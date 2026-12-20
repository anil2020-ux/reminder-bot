"""Small Telegram HTML components. Escape user text before combining markup."""

import time
from html import escape

from .tasks import local


def repeat(rule):
    if rule == "none":
        return "One time"
    if rule in ("daily", "weekly", "monthly"):
        return rule.capitalize()
    count = int(rule[:-1])
    unit = {"m": "minute", "h": "hour", "d": "day", "w": "week"}[rule[-1]]
    return f"Every {count} {unit}s" if count != 1 else f"Every {unit}"


def when(dt):
    clock = dt.strftime("%I:%M %p").lstrip("0")
    return f"{dt:%a, %b} {dt.day}, {dt.year} · {clock} {dt:%Z}".strip()


def reminders(seconds):
    def lead(value):
        if not value:
            return "At due time"
        for size, unit in ((86400, "day"), (3600, "hour"), (60, "minute")):
            if value % size == 0:
                n = value // size
                return f"{n} {unit}{'s' if n != 1 else ''} before"

    return " · ".join(lead(v) for v in seconds)


def card(task, *, detail=False, reminder=False):
    person = task.owner
    name = escape(person.name)
    if reminder and person.telegram:
        name = f'<a href="tg://user?id={person.telegram}">{name}</a>'
    status = task.status
    if status == "pending" and task.due < time.time():
        status = "overdue"
    icon = {
        "review": "🔎",
        "pending": "◻️",
        "overdue": "🔴",
        "done": "✅",
        "skipped": "⏭",
    }[status]
    if status == "review":
        status = "awaiting verification"
    title = escape(task.title)
    heading = (
        f"🔔 <b>{title}</b>"
        if reminder
        else f"{icon} <b>{title}</b>  ·  {status.capitalize()}  <i>#{task.id}</i>"
    )
    lines = [heading, f"Assigned to <b>{name}</b>", f"📅 {when(local(task))}"]
    if task.recurrence != "none" or detail:
        lines.append("↻ " + repeat(task.recurrence))
    if len(task.rotation) > 1:
        order = task.rotation[task.turn :] + task.rotation[: task.turn]
        lines.append("Next: " + escape(order[1].member.name))
        if detail:
            names = " → ".join(turn.member.name for turn in order)
            lines.append(
                "\n<b>Turn order</b>\n"
                + escape(names[:1400] + ("…" if len(names) > 1400 else ""))
            )
    if (detail or reminder) and task.description:
        lines.append("\n" + escape(task.description))
    if detail:
        lines.append(
            "\n<b>Reminders</b>\n" + reminders(task.offsets or task.group.offsets)
        )

    if reminder:
        lines.append(f"\n<i>Task #{task.id}</i>")
    return "\n".join(lines)


def settings(group):
    linked = [
        f"{key.title()}  <code>{getattr(group.settings, key)}</code>"
        for key in ("telegram", "discord")
        if getattr(group.settings, key)
    ]
    enabled = ", ".join(x.title() for x in group.settings.enabled) or "Paused"
    return (
        f"⚙️ <b>Group settings</b>\n\n🌐 <b>Time zone</b>\n{escape(group.timezone)}"
        f"\n\n🔔 <b>Default reminders</b>\n{reminders(group.offsets)}"
        f"\n\n📣 <b>Delivery</b>\n{escape(enabled)}"
        + "\n\n<b>Linked chats</b>\n"
        + "\n".join(linked)
    )


def member(person):
    lines = [f"<b>{escape(person.name)}</b>  ·  #{person.id}"]
    for service in ("telegram", "discord", "email"):
        val = getattr(person, service)
        if val:
            lines.append(f"{service.title()}  <code>{escape(str(val))}</code>")
    return "\n".join(lines)


def pages(text):
    """Break between complete paragraphs so Telegram never sees partial tags."""
    page = ""
    for part in text.split("\n\n"):
        if page and len(page) + len(part) > 3400:
            yield page
            page = ""
        page = page + "\n\n" + part if page else part
    if page:
        yield page


def result(action, task):
    heading = {
        "approve": "✅ Completion verified",
        "add": "✅ Task created",
        "edit": "✅ Changes saved",
        "done": "✅ Turn completed",
        "skip": "⏭ Turn skipped",
    }[action]
    if action in ("done", "skip") and task.recurrence != "none":
        heading += " · Next turn"
    return f"<b>{heading}</b>\n\n{card(task)}"


def notice(text):
    if text == "Settings saved." or text.startswith(("Member #", "Linked.")):
        return "✅ " + escape(text)
    if text.startswith("Private link code"):
        return f"🔐 <b>Private link code</b>\nValid for 10 minutes\n\n<code>{escape(text.split()[-1])}</code>"
    return escape(text)
