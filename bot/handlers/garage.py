"""Maintenance status, service log and mileage updates."""
from datetime import date
from html import escape

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from .. import db, maintenance, ui

router = Router()


class LogForm(StatesGroup):
    mileage = State()


class MileageForm(StatesGroup):
    mileage = State()


async def require_car(message: Message) -> dict | None:
    car = db.get_car(message.chat.id)
    if not car:
        await message.answer("Сначала расскажите о машине — отправьте /start.")
    return car


def current_km(user_id: int, car: dict) -> int:
    return maintenance.estimated_mileage(car, maintenance.daily_km(db.mileage_history(user_id)))


async def status_text(user_id: int, car: dict) -> str:
    items = await maintenance.schedule_for(car)
    cur = current_km(user_id, car)
    sts = maintenance.statuses(items, db.last_log(user_id), cur)
    estimated = cur != car["mileage"]
    head = (f"<b>{ui.car_title(car)}</b>\n"
            f"Пробег: {'≈ ' if estimated else ''}{ui.km(cur)}"
            f"{' (оценка — обновите, если знаете точный)' if estimated else ''}\n")
    urgent = [s for s in sts if s.state in ("overdue", "soon")]
    unknown = [s for s in sts if s.state == "unknown"]
    ok = [s for s in sts if s.state == "ok"]
    parts = [head]
    if urgent:
        parts.append("<b>Пора сделать:</b>\n" + "\n".join(ui.status_line(s) for s in urgent))
    if unknown:
        parts.append("<b>Нет данных</b> (отметьте, если знаете, когда делали, или проверьте на ближайшем ТО):\n"
                     + "\n".join(ui.status_line(s) for s in unknown))
    if ok:
        parts.append(f"🟢 В порядке: {len(ok)} пунктов. Ближайшее — {escape(ok[0].item.title.lower())}"
                     f"{', через ' + ui.km(ok[0].km_left) if ok[0].km_left is not None else ''}.")
    notes = [s for s in sts if s.item.note]
    if notes:
        parts.append("<b>Особенности вашей модели:</b>\n" + "\n".join(f"• {escape(s.item.note)}" for s in notes[:5]))
    if not urgent and not unknown:
        parts.append("Всё в порядке 👌 Я напомню, когда что-то подойдёт.")
    return "\n\n".join(parts)


STATUS_BUTTONS = InlineKeyboardMarkup(inline_keyboard=[
    [InlineKeyboardButton(text="✏️ Обновить пробег", callback_data="km:update"),
     InlineKeyboardButton(text="📝 Отметить замену", callback_data="log:menu")],
    [InlineKeyboardButton(text="🔍 Где сделать ТО", callback_data="svc:repair"),
     InlineKeyboardButton(text="❓ Что это всё значит", callback_data="explain")],
])


@router.message(F.text == ui.BTN_STATUS)
@router.message(Command("status"))
async def show_status(message: Message, state: FSMContext) -> None:
    await state.clear()
    car = await require_car(message)
    if car:
        await message.answer(await status_text(message.chat.id, car), reply_markup=STATUS_BUTTONS)


@router.callback_query(F.data == "explain")
async def explain(cb: CallbackQuery) -> None:
    car = db.get_car(cb.from_user.id)
    if not car:
        await cb.answer()
        return
    items = await maintenance.schedule_for(car)
    lines = []
    for it in items:
        interval = " / ".join(x for x in (
            f"каждые {ui.km(it.km)}" if it.km else "",
            f"раз в {it.months} мес." if it.months else "",
        ) if x)
        lines.append(f"<b>{escape(it.title)}</b> — {interval}\n{escape(it.why)}")
    await cb.message.answer("Регламент для вашей машины:\n\n" + "\n\n".join(lines) +
                            "\n\n<i>Это ориентир. Точные интервалы — в сервисной книжке или у дилера.</i>")
    await cb.answer()


# --- log ---------------------------------------------------------------

@router.message(F.text == ui.BTN_LOG)
async def log_menu(message: Message, state: FSMContext) -> None:
    await state.clear()
    car = await require_car(message)
    if car:
        items = await maintenance.schedule_for(car)
        await message.answer("Что сделали?", reply_markup=ui.items_keyboard(items, "log"))


