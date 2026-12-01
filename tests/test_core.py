import asyncio
from datetime import date

import pytest

from bot import db, maintenance, reminders, services, ui
from bot.maintenance import Item


@pytest.fixture(autouse=True)
def fresh_db(tmp_path, monkeypatch):
    db.connect(tmp_path / "test.sqlite3")
    # Never call the paid LLM from tests, even if .env has a key.
    monkeypatch.setattr("bot.llm.enabled", lambda: False)
    yield


CAR = {"brand": "Kia", "model": "Rio", "year": 2016, "fuel": "Бензин", "gearbox": "Автомат",
       "mileage": 100_000, "city": "Казань"}


@pytest.mark.parametrize("text,expected", [
    ("85000", 85_000), ("85 000", 85_000), ("85к", 85_000), ("85 тыс", 85_000),
    ("120000 км", 120_000), ("85,5к", 85_500), ("abc", None), ("-5", None),
])
def test_parse_km(text, expected):
    assert ui.parse_km(text) == expected


def test_item_status_states():
    oil = Item("oil", "Масло", 10_000, 12, "")
    today = date(2026, 10, 27)
    assert maintenance.item_status(oil, None, 100_000, today).state == "unknown"
    assert maintenance.item_status(oil, {"mileage": 89_000, "date": "2026-06-01"}, 100_000, today).state == "overdue"
    assert maintenance.item_status(oil, {"mileage": 91_000, "date": "2026-06-01"}, 100_000, today).state == "soon"
    assert maintenance.item_status(oil, {"mileage": 95_000, "date": "2026-06-01"}, 100_000, today).state == "ok"
    # time-based overdue even with low mileage
    assert maintenance.item_status(oil, {"mileage": 99_000, "date": "2025-01-01"}, 100_000, today).state == "overdue"


def test_statuses_sorted_overdue_first():
    items = maintenance.base_for(CAR)
    log = {"oil": {"mileage": 85_000, "date": "2026-01-01"}, "cabin_filter": {"mileage": 99_000, "date": "2026-10-01"}}
    sts = maintenance.statuses(items, log, 100_000, date(2026, 10, 27))
    assert sts[0].item.key == "oil" and sts[0].state == "overdue"
    assert sts[-1].state == "ok"


def test_base_for_diesel_and_electric():
    diesel = maintenance.base_for({**CAR, "fuel": "Дизель", "gearbox": "Механика"})
    keys = {i.key: i for i in diesel}
    assert "spark_plugs" not in keys
    assert keys["fuel_filter"].km == 20_000
    assert keys["gearbox_oil"].km == 90_000
    electric = {i.key for i in maintenance.base_for({**CAR, "fuel": "Электро"})}
    assert "oil" not in electric and "brake_fluid" in electric


def test_overrides_are_clamped():
    items = maintenance.base_for(CAR)
    out = {i.key: i for i in maintenance.apply_overrides(items, {
        "oil": {"km": 100_000, "months": 1, "note": "x" * 500},
        "timing": {"km": "bad"},
    })}
    assert out["oil"].km == 15_000
    assert out["oil"].months == 6
    assert len(out["oil"].note) == 200
    assert out["timing"].km == 60_000


def test_parse_json_object():
    assert maintenance.parse_json_object('Вот ответ: {"oil": {"km": 8000}} спасибо') == {"oil": {"km": 8000}}
    assert maintenance.parse_json_object("нет json") is None


def test_schedule_without_llm_is_base():
    items = asyncio.run(maintenance.schedule_for(CAR))
    assert [i.key for i in items] == [i.key for i in maintenance.base_for(CAR)]


def test_daily_km_and_estimate():
    assert maintenance.daily_km([]) == 40.0
    assert maintenance.daily_km([("2026-01-01", 10_000), ("2026-01-31", 11_500)]) == 50.0
    car = {"mileage": 10_000, "mileage_date": "2026-10-01"}
    assert maintenance.estimated_mileage(car, 50, date(2026, 10, 11)) == 10_500


