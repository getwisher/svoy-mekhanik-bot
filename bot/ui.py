"""Keyboards, formatting and small parsers shared by handlers."""
import re
from html import escape

from aiogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
    ReplyKeyboardRemove,
)

from .maintenance import Item, Status
from .services import CATEGORIES, Place

BTN_STATUS = "🔧 Что пора сделать"
BTN_LOG = "📝 Отметить замену"
BTN_SERVICES = "🔍 Найти сервис"
BTN_ASK = "💬 Спросить механика"
BTN_CAR = "🚗 Моя машина"
BTN_PREMIUM = "⭐ Подписка"

MAIN_MENU = ReplyKeyboardMarkup(
    keyboard=[
        [KeyboardButton(text=BTN_STATUS), KeyboardButton(text=BTN_LOG)],
        [KeyboardButton(text=BTN_SERVICES), KeyboardButton(text=BTN_ASK)],
        [KeyboardButton(text=BTN_CAR), KeyboardButton(text=BTN_PREMIUM)],
    ],
    resize_keyboard=True,
)

REMOVE = ReplyKeyboardRemove()


def choices(options: list[str], per_row: int = 2) -> ReplyKeyboardMarkup:
    rows = [[KeyboardButton(text=o) for o in options[i:i + per_row]] for i in range(0, len(options), per_row)]
    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True, one_time_keyboard=True)


def city_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="📍 Отправить геолокацию", request_location=True)]],
        resize_keyboard=True,
        one_time_keyboard=True,
    )


def parse_km(text: str) -> int | None:
    """'85 000', '85000 км', '85к', '85 тыс' → 85000."""
    t = text.lower().replace(" ", " ").strip()
    m = re.fullmatch(r"(\d[\d\s]*)(?:[.,](\d+))?\s*(к|k|тыс\.?|тысяч[аи]?)?\s*(км)?", t)
    if not m:
        return None
    whole = int(m.group(1).replace(" ", ""))
    if m.group(3):
        frac = float("0." + m.group(2)) if m.group(2) else 0.0
        value = int((whole + frac) * 1000)
    else:
        value = whole
    return value if 0 <= value <= 2_000_000 else None


def km(value: int | None) -> str:
    return "—" if value is None else f"{value:,}".replace(",", " ") + " км"


def car_title(car: dict) -> str:
    year = f" {car['year']}" if car.get("year") else ""
    return escape(f"{car['brand']} {car['model']}{year}")


ICONS = {"overdue": "🔴", "soon": "🟡", "unknown": "⚪", "ok": "🟢"}


def status_line(s: Status) -> str:
    title = escape(s.item.title)
    if s.state == "unknown":
        return f"{ICONS['unknown']} <b>{title}</b> — не отмечено, когда делали"
    parts = []
    if s.km_left is not None:
        parts.append(f"просрочено на {km(-s.km_left)}" if s.km_left <= 0 else f"через {km(s.km_left)}")
    if s.days_left is not None:
        if s.days_left <= 0:
            parts.append(f"срок вышел {-s.days_left} дн. назад")
        elif s.km_left is None or s.days_left <= 60:
            parts.append(f"через {s.days_left} дн.")
    return f"{ICONS[s.state]} <b>{title}</b> — " + ", ".join(parts)


def items_keyboard(items: list[Item], prefix: str) -> InlineKeyboardMarkup:
    rows = [[InlineKeyboardButton(text=it.title[:40], callback_data=f"{prefix}:{it.key}")] for it in items]
    return InlineKeyboardMarkup(inline_keyboard=rows)


def categories_keyboard() -> InlineKeyboardMarkup:
    rows = [[InlineKeyboardButton(text=title, callback_data=f"svc:{key}")] for key, title in CATEGORIES.items()]
    return InlineKeyboardMarkup(inline_keyboard=rows)


def place_text(i: int, p: Place, brand: str) -> str:
    lines = [f"<b>{i}. {escape(p.name)}</b> · {p.distance_km} км"]
    if p.brand_match:
        lines.append(f"✔ {escape(brand)} в названии или описании")
    if p.address:
        lines.append(f"📍 {escape(p.address)}")
    if p.phone:
        lines.append(f"📞 {escape(p.phone)}")
    if p.hours:
        lines.append(f"🕘 {escape(p.hours)}")
    if p.website:
        lines.append(f"🌐 {escape(p.website)}")
    lines.append(f'<a href="{p.osm_url}">на карте</a>')
    return "\n".join(lines)


def links_keyboard(links: dict[str, str], extra: list[list[InlineKeyboardButton]] | None = None) -> InlineKeyboardMarkup:
    rows = [[InlineKeyboardButton(text=f"Отзывы и рейтинг: {name}", url=url)] for name, url in links.items()]
    return InlineKeyboardMarkup(inline_keyboard=rows + (extra or []))
