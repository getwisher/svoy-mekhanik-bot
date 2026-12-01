import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")


@dataclass(frozen=True)
class Config:
    bot_token: str
    db_path: Path
    # Any OpenAI-compatible endpoint: OpenRouter, DeepSeek, VseGPT, ProxyAPI, GigaChat proxy, etc.
    llm_base_url: str
    llm_api_key: str
    llm_model: str
    premium_stars: int
    premium_days: int
    # Tribute: paid subscription to a private channel; channel membership = premium.
    tribute_url: str
    pro_channel_id: int | None
    tribute_price_text: str
    free_ai_per_month: int
    premium_ai_per_month: int
    free_ai_per_day: int
    premium_ai_per_day: int
    ai_cooldown_sec: int
    ai_followups: int
    # Spend control: model price (₽ per 1M tokens) and a hard monthly cap for all AI calls.
    llm_price_in: float
    llm_price_out: float
    ai_monthly_budget_rub: float
    admin_id: int | None
    contact_email: str
    reminder_hour_msk: int


def load() -> Config:
    return Config(
        bot_token=os.getenv("BOT_TOKEN", ""),
        db_path=Path(os.getenv("DB_PATH", ROOT / "data" / "bot.sqlite3")),
        llm_base_url=os.getenv("LLM_BASE_URL", ""),
        llm_api_key=os.getenv("LLM_API_KEY", ""),
        llm_model=os.getenv("LLM_MODEL", ""),
        premium_stars=int(os.getenv("PREMIUM_STARS", "150")),
        premium_days=int(os.getenv("PREMIUM_DAYS", "30")),
        tribute_url=os.getenv("TRIBUTE_URL", ""),
        pro_channel_id=int(os.getenv("PRO_CHANNEL_ID")) if os.getenv("PRO_CHANNEL_ID") else None,
        tribute_price_text=os.getenv("TRIBUTE_PRICE_TEXT", "199 ₽ в месяц"),
        free_ai_per_month=int(os.getenv("FREE_AI_PER_MONTH", "3")),
        premium_ai_per_month=int(os.getenv("PREMIUM_AI_PER_MONTH", "100")),
        free_ai_per_day=int(os.getenv("FREE_AI_PER_DAY", "3")),
        premium_ai_per_day=int(os.getenv("PREMIUM_AI_PER_DAY", "15")),
        ai_cooldown_sec=int(os.getenv("AI_COOLDOWN_SEC", "15")),
        ai_followups=int(os.getenv("AI_FOLLOWUPS", "2")),
        llm_price_in=float(os.getenv("LLM_PRICE_IN", "30")),
        llm_price_out=float(os.getenv("LLM_PRICE_OUT", "150")),
        ai_monthly_budget_rub=float(os.getenv("AI_MONTHLY_BUDGET_RUB", "1000")),
        admin_id=int(os.getenv("ADMIN_ID")) if os.getenv("ADMIN_ID") else None,
        contact_email=os.getenv("CONTACT_EMAIL", ""),
        reminder_hour_msk=int(os.getenv("REMINDER_HOUR_MSK", "10")),
    )


cfg = load()
