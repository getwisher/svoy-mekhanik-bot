import asyncio
import logging

from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import BotCommand, Message

from . import db, llm, premium, reminders, services, ui
from .config import cfg
from .handlers import billing, find_service, garage, mechanic, onboarding

fallback = Router()


@fallback.message(F.text)
async def unknown(message: Message) -> None:
    if not db.get_car(message.chat.id):
        await message.answer("Отправьте /start, чтобы добавить машину.")
        return
    await message.answer("Выберите действие в меню ниже 👇", reply_markup=ui.MAIN_MENU)


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if not cfg.bot_token:
        raise SystemExit("BOT_TOKEN is not set. Copy .env.example to .env and fill it in.")
    db.connect(cfg.db_path)
    if not llm.enabled():
        logging.warning("LLM is not configured: base schedule only, «Спросить механика» is off")
    if not premium.tribute_enabled():
        logging.warning("TRIBUTE_URL / PRO_CHANNEL_ID not set: subscription by card is off, Stars only")

    bot = Bot(cfg.bot_token, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dp = Dispatcher(storage=MemoryStorage())
    for r in (billing.router, onboarding.router, garage.router, find_service.router, mechanic.router, fallback):
        dp.include_router(r)

    await bot.set_my_commands([
        BotCommand(command="start", description="Главное меню"),
        BotCommand(command="status", description="Что пора сделать"),
        BotCommand(command="km", description="Обновить пробег"),
        BotCommand(command="newcar", description="Заменить машину"),
        BotCommand(command="premium", description="Подписка"),
        BotCommand(command="paysupport", description="Помощь с оплатой"),
        BotCommand(command="terms", description="Условия"),
    ])
    reminder_task = asyncio.create_task(reminders.loop(bot))
    for car in db.all_cars():
        if car.get("lat") is not None:
            services.prewarm(car["brand"], car["lat"], car["lon"])
    try:
        # chat_member updates are not sent by default; needed to notice Tribute adding a payer to the PRO channel.
        await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())
    finally:
        reminder_task.cancel()


if __name__ == "__main__":
    asyncio.run(main())
