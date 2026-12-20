import asyncio
import logging
import time

from sqlalchemy import select

from .db import DM, Delivery, Task
from .encouragement import HOUR, destination, enqueue, message, request_review, turn_key
from .notifications import format_payload, recipients, snapshot, still_valid
from .tasks import advance, local
from .telegram_ui import card

log = logging.getLogger(__name__)


def targets(s, t):
    cfg = t.group.settings
    p = t.owner
    for provider, recipient in recipients(t):
        yield provider, recipient
        if provider == "discord" and p.discord:
            yield "discord_dm", p.discord
    if destination(t):
        yield "telegram", cfg.telegram
        if p.telegram and s.get(DM, p.telegram):
            yield "telegram_dm", p.telegram


def payload(t, channel, recipient, now):
    if channel in ("email", "discord"):
        return format_payload(snapshot(t, "reminder", now), channel, recipient)
    p = t.owner
    due = local(t)
    who = p.name
    if channel.startswith("discord") and p.discord:
        who = f"<@{p.discord}>"
    lines = [t.title, f"Assigned to {who}", f"Due {due:%Y-%m-%d %H:%M %Z}"]
    if t.description:
        lines.append(t.description)
    if len(t.rotation) > 1:
        following = t.rotation[(t.turn + 1) % len(t.rotation)].member
        lines.append("Next: " + following.name)
    return {
        "title": t.title,
        "date": str(due.date()),
        "recipient": recipient,
        "text": card(t, reminder=True)
        if channel.startswith("telegram")
        else "\n".join(lines),
        "mention": p.discord,
        **({"turn": turn_key(t)} if channel.startswith("telegram") else {}),
    }


def collect(factory, now):
    with factory.begin() as s:
        for waiting in s.scalars(select(Task).where(Task.status == "review")):
            request_review(s, waiting, now)
        tasks = s.scalars(
            select(Task).where(
                Task.status == "pending",
                (Task.processed.is_(False) | (Task.due <= now - HOUR)),
                Task.due <= now + 366 * 86400,
            )
        )
        for task in tasks:
            chat = destination(task)
            hour = (now - task.due) // HOUR
            follow_up = bool(chat) or task.recurrence == "none"
            if follow_up and hour >= 1:
                # A return notice already asks the assignee to act in this slot.
                returned = s.scalar(
                    select(Delivery.payload)
                    .where(
                        Delivery.task_id == task.id,
                        Delivery.due == task.due,
                        Delivery.channel == "telegram_returned",
                    )
                    .order_by(Delivery.id.desc())
                    .limit(1)
                )
                if (
                    not returned
                    or returned.get("returned_at", 0) < task.due + hour * HOUR
                ):
                    enqueue(s, task, "pending", now, hour)
            if task.processed:
                if not chat and task.recurrence != "none":
                    task.processed = False
                    advance(task, now)
                continue
            offsets = task.offsets if task.offsets is not None else task.group.offsets
            offset = min((x for x in offsets if task.due - x <= now), default=None)
            if offset is not None:
                sent = set(
                    s.scalars(
                        select(Delivery.channel).where(
                            Delivery.task_id == task.id,
                            Delivery.due == task.due,
                            Delivery.offset == offset,
                        )
                    )
                )
                for channel, recipient in targets(s, task):
                    if (
                        channel in ("email", "discord", "telegram")
                        and follow_up
                        and hour >= 1
                    ):
                        # On recovery the latest hourly check-in replaces the stale group post.
                        continue
                    if channel not in sent:
                        s.add(
                            Delivery(
                                task_id=task.id,
                                due=task.due,
                                offset=offset,
                                channel=channel,
                                payload=payload(task, channel, recipient, now),
                                retry_at=now,
                            )
                        )
            if now >= task.due and task.recurrence != "none" and not chat:
                advance(task, now)
            elif now >= task.due:
                # Ordinary reminders are complete. Keep the current turn open for follow-ups.
                task.processed = True


class ClosedDM(Exception):
    pass


