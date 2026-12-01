"""Subscription.

Main way: Tribute — a paid subscription to the private PRO channel, payable with a
Russian card, renewed automatically; channel membership = premium.
Fallback: Telegram Stars for a fixed number of days.
"""
from datetime import date

from aiogram import F, Router
from aiogram.filters import IS_MEMBER, IS_NOT_MEMBER, ChatMemberUpdatedFilter, Command
from aiogram.fsm.context import FSMContext
from aiogram.types import (
    CallbackQuery,
    ChatMemberUpdated,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    LabeledPrice,
    Message,
    PreCheckoutQuery,
)

from .. import db, premium, ui
from ..config import cfg

router = Router()

PAYLOAD = "premium"

PERKS = (
    f"• {cfg.premium_ai_per_month} вопросов механику в месяц: «что сказали в сервисе — это нужно?»\n"
    "• до 10 сервисов в подборе и поиск рядом с вами по геолокации\n"
    "• закрытый канал с советами: как обслуживать машину и не переплачивать в сервисе"
)


async def premium_text(bot, user_id: int) -> str:
    stars_until = db.premium_until(user_id) if db.is_premium(user_id) else None
    in_channel = await premium.channel_member(bot, user_id)
    if in_channel:
        status = "✅ Подписка активна (оплачена через Tribute). Управлять ею и отменить можно в @tribute."
    elif stars_until:
        status = f"✅ Подписка активна до {date.fromisoformat(stars_until).strftime('%d.%m.%Y')}."
    else:
        status = "Сейчас у вас бесплатная версия."
    free = ("<b>Бесплатно:</b> план обслуживания, журнал, напоминания, "
            f"3 сервиса в подборе, {cfg.free_ai_per_month} вопроса механику в месяц.")
    offers = []
    if premium.tribute_enabled():
        offers.append(f"<b>Подписка — {cfg.tribute_price_text}</b>, картой российского банка, продлевается сама, "
                      "отменить можно в любой момент.\n"
                      f'Оформить: <a href="{cfg.tribute_url}">открыть Tribute</a>')
    offers.append(f"Или разово за Telegram Stars: {cfg.premium_stars} ⭐ на {cfg.premium_days} дней.")
    return f"{status}\n\n{free}\n\n<b>В подписке:</b>\n{PERKS}\n\n" + "\n".join(offers)


def buy_keyboard() -> InlineKeyboardMarkup:
    rows = []
    if premium.tribute_enabled():
        rows.append([InlineKeyboardButton(text=f"💳 Оформить картой — {cfg.tribute_price_text}", url=cfg.tribute_url)])
        rows.append([InlineKeyboardButton(text="🔄 Я оплатил — проверить", callback_data="premium:check")])
    rows.append([InlineKeyboardButton(text=f"⭐ Оплатить звёздами — {cfg.premium_stars} ⭐", callback_data="buy:premium")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


@router.message(F.text == ui.BTN_PREMIUM)
@router.message(Command("premium"))
async def show_premium(message: Message, state: FSMContext) -> None:
    await state.clear()
    db.ensure_user(message.from_user.id)
    await message.answer(await premium_text(message.bot, message.from_user.id), reply_markup=buy_keyboard())


@router.callback_query(F.data == "premium:check")
async def check(cb: CallbackQuery) -> None:
    premium.forget(cb.from_user.id)
    if await premium.is_active(cb.bot, cb.from_user.id):
        await cb.message.answer("✅ Подписка активна, спасибо! Все функции открыты.", reply_markup=ui.MAIN_MENU)
    else:
        await cb.message.answer(
            "Пока не вижу оплату. Обычно Tribute добавляет в канал в течение минуты после оплаты — "
            "нажмите «Проверить» ещё раз чуть позже. Если не помогло — /paysupport."
        )
    await cb.answer()


# Tribute adds a payer to the PRO channel → greet them in the bot.
@router.chat_member(ChatMemberUpdatedFilter(IS_NOT_MEMBER >> IS_MEMBER))
async def joined_pro(event: ChatMemberUpdated) -> None:
    if event.chat.id != cfg.pro_channel_id:
        return
    user_id = event.new_chat_member.user.id
    premium.forget(user_id)
    try:
        await event.bot.send_message(user_id, "✅ Подписка активна, спасибо! Все функции «Своего механика» открыты.")
    except Exception:
        pass  # the user may never have started the bot


@router.chat_member(ChatMemberUpdatedFilter(IS_MEMBER >> IS_NOT_MEMBER))
async def left_pro(event: ChatMemberUpdated) -> None:
    if event.chat.id == cfg.pro_channel_id:
        premium.forget(event.new_chat_member.user.id)


# --- Telegram Stars --------------------------------------------------------

@router.callback_query(F.data == "buy:premium")
async def buy(cb: CallbackQuery) -> None:
    await cb.message.answer_invoice(
        title="Свой механик — подписка",
        description=f"{cfg.premium_days} дней: вопросы механику и расширенный подбор сервисов",
        payload=PAYLOAD,
        currency="XTR",
        prices=[LabeledPrice(label="Подписка", amount=cfg.premium_stars)],
    )
    await cb.answer()


@router.pre_checkout_query()
async def pre_checkout(query: PreCheckoutQuery) -> None:
    await query.answer(ok=query.invoice_payload == PAYLOAD)


@router.message(F.successful_payment)
async def paid(message: Message) -> None:
    db.ensure_user(message.from_user.id)
    until = db.extend_premium(message.from_user.id, cfg.premium_days)
    await message.answer(
        f"Спасибо! Подписка активна до {date.fromisoformat(until).strftime('%d.%m.%Y')} ⭐",
        reply_markup=ui.MAIN_MENU,
    )


@router.message(Command("paysupport"))
async def paysupport(message: Message) -> None:
    contact = f" на {cfg.contact_email}" if cfg.contact_email else ""
    await message.answer(
        f"Вопросы по оплате: напишите{contact} и укажите дату платежа. "
        "Подписку через Tribute можно отменить или изменить в @tribute. "
        "Если оплата прошла, а функции не открылись — вернём деньги."
    )


@router.message(Command("terms"))
async def terms(message: Message) -> None:
    await message.answer(
        "«Свой механик» даёт справочные подсказки по обслуживанию автомобиля. Это не диагностика и не замена "
        "осмотра мастером. Список сервисов собран из открытых данных OpenStreetMap и не является рекламой "
        "или рекомендацией конкретной организации. Подписка через Tribute продлевается автоматически, "
        "отменить её можно в @tribute; оплата звёздами — разовая."
    )
