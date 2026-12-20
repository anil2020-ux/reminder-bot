"""Shared task snapshots for email and Discord. Keep user input as plain text."""

from datetime import datetime
from html import escape

from sqlalchemy import select

from .db import Delivery
from .tasks import local, next_occurrence
from .telegram_ui import repeat, when

LABELS = {
    "created": "New task",
    "reminder": "Reminder",
    "assignment": "New assignment",
    "pending": "Overdue",
    "submitted": "Verification requested",
    "review": "Verification reminder",
    "returned": "Changes requested",
    "done": "Task completed",
    "skipped": "Turn skipped",
}


def enabled(task):
    channels = set(task.group.settings.enabled)
    return channels if task.channels is None else channels.intersection(task.channels)


def recipients(task):
    channels = enabled(task)
    if "email" in channels:
        addresses = sorted({m.email for m in task.group.members if m.email})
        if addresses:
            yield "email", addresses
    if "discord" in channels and task.group.settings.discord:
        yield "discord", task.group.settings.discord


def latest_offset(task, now):
    offsets = task.offsets if task.offsets is not None else task.group.offsets
    return min((x for x in offsets if task.due - x <= now), default=None)


def snapshot(task, event, now=None, note=None):
    due = local(task)
    owner = task.owner.name
    lead = {
        "created": "Hi everyone! A new task has been added. Here are the details.",
        "assignment": f"{owner}, this turn is yours. Please check the due date below.",
        "reminder": f"{owner}, your scheduled task is coming up."
        if now is not None and now < task.due
        else f"{owner}, this task is due.",
        "submitted": f"{owner} reported this task complete. A group admin needs to verify it in Telegram.",
        "review": f"{owner} is waiting for verification. Admins, please approve or send this turn back in Telegram.",
        "returned": f"{owner}, an admin requested another pass. Please check the task and report it again in Telegram when ready.",
    }.get(event)
    if not lead:
        lead = f"{owner}, {note[0].lower() + note[1:]}"
    fields = [
        ("Assigned to", owner),
        ("Due", when(due)),
        ("Schedule", repeat(task.recurrence)),
    ]
    if event == "created":
        following = task.rotation[(task.turn + 1) % len(task.rotation)].member
        fields = [
            ("Assigned to", owner),
            ("Date", f"{due:%a, %b} {due.day}, {due.year}"),
            ("Time", due.strftime("%I:%M %p %Z").lstrip("0")),
            ("Due cycle", repeat(task.recurrence)),
            (
                "Next person",
                following.name if task.recurrence != "none" else "No next turn",
            ),
        ]
    if task.description:
        fields.append(("Details", task.description))
    if event in ("done", "skipped") and task.recurrence != "none":
        timestamp, turn = next_occurrence(
            task,
            now,
            rotate_once="telegram" in enabled(task)
            and bool(task.group.settings.telegram),
        )
        fields.extend(
            [
                ("Next turn", task.rotation[turn].member.name),
                ("Next due", when(datetime.fromtimestamp(timestamp, due.tzinfo))),
            ]
        )
    elif event != "created" and len(task.rotation) > 1:
        fields.append(
            (
                "Next turn",
                task.rotation[(task.turn + 1) % len(task.rotation)].member.name,
            )
        )
    return {
        "event": event,
        "task_id": task.id,
        "title": task.title,
        "date": str(due.date()),
        "lead": lead,
        "fields": fields,
        "mention": task.owner.discord,
        "owner": task.owner.id,
    }


def format_payload(data, provider, recipient):
    if data["event"] == "created" and provider == "discord":
        lines = [data["lead"], "", f"📌 **{data['title']}**"]
    else:
        lines = [f"{LABELS[data['event']]} · {data['title']}", data["lead"], ""]
    for label, value in data["fields"]:
        if provider == "discord" and label == "Assigned to" and data["mention"]:
            value = f"<@{data['mention']}>"
        lines.append(f"{label}: {value}")
    return {**data, "recipient": recipient, "text": "\n".join(lines)}


