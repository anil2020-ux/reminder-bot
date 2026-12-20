"""Telegram group messages for an individual task occurrence."""

from html import escape

from sqlalchemy import select

from .db import DM, Delivery
from .telegram_ui import card

HOUR = 3600
NUDGES = (
    "A little progress counts. You’ve got this! 💪",
    "One small step is a great start. Thanks for helping out! 🌱",
    "Need a hand? It’s okay to ask the group. 🤝",
    "Every bit helps. Thanks for making time for the team! 🙌",
)
THANKS = (
    "Thanks for taking care of it. You made everyone’s day a little easier! 🙌",
    "Nice work! We appreciate you doing your part. 🌟",
    "Thanks for pitching in. That’s one less thing for the group to worry about! 🎉",
)
SKIPS = (
    "Plans change. Thanks for letting the group know. You’ve got the next one! 🌱",
    "No worries. Everyone needs a little flexibility sometimes. 🤝",
    "It’s okay to take a pause. Thanks for keeping us in the loop! 💛",
)


def destination(task):
    cfg = task.group.settings
    if "telegram" in cfg.enabled and (
        task.channels is None or "telegram" in task.channels
    ):
        return cfg.telegram
    return None


def message(task, status, hour=0):
    person = task.owner
    name = escape(person.name)
    if person.telegram:
        name = f'<a href="tg://user?id={person.telegram}">{name}</a>'
    if status == "returned":
        heading = "↩️ Please take another look"
        note = "Your admin asked for another pass. You’ve got this! 💪"
        footer = "Tap Report done when you’re ready."
    elif status == "pending":
        heading = "⏳ Still pending"
        footer = "Tap Report done or Skip turn below."
        note = NUDGES[(hour - 1) % len(NUDGES)]
    else:
        heading = "✅ Done" if status == "done" else "⏭ Skipped"
        footer = f"<i>Task #{task.id}</i>"
        choices = THANKS if status == "done" else SKIPS
        note = choices[(task.id + task.due // 86400 + task.due // 60) % len(choices)]
    return f"<b>{heading} · {escape(task.title)}</b>\n\n{name}, {note[0].lower() + note[1:]}\n\n{footer}"


def enqueue(session, task, status, now, hour=0):
    chat = destination(task)
    if not chat:
        return
    channel = "telegram_" + status
    # Separate delivery keys for each hourly slot and each terminal status.
    exists = session.scalar(
        select(Delivery.id).where(
            Delivery.task_id == task.id,
            Delivery.due == task.due,
            Delivery.channel == channel,
            Delivery.offset == -hour * HOUR,
        )
    )
    if exists is not None:
        return
    payload = {"recipient": chat, "text": message(task, status, hour)}
    if status in ("pending", "returned"):
        payload["turn"] = turn_key(task)
    session.add(
        Delivery(
            task_id=task.id,
            due=task.due,
            channel=channel,
            offset=-hour * HOUR,
            retry_at=now,
            payload=payload,
        )
    )


def request_review(session, task, now):
    review = task.review
    chat = destination(task)
    if not chat:
        return
    hour = (now - review.reported_at) // HOUR
    channel = f"telegram_review_{review.id}"
    if (
        session.scalar(
            select(Delivery.id).where(
                Delivery.task_id == task.id,
                Delivery.channel == channel,
                Delivery.offset == -hour * HOUR,
            )
        )
        is not None
    ):
        return
    heading = "🔎 Ready for review" if not hour else "⏳ Waiting for review"
    text = (
        f"<b>{heading} · {escape(task.title)}</b>\n\n"
        f"{escape(task.owner.name)} reported this task done.\n"
        f"Admins, please check the work and choose below.\n\n<i>Task #{task.id}</i>"
    )
    session.add(
        Delivery(
            task_id=task.id,
            due=task.due,
            channel=channel,
            offset=-hour * HOUR,
            retry_at=now,
            payload={"recipient": chat, "text": text, "review": review.id},
        )
    )


def cancel_queued(session, task_id, due):
    for row in session.scalars(
        select(Delivery).where(
            Delivery.task_id == task_id, Delivery.due == due, Delivery.state == "queued"
        )
    ):
        row.state = "cancelled"


def turn_key(task):
    return f"{task.id}:{task.due}:{task.owner.id}"


def assignment(session, task, now):
    """Notify opted-in assignees unless a normal reminder is already due."""
    if task.status != "pending" or not destination(task):
        return
    person = task.owner
    if not person.telegram or not session.get(DM, person.telegram):
        return
    if task.due - max(task.offsets or task.group.offsets) <= now:
        return
    channel = f"telegram_assignment_{person.id}"
    if session.scalar(
        select(Delivery.id).where(
            Delivery.task_id == task.id,
            Delivery.due == task.due,
            Delivery.channel == channel,
        )
    ):
        return
    session.add(
        Delivery(
            task_id=task.id,
            due=task.due,
            offset=0,
            channel=channel,
            retry_at=now,
            payload={
                "recipient": person.telegram,
                "turn": turn_key(task),
                "text": "📌 <b>Your new turn</b>\n\n" + card(task),
            },
        )
    )
