"""Finding a service for the user's car in their city."""
import asyncio
from html import escape

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, Message

from .. import db, premium, services, ui

router = Router()

FREE_RESULTS = 3
PREMIUM_RESULTS = 10


class NearMe(StatesGroup):
    location = State()


@router.message(F.text == ui.BTN_SERVICES)
async def services_menu(message: Message, state: FSMContext) -> None:
    await state.clear()
    car = db.get_car(message.chat.id)
    if not car:
        await message.answer("Сначала расскажите о машине — отправьте /start.")
        return
    where = escape(car["city"]) if car.get("city") else "рядом с вашей геолокацией"
    await message.answer(f"Что ищем для <b>{ui.car_title(car)}</b> ({where})?",
                         reply_markup=ui.categories_keyboard())


@router.callback_query(F.data.startswith("svc:"))
async def services_category(cb: CallbackQuery) -> None:
    category = cb.data.split(":", 1)[1]
    if category not in services.CATEGORIES:
        await cb.answer()
        return
    car = db.get_car(cb.from_user.id)
    if not car:
        await cb.answer("Сначала /start", show_alert=True)
        return
    await cb.answer("Ищу…")
    if car.get("lat") is None:
        found = await services.geocode(car.get("city") or "")
        if not found:
            await cb.message.answer("Не получилось определить город. Отправьте /newcar и укажите город заново.")
            return
        db.set_location(cb.from_user.id, found[0], found[1])
        car = db.get_car(cb.from_user.id)
    await send_results(cb.message, cb.from_user.id, car, category)


WAIT_SECONDS = 30


async def send_results(message: Message, user_id: int, car: dict, category: str) -> None:
    is_pro = await premium.is_active(message.bot, user_id)
    brand = car["brand"]
    links = services.map_links(category, brand, car.get("city") or "", car["lat"], car["lon"])
    extra = [[InlineKeyboardButton(text="📍 Искать рядом со мной", callback_data="near:ask")]] if is_pro else []
    title = services.CATEGORIES[category]

    progress = await message.answer(
        f"🔎 <b>{title}</b>: ищу точки рядом, это до 30 секунд.\n"
        "Пока можно сразу открыть отзывы и рейтинги по кнопкам ниже.",
        reply_markup=ui.links_keyboard(links),
    )
    task = services.find_in_background(category, brand, car["lat"], car["lon"])
    try:
        places = await asyncio.wait_for(asyncio.shield(task), WAIT_SECONDS)
    except asyncio.TimeoutError:
        await progress.edit_text(
            f"<b>{title}</b>: открытая карта сейчас отвечает медленно. Я продолжаю поиск — "
            "нажмите эту категорию ещё раз через минуту, результат будет готов.\n\n"
            "А пока посмотрите сервисы с отзывами по кнопкам ниже.",
            reply_markup=ui.links_keyboard(links, extra),
        )
        return
    await progress.delete()

    if places is None:
        await message.answer(
            f"<b>{title}</b>: карта сейчас не отвечает. Попробуйте через пару минут "
            "или посмотрите отзывы по кнопкам ниже.",
            reply_markup=ui.links_keyboard(links, extra),
        )
        return
    if not places:
        hint = f"с маркой {escape(brand)} в названии " if category == "dealer" else ""
        await message.answer(
            f"<b>{title}</b>: в открытых данных не нашёл точек {hint}поблизости. "
            "Посмотрите по кнопкам ниже — там полный список с отзывами.",
            reply_markup=ui.links_keyboard(links, extra),
        )
        return

    limit = PREMIUM_RESULTS if is_pro else FREE_RESULTS
    brand_count = sum(p.brand_match for p in places)
    intro = [f"<b>{title}</b> для {ui.car_title(car)}"]
    if category != "dealer":
        intro.append(f"Нашёл {len(places)} точек, из них с {escape(brand)} в названии — {brand_count}. "
                     "Такие показываю первыми.")
    body = "\n\n".join(ui.place_text(i + 1, p, brand) for i, p in enumerate(places[:limit]))
    tail = ["Перед визитом почитайте отзывы — кнопки ниже. Спросите, работают ли с вашей маркой "
            "и можно ли прийти со своими запчастями."]
    if not is_pro and len(places) > limit:
        tail.append(f"⭐ В подписке — все {min(len(places), PREMIUM_RESULTS)} вариантов и поиск рядом с вами.")
    tail.append("<i>Данные: © участники OpenStreetMap</i>")
    await message.answer("\n\n".join(["\n".join(intro), body, "\n".join(tail)]),
                         reply_markup=ui.links_keyboard(links, extra),
                         disable_web_page_preview=True)


@router.callback_query(F.data == "near:ask")
async def near_ask(cb: CallbackQuery, state: FSMContext) -> None:
    if not await premium.is_active(cb.bot, cb.from_user.id):
        await cb.answer("Доступно в подписке", show_alert=True)
        return
    await state.set_state(NearMe.location)
    await cb.message.answer("Отправьте геолокацию — найду ТО и ремонт ближе всего к вам.",
                            reply_markup=ui.city_keyboard())
    await cb.answer()


@router.message(NearMe.location, F.location)
async def near_location(message: Message, state: FSMContext) -> None:
    await state.clear()
    car = db.get_car(message.from_user.id)
    if not car:
        return
    car = {**car, "lat": message.location.latitude, "lon": message.location.longitude}
    await message.answer("Ищу рядом…", reply_markup=ui.MAIN_MENU)
    await send_results(message, message.from_user.id, car, "repair")
