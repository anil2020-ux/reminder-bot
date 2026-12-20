"""Queue status changes for each enabled delivery channel."""

from html import escape

from sqlalchemy import select

from .db import DM, Delivery
from .notifications import announce_creation, broadcast, enabled, turn_key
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
    return cfg.telegram if "telegram" in enabled(task) else None


def encouragement(task, status, hour):
    if status == "returned":
        return "Your admin asked for another pass. You’ve got this! 💪"
    if status == "pending":
        return NUDGES[(hour - 1) % len(NUDGES)]
    choices = THANKS if status == "done" else SKIPS
    return choices[(task.id + task.due // 86400 + task.due // 60) % len(choices)]


def message(task, status, hour=0):
    note = encouragement(task, status, hour)
    person = task.owner
    name = escape(person.name)
    if person.telegram:
        name = f'<a href="tg://user?id={person.telegram}">{name}</a>'
    if status == "returned":
        heading = "↩️ Please take another look"
        footer = "Tap Report done when you’re ready."
    elif status == "pending":
        heading = "⏳ Still pending"
        footer = "Tap Report done or Skip turn below."
    else:
        heading = "✅ Done" if status == "done" else "⏭ Skipped"
        footer = f"<i>Task #{task.id}</i>"
    return f"<b>{heading} · {escape(task.title)}</b>\n\n{name}, {note[0].lower() + note[1:]}\n\n{footer}"


def enqueue(session, task, status, now, hour=0):
    broadcast(
        session,
        task,
        status,
        now,
        offset=-hour * HOUR,
        note=encouragement(task, status, hour),
    )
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
    if status == "returned":
        payload["returned_at"] = now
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
    hour = max(0, (now - review.reported_at) // HOUR)
    broadcast(
        session,
        task,
        "review" if hour else "submitted",
        now,
        suffix=f"review_{review.id}",
        offset=-hour * HOUR,
        review=review.id,
    )
    chat = destination(task)
    if not chat:
        return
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


def assignment(session, task, now, *, created=False):
    """Notify opted-in assignees unless a normal reminder is already due."""
    if task.status != "pending":
        return
    person = task.owner
    if created:
        announce_creation(session, task, now)
    if task.due - max(task.offsets or task.group.offsets) <= now:
        return
    if not created:
        broadcast(session, task, "assignment", now, suffix=f"assignment_{person.id}")
    if (
        not destination(task)
        or not person.telegram
        or not session.get(DM, person.telegram)
    ):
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