class Worker:
    def __init__(self, factory, senders):
        self.factory = factory
        self.senders = senders
        self.running = set()
        self.jobs = set()

    async def tick(self):
        now = int(time.time())
        collect(self.factory, now)
        with self.factory() as s:
            ids = list(
                s.scalars(
                    select(Delivery.id).where(
                        Delivery.state == "queued", Delivery.retry_at <= now
                    )
                )
            )
        for key in ids:
            if key not in self.running:
                self.running.add(key)
                job = asyncio.create_task(self.deliver(key))
                self.jobs.add(job)
                job.add_done_callback(self.jobs.discard)

    async def deliver(self, key):
        try:
            with self.factory.begin() as s:
                row = s.get(Delivery, key)
                if row.state != "queued":
                    return
                if "_assignment_" in row.channel:
                    task = s.get(Task, row.task_id)
                    if not task or row.due - max(
                        task.offsets or task.group.offsets
                    ) <= int(time.time()):
                        # A scheduled reminder now covers the assignment after downtime.
                        row.state = "cancelled"
                        return
                if row.payload.get("event") and not still_valid(
                    s.get(Task, row.task_id), row, int(time.time())
                ):
                    row.state = "cancelled"
                    return
                if row.channel == "telegram" and int(time.time()) >= row.due + HOUR:
                    # A queued pre-restart reminder is superseded by the hourly check-in.
                    row.state = "cancelled"
                    return
                if row.payload.get("turn"):
                    task = s.get(Task, row.task_id)
                    if (
                        not task
                        or task.status != "pending"
                        or not destination(task)
                        or turn_key(task) != row.payload["turn"]
                    ):
                        row.state = "cancelled"
                        return
                    private = row.channel == "telegram_dm" or row.channel.startswith(
                        "telegram_assignment_"
                    )
                    if private and (
                        task.owner.telegram != row.payload["recipient"]
                        or not s.get(DM, row.payload["recipient"])
                    ):
                        row.state = "cancelled"
                        return
                if row.channel.startswith("telegram_review_"):
                    task = s.get(Task, row.task_id)
                    if (
                        not task
                        or not task.review
                        or task.review.id != row.payload["review"]
                        or destination(task) != row.payload["recipient"]
                        or (int(time.time()) - task.review.reported_at) // HOUR
                        != -row.offset // HOUR
                    ):
                        row.state = "cancelled"
                        return
                if row.channel in {
                    "telegram_pending",
                    "telegram_done",
                    "telegram_returned",
                    "telegram_skipped",
                }:
                    task = s.get(Task, row.task_id)
                    if not task or destination(task) != row.payload["recipient"]:
                        row.state = "cancelled"
                        return
                    if row.channel == "telegram_pending":
                        now = int(time.time())
                        if (
                            task.status != "pending"
                            or task.due != row.due
                            or (now - task.due) // HOUR != -row.offset // HOUR
                        ):
                            row.state = "cancelled"
                            return
                        row.payload = {
                            **row.payload,
                            "text": message(task, "pending", -row.offset // HOUR),
                        }
                row.attempts += 1
                channel, data, attempt = row.channel, row.payload, row.attempts
            recipient = data["recipient"]
            info = (channel, recipient, attempt)
            log.info("Sending %s to %s attempt %s", *info)
            state = "sent"
            refused = None
            try:
                refused = await asyncio.wait_for(
                    self.senders[channel.split("_")[0]](channel, data), 60
                )
                if refused:
                    raise RuntimeError("Partial SMTP rejection")
                log.info("Success %s to %s attempt %s", *info)
            except Exception as exc:  # noqa: BLE001
                log.warning(
                    "Failed %s to %s attempt %s error=%s", *info, type(exc).__name__
                )
                state = (
                    "failed" if isinstance(exc, ClosedDM) or attempt >= 4 else "queued"
                )
                if isinstance(exc, ClosedDM) and (
                    channel == "telegram_dm"
                    or channel.startswith("telegram_assignment_")
                ):
                    with self.factory.begin() as s:
                        dm = s.get(DM, recipient)
                        if dm:
                            s.delete(dm)
            with self.factory.begin() as s:
                row = s.get(Delivery, key)
                if row.state == "cancelled":
                    return
                if refused:
                    row.payload = {**data, "envelope": list(refused)}
                row.state = state
                row.retry_at = (
                    int(time.time()) + 5 * 2 ** (attempt - 1)
                    if state == "queued"
                    else None
                )
        finally:
            self.running.discard(key)
