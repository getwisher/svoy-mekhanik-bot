"""Maintenance schedule and "what is due" logic.

The base schedule is a conservative average for Russian driving conditions
(city traffic, cold winters). The LLM may adjust intervals for a specific
model; adjustments are clamped to sane bounds so a bad answer cannot produce
nonsense like "change oil every 100 000 km".
"""
import json
import re
from dataclasses import dataclass, replace
from datetime import date

from . import db, llm

FUELS = ["Бензин", "Дизель", "Гибрид", "Электро", "Газ/бензин"]
GEARBOXES = ["Механика", "Автомат", "Вариатор", "Робот"]


@dataclass(frozen=True)
class Item:
    key: str
    title: str
    km: int | None          # interval in km, None if only time-based
    months: int | None      # interval in months, None if only mileage-based
    why: str                # plain-language explanation for non-experts
    note: str = ""          # model-specific note from the LLM


BASE: list[Item] = [
    Item("oil", "Масло и масляный фильтр", 10_000, 12,
         "Главная процедура. Старое масло хуже защищает мотор — это самый дорогой ремонт."),
    Item("air_filter", "Воздушный фильтр", 20_000, 24,
         "Грязный фильтр — мотор «задыхается», растёт расход."),
    Item("cabin_filter", "Салонный фильтр", 15_000, 12,
         "Чистый воздух в салоне и не потеют стёкла."),
    Item("spark_plugs", "Свечи зажигания", 30_000, 36,
         "Изношенные свечи — плохой запуск зимой и рывки."),
    Item("fuel_filter", "Топливный фильтр", 40_000, 48,
         "Защищает форсунки от грязи из топлива."),
    Item("brake_fluid", "Тормозная жидкость", None, 24,
         "Со временем набирает воду и хуже тормозит при нагреве."),
    Item("brake_check", "Проверка тормозных колодок и дисков", 15_000, 12,
         "Колодки стираются незаметно. Скрип или вибрация при торможении — сразу в сервис."),
    Item("coolant", "Антифриз", 60_000, 48,
         "Старый антифриз хуже охлаждает и разъедает систему."),
    Item("timing", "Ремень/цепь ГРМ (проверка или замена)", 60_000, 60,
         "Если ремень порвётся, на многих моторах гнутся клапаны — очень дорогой ремонт."),
    Item("gearbox_oil", "Масло в коробке передач", 60_000, 60,
         "Особенно важно для автомата и вариатора — их ремонт стоит как полмашины."),
    Item("suspension", "Диагностика подвески", 15_000, 12,
         "Стуки и уводы руля — признаки износа. Дешевле поменять деталь вовремя."),
    Item("battery", "Проверка аккумулятора", None, 12,
         "Лучше проверить осенью: зимой слабый аккумулятор не заведёт машину."),
]

# Clamp ranges for LLM overrides.
KM_BOUNDS = {"oil": (5_000, 15_000), "default": (5_000, 150_000)}
MONTH_BOUNDS = (6, 120)


def applies(item: Item, car: dict) -> bool:
    fuel = car.get("fuel") or ""
    gearbox = car.get("gearbox") or ""
    if fuel == "Электро":
        return item.key in {"cabin_filter", "brake_fluid", "brake_check", "coolant", "suspension", "battery"}
    if item.key == "spark_plugs" and fuel == "Дизель":
        return False
    if item.key == "gearbox_oil" and gearbox == "Механика":
        return True  # still applies, interval is longer (see base_for)
    return True


def base_for(car: dict) -> list[Item]:
    items = []
    for it in BASE:
        if not applies(it, car):
            continue
        if it.key == "gearbox_oil" and car.get("gearbox") == "Механика":
            it = replace(it, km=90_000, months=None)
        if it.key == "fuel_filter" and car.get("fuel") == "Дизель":
            it = replace(it, km=20_000, months=24)
        items.append(it)
    return items


def _clamp(value, lo, hi):
    return max(lo, min(hi, int(value)))


def apply_overrides(items: list[Item], overrides: dict) -> list[Item]:
    out = []
    for it in items:
        o = overrides.get(it.key) or {}
        km, months, note = it.km, it.months, it.note
        try:
            if o.get("km") and it.km:
                lo, hi = KM_BOUNDS.get(it.key, KM_BOUNDS["default"])
                km = _clamp(o["km"], lo, hi)
            if o.get("months") and it.months:
                months = _clamp(o["months"], *MONTH_BOUNDS)
        except (TypeError, ValueError):
            pass
        if isinstance(o.get("note"), str):
            note = o["note"].strip()[:200]
        out.append(replace(it, km=km, months=months, note=note))
    return out


def _car_key(car: dict) -> str:
    parts = [car.get("brand"), car.get("model"), car.get("year"), car.get("fuel"), car.get("gearbox")]
    return "schedule:" + "|".join(str(p or "").lower().strip() for p in parts)


