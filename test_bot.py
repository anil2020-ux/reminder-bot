import asyncio
import os
import unittest
from datetime import UTC, datetime
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

from sqlalchemy import select

from bot import discord, email, telegram
from bot.commands import execute
from bot.db import DM, Delivery, Review, Task, database
from bot.scheduler import ClosedDM, Worker, collect

NOW = int(datetime(2030, 1, 31, 9, tzinfo=UTC).timestamp())


class BotTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.f = database("sqlite://")
        self.clock = patch("time.time", return_value=NOW - 3600)
        self.now = self.clock.start()
        self.addCleanup(self.clock.stop)
        self.cmd("join")
        self.cmd("settings", "timezone=UTC")
        self.cmd("settings", "member id=1 email=a@example.com discord=10")
        self.cmd("settings", "member name=B telegram=2 email=b@example.com")
        self.cmd("settings", "member name=C telegram=3")

    def cmd(self, action, raw="", user=1, admin=True):
        return execute(
            self.f, "telegram", -100, None, user, "Alice", admin, action, raw
        )

    def add(self, extra=""):
        result = self.cmd(
            "add", 'title="Wash dishes" assigned=1,2,3 due=2030-01-31T09:00 ' + extra
        )
        self.assertIn("#1 Wash dishes", result)

    def review_id(self):
        with self.f() as session:
            return str(session.scalars(select(Review)).one().id)

    def finish(self, user):
        self.assertIn("Report received", self.cmd("done", "1", user, False))
        return self.cmd("approve", self.review_id(), 9)

    def test_rotation_and_authorization(self):
        self.add("recurrence=monthly")
        self.assertIn("admin", self.cmd("edit", "1 title=X", admin=False))
        self.assertIn("assignee", self.cmd("skip", "1", 5, False))
        self.assertIn("B (#2) | 2030-02-28", self.cmd("skip", "1", 1, False))
        self.assertIn("C (#3) | 2030-03-31", self.finish(2))
        self.assertIn("Alice (#1)", self.finish(3))
        self.assertIn("B (#2)", self.cmd("edit", "1 assigned=2"))
        self.assertEqual("No matching tasks.", self.cmd("list", "mine"))
        self.assertIn("Deleted", self.cmd("delete", "1"))

    def test_edit_and_restart(self):
        self.add("offsets=1h,30m,0")
        self.cmd("edit", "1 assigned=2,3 due=2030-01-31T10:00 recurrence=2h")
        collect(self.f, NOW - 3600)
        collect(self.f, NOW + 1900)
        collect(self.f, NOW + 1900)
        collect(self.f, NOW + 3600)
        with self.f() as s:
            rows = list(s.scalars(select(Delivery).order_by(Delivery.id)))
            self.assertEqual(rows.pop(0).state, "cancelled")
            self.assertEqual([r.offset for r in rows], [1800, 0])
            self.assertIn(
                'Assigned to <b><a href="tg://user?id=2">B</a></b>',
                rows[0].payload["text"],
            )
            task = s.get(Task, 1)
            self.assertEqual(task.owner.name, "B")
            self.assertEqual(task.due, NOW + 3600)
        self.now.return_value = NOW + 3600
        self.finish(2)
        with self.f() as s:
            task = s.get(Task, 1)
            self.assertEqual(task.owner.name, "C")
            self.assertEqual(task.due, NOW + 10800)

    def test_invalid(self):
        self.assertIn("positive", self.cmd("list", "-1"))
        self.assertIn("timezone", self.cmd("settings", "timezone=Bad"))
        self.assertIn("email", self.cmd("settings", "member id=1 email=bad").lower())
        self.assertIn("future", self.cmd("add", "title=X assigned=1 due=bad"))
        self.assertEqual(self.cmd("list"), "No matching tasks.")

    async def test_welcome_and_fanout(self):
        app = telegram.build(self.f, "123:test")
        discord.Client(self.f)
        ctx = NS(
            user_data={},
            bot=NS(
                username="examplebot",
                send_message=AsyncMock(),
                get_chat_member=AsyncMock(return_value=NS(status="member")),
                get_chat=AsyncMock(return_value=NS(title="Home")),
            ),
        )
        event = NS(
            chat=NS(type="group", id=-100),
            old_chat_member=NS(status="left"),
            new_chat_member=NS(status="member"),
        )
        await app.handlers[0][0].callback(NS(my_chat_member=event), ctx)
        button = ctx.bot.send_message.call_args.kwargs["reply_markup"].inline_keyboard[
            0
        ][0]
        self.assertEqual(button.url, "https://t.me/examplebot?start=-100")
        code = self.cmd("settings", "code").split()[-1]
        result = execute(
            self.f, "discord", 99, 88, 10, "A", True, "settings", "link " + code
        )
        self.assertIn("Linked", result)
        self.cmd("settings", "enabled=email,telegram,discord")
        self.add('offsets=1h,0 description="<clean>"')
        sent = []

        async def send(channel, data):
            sent.append(channel)
            if channel == "discord_dm":
                raise ClosedDM
            if channel == "discord" and sent.count(channel) == 1:
                raise OSError
            if channel == "telegram":
                self.assertIn("tg://user?id=1", data["text"])
            if channel == "email":
                with patch.dict(os.environ, SMTP_FROM="bot@example.com"):
                    msg = email.message(data)
                self.assertEqual(msg["To"], "a@example.com, b@example.com")
                self.assertNotIn("Bcc", msg)
                label = "New task" if sent.count("email") == 1 else "Reminder"
                self.assertEqual(msg["Subject"], f"[{label}] Wash dishes - 2030-01-31")
                self.assertIn("&lt;clean&gt;", msg.get_body("html").get_content())
                self.assertIn("<clean>", msg.get_body("plain").get_content())

        async def run():
            worker = Worker(
                self.f, dict.fromkeys(["telegram", "discord", "email"], send)
            )
            await worker.tick()
            await asyncio.gather(*worker.jobs)

        await run()
        self.assertCountEqual(sent, ["discord", "discord_dm", "email", "telegram"])
        self.now.return_value += 6
        await run()
        self.assertEqual(sent.count("discord"), 2)
        self.assertEqual(len(sent), 5)
        msg = NS(text="/start -100", sender_chat=None, reply_text=AsyncMock())
        await app.handlers[0][-1].callback(
            NS(
                effective_chat=NS(type="private", id=1),
                effective_message=msg,
                effective_user=NS(id=1, is_bot=False, full_name="Alice"),
            ),
            ctx,
        )
        self.now.return_value = NOW
        await run()
        await run()
        self.assertCountEqual(
            sent[5:], ["discord", "discord_dm", "email", "telegram", "telegram_dm"]
        )
        with self.f() as s:
            self.assertEqual(
                len(list(s.scalars(select(Delivery).where(Delivery.state == "sent")))),
                7,
            )

    def test_downtime_advances_and_limits_channels(self):
        self.cmd("settings", "enabled=email,telegram")
        self.add("recurrence=daily offsets=1h,30m,0 channels=email")
        collect(self.f, NOW + 3 * 86400 + 20)
        collect(self.f, NOW + 3 * 86400 + 25)
        with self.f() as session:
            task = session.get(Task, 1)
            self.assertEqual(task.due, NOW + 4 * 86400)
            self.assertEqual(task.owner.name, "B")
            creation, row = session.scalars(select(Delivery).order_by(Delivery.id))
            self.assertEqual((creation.channel, creation.offset), ("email", 3600))
            self.assertEqual((row.channel, row.offset), ("email", 0))
            self.assertIn("Alice", row.payload["text"])

    async def test_backoff_stops_after_three_retries(self):
        self.add()
        self.now.return_value = NOW
        sender = AsyncMock(side_effect=OSError)
        worker = Worker(self.f, {"telegram": sender})
        for elapsed, count in [
            (0, 1),
            (4, 1),
            (5, 2),
            (14, 2),
            (15, 3),
            (34, 3),
            (35, 4),
            (100, 4),
        ]:
            self.now.return_value = NOW + elapsed
            await worker.tick()
            await asyncio.gather(*worker.jobs)
            self.assertEqual(sender.await_count, count)
        with self.f() as session:
            self.assertEqual(
                list(session.scalars(select(Delivery.state).order_by(Delivery.id))),
                ["cancelled", "failed"],
            )

    async def test_group_thanks_go_to_original_owner(self):
        self.add("recurrence=daily")
        self.assertIn("assignee", self.cmd("edit", "1 status=done"))
        self.finish(1)
        sender = AsyncMock(return_value=None)
        worker = Worker(self.f, {"telegram": sender})
        for _ in range(2):
            await worker.tick()
            await asyncio.gather(*worker.jobs)
        sender.assert_awaited_once()
        channel, payload = sender.await_args.args
        self.assertEqual(channel, "telegram_done")
        self.assertEqual(payload["recipient"], -100)
        self.assertIn("tg://user?id=1", payload["text"])
        self.assertIn("Wash dishes", payload["text"])
        self.assertIn("B (#2)", self.cmd("list"))

    def test_skip_message_and_duplicate_status(self):
        self.add()
        self.cmd("edit", "1 status=skipped")
        self.cmd("edit", "1 status=skipped")
        with self.f() as session:
            creation, delivery = session.scalars(select(Delivery).order_by(Delivery.id))
            self.assertEqual(creation.state, "cancelled")
            self.assertEqual(delivery.channel, "telegram_skipped")
            self.assertEqual(delivery.state, "queued")
            self.assertIn("Skipped", delivery.payload["text"])

    async def test_hourly_until_closed(self):
        self.add("recurrence=daily")
        sender = AsyncMock(return_value=None)

        async def run(at):
            self.now.return_value = at
            worker = Worker(self.f, {"telegram": sender})
            await worker.tick()
            await asyncio.gather(*worker.jobs)

        await run(NOW)
        await run(NOW + 3599)
        self.assertEqual(sender.await_count, 1)
        await run(NOW + 3600)
        await run(NOW + 3605)
        self.assertEqual(sender.await_count, 2)
        first = sender.await_args.args[1]["text"]
        self.assertIn("Still pending", first)
        await run(NOW + 7200)
        self.assertEqual(sender.await_count, 3)
        self.assertNotEqual(first, sender.await_args.args[1]["text"])
        await run(NOW + 86400 * 3 + 1)
        self.assertEqual(sender.await_count, 4)
        self.assertIn("Alice", sender.await_args.args[1]["text"])
        self.finish(1)
        await run(NOW + 86400 * 3 + 6)
        await run(NOW + 86400 * 3 + 3601)
        self.assertEqual(sender.await_count, 5)
        self.assertIn("Done", sender.await_args.args[1]["text"])
        with self.f() as session:
            task = session.get(Task, 1)
            self.assertEqual(task.due, NOW + 86400 * 4)
            self.assertEqual(task.owner.name, "B")

    def test_overdue_oneoff_and_cancel(self):
        self.add()
        collect(self.f, NOW + 5 * 3600)
        collect(self.f, NOW + 5 * 3600 + 30)
        self.cmd("skip", "1")
        collect(self.f, NOW + 7 * 3600)
        with self.f() as session:
            rows = list(session.scalars(select(Delivery).order_by(Delivery.id)))
            self.assertEqual(
                [(r.channel, r.state) for r in rows],
                [
                    ("telegram_created", "cancelled"),
                    ("telegram_pending", "cancelled"),
                    ("telegram_skipped", "queued"),
                ],
            )

    async def test_recovery_replaces_stale_posts(self):
        self.add()
        collect(self.f, NOW)
        collect(self.f, NOW + 3600)
        self.now.return_value = NOW + 4 * 3600
        sender = AsyncMock(return_value=None)
        worker = Worker(self.f, {"telegram": sender})
        await worker.tick()
        await asyncio.gather(*worker.jobs)
        sender.assert_awaited_once()
        self.assertEqual(sender.await_args.args[0], "telegram_pending")
        self.assertIn("Report done", sender.await_args.args[1]["text"])
        self.assertIn("turn", sender.await_args.args[1])

    async def test_public_creation_combines_immediate_reminder(self):
        self.cmd("settings", "timezone=America/Chicago enabled=telegram,email")
        result = execute(
            self.f,
            "telegram",
            -100,
            None,
            1,
            "Alice",
            True,
            "add",
            'title="Trash & recycling" assigned=1 due=2030-01-31T03:00 offsets=1h,0',
            group_reply=True,
        )
        self.assertEqual(result, "")
        sender = AsyncMock(return_value=None)
        worker = Worker(self.f, dict.fromkeys(["telegram", "email"], sender))
        for _ in range(2):
            await worker.tick()
            await asyncio.gather(*worker.jobs)
        self.assertCountEqual(
            [call.args[0] for call in sender.await_args_list], ["telegram", "email"]
        )
        for call in sender.await_args_list:
            channel, data = call.args
            self.assertEqual(data["event"], "created")
            self.assertIn("3:00 AM CST", data["text"])
            self.assertIn("One time", data["text"])
            self.assertIn("No next turn", data["text"])
            if channel == "telegram":
                self.assertIn("Trash &amp; recycling", data["text"])
            else:
                with patch.dict(os.environ, SMTP_FROM="bot@example.com"):
                    msg = email.message(data)
                self.assertIn("[New task]", msg["Subject"])
                self.assertIn("Hi everyone!", msg.get_body("html").get_content())

    async def test_notification_lifecycle(self):
        code = self.cmd("settings", "code").split()[-1]
        execute(self.f, "discord", 99, 88, 10, "A", True, "settings", "link " + code)
        self.cmd("settings", "enabled=email,telegram,discord")
        with self.f.begin() as s:
            s.add(DM(id=1))
        self.add('offsets=0 recurrence=daily description="<clean> & dry"')
        sender = AsyncMock(return_value=None)
        worker = Worker(self.f, dict.fromkeys(["email", "discord", "telegram"], sender))

        async def check(*events):
            sender.reset_mock()
            for _ in range(2):
                await worker.tick()
                await asyncio.gather(*worker.jobs)
            calls = [call.args for call in sender.await_args_list]
            emails = [data for channel, data in calls if channel.startswith("email")]
            self.assertCountEqual([d["event"] for d in emails], events)
            self.assertCountEqual(
                [
                    d.get("event", "reminder")
                    for c, d in calls
                    if c.startswith("discord") and c != "discord_dm"
                ],
                events,
            )
            if "created" in events:
                groups = {c: d for c, d in calls if c.endswith("_created")}
                self.assertEqual(
                    set(groups),
                    {"telegram_created", "discord_created", "email_created"},
                )
                self.assertEqual(groups["telegram_created"]["recipient"], -100)
                self.assertIn("<@10>", groups["discord_created"]["text"])
                for d in groups.values():
                    for text in (
                        "Hi everyone!",
                        "Wash dishes",
                        "Jan 31, 2030",
                        "9:00 AM UTC",
                        "Daily",
                        "Next person",
                        "B",
                    ):
                        self.assertIn(text, d["text"])
            for data in emails:
                with patch.dict(os.environ, SMTP_FROM="bot@example.com"):
                    msg = email.message(data)
                html = msg.get_body("html").get_content()
                self.assertIn("&lt;clean&gt; &amp; dry", html)
                self.assertNotIn("tg://", html)
                self.assertIn("<clean> & dry", msg.get_body("plain").get_content())
                self.assertEqual(msg["To"], "a@example.com, b@example.com")
                if data["event"] == "done":
                    self.assertIn("[Task completed]", msg["Subject"])
                    self.assertEqual(dict(data["fields"])["Assigned to"], "Alice")
                    self.assertEqual(dict(data["fields"])["Next turn"], "B")
                    self.assertIn("Feb 1", dict(data["fields"])["Next due"])
            self.assertTrue(any(c.startswith("telegram") for c, d in calls))

        await check("created")
        self.now.return_value = NOW
        await check("reminder")
        self.now.return_value += 3600
        await check("pending")
        self.cmd("done", "1")
        await check("submitted")
        self.now.return_value += 3600
        await check("review")
        self.cmd("reject", self.review_id(), 9)
        await check("returned")
        self.cmd("done", "1")
        await check("submitted")
        self.cmd("approve", self.review_id(), 9)
        await check("done", "assignment")
        self.cmd("skip", "1", 9)
        await check("skipped", "assignment")

    async def test_partial_email_retry_and_disabled_channel(self):
        self.cmd("settings", "enabled=email,telegram")
        self.add("offsets=1h,0")
        mail = AsyncMock(side_effect=[{"b@example.com": (450, b"busy")}, None])
        chat = AsyncMock(return_value=None)
        worker = Worker(self.f, {"telegram": chat, "email": mail})
        for timestamp in [NOW - 3600, NOW - 3594]:
            self.now.return_value = timestamp
            await worker.tick()
            await asyncio.gather(*worker.jobs)
        self.assertEqual(chat.await_count, 1)
        self.assertEqual(mail.await_count, 2)
        self.assertEqual(mail.await_args.args[1]["envelope"], ["b@example.com"])
        self.cmd("skip", "1")
        self.cmd("settings", "enabled=telegram")
        await worker.tick()
        await asyncio.gather(*worker.jobs)
        self.assertEqual(mail.await_count, 2)
        self.assertEqual(chat.await_args.args[0], "telegram_skipped")

    async def test_assignment_rechecks_mailing_list(self):
        self.cmd("settings", "enabled=email,telegram")
        self.add("offsets=0")
        self.cmd("settings", "member id=2 email=-")
        self.cmd("settings", "member id=3 email=c@example.com")
        mail = AsyncMock(return_value=None)
        worker = Worker(
            self.f, {"email": mail, "telegram": AsyncMock(return_value=None)}
        )
        await worker.tick()
        await asyncio.gather(*worker.jobs)
        mail.assert_awaited_once()
        self.assertEqual(mail.await_args.args[1]["recipient"], ["a@example.com"])
        self.assertEqual(mail.await_args.args[1]["envelope"], ["a@example.com"])

    async def test_overdue_email_recovery(self):
        self.cmd("settings", "enabled=email,telegram")
        self.add("offsets=30m,0")
        collect(self.f, NOW - 1800)
        self.now.return_value = NOW + 5 * 3600
        mail = AsyncMock(return_value=None)
        worker = Worker(
            self.f, {"telegram": AsyncMock(return_value=None), "email": mail}
        )
        await worker.tick()
        await asyncio.gather(*worker.jobs)
        mail.assert_awaited_once()
        self.assertEqual(mail.await_args.args[0], "email_pending")

    async def test_approval_reminders_and_rejection(self):
        self.add("recurrence=daily")
        self.assertIn("Only the assigned", self.cmd("done", "1", 9))
        self.assertIn("Report received", self.cmd("done", "1", 1, False))
        ident = self.review_id()
        self.assertIn("admin", self.cmd("approve", ident, 8, False))
        self.assertIn("Another admin", self.cmd("approve", ident, 1))
        self.assertIn("Waiting", self.cmd("done", "1"))
        self.assertIn("Waiting", self.cmd("edit", "1 status=done"))
        self.assertIn(
            "Unknown",
            execute(self.f, "telegram", -500, None, 9, "Admin", True, "approve", ident),
        )
        bot = NS(send_message=AsyncMock())

        async def deliver(channel, data):
            await telegram.send(bot, channel, data)

        for elapsed in [0, 100, 3600, 3601, 7200]:
            self.now.return_value = NOW - 3600 + elapsed
            worker = Worker(self.f, {"telegram": deliver})
            await worker.tick()
            await asyncio.gather(*worker.jobs)
        self.assertEqual(bot.send_message.await_count, 3)
        for call in bot.send_message.await_args_list:
            self.assertEqual(call.args[0], -100)
            self.assertIn("Admins", call.args[1])
            buttons = call.kwargs["reply_markup"].inline_keyboard[0]
            self.assertEqual(buttons[0].callback_data, "verify:approve:" + ident)
        self.assertIn("Sent back", self.cmd("reject", ident, 9))
        self.assertIn("Alice (#1)", self.cmd("list"))
        self.cmd("done", "1")
        self.assertNotEqual(self.review_id(), ident)
        self.assertIn("resolved", self.cmd("approve", ident, 9))
        self.assertIn("B (#2)", self.cmd("approve", self.review_id(), 9))

    async def test_single_human_admin(self):
        self.add()
        self.cmd("done", "1")
        user = NS(id=1, full_name="Alice", is_bot=False)
        bot = NS(
            get_chat_member=AsyncMock(return_value=NS(status="creator")),
            get_chat_administrators=AsyncMock(),
        )
        query = NS(
            data="verify:approve:" + self.review_id(),
            answer=AsyncMock(),
            edit_message_reply_markup=AsyncMock(),
        )
        update = NS(
            effective_user=user,
            effective_chat=NS(type="group", id=-100),
            callback_query=query,
        )
        admins = [NS(user=user), NS(user=NS(id=5, is_bot=True))]
        bot.get_chat_administrators.return_value = admins + [
            NS(user=NS(id=3, is_bot=False))
        ]
        await telegram.verify(self.f, update, NS(bot=bot))
        self.assertIn("Another admin", query.answer.await_args.args[0])
        bot.get_chat_administrators.return_value = admins
        await telegram.verify(self.f, update, NS(bot=bot))
        self.assertIn("Approved", query.answer.await_args.args[0])
        self.assertIn("done", self.cmd("list"))
