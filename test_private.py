import unittest
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

from sqlalchemy import select

from bot.commands import execute
from bot.db import Delivery, Task, database
from bot.scheduler import collect
from bot.telegram import build


class PrivateFlow(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.db = database("sqlite://")
        self.app = build(self.db, "123:test")
        self.user = NS(id=1, full_name="Alice", is_bot=False)
        self.msg = NS(text="/menu", sender_chat=None, reply_text=AsyncMock())
        self.update = NS(
            effective_user=self.user,
            effective_chat=NS(type="private", id=1),
            effective_message=self.msg,
        )
        self.role = NS(status="administrator")
        self.context = NS(
            user_data={},
            bot=NS(
                get_chat_member=AsyncMock(return_value=self.role),
                get_chat=AsyncMock(return_value=NS(title="Home")),
            ),
        )
        for uid, name in [(1, "Alice"), (2, "Bob")]:
            execute(self.db, "telegram", -123, None, uid, name, True, "join")
        execute(
            self.db,
            "telegram",
            -123,
            None,
            1,
            "Alice",
            True,
            "settings",
            "timezone=UTC",
        )
        self.day = str(datetime.now(UTC).date() + timedelta(days=2))

    async def open(self):
        self.msg.text = "/menu"
        await self.app.handlers[0][-1].callback(self.update, self.context)

    @property
    def screen(self):
        return self.msg.reply_text.call_args.args[0]

    def buttons(self):
        markup = self.msg.reply_text.call_args.kwargs["reply_markup"]
        return {b.text: b.callback_data for row in markup.inline_keyboard for b in row}

    async def tap(self, text):
        buttons = self.buttons()
        matches = [token for label, token in buttons.items() if text in label]
        self.assertEqual(len(matches), 1, (self.screen, buttons, text))
        self.update.callback_query = NS(
            data=matches[0], answer=AsyncMock(), edit_message_text=self.msg.reply_text
        )
        await self.app.handlers[1][0].callback(self.update, self.context)

    async def type_text(self, text):
        self.msg.text = text
        await self.app.handlers[1][1].callback(self.update, self.context)

    async def draft(self):
        await self.open()
        await self.tap("Create Task")
        await self.type_text("Kitchen cleaning")
        await self.tap("Bob")
        await self.tap("Alice")
        await self.tap("Continue")
        await self.tap("Daily")
        await self.type_text(self.day)
        await self.type_text("25:67")
        self.assertIn("Use a time", self.screen)
        await self.type_text("8:00 PM")
        await self.tap("1 hour before +")
        self.assertIn("Bob → Alice", self.screen)
        with self.db() as s:
            self.assertIsNone(s.scalar(select(Task)))

    async def test_create_remind_edit_delete(self):
        await self.draft()
        await self.tap("Save")
        await self.app.handlers[1][0].callback(self.update, self.context)
        self.assertIn("Old button", self.update.callback_query.answer.call_args.args[0])
        with self.db() as s:
            t = s.scalars(select(Task)).one()
            self.assertEqual(t.owner.name, "Bob")
            self.assertEqual(t.recurrence, "daily")
            self.assertEqual(t.offsets, [3600, 0])
            due = t.due
            self.assertEqual(datetime.fromtimestamp(due, UTC).hour, 20)
        collect(self.db, due - 3600)
        with self.db() as s:
            created, row = s.scalars(select(Delivery).order_by(Delivery.id))
            self.assertEqual(created.channel, "telegram_created")
            self.assertIn("Kitchen", created.payload["text"])
            self.assertEqual(row.payload["recipient"], -123)
            self.assertIn("tg://user?id=2", row.payload["text"])
        await self.tap("Menu")
        await self.tap("Edit Task")
        await self.tap("Kitchen")
        await self.tap("Task name")
        await self.type_text("Bob's dishes")
        await self.tap("Save")
        await self.tap("Menu")
        await self.tap("Delete Task")
        await self.tap("Bob's dishes")
        await self.tap("Confirm deletion")
        with self.db() as s:
            self.assertIsNone(s.scalar(select(Task)))

    async def test_admin_revoked_and_member_removed(self):
        await self.draft()
        self.role.status = "member"
        await self.tap("Save")
        self.assertIn("admin required", self.screen)
        with self.db() as s:
            self.assertIsNone(s.scalar(select(Task)))
        await self.tap("Menu")
        self.assertFalse(any("Create" in label for label in self.buttons()))
        await self.tap("My Tasks")
        self.assertIn("No matching", self.screen)
        self.role.status = "left"
        await self.tap("Menu")
        self.assertIn("Cannot verify", self.screen)

    async def test_group_selection_and_settings(self):
        execute(self.db, "telegram", -456, None, 1, "Alice", True, "join")

        async def lookup(chat):
            return NS(title="Office" if chat == -456 else "Home")

        self.context.bot.get_chat.side_effect = lookup
        await self.open()
        await self.tap("Home")
        await self.tap("Members")
        self.assertIn("Bob", self.screen)
        await self.tap("Menu")
        await self.tap("Settings")
        await self.tap("Timezone")
        await self.type_text("America/Chicago")
        await self.tap("Menu")
        self.assertIn("America/Chicago", self.screen)
        await self.tap("Switch group")
        await self.tap("Office")
        await self.tap("Members")
        self.assertNotIn("Bob", self.screen)

    async def test_admin_dashboard_and_presets(self):
        await self.open()
        self.assertIn("Admin", self.screen)
        self.assertIn("assigned to you", self.screen)
        self.assertEqual(
            len(
                self.msg.reply_text.call_args.kwargs["reply_markup"].inline_keyboard[0]
            ),
            2,
        )
        await self.tap("Settings")
        self.assertIn("At due time", self.screen)
        await self.tap("Default reminders")
        await self.tap("30 minutes before")
        self.assertIn("Settings saved", self.screen)
        await self.tap("Menu")
        await self.tap("Create Task")
        self.assertIn("1 of 6", self.screen)
        await self.type_text("Wash <cups> & dishes")
        self.assertIn("Wash &lt;cups&gt; &amp; dishes", self.screen)
        await self.tap("Alice")
        await self.tap("Continue")
        await self.tap("Every 3 days")
        await self.tap("Tomorrow")
        await self.tap("10 PM")
        await self.tap("Group defaults")
        self.assertIn("30 minutes before", self.screen)
        self.assertIn("Every 3 days", self.screen)

    async def test_status_preview_and_stale_turn(self):
        await self.draft()
        await self.tap("Save")
        await self.tap("Menu")
        await self.tap("Edit Task")
        await self.tap("Kitchen")
        await self.tap("Status")
        await self.tap("Skipped")
        self.assertIn("Telegram group preview", self.screen)
        self.assertIn("Bob", self.screen)
        with self.db() as session:
            self.assertEqual(
                session.scalars(select(Delivery)).one().channel, "telegram_created"
            )
        execute(self.db, "telegram", -123, None, 1, "Alice", True, "skip", "1")
        await self.tap("Save")
        self.assertIn("turn changed", self.screen)
        with self.db() as session:
            self.assertEqual(
                session.scalars(select(Delivery).where(Delivery.state == "queued"))
                .one()
                .channel,
                "telegram_skipped",
            )

    async def test_report_and_review_privately(self):
        execute(
            self.db,
            "telegram",
            -123,
            None,
            1,
            "Alice",
            True,
            "add",
            f"title=Dishes assigned=1 due={self.day}T18:00",
        )
        self.role.status = "member"
        await self.open()
        await self.tap("Report done")
        await self.tap("Dishes")
        await self.tap("Send for verification")
        self.assertIn("Waiting", self.screen)
        self.role.status = "administrator"
        self.user.id = 2
        self.context.user_data = {}
        self.context.bot.get_chat_administrators = AsyncMock(
            return_value=[NS(user=self.user)]
        )
        await self.open()
        await self.tap("Reviews")
        await self.tap("Dishes")
        await self.tap("Approve")
        self.assertIn("verified", self.screen)

    async def test_bottom_menu_shortcut_interrupts_task_input(self):
        from telegram import Update

        from bot.telegram import MENU_BUTTON

        await self.open()
        keyboard = self.msg.reply_text.await_args_list[0].kwargs["reply_markup"]
        self.assertTrue(keyboard.is_persistent)
        self.assertTrue(keyboard.resize_keyboard)
        self.assertFalse(keyboard.one_time_keyboard)
        self.assertEqual(keyboard.keyboard[0][0].text, MENU_BUTTON)
        await self.tap("Create Task")
        update = Update.de_json(
            {
                "update_id": 1,
                "message": {
                    "message_id": 1,
                    "date": 123456,
                    "chat": {"id": 1, "type": "private"},
                    "from": {"id": 1, "is_bot": False, "first_name": "Alice"},
                    "text": MENU_BUTTON,
                },
            },
            self.app.bot,
        )
        matches = [h for h in self.app.handlers[1] if h.check_update(update)]
        self.assertEqual(len(matches), 1)
        self.msg.text = MENU_BUTTON
        await matches[0].callback(self.update, self.context)
        self.assertIn("Admin", self.screen)
        self.assertIsNone(self.context.user_data["menu"]["step"])
        self.assertEqual(self.context.user_data["menu"]["fields"], {})

    async def test_private_bottom_controls_follow_role_and_confirm_skip(self):
        from bot.shortcuts import SKIP

        await self.open()
        admin = self.msg.reply_text.await_args_list[0].kwargs["reply_markup"].keyboard
        self.assertTrue(any("Reviews" in b.text for row in admin for b in row))
        execute(
            self.db,
            "telegram",
            -123,
            None,
            1,
            "Alice",
            True,
            "add",
            f"title=Dishes assigned=1 due={self.day}T18:00",
        )
        self.role.status = "member"
        self.msg.reply_text.reset_mock()
        self.msg.text = SKIP
        await self.app.handlers[0][-1].callback(self.update, self.context)
        member = self.msg.reply_text.await_args_list[0].kwargs["reply_markup"].keyboard
        self.assertFalse(any("Reviews" in b.text for row in member for b in row))
        await self.tap("Dishes")
        with self.db() as s:
            self.assertEqual(s.get(Task, 1).status, "pending")
        await self.tap("Confirm skip")
        with self.db() as s:
            self.assertEqual(s.get(Task, 1).status, "skipped")
