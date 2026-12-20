"""Read-only Telegram task board shared by everyone in the current chat."""

import re
import time

from sqlalchemy import select
from telegram import InlineKeyboardButton as Button
from telegram import InlineKeyboardMarkup
from telegram.error import BadRequest

from .db import Settings, Task, Turn
from .encouragement import destination
from .shortcuts import turn_buttons, turn_key
from .telegram_ui import card

PAGE_SIZE = 4
VIEWS = {
    "all": "📋 All tasks",
    "upcoming": "📅 Upcoming",
    "overdue": "⏰ Overdue",
    "rotation": "🔄 Rotations",
}
ROUTE = re.compile(r"board:(all|upcoming|overdue|rotation):([0-9]{1,8}):([0-9]{1,18})")


def link(title, view="all", page=0, task=0):
    return Button(title, callback_data=f"board:{view}:{page}:{task}")


def render(factory, chat, username, view="all", page=0, task_id=0):
    rows = []
    with factory() as session:
        group_id = session.scalar(
            select(Settings.group_id).where(Settings.telegram == chat)
        )
        query = select(Task).where(Task.group_id == group_id)
        if task_id:
            task = session.scalar(query.where(Task.id == task_id))
            text = card(task, detail=True) if task else "Task no longer available."
            if task and task.status == "pending" and destination(task):
                rows.append(turn_buttons(turn_key(task)))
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
            heading = f"<b>{VIEWS[view]}</b>"
            paginated = bool(page or len(tasks) > PAGE_SIZE)
            if paginated:
                heading += f"  ·  Page {page + 1}"
            if tasks:
                lines = [heading]
                for task in tasks[:PAGE_SIZE]:
                    lines.append(f"<blockquote>{card(task)}</blockquote>")
                rows.append(
                    [
                        link(
                            "View details  ›" if len(tasks) == 1 else f"#{task.id}  ›",
                            view,
                            page,
                            task.id,
                        )
                        for task in tasks[:PAGE_SIZE]
                    ]
                )
                text = "\n\n".join(lines)
            else:
                empty = {
                    "all": "No tasks yet. An admin can create one in the private menu.",
                    "overdue": "All caught up. Nothing is overdue.",
                    "upcoming": "Nothing scheduled yet.",
                    "rotation": "No shared turns yet. Assign several people to a task to start a rotation.",
                }
                text = (
                    heading
                    + "\n\n"
                    + ("No more tasks on this page." if page else empty[view])
                )
            nav = []
            if page:
                nav.append(link("‹ Previous", view, page - 1))
            nav.append(link("↻ Refresh", view, page))
            if len(tasks) > PAGE_SIZE:
                nav.append(link("Next ›", view, page + 1))
            if len(tasks) == 1 and not paginated:
                rows[-1].extend(nav)
            else:
                rows.append(nav)
    buttons = [
        link("✓ " + name.split(" ", 1)[1] if key == view and not task_id else name, key)
        for key, name in VIEWS.items()
    ]
    rows.extend(
        [
            buttons[:2],
            buttons[2:],
            [
                Button(
                    "🔒 Open private menu",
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
            text,
            do_quote=False,
            parse_mode="HTML",
            reply_markup=markup,
            disable_web_page_preview=True,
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
            text, parse_mode="HTML", reply_markup=markup, disable_web_page_preview=True
        )
    except BadRequest as error:
        if "message is not modified" not in str(error).lower():
            raise
        return await query.answer("Already up to date.")
    await query.answer()
