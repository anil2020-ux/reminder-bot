"""Telegram private menus. Only the current screen's opaque button IDs are valid."""

import secrets
import shlex
from datetime import date, datetime, timedelta

from dateutil.tz import datetime_exists
from sqlalchemy import select
from telegram import InlineKeyboardButton, InlineKeyboardMarkup
from telegram.error import TelegramError

from .commands import execute, observe, summary
from .db import Group, Member, Settings, Task
from .tasks import channels, duration, label, offsets, zone

HOME = ("🏠 Menu", "home")
REMINDERS = [
    ("At due time", "0"),
    ("30 minutes before", "30m"),
    ("1 hour before", "1h"),
    ("1 hour before + at due time", "1h,0"),
    ("1 day before + at due time", "1d,0"),
]
FIELDS = {
    "title": "Task name",
    "assigned": "People / rotation",
    "recurrence": "Repeat",
    "date": "Date and time",
    "offsets": "Reminders",
    "description": "Description",
    "channels": "Channels",
    "status": "Status",
}


def parse_time(value):
    for fmt in ("%H:%M", "%I:%M %p", "%I %p"):
        try:
            return datetime.strptime(value.upper(), fmt).time()
        except ValueError:
            continue
    raise ValueError("Use a time like 8:00 PM or 20:00.")


def arguments(fields):
    return shlex.join([f"{k}={v}" for k, v in fields.items()])


