"""/start and the car questionnaire."""
from datetime import date, timedelta
from html import escape

from aiogram import F, Router
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import Message

from .. import db, services, ui
from ..maintenance import FUELS, GEARBOXES, daily_km

router = Router()

POPULAR_BRANDS = ["Lada", "Kia", "Hyundai", "Toyota", "Renault", "Volkswagen", "Skoda", "Haval", "Chery", "Geely"]


class CarForm(StatesGroup):
    brand = State()
    model = State()
    year = State()
    fuel = State()
    gearbox = State()
    mileage = State()
    city = State()
    oil_last = State()


@router.message(CommandStart())
async def start(message: Message, state: FSMContext) -> None:
    db.ensure_user(message.from_user.id)
    await state.clear()
    car = db.get_car(message.from_user.id)
    if car:
        await message.answer(
            f"С возвращением! Ваша машина: <b>{ui.car_title(car)}</b>.\n"
            "Выберите, что сделать. Чтобы заменить машину, отправьте /newcar.",
            reply_markup=ui.MAIN_MENU,
        )
        return
    await message.answer(
        "Привет! Я «Свой механик» 🔧\n\n"
        "• скажу, что и когда менять в вашей машине — простыми словами;\n"
        "• напомню вовремя: масло, резина, аккумулятор;\n"
        "• объясню, что вам сказали в сервисе и срочно ли это;\n"
        "• подберу сервисы в вашем городе под вашу марку.\n\n"
        "Займёт минуту. Какая марка машины?",
        reply_markup=ui.choices(POPULAR_BRANDS, per_row=5),
    )
    await state.set_state(CarForm.brand)


@router.message(Command("newcar"))
async def new_car(message: Message, state: FSMContext) -> None:
    db.ensure_user(message.from_user.id)
    await state.clear()
    await message.answer("Какая марка машины?", reply_markup=ui.choices(POPULAR_BRANDS, per_row=5))
    await state.set_state(CarForm.brand)


@router.message(CarForm.brand, F.text)
async def got_brand(message: Message, state: FSMContext) -> None:
    brand = message.text.strip()[:40]
    await state.update_data(brand=brand)
    await message.answer(f"{escape(brand)} — отлично. Какая модель? Например: Rio, Solaris, Camry, Vesta.",
                         reply_markup=ui.REMOVE)
    await state.set_state(CarForm.model)


@router.message(CarForm.model, F.text)
async def got_model(message: Message, state: FSMContext) -> None:
    await state.update_data(model=message.text.strip()[:60])
    await message.answer("Год выпуска?")
    await state.set_state(CarForm.year)


@router.message(CarForm.year, F.text)
async def got_year(message: Message, state: FSMContext) -> None:
    text = message.text.strip()
    if not (text.isdigit() and 1960 <= int(text) <= date.today().year + 1):
        await message.answer("Напишите год цифрами, например 2016.")
        return
    await state.update_data(year=int(text))
    await message.answer("Какое топливо?", reply_markup=ui.choices(FUELS, per_row=3))
    await state.set_state(CarForm.fuel)


@router.message(CarForm.fuel, F.text.in_(FUELS))
async def got_fuel(message: Message, state: FSMContext) -> None:
    await state.update_data(fuel=message.text)
    await message.answer("Какая коробка передач?", reply_markup=ui.choices(GEARBOXES, per_row=2))
    await state.set_state(CarForm.gearbox)


@router.message(CarForm.fuel)
async def bad_fuel(message: Message) -> None:
    await message.answer("Выберите вариант кнопкой ниже.", reply_markup=ui.choices(FUELS, per_row=3))


@router.message(CarForm.gearbox, F.text.in_(GEARBOXES))
async def got_gearbox(message: Message, state: FSMContext) -> None:
    await state.update_data(gearbox=message.text)
    await message.answer("Какой сейчас пробег? Можно так: 85000 или 85к.", reply_markup=ui.REMOVE)
    await state.set_state(CarForm.mileage)


@router.message(CarForm.gearbox)
async def bad_gearbox(message: Message) -> None:
    await message.answer("Выберите вариант кнопкой ниже. Не знаете — выберите «Механика», если есть педаль сцепления, иначе «Автомат».",
                         reply_markup=ui.choices(GEARBOXES, per_row=2))


@router.message(CarForm.mileage, F.text)
async def got_mileage(message: Message, state: FSMContext) -> None:
    value = ui.parse_km(message.text)
    if value is None:
        await message.answer("Не понял пробег. Напишите числом, например 85000.")
        return
    await state.update_data(mileage=value)
    await message.answer(
        "В каком городе обслуживаете машину? Напишите название или отправьте геолокацию — "
        "по ней буду искать сервисы рядом.",
        reply_markup=ui.city_keyboard(),
    )
    await state.set_state(CarForm.city)


@router.message(CarForm.city, F.location)
async def got_location(message: Message, state: FSMContext) -> None:
    await state.update_data(city=None, lat=message.location.latitude, lon=message.location.longitude)
    await ask_oil(message, state)


@router.message(CarForm.city, F.text)
async def got_city(message: Message, state: FSMContext) -> None:
    found = await services.geocode(message.text.strip())
    if not found:
        await message.answer("Не нашёл такой город. Проверьте написание или отправьте геолокацию.",
                             reply_markup=ui.city_keyboard())
        return
    lat, lon, name = found
    await state.update_data(city=name, lat=lat, lon=lon)
    await ask_oil(message, state)


async def ask_oil(message: Message, state: FSMContext) -> None:
    await message.answer(
        "Последний вопрос: на каком пробеге последний раз меняли масло? "
        "Если не знаете — напишите «не знаю», я подскажу, с чего начать.",
        reply_markup=ui.choices(["Не знаю"], per_row=1),
    )
    await state.set_state(CarForm.oil_last)


@router.message(CarForm.oil_last, F.text)
async def got_oil(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    oil_km = None
    if "не знаю" not in message.text.lower():
        oil_km = ui.parse_km(message.text)
        if oil_km is None or oil_km > data["mileage"]:
            await message.answer("Напишите пробег числом (не больше текущего) или «не знаю».")
            return

    user_id = message.from_user.id
    car = {k: data.get(k) for k in ("brand", "model", "year", "fuel", "gearbox", "mileage", "city")}
    db.save_car(user_id, car)
    if data.get("lat") is not None:
        db.set_location(user_id, data["lat"], data["lon"])
        services.prewarm(car["brand"], data["lat"], data["lon"])
    if oil_km is not None:
        # The date is unknown; estimate it from typical daily mileage.
        days_ago = int((data["mileage"] - oil_km) / daily_km([]))
        db.add_log(user_id, "oil", oil_km, on=(date.today() - timedelta(days=days_ago)).isoformat())
    await state.clear()

    hint = "" if oil_km is not None else (
        "\n\nРаз неизвестно, когда меняли масло, лучше заменить его в ближайшее время вместе с фильтрами — "
        "так вы начнёте журнал с чистого листа."
    )
    await message.answer(
        f"Готово! Записал: <b>{ui.car_title(db.get_car(user_id))}</b>, {ui.km(data['mileage'])}.{hint}\n\n"
        f"Нажмите «{ui.BTN_STATUS}», чтобы увидеть план обслуживания.",
        reply_markup=ui.MAIN_MENU,
    )
