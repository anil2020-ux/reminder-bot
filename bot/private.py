"""Telegram private menus. Only the current screen's opaque button IDs are valid."""

import secrets
import shlex
from datetime import date, datetime, timedelta
from html import escape

from dateutil.tz import datetime_exists
from sqlalchemy import select
from telegram import InlineKeyboardButton, InlineKeyboardMarkup
from telegram.error import TelegramError

from . import shortcuts
from . import telegram_ui as ui
from .commands import execute, observe
from .db import Group, Member, Settings, Task
from .encouragement import destination, message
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


async def is_sole_admin(bot, chat, uid):
    admins = await bot.get_chat_administrators(chat)
    return {a.user.id for a in admins if not a.user.is_bot} == {uid}


class Menu:
    def __init__(self, factory, update, context):
        self.factory = factory
        self.user = update.effective_user
        self.msg = update.effective_message
        self.edit_message = None
        self.bot = context.bot
        self.user_data = context.user_data
        self.state = context.user_data.setdefault("menu", {})

    async def show(self, text, choices=(), step=None, home=True, columns=1):
        actions = {}
        buttons = []
        for title, action in choices:
            token = "menu:" + secrets.token_urlsafe(9)
            actions[token] = action
            buttons.append(InlineKeyboardButton(title[:60], callback_data=token))
        rows = [buttons[i : i + columns] for i in range(0, len(buttons), columns)]
        if home:
            token = "menu:" + secrets.token_urlsafe(9)
            actions[token] = "home"
            rows.append([InlineKeyboardButton(HOME[0], callback_data=token)])
        self.state.update(actions=actions, step=step)
        parts = list(ui.pages(text))
        for index, part in enumerate(parts):
            markup = (
                InlineKeyboardMarkup(rows) if rows and index == len(parts) - 1 else None
            )
            options = {
                "parse_mode": "HTML",
                "reply_markup": markup,
                "disable_web_page_preview": True,
            }
            if self.edit_message and index == 0:
                await self.edit_message(part, **options)
            else:
                await self.msg.reply_text(part, do_quote=False, **options)

    async def groups(self, preferred=None, next_action="home"):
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
                    (
                        info.title or str(chat),
                        ("select", chat, info.title or str(chat), next_action),
                    )
                )
            except TelegramError:
                continue
        if len(choices) == 1:
            return await self.dispatch(choices[0][1])
        if not choices:
            return await self.show(
                "No verified groups yet. Tap Join in your group, make the bot an admin, then tap Task menu here.",
                home=False,
            )
        await self.show(
            "🏠 <b>Choose a group</b>\nEach group has its own schedule.",
            choices,
            home=False,
        )

    async def role(self, chat):
        record = await self.bot.get_chat_member(chat, self.user.id)
        if record.status in ("administrator", "creator"):
            return True
        if record.status == "member" or (
            record.status == "restricted" and record.is_member
        ):
            return False
        return None

    def command(self, action, raw="", *, sole_admin=False, expected_turn=None):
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
            ui=ui,
            sole_admin=sole_admin,
            expected_turn=expected_turn,
        )

    async def dispatch(self, action, value=None):
        st = self.state
        if action == "groups":
            return await self.groups()
        if isinstance(action, tuple) and action[0] == "select":
            st.update(chat=action[1], name=action[2])
            action = action[3]
        if "chat" not in st:
            return await self.groups()
        try:
            self.admin = await self.role(st["chat"])
        except TelegramError:
            self.admin = None
        if self.admin is None:
            st.clear()
            return await self.show(
                "Cannot verify membership. Check bot admin rights and tap Task menu.",
                home=False,
            )
        role_key = "admin" if self.admin else "member"
        if self.user_data.get("keyboard") != role_key:
            rows = shortcuts.PRIVATE + (shortcuts.ADMIN if self.admin else [])
            await self.msg.reply_text(
                shortcuts.MENU_HINT,
                reply_markup=shortcuts.keyboard(rows),
                do_quote=False,
            )
            self.user_data["keyboard"] = role_key
        with self.factory.begin() as s:
            cfg = s.scalar(select(Settings).where(Settings.telegram == st["chat"]))
            if not cfg:
                return await self.show(
                    "Group no longer linked. Tap Task menu.", home=False
                )
            group = s.get(Group, cfg.group_id)
            if action == "home":
                observe(group, "telegram", self.user.id, self.user.full_name)
                s.flush()
            self.group_id = group.id
            self.tz = zone(group.timezone)
            self.defaults = group.offsets
            if action == "home":
                reviews = len(
                    list(
                        s.scalars(
                            select(Task.id).where(
                                Task.group_id == group.id, Task.status == "review"
                            )
                        )
                    )
                )
                pending = list(
                    s.scalars(
                        select(Task)
                        .where(Task.group_id == group.id, Task.status == "pending")
                        .order_by(Task.due)
                    )
                )
                overview = f"{len(pending)} open · {sum(t.owner.telegram == self.user.id for t in pending)} assigned to you"
                upcoming = (
                    ui.card(pending[0])
                    if pending
                    else "No open tasks. Enjoy the break!"
                )
            self.people = {str(p.id): p.name for p in group.members}
        if action == "home":
            st.update(fields={}, task=None, selected=[], timezone=None)
            choices = [("📋 View Tasks", "list"), ("🙋 My Tasks", "mine")]
            choices.append(("✅ Report done", "report"))
            if self.admin:
                choices.append((f"🔎 Reviews ({reviews})", "reviews"))
                choices.extend(
                    [
                        ("＋ Create Task", "create"),
                        ("✏️ Edit Task", "edit"),
                        ("👥 Members", "members"),
                        ("⚙️ Settings", "settings"),
                        ("🗑 Delete Task", "delete"),
                    ]
                )
            choices.append(("⇄ Switch group", "groups"))
            role = "Admin" if self.admin else "Member"
            return await self.show(
                f"🏠 <b>{escape(st['name'])}</b>\n{role}  ·  {escape(self.tz.key)}\n\n{overview}\n\n<b>First on the list</b>\n<blockquote>{upcoming}</blockquote>",
                choices,
                home=False,
                columns=2,
            )
        if isinstance(action, tuple) and action[0] == "browse":
            _, action, value = action
        if action in ("report", "skip") or (action == "reviews" and self.admin):
            reviewing = action == "reviews"
            with self.factory() as session:
                tasks = session.scalars(
                    select(Task)
                    .where(
                        Task.group_id == self.group_id,
                        Task.status == ("review" if reviewing else "pending"),
                    )
                    .order_by(Task.due)
                )
                choices = [
                    (
                        f"#{t.id} {t.title}",
                        (
                            "inspect",
                            t.id,
                            t.due,
                            t.review.id if reviewing else None,
                            action,
                            t.owner.id,
                        ),
                    )
                    for t in tasks
                    if reviewing
                    or (
                        (
                            t.owner.telegram == self.user.id
                            or (self.admin and action == "skip")
                        )
                        and destination(t)
                    )
                ]
            title = {
                "reviews": "🔎 Admin reviews",
                "skip": "⏭ Skip turn",
                "report": "✅ Report done",
            }[action]
            hint = "Select a task." if choices else "Nothing waiting here."
            return await self.page(f"<b>{title}</b>\n{hint}", choices, 0)
        if isinstance(action, tuple) and action[0] == "inspect":
            _, tid, due, rid, mode, owner = action
            with self.factory() as session:
                t = session.get(Task, tid)
                if (
                    not t
                    or t.group_id != self.group_id
                    or t.due != due
                    or t.owner.id != owner
                ):
                    return await self.show("This turn changed. Please reopen the menu.")
                if rid and self.admin and t.review and t.review.id == rid:
                    buttons = [
                        ("✅ Approve", ("decision", "approve", rid)),
                        ("↩️ Send back", ("decision", "reject", rid)),
                    ]
                    hint = "Check the work before approving."
                elif (
                    mode == "skip"
                    and t.status == "pending"
                    and destination(t)
                    and (self.admin or t.owner.telegram == self.user.id)
                ):
                    buttons = [("Confirm skip", ("submit", tid, due, owner, "skip"))]
                    hint = (
                        "Skip this turn? A repeating task will move to the next turn."
                    )
                elif (
                    not rid
                    and t.status == "pending"
                    and t.owner.telegram == self.user.id
                    and destination(t)
                ):
                    buttons = [
                        ("Send for verification", ("submit", tid, due, owner, "done"))
                    ]
                    hint = "Finished? An admin will verify this turn."
                else:
                    return await self.show("This review is unavailable.")
                text = ui.card(t, detail=True)
            return await self.show(text + "\n\n" + hint, buttons)
        if isinstance(action, tuple) and action[0] == "submit":
            _, tid, due, owner, operation = action
            return await self.show(
                self.command(operation, str(tid), expected_turn=(due, owner))
            )
        if (
            isinstance(action, tuple)
            and action[0] == "page"
            and not self.admin
            and all(
                item[1][0] == "inspect" and item[1][3] is None for item in action[2]
            )
        ):
            return await self.page(*action[1:])
        if not self.admin and action not in ("mine", "list"):
            return await self.show("Group admin required.")
        if action in ("mine", "list", "members"):
            index = value or 0
            if action == "members":
                title = f"👥 Members  ·  {len(self.people)}"
                items = self.command("settings", "members").split("\n\n")
            else:
                title = "🙋 My tasks" if action == "mine" else "📋 Group tasks"
                items = self.command(
                    "list", "mine" if action == "mine" else "all"
                ).split("\n\n")
            if index >= len(items):
                index = 0
            choices = []
            if index:
                choices.append(("‹ Previous", ("browse", action, index - 4)))
            if index + 4 < len(items):
                choices.append(("Next ›", ("browse", action, index + 4)))
            if action == "members":
                choices.append(("Add or update member", "member"))
            body = "\n\n".join(
                f"<blockquote>{item}</blockquote>" for item in items[index : index + 4]
            )
            return await self.show(f"<b>{title}</b>\n\n" + body, choices)
        if action == "settings":
            return await self.show(
                self.command("settings"),
                [
                    ("Timezone", "timezone"),
                    ("Default reminders", "defaults"),
                    ("Enabled channels", "enabled"),
                    ("Link groups", "advanced"),
                ],
                columns=2,
            )
        if isinstance(action, tuple) and action[0] == "setting":
            _, action, value = action
        if action in ("member", "timezone", "defaults", "enabled", "advanced"):
            hints = {
                "member": 'To add someone, send\n<code>name="Sam Lee" telegram=123456</code>\n\nTo update a member, send\n<code>id=2 email=sam@example.com</code>',
                "timezone": "Enter an IANA timezone like America/Chicago.",
                "defaults": "Type <code>1h,0</code> for one hour before and at the due time.\nUse m for minutes, h for hours or d for days.",
                "enabled": "Enter enabled channels, e.g. telegram or telegram,email or none.",
                "advanced": "Send <code>code</code> to create a private code or <code>link CODE</code> to redeem one.",
            }
            if value is None:
                titles = {
                    "member": "Member details",
                    "timezone": "Time zone",
                    "defaults": "Default reminders",
                    "enabled": "Delivery channels",
                    "advanced": "Link groups",
                }
                examples = {
                    "defaults": REMINDERS,
                    "timezone": [
                        ("US Central", "America/Chicago"),
                        ("US Eastern", "America/New_York"),
                        ("US Mountain", "America/Denver"),
                        ("US Pacific", "America/Los_Angeles"),
                    ],
                    "advanced": [("Create link code", "code")],
                }
                return await self.show(
                    f"⚙️ <b>{titles[action]}</b>\n\n" + hints[action],
                    [
                        (name, ("setting", action, v))
                        for name, v in examples.get(action, [])
                    ],
                    step=action,
                    columns=2 if action == "timezone" else 1,
                )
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
                f"<b>{action.title()} task</b>\nChoose a task below."
                if choices
                else "No tasks yet.",
                choices,
                0,
            )
        if isinstance(action, tuple):
            op, *args = action
            if op == "decision":
                decision, rid = args
                try:
                    sole = await is_sole_admin(self.bot, st["chat"], self.user.id)
                except TelegramError:
                    return await self.show(
                        "Could not check group admins. Please retry."
                    )
                return await self.show(
                    self.command(decision, str(rid), sole_admin=sole)
                )
            if op == "page":
                return await self.page(*args)
            if op == "task":
                mode, tid = args
                with self.factory() as s:
                    task = s.get(Task, tid)
                    if not task or task.group_id != self.group_id:
                        return await self.show("Task no longer available.")
                    text = ui.card(task, detail=True)
                    st["verified_workflow"] = bool(destination(task))
                    st["original_turn"] = (task.due, task.owner.id, task.status)
                    st["announcements"] = {
                        status: message(task, status)
                        for status in ("skipped",)
                        if destination(task) and status != task.status
                    }
                if mode == "delete":
                    return await self.show(
                        "🗑 <b>Delete this task?</b>\nThis cannot be undone.\n\n" + text,
                        [("Confirm deletion", ("remove", tid)), ("Cancel", "home")],
                    )
                st.update(task=tid, fields={}, selected=[], timezone=None)
                return await self.show(
                    text + "\nChoose a field to edit.",
                    [(name, key) for key, name in FIELDS.items()],
                    columns=2,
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
            if st["task"] and "status" in st["fields"]:
                with self.factory() as session:
                    current = session.get(Task, st["task"])
                    changed = (
                        not current
                        or current.group_id != self.group_id
                        or st.get("original_turn")
                        != (current.due, current.owner.id, current.status)
                    )
                if changed:
                    return await self.show(
                        "This turn changed. Open the task again to review the current assignee."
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
        steps = ["title", "assigned", "recurrence", "date", "time", "offsets"]
        heading = (
            "Edit task"
            if self.state.get("task")
            else f"New task  ·  {steps.index(key) + 1} of 6"
        )
        if self.state["fields"].get("title"):
            heading += f"  ·  {escape(self.state['fields']['title'])}"
        prompt_title = FIELDS.get(key, "Time")
        prefix = f"<i>{heading}</i>\n<b>{prompt_title}</b>\n\n" + (
            "⚠️ " + escape(prefix) if prefix else ""
        )
        if key == "assigned":
            chosen = self.state["selected"]
            people = [
                (f"{'✓ ' if uid in chosen else ''}{name} (#{uid})", ("pick", uid))
                for uid, name in self.people.items()
            ]
            order = escape(" → ".join(self.people.get(i, "?") for i in chosen)[:1600])
            return await self.page(
                prefix
                + "Choose one person or tap several in turn order. Tap again to remove.\n\n"
                + (order or "Ask missing people to tap Join in the group."),
                people,
                0,
                [("Continue", ("input", "assigned", ",".join(chosen)))]
                if chosen
                else [],
            )
        prompts = {
            "title": "Type a short name like <i>Take out the trash</i>.",
            "recurrence": "Choose a schedule or type <code>3d</code> for every 3 days.",
            "date": f"First due date in {self.tz.key}? Choose below or type YYYY-MM-DD.",
            "time": f"Choose a time or type <code>8:00 PM</code> or <code>20:00</code>.\n{self.tz.key}",
            "offsets": f"Choose when to notify the group.\nDefault: {ui.reminders(self.defaults)}\n\nFor custom timing, type <code>1d,1h,0</code> for one day before, one hour before and at the due time.",
            "description": "Enter a description or tap Clear.",
            "channels": "Enter channels like telegram,email or use group defaults.",
            "status": "Choose status. Done or skipped advances a repeating task.",
        }
        presets = {
            "recurrence": [
                ("Once", "none"),
                ("Daily", "daily"),
                ("Every 3 days", "3d"),
                ("Weekly", "weekly"),
                ("Every 2 weeks", "2w"),
                ("Monthly", "monthly"),
            ],
            "date": [
                ("Today", str(today)),
                ("Tomorrow", str(today + timedelta(days=1))),
                *[
                    (d.strftime("%a, %b %d"), str(d))
                    for d in (today + timedelta(days=n) for n in range(2, 8))
                ],
            ],
            "time": [
                ("8 AM", "08:00"),
                ("12 PM", "12:00"),
                ("5 PM", "17:00"),
                ("6 PM", "18:00"),
                ("8 PM", "20:00"),
                ("10 PM", "22:00"),
            ],
            "offsets": [*REMINDERS, ("Group defaults", "default")],
            "description": [("Clear", "")],
            "channels": [("Group defaults", "default")],
            "status": [(v.title(), v) for v in ("pending", "done", "skipped")],
        }
        if key == "status" and self.state.get("verified_workflow"):
            prompts["status"] = (
                "Only the assignee can report completion. Use Reviews to verify it. Skipping advances the turn."
            )
            presets["status"] = [("Pending", "pending"), ("Skipped", "skipped")]
        await self.show(
            prefix + prompts[key],
            [(name, ("input", key, val)) for name, val in presets.get(key, [])],
            step=key,
            columns=2
            if key in ("recurrence", "date")
            else 3
            if key in ("time", "status")
            else 1,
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
        lines = [f"📝 <b>Review task</b>\n{escape(st['name'])}  ·  {self.tz.key}\n"]
        if st["task"]:
            lines.append(f"Edit task #{st['task']}")
        for field, val in fields.items():
            if field == "assigned":
                val = " → ".join(self.people.get(i, "?") for i in val.split(","))
            elif field == "offsets":
                val = ui.reminders(self.defaults if val == "default" else offsets(val))
            elif field == "due":
                val = ui.when(datetime.fromisoformat(val).replace(tzinfo=self.tz))
            elif field == "recurrence":
                val = ui.repeat(val)
            lines.append(
                f"<b>{FIELDS.get(field, 'Due')}</b>  {escape(val[:1600]) or '(clear)'}"
            )
        if key == "status" and value in st.get("announcements", {}):
            lines.append("\n<b>Telegram group preview</b>")
            lines.append("<blockquote>" + st["announcements"][value] + "</blockquote>")
        await self.show("\n".join(lines), [("✅ Save", "save")])


async def button(factory, update, context):
    query = update.callback_query
    if update.effective_chat.type != "private":
        return
    menu = Menu(factory, update, context)
    action = menu.state.get("actions", {}).get(query.data)
    if action is None:
        return await query.answer(
            "Old button. Use the latest message or tap Task menu."
        )
    await query.answer()
    menu.state["actions"] = {}
    menu.edit_message = query.edit_message_text
    await menu.dispatch(action)


async def reply(factory, update, context):
    menu = Menu(factory, update, context)
    step = menu.state.get("step")
    if not step:
        return await menu.msg.reply_text("Tap Task menu to manage tasks.")
    await menu.dispatch(step, menu.msg.text.strip())