def announce_creation(session, task, now):
    """An announcement also fills any group reminder slot already due."""
    targets = dict(recipients(task))
    if "telegram" in enabled(task) and task.group.settings.telegram:
        targets["telegram"] = task.group.settings.telegram
    offset = latest_offset(task, now)
    data = snapshot(task, "created", now)
    for provider, recipient in targets.items():
        if provider == "telegram":
            lines = [f"👋 {data['lead']}", "", f"📌 <b>{escape(task.title)}</b>", ""]
            for label, value in data["fields"]:
                value = escape(value)
                if label == "Assigned to" and task.owner.telegram:
                    value = f'<a href="tg://user?id={task.owner.telegram}">{value}</a>'
                lines.append(f"{label}  ·  <b>{value}</b>")
            payload = {
                "recipient": recipient,
                "text": "\n".join(lines),
                "turn": turn_key(task),
                "event": "created",
            }
        else:
            payload = format_payload(data, provider, recipient)
        session.add(
            Delivery(
                task_id=task.id,
                due=task.due,
                retry_at=now,
                channel=provider if offset is not None else f"{provider}_created",
                offset=offset if offset is not None else -1,
                payload=payload,
            )
        )


def turn_key(task):
    return f"{task.id}:{task.due}:{task.owner.id}"


def broadcast(
    session, task, event, now, *, suffix=None, offset=0, note=None, review=None
):
    """Reserve each group delivery separately under the existing unique key."""
    data = None
    for provider, recipient in recipients(task):
        channel = f"{provider}_{suffix or event}"
        if session.scalar(
            select(Delivery.id).where(
                Delivery.task_id == task.id,
                Delivery.due == task.due,
                Delivery.channel == channel,
                Delivery.offset == offset,
            )
        ):
            continue
        if data is None:
            data = snapshot(task, event, now, note)
        payload = format_payload(data, provider, recipient)
        if review is not None:
            payload["review"] = review
        session.add(
            Delivery(
                task_id=task.id,
                due=task.due,
                offset=offset,
                channel=channel,
                payload=payload,
                retry_at=now,
            )
        )


def still_valid(task, row, now):
    """Drop obsolete notifications and never add new people to an older email."""
    if not task:
        return False
    data = row.payload
    provider = row.channel.split("_")[0]
    if data.get("event") == "created":
        offset = latest_offset(task, now)
        if (
            task.due != row.due
            or now >= task.due + 3600
            or (offset is not None and offset != row.offset)
        ):
            return False
        if provider == "telegram":
            return (
                "telegram" in enabled(task)
                and data["recipient"] == task.group.settings.telegram
            )
    target = dict(recipients(task)).get(provider)
    if not target:
        return False
    if provider == "email":
        addresses = [addr for addr in data["recipient"] if addr in target]
        envelope = [
            addr for addr in data.get("envelope", addresses) if addr in addresses
        ]
        if not envelope:
            return False
        row.payload = {**data, "recipient": addresses, "envelope": envelope}
    elif target != data["recipient"]:
        return False
    event = data.get("event", "reminder")
    if event in ("done", "skipped"):
        return True
    if event in ("submitted", "review"):
        return bool(
            task.review
            and task.review.id == data["review"]
            and (now - task.review.reported_at) // 3600 == -row.offset // 3600
        )
    if (
        event == "reminder"
        and ("telegram" not in enabled(task) or not task.group.settings.telegram)
        and task.recurrence != "none"
    ):
        # Non-Telegram repeats advance immediately after the due send is queued.
        return True
    if (
        task.due != row.due
        or task.status != "pending"
        or task.owner.id != data.get("owner", task.owner.id)
    ):
        return False
    if event == "pending":
        return (now - task.due) // 3600 == -row.offset // 3600
    return event != "reminder" or now < row.due + 3600
