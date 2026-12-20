import asyncio
import logging
import time
from html import escape

from sqlalchemy import select

from .db import DM, Delivery, Task
from .tasks import advance, local

log = logging.getLogger(__name__)


def targets(s, t):
    cfg = t.group.settings
    enabled = set(cfg.enabled)
    if t.channels is not None:
        enabled.intersection_update(t.channels)
    p = t.owner
    if "discord" in enabled and cfg.discord:
        yield "discord", cfg.discord
        if p.discord:
            yield "discord_dm", p.discord
    if "telegram" in enabled and cfg.telegram:
        yield "telegram", cfg.telegram
        if p.telegram and s.get(DM, p.telegram):
            yield "telegram_dm", p.telegram
    if "email" in enabled:
        emails = sorted({m.email for m in t.group.members if m.email})
        if emails:
            yield "email", emails


def payload(t, channel, recipient):
    p = t.owner
    due = local(t)
    who = p.name
    safe = str
    if channel.startswith("telegram"):
        safe = escape
        who = escape(p.name)
        if p.telegram:
            who = f'<a href="tg://user?id={p.telegram}">{who}</a>'
    if channel.startswith("discord") and p.discord:
        who = f"<@{p.discord}>"
    lines = [safe(t.title), f"Assigned to {who}", f"Due {due:%Y-%m-%d %H:%M %Z}"]
    if t.description:
        lines.append(safe(t.description))
    if len(t.rotation) > 1:
        following = t.rotation[(t.turn + 1) % len(t.rotation)].member
        lines.append("Next: " + safe(following.name))
    return {
        "title": t.title,
        "date": str(due.date()),
        "recipient": recipient,
        "text": "\n".join(lines),
        "mention": p.discord,
    }


def collect(factory, now):
    with factory.begin() as s:
        tasks = s.scalars(
            select(Task).where(
                Task.status == "pending",
                Task.processed.is_(False),
                Task.due <= now + 366 * 86400,
            )
        )
        for task in tasks:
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
                    if channel not in sent:
                        s.add(
                            Delivery(
                                task_id=task.id,
                                due=task.due,
                                offset=offset,
                                channel=channel,
                                payload=payload(task, channel, recipient),
                                retry_at=now,
                            )
                        )
            if now >= task.due and task.recurrence != "none":
                advance(task, now)
            elif now >= task.due:
                # Keep overdue one-offs actionable but stop generating new deliveries.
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
                if isinstance(exc, ClosedDM) and channel == "telegram_dm":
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
