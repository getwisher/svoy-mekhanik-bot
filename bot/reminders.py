"""Daily reminders: due maintenance, seasonal tips, mileage check-ins."""
import asyncio
import logging
from datetime import date, datetime, timedelta, timezone
from html import escape

from aiogram import Bot
from aiogram.exceptions import TelegramForbiddenError

from . import db, maintenance, ui
from .config import cfg

log = logging.getLogger(__name__)

MSK = timezone(timedelta(hours=3))
ITEM_REPEAT_DAYS = 14
MILEAGE_ASK_DAYS = 30


async def build_message(user_id: int, car: dict, today: date) -> str | None:
    parts = []
    items = await maintenance.schedule_for(car)
    cur = maintenance.estimated_mileage(car, maintenance.daily_km(db.mileage_history(user_id)), today)
    due = []
    for s in maintenance.statuses(items, db.last_log(user_id), cur, today):
        key = f"item:{s.item.key}:{s.state}"
        if s.state in ("overdue", "soon") and db.reminder_due(user_id, key, ITEM_REPEAT_DAYS):
            due.append(s)
            db.mark_reminded(user_id, key)
    if due:
        parts.append("🔧 <b>По вашей машине пора:</b>\n" + "\n".join(ui.status_line(s) for s in due))

    for key, text in maintenance.seasonal_tips(today):
        if db.reminder_due(user_id, key, 365):
            parts.append(text)
            db.mark_reminded(user_id, key)

    stale = date.fromisoformat(car["mileage_date"]) + timedelta(days=MILEAGE_ASK_DAYS) <= today
    if stale and db.reminder_due(user_id, "mileage", MILEAGE_ASK_DAYS):
        parts.append(f"📏 Какой сейчас пробег у {ui.car_title(car)}? Отправьте /km — так напоминания будут точнее.")
        db.mark_reminded(user_id, "mileage")

    if not parts:
        return None
    return "\n\n".join(parts) + f"\n\nПодробно — «{escape(ui.BTN_STATUS)}»."


async def run_once(bot: Bot, today: date | None = None) -> int:
    today = today or date.today()
    sent = 0
    for car in db.all_cars():
        user_id = car["user_id"]
        try:
            text = await build_message(user_id, car, today)
            if text:
                await bot.send_message(user_id, text)
                sent += 1
                await asyncio.sleep(0.05)  # stay well under Telegram rate limits
        except TelegramForbiddenError:
            log.info("User %s blocked the bot", user_id)
        except Exception:
            log.exception("Reminder failed for %s", user_id)
    return sent


async def loop(bot: Bot) -> None:
    last_run: date | None = None
    while True:
        now = datetime.now(MSK)
        if now.hour >= cfg.reminder_hour_msk and last_run != now.date():
            last_run = now.date()
            sent = await run_once(bot, now.date())
            log.info("Reminders sent: %s", sent)
        await asyncio.sleep(600)