def test_seasonal_tips():
    assert len(maintenance.seasonal_tips(date(2026, 10, 27))) == 3
    assert maintenance.seasonal_tips(date(2026, 7, 1)) == []
    assert maintenance.seasonal_tips(date(2026, 4, 10))[0][0] == "summer_tyres:2026"


def test_brand_matching():
    assert services.matches_brand({"name": "KIA Сервис"}, "Kia")
    assert services.matches_brand({"name": "Автоцентр Киа"}, "KIA")
    assert services.matches_brand({"name": "ТехЦентр", "brand": "Hyundai"}, "Хендай")
    assert not services.matches_brand({"name": "Skiatech"}, "Kia")
    assert not services.matches_brand({"name": "Шиномонтаж R16"}, "Kia")


def test_to_place_and_rank():
    els = [
        {"type": "node", "id": 1, "lat": 55.80, "lon": 49.11, "tags": {"name": "Гараж"}},
        {"type": "node", "id": 2, "lat": 55.85, "lon": 49.20, "tags": {"name": "KIA сервис", "phone": "+7"}},
        {"type": "way", "id": 3, "center": {"lat": 55.79, "lon": 49.11}, "tags": {"name": "Мотор", "phone": "+7",
                                                                                  "opening_hours": "Mo-Fr"}},
        {"type": "node", "id": 4, "lat": 55.79, "lon": 49.11, "tags": {}},
    ]
    places = [p for e in els if (p := services.to_place(e, "Kia", 55.79, 49.11))]
    assert len(places) == 3
    ranked = services.rank(places)
    assert ranked[0].name == "KIA сервис"
    assert ranked[1].name == "Мотор"


def test_rank_drops_trucks_and_prefers_close_complete():
    P = services.Place
    places = [
        P("Грузовик 21", 0, 0, "ул 1", "+7", "24/7", "x", False, 1.0, ""),
        P("Далёкий", 0, 0, "ул 2", "+7", "Mo-Fr", "x", False, 12.0, ""),
        P("Близкий", 0, 0, "ул 3", "", "", "", False, 2.0, ""),
    ]
    assert [p.name for p in services.rank(places)] == ["Близкий", "Далёкий"]


def test_map_links():
    links = services.map_links("repair", "Kia", "Казань", 55.79, 49.11)
    assert "yandex.ru/maps" in links["Яндекс Карты"] and "%D0%9A%D0%B0%D0%B7%D0%B0%D0%BD%D1%8C" in links["Яндекс Карты"]
    assert links["2ГИС"].startswith("https://2gis.ru/search/")


def test_quota_and_premium():
    db.ensure_user(1)
    assert db.ai_quota_use(1, 2) == 1
    assert db.ai_quota_use(1, 2) == 0
    assert db.ai_quota_use(1, 2) is None
    db.ai_quota_refund(1)
    assert db.ai_quota_use(1, 2) == 0
    assert not db.is_premium(1)
    db.extend_premium(1, 30)
    assert db.is_premium(1)


def test_reminder_message_once():
    db.ensure_user(7)
    db.save_car(7, CAR)
    db.add_log(7, "oil", 85_000, on="2026-01-01")
    today = date(2026, 10, 27)
    car = db.get_car(7)
    first = asyncio.run(reminders.build_message(7, car, today))
    assert "Масло" in first and "зимнюю резину" in first
    second = asyncio.run(reminders.build_message(7, car, today))
    assert second is None


class FakeBot:
    def __init__(self, statuses):
        self.statuses = statuses
        self.calls = 0

    async def get_chat_member(self, chat_id, user_id):
        self.calls += 1
        status = self.statuses[user_id]
        if isinstance(status, Exception):
            raise status
        return type("M", (), {"status": status, "is_member": status == "restricted"})()


