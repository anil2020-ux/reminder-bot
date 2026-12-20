from functools import partial

from telegram import InlineKeyboardButton, InlineKeyboardMarkup
from telegram.error import Forbidden, TelegramError
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    ChatMemberHandler,
    CommandHandler,
    MessageHandler,
    filters,
)

from . import group_menu, shortcuts, telegram_ui
from . import private as private_menu
from .commands import execute, group_for, observe
from .db import DM
from .scheduler import ClosedDM
from .shortcuts import MENU_HINT

MENU_BUTTON = shortcuts.MENU_BUTTON
MENU_KEYBOARD = shortcuts.keyboard(shortcuts.GROUP)
PRIVATE_KEYBOARD = shortcuts.keyboard(shortcuts.PRIVATE)


def build(factory, token):
    app = Application.builder().token(token).build()

    async def welcome(update, context):
        event = update.my_chat_member
        chat = event.chat
        if chat.type not in ("group", "supergroup"):
            return
        if event.old_chat_member.status not in (
            "left",
            "kicked",
        ) or event.new_chat_member.status not in ("member", "administrator"):
            return
        with factory.begin() as s:
            group_for(s, "telegram", chat.id, None)
        # Telegram allows only one markup per message. Install the bottom
        # keyboard separately from the welcome message's inline links.
        await context.bot.send_message(chat.id, MENU_HINT, reply_markup=MENU_KEYBOARD)
        url = f"https://t.me/{context.bot.username}?start={chat.id}"
        await context.bot.send_message(
            chat.id,
            f"👋 <b>Welcome to your task board</b>\n\nTap Join to register for turns\nTap Task menu to see what’s due and who’s next\n\nTap <b>Start bot</b> to get private reminders.\n<i>Group ID</i>  <code>{chat.id}</code>",
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup(
                [
                    [InlineKeyboardButton("Start bot", url=url)],
                    [
                        InlineKeyboardButton(
                            "📋 Group tasks", callback_data="board:open"
                        )
                    ],
                ]
            ),
        )

    async def track(update, context):
        chat = update.effective_chat
        event = update.chat_member
        if event and event.new_chat_member.status in ("left", "kicked"):
            return
        users = (
            [event.new_chat_member.user]
            if event
            else [update.effective_user, *update.effective_message.new_chat_members]
        )
        with factory.begin() as s:
            g = group_for(s, "telegram", chat.id, None)
            for user in users:
                if user and not user.is_bot:
                    observe(g, "telegram", user.id, user.full_name)

    async def handle(update, context):
        msg = update.effective_message
        user = update.effective_user
        if not user or user.is_bot or msg.sender_chat:
            return
        chat = update.effective_chat
        private = chat.type == "private"
        shortcut = shortcuts.ACTIONS.get(msg.text)
        if shortcut and private:
            menu = private_menu.Menu(factory, update, context)
            if shortcut in ("home", "groups") or "chat" not in menu.state:
                await menu.groups(
                    next_action="home" if shortcut == "groups" else shortcut
                )
            else:
                menu.state.update(fields={}, task=None, selected=[], timezone=None)
                await menu.dispatch(shortcut)
            return
        if shortcut:
            cmd, raw = "menu", ""
            if shortcut == "join":
                cmd = "join"
            elif shortcut == "mine":
                cmd = "mytasks"
            elif shortcut == "private":
                return await msg.reply_text(
                    "Open your personal dashboard and admin tools.",
                    do_quote=False,
                    reply_markup=InlineKeyboardMarkup(
                        [
                            [
                                InlineKeyboardButton(
                                    "🔒 Open private menu",
                                    url=f"https://t.me/{context.bot.username}?start={chat.id}",
                                )
                            ]
                        ]
                    ),
                )
            elif shortcut in ("report", "skip"):
                admin = False
                if shortcut == "skip":
                    try:
                        admin = (
                            await context.bot.get_chat_member(chat.id, user.id)
                        ).status in ("administrator", "creator")
                    except TelegramError:
                        pass
                buttons = shortcuts.picker(factory, chat.id, user.id, shortcut, admin)
                if not buttons:
                    return await msg.reply_text(
                        "No pending turns available.", do_quote=False
                    )
                for start in range(0, len(buttons), 20):
                    await msg.reply_text(
                        "Choose a task to report done."
                        if shortcut == "report"
                        else "Choose a turn to skip.",
                        do_quote=False,
                        reply_markup=InlineKeyboardMarkup(
                            [[b] for b in buttons[start : start + 20]]
                        ),
                    )
                return
        else:
            cmd, _, raw = msg.text.partition(" ")
            cmd = cmd.split("@")[0][1:].lower()
        if not private and (
            cmd == "start"
            or (
                cmd == "menu"
                and (
                    not shortcut
                    or (shortcut == "home" and not context.chat_data.get("keyboard"))
                )
            )
        ):
            await msg.reply_text(MENU_HINT, reply_markup=MENU_KEYBOARD, do_quote=False)
            context.chat_data["keyboard"] = True
        if private and cmd == "menu":
            context.user_data.pop("keyboard", None)
        chat_id = chat.id
        if cmd == "start" and private:
            with factory.begin() as s:
                s.merge(DM(id=user.id))
            await msg.reply_text(
                "🔔 Private reminders are on. " + MENU_HINT,
                reply_markup=PRIVATE_KEYBOARD,
            )
            context.user_data["keyboard"] = "member"
            preferred = (
                int(raw)
                if raw.startswith("-")
                and raw[1:].isascii()
                and raw[1:].isdigit()
                and len(raw) <= 19
                else None
            )
            await private_menu.Menu(factory, update, context).groups(preferred)
            return
        if cmd in ("menu", "cancel"):
            if private:
                await private_menu.Menu(factory, update, context).groups()
            elif cmd == "menu":
                view = shortcut if shortcut in group_menu.VIEWS else "all"
                text, markup = group_menu.render(
                    factory, chat_id, context.bot.username, view
                )
                await msg.reply_text(
                    text,
                    do_quote=False,
                    parse_mode="HTML",
                    reply_markup=markup,
                    disable_web_page_preview=True,
                )
            return
        if private:
            ident, _, raw = raw.strip().partition(" ")
            if (
                cmd != "settings"
                or not ident.startswith("-")
                or not ident[1:].isascii()
                or not ident[1:].isdigit()
                or len(ident) > 19
            ):
                await msg.reply_text(
                    "Tap Task menu to manage tasks. Admins can choose Settings."
                )
                return
            chat_id = int(ident)
        elif cmd == "start":
            await msg.reply_text(
                "👋 <b>Group tasks</b>\n\nTap Join to register, Task menu to browse, or My tasks to see your turns.",
                parse_mode="HTML",
                do_quote=False,
                reply_markup=InlineKeyboardMarkup(
                    [
                        [
                            InlineKeyboardButton(
                                "🔔 Start private reminders",
                                url=f"https://t.me/{context.bot.username}?start={chat_id}",
                            )
                        ]
                    ]
                ),
            )
            return
        elif cmd == "settings" and raw.strip():
            await msg.reply_text(
                f"For privacy, DM me /settings {chat_id} options. Remove sensitive messages from this chat."
            )
            return
        action = {
            "tasks": "list",
            "mytasks": "list",
            "addtask": "add",
            "edittask": "edit",
            "deletetask": "delete",
        }.get(cmd, cmd)
        if cmd == "mytasks":
            raw = "mine"
        admin = False
        if action not in ("list", "join"):
            try:
                record = await context.bot.get_chat_member(chat_id, user.id)
                admin = record.status in ("administrator", "creator")
            except TelegramError:
                if action not in ("done", "skip"):
                    await msg.reply_text(
                        "Cannot verify admin. Check group ID and bot admin rights."
                    )
                    return
        result = execute(
            factory,
            "telegram",
            chat_id,
            None,
            user.id,
            user.full_name,
            admin,
            action,
            raw,
            ui=telegram_ui,
            group_reply=not private,
        )
        for page in telegram_ui.pages(result):
            await msg.reply_text(
                page, parse_mode="HTML", do_quote=False, disable_web_page_preview=True
            )

    async def restore_keyboard(update, context):
        query = update.callback_query
        await query.answer()
        private = update.effective_chat.type == "private"
        if private:
            context.user_data["keyboard"] = "member"
        else:
            context.chat_data["keyboard"] = True
        await query.message.reply_text(
            MENU_HINT,
            do_quote=False,
            reply_markup=PRIVATE_KEYBOARD if private else MENU_KEYBOARD,
        )
        if private:
            await private_menu.Menu(factory, update, context).groups()
        else:
            text, markup = group_menu.render(
                factory, update.effective_chat.id, context.bot.username
            )
            await query.message.reply_text(
                text,
                do_quote=False,
                parse_mode="HTML",
                reply_markup=markup,
                disable_web_page_preview=True,
            )

    app.add_handler(ChatMemberHandler(welcome, ChatMemberHandler.MY_CHAT_MEMBER))
    app.add_handler(ChatMemberHandler(track, ChatMemberHandler.CHAT_MEMBER))
    app.add_handler(
        MessageHandler(filters.ChatType.GROUPS & filters.UpdateType.MESSAGE, track),
        group=-1,
    )
    app.add_handler(
        CommandHandler(
            [
                "start",
                "menu",
                "cancel",
                "join",
                "tasks",
                "mytasks",
                "addtask",
                "edittask",
                "deletetask",
                "done",
                "skip",
                "settings",
            ],
            handle,
            filters=filters.UpdateType.MESSAGE,
        )
    )
    app.add_handler(
        CallbackQueryHandler(partial(private_menu.button, factory), pattern=r"^menu:"),
        group=1,
    )
    app.add_handler(
        MessageHandler(
            filters.ChatType.PRIVATE
            & filters.UpdateType.MESSAGE
            & filters.TEXT
            & ~filters.COMMAND
            & ~filters.Text(shortcuts.PRIVATE_LABELS),
            partial(private_menu.reply, factory),
        ),
        group=1,
    )
    app.add_handler(
        CallbackQueryHandler(partial(group_menu.button, factory), pattern=r"^board:"),
        group=1,
    )
    app.add_handler(
        CallbackQueryHandler(
            partial(verify, factory),
            pattern=r"^verify:(approve|reject):[1-9][0-9]{0,17}$",
        ),
        group=1,
    )
    app.add_handler(
        MessageHandler(
            filters.UpdateType.MESSAGE
            & (
                (filters.ChatType.PRIVATE & filters.Text(shortcuts.PRIVATE_LABELS))
                | (filters.ChatType.GROUPS & filters.Text(shortcuts.GROUP_LABELS))
            ),
            handle,
        ),
        group=1,
    )
    app.add_handler(
        CallbackQueryHandler(
            partial(shortcuts.act, factory),
            pattern=r"^turn:(done|skip|confirm|cancel):[1-9][0-9]{0,17}:[0-9]{1,12}:[1-9][0-9]{0,17}$",
        ),
        group=1,
    )
    app.add_handler(
        CallbackQueryHandler(restore_keyboard, pattern=r"^shortcuts:open$"), group=1
    )
    return app


