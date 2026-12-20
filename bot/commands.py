import secrets
import shlex
import time

from sqlalchemy import select

from .db import Delivery, Group, Member, Review, Settings, Task
from .email import address
from .encouragement import (
    assignment,
    cancel_queued,
    destination,
    enqueue,
    request_review,
)
from .tasks import advance, channels, edit, label, local, member, number, offsets, zone


def group_for(s, platform, chat, channel):
    field = Settings.guild if platform == "discord" else Settings.telegram
    cfg = s.scalar(select(Settings).where(field == chat))
    if cfg:
        return s.get(Group, cfg.group_id)
    cfg = Settings(enabled=[platform])
    if platform == "discord":
        cfg.guild = chat
        cfg.discord = channel
    else:
        cfg.telegram = chat
    group = Group(settings=cfg)
    s.add(group)
    s.flush()
    return group


def observe(group, platform, uid, name):
    person = next((p for p in group.members if getattr(p, platform) == uid), None)
    if not person:
        person = Member(name=" ".join(name.split())[:80] or str(uid))
        setattr(person, platform, uid)
        group.members.append(person)
    return person


def parse(args):
    result = {}
    for item in args:
        key, sep, value = item.partition("=")
        if not sep or key in result:
            raise ValueError(
                "Use unique key=value fields. Quote text containing spaces."
            )
        result[key] = value
    return result


def link(s, g, platform, code, now):
    cfg = s.scalar(
        select(Settings).where(Settings.link == code, Settings.expires > now)
    )
    source = g.settings
    if (
        not cfg
        or cfg is source
        or getattr(cfg, "guild" if platform == "discord" else "telegram")
    ):
        raise ValueError("Invalid or expired code, or destination already linked.")
    if (source.guild and source.telegram) or s.scalar(
        select(Task.id).where(Task.group_id == g.id)
    ):
        raise ValueError("Redeem in a standalone group with no tasks.")
    target = s.get(Group, cfg.group_id)
    for person in list(g.members):
        uid = getattr(person, platform)
        if not uid or person.email or (person.discord and person.telegram):
            raise ValueError("Redeem in a fresh group with only automatic members.")
        observe(target, platform, uid, person.name)
    ids = (source.guild, source.discord, source.telegram)
    s.delete(g)
    s.flush()
    if platform == "discord":
        cfg.guild, cfg.discord = ids[:2]
    else:
        cfg.telegram = ids[2]
    cfg.link = cfg.expires = None
    cfg.enabled = sorted(set(cfg.enabled + [platform]))
    return "Linked. Review /settings members and merge matching accounts."


def settings(s, g, platform, args, now, channel):
    cfg = g.settings
    if not args:
        return f"{g.timezone} | offsets (seconds) {g.offsets} | enabled {cfg.enabled} | Discord {cfg.discord} | Telegram {cfg.telegram}"
    if args == ["members"]:
        return (
            "\n".join(
                f"{p.id} {p.name} | Discord {p.discord} | Telegram {p.telegram} | {p.email or '-'}"
                for p in g.members
            )
            or "No members."
        )
    if args == ["code"]:
        if cfg.guild and cfg.telegram:
            raise ValueError("Already linked.")
        cfg.link = secrets.token_urlsafe(16)
        cfg.expires = now + 600
        return "Private link code (10 min): " + cfg.link
    if args[0] == "link" and len(args) == 2:
        return link(s, g, platform, args[1], now)
    if args[0] == "member":
        fields = parse(args[1:])
        if not fields or fields.keys() - {"id", "name", "discord", "telegram", "email"}:
            raise ValueError(
                "Use member [id=N] name=... discord=... telegram=... email=..."
            )
        if "id" in fields:
            p = member(s, g, fields.pop("id"))
        else:
            if "name" not in fields:
                raise ValueError("Provide name for a new member.")
            p = Member()
            g.members.append(p)
        for key, value in fields.items():
            if key == "name":
                p.name = label(value)
                continue
            val = (
                None
                if value == "-"
                else (address(value) if key == "email" else number(value))
            )
            if val and any(q is not p and getattr(q, key) == val for q in g.members):
                raise ValueError(
                    "Already assigned. Clear the other record with field=- first."
                )
            setattr(p, key, val)
        s.flush()
        return f"Member #{p.id} saved."
    fields = parse(args)
    if fields.keys() - {"timezone", "offsets", "enabled", "discord"}:
        raise ValueError(
            "Settings: timezone offsets enabled discord, members, member, code or link."
        )
    if "timezone" in fields:
        g.timezone = zone(fields["timezone"]).key
    if "offsets" in fields:
        g.offsets = offsets(fields["offsets"])
    if "discord" in fields:
        if platform != "discord" or number(fields["discord"]) != channel:
            raise ValueError("Run settings in the target Discord channel with its ID.")
        cfg.discord = channel
    if "enabled" in fields:
        enabled = [] if fields["enabled"] == "none" else channels(fields["enabled"])
        if any(not getattr(cfg, key) for key in enabled if key != "email"):
            raise ValueError("Link the chat first.")
        cfg.enabled = enabled
    return "Settings saved."


def summary(t):
    return f"#{t.id} {t.title} | {t.owner.name} (#{t.owner.id}) | {local(t):%Y-%m-%d %H:%M %Z} | {t.recurrence} | {t.status}"


