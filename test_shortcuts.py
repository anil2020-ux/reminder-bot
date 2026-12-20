import asyncio
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

from sqlalchemy import select
from telegram import Update

from bot import shortcuts, telegram
from bot.commands import execute
from bot.db import DM, Delivery, Task, database
from bot.scheduler import Worker, collect


class ShortcutTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        clock = patch("time.time", return_value=1893456000)
        self.now = clock.start()
        self.addCleanup(clock.stop)
        self.db = database("sqlite://")
        self.bot = NS(
            send_message=AsyncMock(),
            get_chat_member=AsyncMock(return_value=NS(status="member")),
            username="testbot",
        )
        self.ctx = NS(bot=self.bot, chat_data={})
        for uid in (1, 2):
            execute(
                self.db, "telegram", -123, None, uid, f"Person {uid}", False, "join"
            )
        self.cmd("settings", "timezone=UTC")

    def cmd(self, action, fields):
        return execute(
            self.db, "telegram", -123, None, 1, "Person 1", True, action, fields
        )

    def add(self):
        self.assertIn(
            "Trash",
            self.cmd(
                "add", "title=Trash assigned=1,2 due=2030-01-02T12:00 recurrence=daily"
            ),
        )

    async def click(self, data, uid=1, chat=-123):
        query = NS(data=data, answer=AsyncMock(), message=NS(reply_text=AsyncMock()))
        update = NS(
            effective_chat=NS(id=chat, type="private" if chat > 0 else "supergroup"),
            effective_user=NS(id=uid, full_name="Test"),
            callback_query=query,
        )
        await shortcuts.act(self.db, update, self.ctx)
        return query

    async def test_assignment_dm_and_review(self):
        with self.db.begin() as session:
            session.add(DM(id=1))
        self.add()

        async def send(channel, data):
            await telegram.send(self.bot, channel, data)

        worker = Worker(self.db, {"telegram": send})
        await worker.tick()
        await asyncio.gather(*worker.jobs)
        self.assertEqual(self.bot.send_message.await_count, 2)
        calls = {c.args[0]: c for c in self.bot.send_message.await_args_list}
        self.assertIn("Hi everyone!", calls[-123].args[1])
        self.assertIn("Person 2", calls[-123].args[1])
        call = calls[1]
        self.assertEqual(call.args[0], 1)
        done, skip = call.kwargs["reply_markup"].inline_keyboard[0]
        self.assertEqual((done.text, skip.text), (shortcuts.DONE, shortcuts.SKIP))
        denied = await self.click(done.callback_data, uid=2)
        self.assertIn("Only the assignee", denied.answer.await_args.args[0])
        wrong_chat = await self.click(done.callback_data, chat=-124)
        self.assertIn("no longer", wrong_chat.answer.await_args.args[0])
        await self.click(done.callback_data, chat=1)
        with self.db() as session:
            self.assertEqual(session.get(Task, 1).status, "review")

    async def test_group_skip_and_stale_button(self):
        self.add()
        with self.db() as session:
            created = session.scalars(select(Delivery)).one()
            self.assertEqual(created.channel, "telegram_created")
            self.assertEqual(created.payload["recipient"], -123)
        buttons = shortcuts.picker(self.db, -123, 1, "skip", False)
        self.assertEqual(shortcuts.picker(self.db, -123, 2, "report", False), [])
        prompt = await self.click(buttons[0].callback_data)
        confirm = prompt.message.reply_text.await_args.kwargs[
            "reply_markup"
        ].inline_keyboard[0][0]
        denied = await self.click(confirm.callback_data, uid=2)
        self.assertIn("Only", denied.answer.await_args.args[0])
        await self.click(confirm.callback_data)
        replay = await self.click(confirm.callback_data)
        self.assertIn("no longer", replay.answer.await_args.args[0])
        with self.db() as session:
            self.assertEqual(session.get(Task, 1).owner.telegram, 2)

    async def test_group_reminders_and_followup(self):
        self.add()
        for now in (1893585600, 1893589200):
            collect(self.db, now)
        with self.db() as session:
            rows = list(session.scalars(select(Delivery)))
            self.assertCountEqual(
                [r.channel for r in rows],
                ["telegram_created", "telegram", "telegram_pending"],
            )
            for row in rows:
                await telegram.send(self.bot, row.channel, row.payload)
                self.assertEqual(
                    len(
                        self.bot.send_message.await_args.kwargs[
                            "reply_markup"
                        ].inline_keyboard[0]
                    ),
                    2,
                )

    def test_every_keyboard_label_has_one_handler(self):
        app = telegram.build(self.db, "123:test")
        for kind, labels in [
            ("private", shortcuts.PRIVATE_LABELS),
            ("supergroup", shortcuts.GROUP_LABELS),
        ]:
            for label in labels:
                update = Update.de_json(
                    {
                        "update_id": 1,
                        "message": {
                            "message_id": 1,
                            "date": 123456,
                            "chat": {"id": 1, "type": kind},
                            "from": {"id": 1, "is_bot": False, "first_name": "Alice"},
                            "text": label,
                        },
                    },
                    app.bot,
                )
                matched = [h for h in app.handlers[1] if h.check_update(update)]
                self.assertEqual(len(matched), 1, label)
                self.assertEqual(matched[0].callback.__name__, "handle")
                self.assertIn(label, shortcuts.ACTIONS)