async def send(bot, channel, data):
    try:
        markup = (
            InlineKeyboardMarkup(
                [
                    shortcuts.turn_buttons(data["turn"]),
                    [InlineKeyboardButton(MENU_BUTTON, callback_data="shortcuts:open")],
                ]
            )
            if data.get("turn")
            else None
        )
        if "review" in data:
            ident = data["review"]
            markup = InlineKeyboardMarkup(
                [
                    [
                        InlineKeyboardButton(
                            "✅ Approve", callback_data=f"verify:approve:{ident}"
                        ),
                        InlineKeyboardButton(
                            "↩️ Send back", callback_data=f"verify:reject:{ident}"
                        ),
                    ]
                ]
            )
        await bot.send_message(
            data["recipient"], data["text"], parse_mode="HTML", reply_markup=markup
        )
    except Forbidden as exc:
        if channel == "telegram_dm" or channel.startswith("telegram_assignment_"):
            raise ClosedDM from exc
        raise


async def verify(factory, update, context):
    query = update.callback_query
    user = update.effective_user
    chat = update.effective_chat
    if not chat or chat.type not in ("group", "supergroup"):
        return await query.answer("Use the original group message.", show_alert=True)
    _, action, ident = query.data.split(":")
    try:
        record = await context.bot.get_chat_member(chat.id, user.id)
        if record.status not in ("creator", "administrator"):
            return await query.answer(
                "Only a group admin can verify this task.", show_alert=True
            )
        # Telegram includes bot administrators. They cannot review a turn.
        sole = await private_menu.is_sole_admin(context.bot, chat.id, user.id)
    except TelegramError:
        return await query.answer(
            "Cannot verify admin rights. Please try again.", show_alert=True
        )
    result = execute(
        factory,
        "telegram",
        chat.id,
        None,
        user.id,
        user.full_name,
        True,
        action,
        ident,
        sole_admin=sole,
    )
    if result.startswith(("#", "↩")):
        await query.answer("Approved" if action == "approve" else "Sent back")
        await query.edit_message_reply_markup(reply_markup=None)
    else:
        await query.answer(result[:190], show_alert=True)
