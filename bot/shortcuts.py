"""Telegram reply keyboards and occurrence-specific task actions."""

from sqlalchemy import select
from telegram import InlineKeyboardButton as Button
from telegram import InlineKeyboardMarkup, ReplyKeyboardMarkup
from telegram.error import TelegramError

from .commands import execute
from .db import Settings, Task
from .encouragement import destination
from .notifications import turn_key
from .telegram_ui import card

MENU_BUTTON = "📋 Task menu"
MINE = "🙋 My tasks"
DONE = "✅ Report done"
SKIP = "⏭ Skip turn"
COMMON = [[MENU_BUTTON, MINE], [DONE, SKIP]]
GROUP = COMMON + [
    ["📅 Upcoming", "⏰ Overdue", "🔄 Rotations"],
    ["👋 Join", "🔒 Private menu"],
]
PRIVATE = COMMON + [["📋 All tasks", "⇄ Switch group"], ["↩ Cancel"]]
ADMIN = [
    ["＋ Create task", "✏️ Edit task", "🗑 Delete task"],
    ["🔎 Reviews", "👥 Members", "⚙️ Settings"],
]
ACTIONS = {
    MENU_BUTTON: "home",
    MINE: "mine",
    DONE: "report",
    SKIP: "skip",
    "📅 Upcoming": "upcoming",
    "⏰ Overdue": "overdue",
    "🔄 Rotations": "rotation",
    "👋 Join": "join",
    "🔒 Private menu": "private",
    "📋 All tasks": "list",
    "⇄ Switch group": "groups",
    "↩ Cancel": "home",
    "＋ Create task": "create",
    "✏️ Edit task": "edit",
    "🗑 Delete task": "delete",
    "🔎 Reviews": "reviews",
    "👥 Members": "members",
    "⚙️ Settings": "settings",
}
GROUP_LABELS = [label for row in GROUP for label in row]
PRIVATE_LABELS = [label for row in PRIVATE + ADMIN for label in row]
MENU_HINT = "Your task shortcuts are ready below."


def keyboard(rows):
    return ReplyKeyboardMarkup(
        rows, resize_keyboard=True, is_persistent=True, one_time_keyboard=False
    )


def action_button(label, action, turn):
    return Button(label, callback_data=f"turn:{action}:{turn}")


def turn_buttons(turn):
    return [action_button(DONE, "done", turn), action_button(SKIP, "skip", turn)]


def picker(factory, chat, uid, action, admin):
    with factory() as s:
        query = (
            select(Task)
            .join(Settings, Task.group_id == Settings.group_id)
            .where(Settings.telegram == chat, Task.status == "pending")
            .order_by(Task.due)
        )
        buttons = []
        for task in s.scalars(query):
            if destination(task) and (
                task.owner.telegram == uid or (action == "skip" and admin)
            ):
                buttons.append(
                    action_button(
                        f"#{task.id} · {task.title[:38]}",
                        "done" if action == "report" else "skip",
                        turn_key(task),
                    )
                )
    return buttons


async def act(factory, update, context):
    query = update.callback_query
    chat = update.effective_chat
    user = update.effective_user
    _, action, tid, due, owner = query.data.split(":")
    key = f"{tid}:{due}:{owner}"
    with factory() as s:
        task = s.get(Task, int(tid))
        group = destination(task) if task else None
        if (
            not group
            or task.status != "pending"
            or turn_key(task) != key
            or (chat.type != "private" and chat.id != group)
        ):
            return await query.answer(
                "This turn is no longer active. Open Task menu.", show_alert=True
            )
        is_owner = task.owner.telegram == user.id
        text = card(task)
    admin = False
    if chat.type == "private" or not is_owner:
        try:
            record = await context.bot.get_chat_member(group, user.id)
        except TelegramError:
            return await query.answer(
                "Cannot check group membership. Try again.", show_alert=True
            )
        admin = record.status in ("creator", "administrator")
        if (
            not admin
            and record.status != "member"
            and not (record.status == "restricted" and record.is_member)
        ):
            return await query.answer("Group membership required.", show_alert=True)
    if not is_owner and (not admin or action == "done"):
        return await query.answer(
            "Only the assignee can report done. Only they or an admin can skip.",
            show_alert=True,
        )
    if action == "skip":
        await query.answer()
        return await query.message.reply_text(
            f"<b>Skip this turn?</b>\n\n{text}",
            parse_mode="HTML",
            do_quote=False,
            reply_markup=InlineKeyboardMarkup(
                [
                    [
                        action_button("Confirm skip", "confirm", key),
                        action_button("Cancel", "cancel", key),
                    ]
                ]
            ),
        )
    if action == "cancel":
        await query.answer("Cancelled")
        return await query.edit_message_reply_markup(reply_markup=None)
    # Check the turn again after awaiting Telegram's permission lookup.
    result = execute(
        factory,
        "telegram",
        group,
        None,
        user.id,
        user.full_name,
        admin,
        "done" if action == "done" else "skip",
        tid,
        expected_turn=(int(due), int(owner)),
    )
    await query.answer(
        "Turn skipped" if result.startswith("#") else result[:190], show_alert=True
    )
