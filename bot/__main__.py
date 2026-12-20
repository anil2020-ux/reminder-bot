import asyncio
import logging
import os
from contextlib import AsyncExitStack
from functools import partial

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from telegram import Update

from . import config, discord, email, telegram
from .db import database
from .scheduler import Worker


async def send_mail(channel, data):
    return await asyncio.to_thread(email.send, data)


log = logging.getLogger(__name__)


async def gateway(platform, factory, senders):
    while True:
        try:
            async with AsyncExitStack() as stack:
                if platform == "discord":
                    client = await stack.enter_async_context(discord.Client(factory))
                    await client.login(config.DISCORD)
                    senders[platform] = client.send
                    await client.connect()
                else:
                    app = await stack.enter_async_context(
                        telegram.build(factory, config.TELEGRAM)
                    )
                    await app.start()
                    stack.push_async_callback(app.stop)
                    await app.updater.start_polling(allowed_updates=Update.ALL_TYPES)
                    stack.push_async_callback(app.updater.stop)
                    senders[platform] = partial(telegram.send, app.bot)
                    await asyncio.Event().wait()
        except Exception as exc:  # noqa: BLE001
            log.error(
                "%s gateway failed (%s), retry in 15s", platform, type(exc).__name__
            )
        finally:
            senders.pop(platform, None)
        await asyncio.sleep(15)


async def main():
    logging.basicConfig(level=logging.INFO)
    for name in ("httpx", "apscheduler", "sqlalchemy.engine"):
        logging.getLogger(name).setLevel(logging.WARNING)
    factory = database()
    senders = {}
    gateways = [
        asyncio.create_task(gateway(key, factory, senders))
        for key, token in [("discord", config.DISCORD), ("telegram", config.TELEGRAM)]
        if token
    ]
    if os.getenv("SMTP_HOST") and os.getenv("SMTP_FROM"):
        senders["email"] = send_mail
    if not gateways and not senders:
        raise SystemExit("Configure a bot token or SMTP_HOST and SMTP_FROM in .env")
    worker = Worker(factory, senders)
    scheduler = AsyncIOScheduler()
    scheduler.add_job(
        worker.tick, "interval", seconds=5, max_instances=1, coalesce=True
    )
    scheduler.start()
    log.info("Reminder scheduler started")
    try:
        await asyncio.Event().wait()
    finally:
        scheduler.shutdown(wait=False)
        await asyncio.gather(*worker.jobs, return_exceptions=True)
        for job in gateways:
            job.cancel()
        await asyncio.gather(*gateways, return_exceptions=True)


if __name__ == "__main__":
    asyncio.run(main())
