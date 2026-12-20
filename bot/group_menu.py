"""Read-only Telegram task board shared by everyone in the current chat."""

import re
import time

from sqlalchemy import select
from telegram import InlineKeyboardButton as Button
from telegram import InlineKeyboardMarkup
from telegram.error import BadRequest

from .db import Settings, Task, Turn
from .tasks import local

PAGE_SIZE = 6
VIEWS = {
    "all": "📋 All tasks",
    "upcoming": "📅 Upcoming",
    "overdue": "⏰ Overdue",
    "rotation": "🔄 Rotations",
}
ROUTE = re.compile(r"board:(all|upcoming|overdue|rotation):([0-9]{1,8}):([0-9]{1,18})")


def link(title, view="all", page=0, task=0):
    return Button(title, callback_data=f"board:{view}:{page}:{task}")


def describe(task, detail=False):
    due = local(task)
    lines = [
        f"#{task.id} {task.title} · {task.status}",
        f"{task.owner.name} · {due:%b %d, %Y %H:%M %Z} · {task.recurrence}",
    ]
    if len(task.rotation) > 1:
        order = task.rotation[task.turn :] + task.rotation[: task.turn]
        if detail:
            lines.append(
                "Turn order: " + " → ".join(turn.member.name for turn in order)[:1800]
            )
        else:
            lines.append("Next: " + order[1].member.name)
    if detail and task.description:
        lines.append(task.description)
    return "\n".join(lines)


def render(factory, chat, username, view="all", page=0, task_id=0):
    rows = []
    with factory() as session:
        group_id = session.scalar(
            select(Settings.group_id).where(Settings.telegram == chat)
        )
        query = select(Task).where(Task.group_id == group_id)
        if task_id:
            task = session.scalar(query.where(Task.id == task_id))
            text = describe(task, True) if task else "Task no longer available."
            rows.append([link("‹ Back to list", view, page)])
        else:
            now = int(time.time())
            if view == "upcoming":
                query = query.where(Task.status == "pending", Task.due >= now)
            elif view == "overdue":
                query = query.where(Task.status == "pending", Task.due < now)
            elif view == "rotation":
                query = query.where(Task.rotation.any(Turn.position == 1))
            tasks = list(
                session.scalars(
                    query.order_by(Task.due, Task.id)
                    .offset(page * PAGE_SIZE)
                    .limit(PAGE_SIZE + 1)
                )
            )
            lines = [f"{VIEWS[view]} · Page {page + 1}"]
            for task in tasks[:PAGE_SIZE]:
                lines.append(describe(task))
                rows.append(
                    [link(f"#{task.id} · {task.title[:45]}", view, page, task.id)]
                )
            if not tasks:
                lines.append("No tasks on this page." if page else "No matching tasks.")
            text = "\n\n".join(lines)
            nav = []
            if page:
                nav.append(link("‹ Previous", view, page - 1))
            nav.append(link("↻ Refresh", view, page))
            if len(tasks) > PAGE_SIZE:
                nav.append(link("Next ›", view, page + 1))
            rows.append(nav)
    buttons = [link(name, key) for key, name in VIEWS.items()]
    rows.extend(
        [
            buttons[:2],
            buttons[2:],
            [
                Button(
                    "🔒 My tasks & private menu",
                    url=f"https://t.me/{username}?start={chat}",
                )
            ],
        ]
    )
    return text, InlineKeyboardMarkup(rows)


async def button(factory, update, context):
    query = update.callback_query
    chat = update.effective_chat
    if chat and chat.type in ("group", "supergroup") and query.data == "board:open":
        await query.answer()
        text, markup = render(factory, chat.id, context.bot.username)
        return await query.message.reply_text(
            text, reply_markup=markup, disable_web_page_preview=True
        )
    match = ROUTE.fullmatch(query.data)
    if not chat or chat.type not in ("group", "supergroup") or not match:
        return await query.answer("Send /menu in the group.")
    view, page, task = match.groups()
    text, markup = render(
        factory, chat.id, context.bot.username, view, int(page), int(task)
    )
    try:
        await query.edit_message_text(
            text, reply_markup=markup, disable_web_page_preview=True
        )
    except BadRequest as error:
        if "message is not modified" not in str(error).lower():
            raise
        return await query.answer("Already up to date.")
    await query.answer()