SCHEDULE_PROMPT = """Ты опытный автомеханик в России. Для автомобиля {brand} {model} {year} г., топливо: {fuel}, КПП: {gearbox}
уточни интервалы обслуживания для эксплуатации в российском городе (пробки, холодная зима).
Базовые пункты (ключ: название, км, месяцы):
{items}
Верни ТОЛЬКО JSON-объект вида {{"<ключ>": {{"km": число или null, "months": число или null, "note": "короткая подсказка именно для этой модели или пустая строка"}}}}.
Указывай только пункты, где для этой модели есть отличие от базы или важная особенность (например, цепь вместо ремня ГРМ, известные слабые места).
Не выдумывай. Если не уверен — не включай пункт."""


async def schedule_for(car: dict) -> list[Item]:
    items = base_for(car)
    key = _car_key(car)
    overrides = db.cache_get(key)
    if overrides is None:
        overrides = {}
        listing = "\n".join(f"{i.key}: {i.title}, {i.km or '-'} км, {i.months or '-'} мес" for i in items)
        answer = await llm.ask(
            "Ты отвечаешь только валидным JSON.",
            SCHEDULE_PROMPT.format(items=listing, **{k: car.get(k) or "не указано" for k in
                                                   ("brand", "model", "year", "fuel", "gearbox")}),
        )
        parsed = parse_json_object(answer) if answer else None
        if parsed is not None:
            overrides = parsed
            db.cache_set(key, overrides, ttl_days=180)
    return apply_overrides(items, overrides)


def parse_json_object(text: str) -> dict | None:
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        return None
    try:
        data = json.loads(m.group(0))
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


# --- status --------------------------------------------------------------

@dataclass(frozen=True)
class Status:
    item: Item
    state: str               # "overdue" | "soon" | "ok" | "unknown"
    km_left: int | None
    days_left: int | None


SOON_KM = 1_500
SOON_DAYS = 30


def daily_km(history: list[tuple[str, int]]) -> float:
    """Average km per day from mileage history; 40 km/day if not enough data."""
    if len(history) >= 2:
        (d0, m0), (d1, m1) = history[0], history[-1]
        days = (date.fromisoformat(d1) - date.fromisoformat(d0)).days
        if days >= 7 and m1 > m0:
            return (m1 - m0) / days
    return 40.0


def estimated_mileage(car: dict, per_day: float, on: date | None = None) -> int:
    on = on or date.today()
    days = (on - date.fromisoformat(car["mileage_date"])).days
    return car["mileage"] + int(max(days, 0) * per_day)


def add_months(d: date, months: int) -> date:
    y, m = divmod(d.month - 1 + months, 12)
    return date(d.year + y, m + 1, min(d.day, 28))


def item_status(item: Item, last: dict | None, current_km: int, today: date) -> Status:
    if not last:
        return Status(item, "unknown", None, None)
    km_left = days_left = None
    if item.km and last.get("mileage") is not None:
        km_left = last["mileage"] + item.km - current_km
    if item.months and last.get("date"):
        days_left = (add_months(date.fromisoformat(last["date"]), item.months) - today).days
    checks = [x for x in (km_left, days_left) if x is not None]
    if not checks:
        return Status(item, "unknown", None, None)
    if (km_left is not None and km_left <= 0) or (days_left is not None and days_left <= 0):
        state = "overdue"
    elif (km_left is not None and km_left <= SOON_KM) or (days_left is not None and days_left <= SOON_DAYS):
        state = "soon"
    else:
        state = "ok"
    return Status(item, state, km_left, days_left)


ORDER = {"overdue": 0, "soon": 1, "unknown": 2, "ok": 3}


def statuses(items: list[Item], log: dict[str, dict], current_km: int, today: date | None = None) -> list[Status]:
    today = today or date.today()
    result = [item_status(it, log.get(it.key), current_km, today) for it in items]
    return sorted(result, key=lambda s: (ORDER[s.state], s.km_left if s.km_left is not None else 10**9))


def seasonal_tips(today: date | None = None) -> list[tuple[str, str]]:
    """(reminder key, text) for the current season. Keys include the year so they fire once a season."""
    today = today or date.today()
    tips = []
    if today.month == 10 or (today.month == 11 and today.day <= 15):
        tips += [
            (f"winter_tyres:{today.year}", "❄️ Пора на зимнюю резину: менять, когда днём стабильно ниже +5°C."),
            (f"washer:{today.year}", "🧴 Залейте незамерзающую омывайку (до −30°C)."),
            (f"battery_autumn:{today.year}", "🔋 Проверьте аккумулятор до морозов — в любом сервисе это 5 минут."),
        ]
    if today.month == 4 or (today.month == 5 and today.day <= 10):
        tips.append((f"summer_tyres:{today.year}", "☀️ Пора на летнюю резину: когда днём стабильно выше +7°C."))
    return tips
