import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

from telegram.error import BadRequest

from bot.commands import execute
from bot.db import database
from bot.group_menu import button, render
from bot.telegram import build


class BoardTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.db = database("sqlite://")
        self.clock = patch("time.time", return_value=1893456000)
        self.now = self.clock.start()
        self.addCleanup(self.clock.stop)

        def cmd(action, raw, chat=-1):
            return execute(
                self.db, "telegram", chat, None, 11, "Alice", True, action, raw
            )

        self.cmd = cmd
        cmd("settings", "timezone=UTC")
        cmd("settings", "member name=Bob email=bob@example.com")
        cmd(
            "add",
            "title=Kitchen assigned=1,2 due=2030-01-02T09:00 description=Sink recurrence=daily",
        )
        cmd("add", "title=Rent assigned=2 due=2030-01-03T08:00")
        cmd("add", "title=Secret assigned=3 due=2030-01-05T08:00", -2)
        self.ctx = NS(chat_data={}, bot=NS(username="testbot"))
        self.msg = NS(text="/menu", sender_chat=None, reply_text=AsyncMock())
        self.update = NS(
            effective_chat=NS(type="supergroup", id=-1),
            effective_user=NS(is_bot=False, id=22),
            effective_message=self.msg,
        )

    async def tap(self, data):
        query = NS(
            data=data,
            answer=AsyncMock(),
            edit_message_text=AsyncMock(),
            message=self.msg,
        )
        self.update.callback_query = query
        await button(self.db, self.update, self.ctx)
        query.answer.assert_awaited_once()
        return query

    async def test_shared_menu(self):
        app = build(self.db, "123:test")
        await app.handlers[0][-1].callback(self.update, self.ctx)
        call = self.msg.reply_text.call_args
        text = call.args[0]
        self.assertIn("Kitchen", text)
        self.assertIn("Next: Bob", text)
        self.assertNotIn("Secret", text)
        self.assertNotIn("@example.com", text)
        keys = call.kwargs["reply_markup"].inline_keyboard
        self.assertEqual(keys[-1][0].url, "https://t.me/testbot?start=-1")
        query = await self.tap(keys[0][0].callback_data)
        detail = query.edit_message_text.call_args.args[0]
        self.assertIn("Alice → Bob", detail)
        self.assertIn("Sink", detail)
        forged = await self.tap("board:all:0:3")
        self.assertNotIn("Secret", forged.edit_message_text.call_args.args[0])
        welcome = await self.tap("board:open")
        welcome.edit_message_text.assert_not_awaited()
        self.assertEqual(self.msg.reply_text.await_count, 3)

    async def test_filters_and_refresh(self):
        self.now.return_value += 2 * 86400
        for view, expected, excluded in [
            ("upcoming", "Rent", "Kitchen"),
            ("overdue", "Kitchen", "Rent"),
            ("rotation", "Kitchen", "Rent"),
        ]:
            text, _ = render(self.db, -1, "testbot", view)
            self.assertIn(expected, text)
            self.assertNotIn(excluded, text)
        query = NS(
            data="board:all:0:0",
            answer=AsyncMock(),
            edit_message_text=AsyncMock(
                side_effect=BadRequest("Message is not modified")
            ),
        )
        self.update.callback_query = query
        await button(self.db, self.update, self.ctx)
        query.answer.assert_awaited_once_with("Already up to date.")

    def test_pagination(self):
        for i in range(6):
            self.cmd("add", f"title=Task{i} assigned=1 due=2030-02-01T09:00")
        first, keys = render(self.db, -1, "testbot")
        self.assertNotIn("Task5", first)
        self.assertIn("Next ›", [b.text for row in keys.inline_keyboard for b in row])
        second, _ = render(self.db, -1, "testbot", page=1)
        self.assertIn("Task5", second)

    async def test_compact_rotation_card(self):
        self.cmd("edit", '1 title="Trash & <bins>" recurrence=3d due=2030-01-02T22:00')
        text, keys = render(self.db, -1, "testbot", "rotation")
        self.assertIn("<b>Trash &amp; &lt;bins&gt;</b>", text)
        self.assertIn("Every 3 days", text)
        self.assertIn("10:00 PM UTC", text)
        self.assertNotIn("Page 1", text)
        self.assertEqual(len(keys.inline_keyboard[0]), 2)
        await build(self.db, "123:test").handlers[0][-1].callback(self.update, self.ctx)
        options = self.msg.reply_text.call_args.kwargs
        self.assertFalse(options["do_quote"])
        self.assertEqual(options["parse_mode"], "HTML")

    async def test_bottom_menu_opens_shared_board_without_reinstalling(self):
        from telegram import Update

        from bot.telegram import MENU_BUTTON

        app = build(self.db, "123:test")
        await app.handlers[0][-1].callback(self.update, self.ctx)
        keyboard = self.msg.reply_text.await_args_list[0].kwargs["reply_markup"]
        self.assertTrue(keyboard.is_persistent)
        self.assertEqual(keyboard.keyboard[0][0].text, MENU_BUTTON)
        self.msg.reply_text.reset_mock()
        update = Update.de_json(
            {
                "update_id": 2,
                "message": {
                    "message_id": 2,
                    "date": 123456,
                    "chat": {"id": -1, "type": "supergroup"},
                    "from": {"id": 22, "is_bot": False, "first_name": "Bob"},
                    "text": MENU_BUTTON,
                },
            },
            app.bot,
        )
        matches = [h for h in app.handlers[1] if h.check_update(update)]
        self.assertEqual(len(matches), 1)
        self.msg.text = MENU_BUTTON
        await matches[0].callback(self.update, self.ctx)
        self.msg.reply_text.assert_awaited_once()
        self.assertIn("Kitchen", self.msg.reply_text.await_args.args[0])