class Menu:
    def __init__(self, factory, update, context):
        self.factory = factory
        self.user = update.effective_user
        self.msg = update.effective_message
        self.bot = context.bot
        self.state = context.user_data.setdefault("menu", {})

    async def show(self, text, choices=(), step=None, home=True):
        actions = {}
        rows = []
        for title, action in [*choices, *([HOME] if home else [])]:
            token = "menu:" + secrets.token_urlsafe(9)
            actions[token] = action
            rows.append([InlineKeyboardButton(title[:60], callback_data=token)])
        self.state.update(actions=actions, step=step)
        for start in range(0, len(text) - 3500, 3500):
            await self.msg.reply_text(text[start : start + 3500])
        await self.msg.reply_text(
            text[((len(text) - 1) // 3500) * 3500 :],
            reply_markup=InlineKeyboardMarkup(rows) if rows else None,
        )

    async def groups(self, preferred=None):
        self.state.clear()
        with self.factory() as s:
            ids = list(
                s.scalars(
                    select(Settings.telegram)
                    .join(Member, Member.group_id == Settings.group_id)
                    .where(
                        Member.telegram == self.user.id, Settings.telegram.is_not(None)
                    )
                )
            )
            if preferred and s.scalar(
                select(Settings.group_id).where(Settings.telegram == preferred)
            ):
                ids = [preferred]
        choices = []
        for chat in ids:
            try:
                if await self.role(chat) is None:
                    continue
                info = await self.bot.get_chat(chat)
                choices.append(
                    (info.title or str(chat), ("select", chat, info.title or str(chat)))
                )
            except TelegramError:
                continue
        if len(choices) == 1:
            return await self.dispatch(choices[0][1])
        if not choices:
            return await self.show(
                "No verified groups yet. Send /join in your group, make the bot an admin, then send /menu here.",
                home=False,
            )
        await self.show("Choose a group", choices, home=False)

    async def role(self, chat):
        record = await self.bot.get_chat_member(chat, self.user.id)
        if record.status in ("administrator", "creator"):
            return True
        if record.status == "member" or (
            record.status == "restricted" and record.is_member
        ):
            return False
        return None

    def command(self, action, raw=""):
        return execute(
            self.factory,
            "telegram",
            self.state["chat"],
            None,
            self.user.id,
            self.user.full_name,
            self.admin,
            action,
            raw,
        )

    async def dispatch(self, action, value=None):
        st = self.state
        if action == "groups":
            return await self.groups()
        if isinstance(action, tuple) and action[0] == "select":
            st.update(chat=action[1], name=action[2])
            action = "home"
        if "chat" not in st:
            return await self.groups()
        try:
            self.admin = await self.role(st["chat"])
        except TelegramError:
            self.admin = None
        if self.admin is None:
            st.clear()
            return await self.show(
                "Cannot verify membership. Check bot admin rights and send /menu.",
                home=False,
            )
        with self.factory.begin() as s:
            cfg = s.scalar(select(Settings).where(Settings.telegram == st["chat"]))
            if not cfg:
                return await self.show(
                    "Group no longer linked. Send /menu.", home=False
                )
            group = s.get(Group, cfg.group_id)
            if action == "home":
                observe(group, "telegram", self.user.id, self.user.full_name)
                s.flush()
            self.group_id = group.id
            self.tz = zone(group.timezone)
            self.people = {str(p.id): p.name for p in group.members}
        if action == "home":
            st.update(fields={}, task=None, selected=[], timezone=None)
            choices = [("📋 View Tasks", "list"), ("🙋 My Tasks", "mine")]
            if self.admin:
                choices.extend(
                    [
                        ("👥 Members", "members"),
                        ("➕ Create Task", "create"),
                        ("✏️ Edit Task", "edit"),
                        ("🗑 Delete Task", "delete"),
                        ("⚙️ Settings", "settings"),
                    ]
                )
            choices.append(("Switch group", "groups"))
            return await self.show(
                f"🏠 {st['name']}\n{self.tz.key}", choices, home=False
            )
        if action in ("mine", "list"):
            return await self.show(
                self.command("list", action if action == "mine" else "all")
            )
        if not self.admin:
            return await self.show("Group admin required.")
        if action == "members":
            return await self.show(
                self.command("settings", "members"),
                [("Add or update member", "member")],
            )
        if action == "settings":
            return await self.show(
                self.command("settings"),
                [
                    ("Timezone", "timezone"),
                    ("Default reminders", "defaults"),
                    ("Enabled channels", "enabled"),
                    ("Advanced settings", "advanced"),
                ],
            )
        if action in ("member", "timezone", "defaults", "enabled", "advanced"):
            hints = {
                "member": 'Enter name="Sam Lee" telegram=123456 or id=2 email=sam@example.com to update.',
                "timezone": "Enter an IANA timezone like America/Chicago.",
                "defaults": "Enter reminders like 1h,0.",
                "enabled": "Enter enabled channels, e.g. telegram or telegram,email or none.",
                "advanced": "Enter settings options, e.g. code or link CODE.",
            }
            if value is None:
                return await self.show(hints[action], step=action)
            raw = {"member": "member " + value, "advanced": value}.get(
                action,
                arguments({"offsets" if action == "defaults" else action: value}),
            )
            return await self.show(self.command("settings", raw))
        if action in ("edit", "delete"):
            with self.factory() as s:
                choices = [
                    (f"#{t.id} {t.title}", ("task", action, t.id))
                    for t in s.scalars(
                        select(Task)
                        .where(Task.group_id == self.group_id)
                        .order_by(Task.due)
                    )
                ]
            return await self.page(
                "Choose a task" if choices else "No tasks yet.", choices, 0
            )
        if isinstance(action, tuple):
            op, *args = action
            if op == "page":
                return await self.page(*args)
            if op == "task":
                mode, tid = args
                with self.factory() as s:
                    task = s.get(Task, tid)
                    if not task or task.group_id != self.group_id:
                        return await self.show("Task no longer available.")
                    text = summary(task)
                if mode == "delete":
                    return await self.show(
                        "Delete this task?\n" + text,
                        [("Confirm deletion", ("remove", tid))],
                    )
                st.update(task=tid, fields={}, selected=[], timezone=None)
                return await self.show(
                    text + "\nChoose a field to edit.",
                    [(name, key) for key, name in FIELDS.items()],
                )
            if op == "remove":
                return await self.show(self.command("delete", str(args[0])))
            if op == "pick":
                person = args[0]
                selected = st["selected"]
                if person in selected:
                    selected.remove(person)
                else:
                    selected.append(person)
                return await self.prompt("assigned")
            if op == "input":
                action, value = args
        if action == "create":
            st.update(task=None, fields={}, selected=[], timezone=None)
            return await self.prompt("title")
        if action == "save":
            if st.get("timezone") and st["timezone"] != self.tz.key:
                return await self.show(
                    "Group timezone changed. Please restart from the menu."
                )
            raw = arguments(st["fields"])
            result = (
                self.command("edit", f"{st['task']} {raw}")
                if st["task"]
                else self.command("add", raw)
            )
            return await self.show(result)
        if value is None:
            return await self.prompt(action)
        try:
            await self.accept(action, value)
        except ValueError as exc:
            await self.prompt(action, str(exc) + "\n")

    async def page(self, text, choices, index, extra=()):
        visible = choices[index : index + 12]
        for name, pos in (("Previous", index - 12), ("More", index + 12)):
            if 0 <= pos < len(choices):
                visible.append((name, ("page", text, choices, pos, extra)))
        await self.show(text, [*visible, *extra])

    async def prompt(self, key, prefix=""):
        today = datetime.now(self.tz).date()
        if key == "assigned":
            chosen = self.state["selected"]
            people = [
                (f"{'✓ ' if uid in chosen else ''}{name} (#{uid})", ("pick", uid))
                for uid, name in self.people.items()
            ]
            order = " → ".join(self.people.get(i, "?") for i in chosen)
            return await self.page(
                prefix
                + "Tap people in rotation order. Tap again to remove.\n"
                + (order or "Ask missing people to /join in the group."),
                people,
                0,
                [("Continue", ("input", "assigned", ",".join(chosen)))]
                if chosen
                else [],
            )
        prompts = {
            "title": "What is the task name?",
            "recurrence": "How often? Or type an interval like 3d.",
            "date": f"First due date in {self.tz.key}? Choose below or type YYYY-MM-DD.",
            "time": "What time? Enter 8:00 PM or 20:00.",
            "offsets": "When should reminders arrive? Or type 1d,1h,0.",
            "description": "Enter a description or tap Clear.",
            "channels": "Enter channels like telegram,email or use group defaults.",
            "status": "Choose status. Done or skipped advances a repeating task.",
        }
        presets = {
            "recurrence": [
                ("Once", "none"),
                ("Daily", "daily"),
                ("Weekly", "weekly"),
                ("Monthly", "monthly"),
            ],
            "date": [
                ("Today", str(today)),
                ("Tomorrow", str(today + timedelta(days=1))),
            ],
            "time": [("8 AM", "08:00"), ("6 PM", "18:00"), ("8 PM", "20:00")],
            "offsets": [*REMINDERS, ("Group defaults", "default")],
            "description": [("Clear", "")],
            "channels": [("Group defaults", "default")],
            "status": [(v.title(), v) for v in ("pending", "done", "skipped")],
        }
        await self.show(
            prefix + prompts[key],
            [(name, ("input", key, val)) for name, val in presets.get(key, [])],
            step=key,
        )

    async def accept(self, key, value):
        st = self.state
        fields = st["fields"]
        if key == "date":
            try:
                day = date.fromisoformat(value)
            except ValueError:
                raise ValueError("Use YYYY-MM-DD.")
            if day < datetime.now(self.tz).date() or day.year > 2100:
                raise ValueError("Choose today or later through 2100.")
            st.update(day=day, timezone=self.tz.key)
            return await self.prompt("time")
        if key == "time":
            due = datetime.combine(st["day"], parse_time(value), self.tz)
            if due <= datetime.now(self.tz) or not datetime_exists(due):
                return await self.prompt(
                    "date", "Choose a valid future date and time.\n"
                )
            key, value = "due", due.strftime("%Y-%m-%dT%H:%M")
        elif key == "title":
            value = label(value, 120)
        elif key == "description" and value:
            value = label(value, 800)
        elif key == "recurrence" and value not in (
            "none",
            "daily",
            "weekly",
            "monthly",
        ):
            duration(value)
        elif key == "offsets" and value != "default":
            offsets(value)
        elif key == "channels" and value != "default":
            channels(value)
        elif key == "status" and value not in ("pending", "done", "skipped"):
            raise ValueError("Choose a listed status.")
        fields[key] = value
        following = {
            "title": "assigned",
            "assigned": "recurrence",
            "recurrence": "date",
            "due": "offsets",
        }
        if not st["task"] and key in following:
            return await self.prompt(following[key])
        lines = [f"Review • {st['name']} ({self.tz.key})"]
        if st["task"]:
            lines.append(f"Edit task #{st['task']}")
        for field, val in fields.items():
            if field == "assigned":
                val = " → ".join(self.people.get(i, "?") for i in val.split(","))
            elif field == "offsets":
                val = next((name for name, code in REMINDERS if code == val), val)
            elif field == "due":
                val = val.replace("T", " ")
            lines.append(f"{FIELDS.get(field, 'Due')}: {val or '(clear)'}")
        await self.show("\n".join(lines), [("✅ Save", "save")])


async def button(factory, update, context):
    query = update.callback_query
    if update.effective_chat.type != "private":
        return
    menu = Menu(factory, update, context)
    action = menu.state.get("actions", {}).get(query.data)
    if action is None:
        return await query.answer("Old button. Use the latest message or /menu.")
    await query.answer()
    menu.state["actions"] = {}
    await menu.dispatch(action)


async def reply(factory, update, context):
    menu = Menu(factory, update, context)
    step = menu.state.get("step")
    if not step:
        return await menu.msg.reply_text("Send /menu to manage tasks.")
    await menu.dispatch(step, menu.msg.text.strip())