def test_premium_by_tribute_channel(monkeypatch):
    import dataclasses
    from bot import premium
    monkeypatch.setattr(premium, "cfg", dataclasses.replace(premium.cfg, tribute_url="https://t.me/tribute/app?startapp=x",
                                                            pro_channel_id=-100123))
    premium._cache.clear()
    for uid in (1, 2, 3, 4):
        db.ensure_user(uid)
    bot = FakeBot({1: "member", 2: "left", 3: RuntimeError("bot is not admin"), 4: "kicked"})
    assert asyncio.run(premium.is_active(bot, 1))
    assert not asyncio.run(premium.is_active(bot, 2))
    assert not asyncio.run(premium.is_active(bot, 3))
    assert not asyncio.run(premium.is_active(bot, 4))
    calls = bot.calls
    asyncio.run(premium.is_active(bot, 1))  # cached
    assert bot.calls == calls
    premium.forget(1)
    asyncio.run(premium.is_active(bot, 1))
    assert bot.calls == calls + 1
    # Stars purchase works even without channel membership
    db.extend_premium(2, 30)
    assert asyncio.run(premium.is_active(bot, 2))


def test_premium_without_tribute_config(monkeypatch):
    import dataclasses
    from bot import premium
    monkeypatch.setattr(premium, "cfg", dataclasses.replace(premium.cfg, tribute_url="", pro_channel_id=None))
    db.ensure_user(9)
    bot = FakeBot({})
    assert not asyncio.run(premium.is_active(bot, 9))
    assert bot.calls == 0


def test_correct_mileage_down():
    db.ensure_user(11)
    db.save_car(11, {**CAR, "mileage": 204_000})
    db.correct_mileage(11, 202_000)
    assert db.get_car(11)["mileage"] == 202_000
    assert all(m <= 202_000 for _, m in db.mileage_history(11))


class FakeLLM:
    """Stands in for AsyncOpenAI: returns a fixed answer with fixed usage."""
    def __init__(self, answer="Срочность: 🟢", tokens=(1000, 1000)):
        self.answer, self.tokens, self.calls = answer, tokens, 0
        self.chat = type("C", (), {})()
        self.chat.completions = type("CC", (), {"create": self.create})()

    async def create(self, **kw):
        self.calls += 1
        usage = type("U", (), {"prompt_tokens": self.tokens[0], "completion_tokens": self.tokens[1]})()
        msg = type("M", (), {"content": self.answer})()
        return type("R", (), {"choices": [type("Ch", (), {"message": msg})()], "usage": usage})()


def _llm_on(monkeypatch, fake, budget=1000.0):
    import dataclasses
    from bot import llm
    monkeypatch.setattr("bot.llm.enabled", lambda: True)
    monkeypatch.setattr(llm, "cfg", dataclasses.replace(llm.cfg, llm_model="m", llm_price_in=30, llm_price_out=150,
                                                        ai_monthly_budget_rub=budget))
    monkeypatch.setattr(llm, "_get", lambda: fake)
    return llm


def test_llm_logs_usage_and_cost(monkeypatch):
    llm = _llm_on(monkeypatch, FakeLLM())
    assert asyncio.run(llm.chat([{"role": "user", "content": "x"}], user_id=5, kind="question")) == "Срочность: 🟢"
    assert db.ai_questions_today(5) == 1
    assert abs(db.ai_month_cost() - 0.18) < 1e-9  # 1000*30/1e6 + 1000*150/1e6


def test_llm_stops_at_budget(monkeypatch):
    fake = FakeLLM(tokens=(1_000_000, 0))  # 30 ₽ per call
    llm = _llm_on(monkeypatch, fake, budget=50)
    assert asyncio.run(llm.chat([], user_id=1)) is not None
    assert asyncio.run(llm.chat([], user_id=1)) is not None  # 60 ₽ spent now
    assert asyncio.run(llm.chat([], user_id=1)) is None
    assert fake.calls == 2


def test_offtopic_relabel_not_counted_today():
    db.log_ai_usage(3, "question", 10, 10, 0.01)
    db.log_ai_usage(3, "question", 10, 10, 0.01)
    db.relabel_last_usage(3, "offtopic")
    assert db.ai_questions_today(3) == 1
    assert db.ai_top_users()[0]["calls"] == 2
