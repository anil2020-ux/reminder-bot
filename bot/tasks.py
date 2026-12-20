import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from dateutil.relativedelta import relativedelta
from dateutil.tz import datetime_exists, resolve_imaginary

from .db import Member, Turn


def number(value):
    if not re.fullmatch("[1-9][0-9]{0,18}", str(value)) or int(value) >= 2**63:
        raise ValueError("Expected a positive numeric ID.")
    return int(value)


def zone(value):
    try:
        return ZoneInfo(value)
    except (ValueError, ZoneInfoNotFoundError):
        raise ValueError("Use an IANA timezone like Europe/London.")


def local(task):
    return datetime.fromtimestamp(task.due, zone(task.group.timezone))


def duration(value):
    match = re.fullmatch(r"([0-9]{1,6})([mhdw])", value)
    if not match:
        raise ValueError("Use intervals like 30m, 2h, 3d or 2w.")
    seconds = int(match[1]) * {"m": 60, "h": 3600, "d": 86400, "w": 604800}[match[2]]
    if not 60 <= seconds <= 366 * 86400:
        raise ValueError("Interval must be between one minute and 366 days.")
    return seconds


def offsets(value):
    items = sorted(
        {0 if x == "0" else duration(x) for x in value.split(",")}, reverse=True
    )
    if len(items) > 10:
        raise ValueError("Use up to ten offsets.")
    return items


def channels(value):
    items = sorted(set(value.split(",")))
    if set(items) - {"discord", "telegram", "email"}:
        raise ValueError("Choose discord,telegram,email.")
    return items


def label(value, limit=80):
    if not value.strip() or len(value) > limit or not value.isprintable():
        raise ValueError(f"Use 1–{limit} printable characters.")
    return value.strip()


def member(session, group, value):
    person = session.get(Member, number(value))
    if not person or person.group_id != group.id:
        raise ValueError("Unknown group member. See /settings members.")
    return person


def next_occurrence(task, now, *, rotate_once=False):
    rule = task.recurrence
    if rule == "none":
        return
    current = local(task)
    if rule in ("daily", "weekly", "monthly"):
        steps = 0
        while True:
            steps += 1
            delta = (
                relativedelta(months=steps, day=task.anchor)
                if rule == "monthly"
                else timedelta(days=steps * (7 if rule == "weekly" else 1))
            )
            due = int(resolve_imaginary(current + delta).timestamp())
            if due > now:
                break

    else:
        period = duration(rule)
        steps = max(1, (now - task.due) // period + 1)
        due = task.due + steps * period
    return due, (task.turn + (1 if rotate_once else steps)) % len(task.rotation)


def advance(task, now, *, rotate_once=False):
    upcoming = next_occurrence(task, now, rotate_once=rotate_once)
    if not upcoming:
        return
    task.due, task.turn = upcoming
    task.status = "pending"


def edit(session, task, fields, now):
    task.processed = False
    if not fields or fields.keys() - {
        "title",
        "description",
        "assigned",
        "due",
        "recurrence",
        "offsets",
        "channels",
        "status",
    }:
        raise ValueError(
            "Fields: title description assigned due recurrence offsets channels status."
        )
    if "title" in fields:
        task.title = label(fields["title"], 120)
    if "description" in fields:
        task.description = (
            label(fields["description"], 800) if fields["description"] else ""
        )
    if "due" in fields:
        try:
            dt = datetime.strptime(fields["due"], "%Y-%m-%dT%H:%M").replace(
                tzinfo=zone(task.group.timezone)
            )
            if not datetime_exists(dt) or not now < dt.timestamp() or dt.year > 2100:
                raise ValueError
        except ValueError:
            raise ValueError("Use a future local time YYYY-MM-DDTHH:MM through 2100.")
        task.due = int(dt.timestamp())
        task.anchor = dt.day
    if "recurrence" in fields:
        rule = fields["recurrence"]
        if rule not in ("none", "daily", "weekly", "monthly"):
            duration(rule)
        task.recurrence = rule
        task.anchor = local(task).day
    if "assigned" in fields:
        ids = fields["assigned"].split(",")
        if len(set(ids)) != len(ids):
            raise ValueError("Rotation members must be distinct.")
        people = [member(session, task.group, x) for x in ids]
        task.rotation = [Turn(position=i, member=p) for i, p in enumerate(people)]
        task.turn = 0
    for key, parse in [("channels", channels), ("offsets", offsets)]:
        if key in fields:
            setattr(task, key, None if fields[key] == "default" else parse(fields[key]))
    if "status" in fields:
        if fields["status"] not in ("done", "skipped", "pending"):
            raise ValueError("Use pending, done or skipped.")
        task.status = fields["status"]
