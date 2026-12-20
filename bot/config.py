import os
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

load_dotenv()
DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///reminders.db")
TIMEZONE = ZoneInfo(os.getenv("TIMEZONE", "UTC")).key
DISCORD = os.getenv("DISCORD_TOKEN")
TELEGRAM = os.getenv("TELEGRAM_TOKEN")
