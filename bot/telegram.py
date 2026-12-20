from functools import partial

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, ReplyKeyboardMarkup
from telegram.error import Forbidden, TelegramError
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    ChatMemberHandler,
    CommandHandler,
    MessageHandler,
    filters,
)

from . import group_menu, telegram_ui
from . import private as private_menu
from .commands import execute, group_for, observe
from .db import DM
from .scheduler import ClosedDM

MENU_BUTTON = "📋 Task menu"
MENU_KEYBOARD = ReplyKeyboardMarkup(
    [[MENU_BUTTON]], resize_keyboard=True, is_persistent=True, one_time_keyboard=False
)
MENU_HINT = "Tap 📋 Task menu below to open your tasks anytime."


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
            f"👋 <b>Welcome to your task board</b>\n\n/join to register for turns\n/menu to see what’s due and who’s next\n\nTap <b>Start bot</b> to get private reminders.\n<i>Group ID</i>  <code>{chat.id}</code>",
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
        shortcut = msg.text == MENU_BUTTON
        if shortcut:
            cmd, raw = "menu", ""
        else:
            cmd, _, raw = msg.text.partition(" ")
            cmd = cmd.split("@")[0][1:].lower()
        if not shortcut and (cmd == "menu" or (cmd == "start" and not private)):
            await msg.reply_text(MENU_HINT, reply_markup=MENU_KEYBOARD, do_quote=False)
        chat_id = chat.id
        if cmd == "start" and private:
            with factory.begin() as s:
                s.merge(DM(id=user.id))
            await msg.reply_text(
                "🔔 Private reminders are on. " + MENU_HINT, reply_markup=MENU_KEYBOARD
            )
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
                text, markup = group_menu.render(factory, chat_id, context.bot.username)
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
                    "Use /menu to manage tasks. Admins: /settings -GROUP_ID options"
                )
                return
            chat_id = int(ident)
        elif cmd == "start":
            await msg.reply_text(
                "👋 <b>Group tasks</b>\n\n/join to register\n/menu to browse tasks\n/mytasks to check your turns",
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
        )
        for page in telegram_ui.pages(result):
            await msg.reply_text(
                page, parse_mode="HTML", do_quote=False, disable_web_page_preview=True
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
            & ~filters.Text([MENU_BUTTON]),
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
            & (filters.ChatType.PRIVATE | filters.ChatType.GROUPS)
            & filters.Text([MENU_BUTTON]),
            handle,
        ),
        group=1,
    )
    return app


async def send(bot, channel, data):
    try:
        markup = None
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
        if channel == "telegram_dm":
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