def execute(
    factory,
    platform,
    chat,
    channel,
    uid,
    name,
    admin,
    action,
    raw="",
    *,
    ui=None,
    sole_admin=False,
    expected_turn=None,
    group_reply=False,
):
    describe = ui.card if ui else summary
    try:
        now = int(time.time())
        args = shlex.split(raw)
        with factory.begin() as s:
            g = group_for(s, platform, chat, channel)
            actor = observe(g, platform, uid, name)
            s.flush()
            if action == "join":
                if ui:
                    return f"✅ <b>You’re registered</b> · Member #{actor.id}\nTap Task menu to see the group’s tasks."
                return f"Joined as member #{actor.id}."
            if action == "list":
                query = select(Task).where(Task.group_id == g.id).order_by(Task.due)
                if args == ["upcoming"]:
                    query = query.where(Task.status == "pending", Task.due >= now)
                who = (
                    None
                    if not args or args in (["all"], ["upcoming"])
                    else (actor if args == ["mine"] else member(s, g, args[0]))
                )
                if len(args) > 1:
                    raise ValueError("Use all, upcoming, mine or a member ID.")
                return ("\n\n" if ui else "\n").join(
                    describe(t) for t in s.scalars(query) if not who or t.owner == who
                ) or "No matching tasks."
            if not admin and action not in ("done", "skip"):
                raise ValueError("Group admin required.")
            if action == "settings":
                if ui and not args:
                    return ui.settings(g)
                if ui and args == ["members"]:
                    return "\n\n".join(ui.member(p) for p in g.members) or "No members."
                message = settings(s, g, platform, args, now, channel)
                return ui.notice(message) if ui else message
            old_owner = None
            if action == "add":
                fields = parse(args)
                if not {"title", "due", "assigned"} <= fields.keys():
                    raise ValueError(
                        'Example: title="Rent" assigned=1 due=2030-01-01T09:00'
                    )
                task = Task(group=g, turn=0, status="pending", recurrence="none")
                edit(s, task, fields, now)
                if task.status == "done" and destination(task):
                    raise ValueError(
                        "Create a pending task first. The assignee must report it done."
                    )
                s.add(task)
            else:
                if not args or (action != "edit" and len(args) != 1):
                    raise ValueError("Provide a task ID.")
                decision = action in ("approve", "reject")
                if decision:
                    review = s.get(Review, number(args[0]))
                    if not review:
                        raise ValueError("This review has already been resolved.")
                    task = s.get(Task, review.task_id)
                else:
                    task = s.get(Task, number(args[0]))
                if not task or task.group_id != g.id:
                    raise ValueError("Unknown task.")
                if expected_turn and (
                    task.status != "pending"
                    or not destination(task)
                    or (task.due, task.owner.id) != expected_turn
                ):
                    raise ValueError("This turn has changed. Open Task menu.")
                if not admin and actor != task.owner:
                    raise ValueError("Only the assignee or an admin can do this.")
                if action == "delete":
                    for row in s.scalars(
                        select(Delivery).where(
                            Delivery.task_id == task.id, Delivery.state == "queued"
                        )
                    ):
                        row.state = "cancelled"
                    s.delete(task)
                    return "🗑 <b>Task deleted</b>" if ui else "Deleted."
                if decision:
                    if (
                        platform != "telegram"
                        or task.status != "review"
                        or task.review.id != review.id
                    ):
                        raise ValueError("This review is no longer active.")
                    if (
                        actor == task.owner or uid == review.reporter
                    ) and not sole_admin:
                        raise ValueError("Another admin must verify your own task.")
                    cancel_queued(s, task.id, task.due)
                    task.review = None
                    if action == "reject":
                        task.status = "pending"
                        task.processed = False
                        enqueue(s, task, "returned", now, review.id)
                        return "↩️ Sent back to the assignee. The same turn stays open."
                    fields = {"status": "done"}
                elif task.status == "review":
                    raise ValueError(
                        "Waiting for an admin to approve or return this task."
                    )
                elif action == "done" and destination(task):
                    if task.status != "pending":
                        raise ValueError("Already closed.")
                    if actor != task.owner or not actor.telegram:
                        raise ValueError(
                            "Only the assigned person can report completion. Link their Telegram account first."
                        )
                    cancel_queued(s, task.id, task.due)
                    task.status = "review"
                    task.review = Review(reporter=actor.telegram, reported_at=now)
                    s.flush()
                    request_review(s, task, now)
                    return "🔎 Report received. Waiting for admin verification."
                elif action in ("done", "skip"):
                    if task.status != "pending":
                        raise ValueError("Already closed.")
                    fields = {"status": "done" if action == "done" else "skipped"}
                elif action == "edit":
                    fields = parse(args[1:])
                else:
                    raise ValueError("Unknown action.")
                if (
                    action == "edit"
                    and fields.get("status") == "done"
                    and destination(task)
                ):
                    raise ValueError("The assignee must tap Report done first.")
                old_owner = task.owner.id
                previous_due = task.due
                previous_status = task.status
                edit(s, task, fields, now)
                if previous_due != task.due or task.status != previous_status:
                    cancel_queued(s, task.id, previous_due)
                if task.status != previous_status and task.status in (
                    "done",
                    "skipped",
                ):
                    # Capture the outgoing person before the turn advances.
                    enqueue(s, task, task.status, now)
            if task.status != "pending":
                advance(task, now, rotate_once=bool(destination(task)))
            s.flush()
            if (
                old_owner != task.owner.id
                or action == "approve"
                or fields.get("status") == "skipped"
            ):
                assignment(s, task, now, created=action == "add")
            if (
                group_reply
                and action == "add"
                and task.status == "pending"
                and destination(task)
            ):
                # The queued announcement is also the public confirmation.
                return ""
            return ui.result(action, task) if ui else summary(task)
    except ValueError as exc:
        return ui.notice(str(exc)) if ui else str(exc)