@router.callback_query(F.data == "log:menu")
async def log_menu_cb(cb: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    car = db.get_car(cb.from_user.id)
    if car:
        items = await maintenance.schedule_for(car)
        await cb.message.answer("Что сделали?", reply_markup=ui.items_keyboard(items, "log"))
    await cb.answer()


@router.callback_query(F.data.startswith("log:"))
async def log_item(cb: CallbackQuery, state: FSMContext) -> None:
    key = cb.data.split(":", 1)[1]
    car = db.get_car(cb.from_user.id)
    if not car:
        await cb.answer()
        return
    items = {it.key: it for it in await maintenance.schedule_for(car)}
    if key not in items:
        await cb.answer("Неизвестный пункт")
        return
    cur = current_km(cb.from_user.id, car)
    await state.set_state(LogForm.mileage)
    await state.update_data(item=key)
    await cb.message.answer(
        f"<b>{escape(items[key].title)}</b>. На каком пробеге сделали?\n"
        f"Если сегодня — нажмите кнопку.",
        reply_markup=ui.choices([f"Сегодня, {cur}"], per_row=1),
    )
    await cb.answer()


@router.message(LogForm.mileage, F.text)
async def log_mileage(message: Message, state: FSMContext) -> None:
    text = message.text
    if text.startswith("Сегодня, "):
        text = text.removeprefix("Сегодня, ")
    value = ui.parse_km(text)
    if value is None:
        await message.answer("Напишите пробег числом, например 92000.")
        return
    data = await state.get_data()
    user_id = message.from_user.id
    car = db.get_car(user_id)
    db.add_log(user_id, data["item"], value)
    if value > car["mileage"]:
        db.update_mileage(user_id, value)
    await state.clear()
    items = {it.key: it for it in await maintenance.schedule_for(car)}
    it = items.get(data["item"])
    nxt = ""
    if it:
        bits = [f"на {ui.km(value + it.km)}" if it.km else "", f"через {it.months} мес." if it.months else ""]
        nxt = "\nСледующий раз: " + " или ".join(b for b in bits if b) + " — что наступит раньше. Я напомню."
    await message.answer(f"✅ Записал.{nxt}", reply_markup=ui.MAIN_MENU)


# --- mileage -----------------------------------------------------------

@router.callback_query(F.data == "km:update")
async def km_update(cb: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(MileageForm.mileage)
    await cb.message.answer("Какой сейчас пробег?", reply_markup=ui.REMOVE)
    await cb.answer()


@router.message(Command("km"))
async def km_command(message: Message, state: FSMContext) -> None:
    await state.set_state(MileageForm.mileage)
    await message.answer("Какой сейчас пробег?", reply_markup=ui.REMOVE)


YES_WORDS = ("да", "верно", "всё верно", "все верно", "исправ", "ок")


@router.message(MileageForm.mileage, F.text)
async def km_save(message: Message, state: FSMContext) -> None:
    car = db.get_car(message.from_user.id)
    if not car:
        return
    data = await state.get_data()
    pending = data.get("pending_km")
    if pending is not None and message.text.strip().lower().startswith(YES_WORDS):
        await apply_correction(message, state, pending)
        return
    value = ui.parse_km(message.text)
    if value is None:
        await message.answer("Напишите пробег числом, например 92000.")
        return
    if value < car["mileage"]:
        await state.update_data(pending_km=value)
        await message.answer(
            f"Это меньше, чем было записано ({ui.km(car['mileage'])}). Исправить пробег на {ui.km(value)}?",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
                InlineKeyboardButton(text=f"Да, исправить на {ui.km(value)}", callback_data="km:fix"),
                InlineKeyboardButton(text="Отмена", callback_data="km:cancel"),
            ]]),
        )
        return
    db.update_mileage(message.from_user.id, value)
    await state.clear()
    await message.answer(await status_text(message.from_user.id, db.get_car(message.from_user.id)),
                         reply_markup=ui.MAIN_MENU)


async def apply_correction(message: Message, state: FSMContext, value: int) -> None:
    user_id = message.chat.id
    db.correct_mileage(user_id, value)
    await state.clear()
    await message.answer(f"✅ Исправил пробег на {ui.km(value)}.\n\n" + await status_text(user_id, db.get_car(user_id)),
                         reply_markup=ui.MAIN_MENU)


@router.callback_query(F.data == "km:fix")
async def km_fix(cb: CallbackQuery, state: FSMContext) -> None:
    pending = (await state.get_data()).get("pending_km")
    if pending is None:
        await cb.answer("Отправьте пробег ещё раз: /km", show_alert=True)
        return
    await apply_correction(cb.message, state, pending)
    await cb.answer()


@router.callback_query(F.data == "km:cancel")
async def km_cancel(cb: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await cb.message.answer("Хорошо, пробег не меняю.", reply_markup=ui.MAIN_MENU)
    await cb.answer()


# --- car card ----------------------------------------------------------

@router.message(F.text == ui.BTN_CAR)
async def show_car(message: Message, state: FSMContext) -> None:
    await state.clear()
    car = await require_car(message)
    if not car:
        return
    names = {it.key: it.title for it in maintenance.BASE}
    history = db.recent_log(message.chat.id)
    log_lines = "\n".join(
        f"• {date.fromisoformat(r['date']).strftime('%d.%m.%Y')} — {escape(names.get(r['item_key'], r['item_key']))}"
        f"{', ' + ui.km(r['mileage']) if r['mileage'] is not None else ''}"
        for r in history
    ) or "пока пусто"
    city = escape(car["city"]) if car.get("city") else ("по геолокации" if car.get("lat") else "не указан")
    await message.answer(
        f"<b>{ui.car_title(car)}</b>\n"
        f"Топливо: {escape(car.get('fuel') or '—')} · КПП: {escape(car.get('gearbox') or '—')}\n"
        f"Пробег: {ui.km(car['mileage'])} (на {date.fromisoformat(car['mileage_date']).strftime('%d.%m.%Y')})\n"
        f"Город: {city}\n\n"
        f"<b>Журнал:</b>\n{log_lines}\n\n"
        "Поменять машину — /newcar · обновить пробег — /km",
    )
