"""Who has premium: a Telegram Stars purchase (stored in the DB) or membership in the
private PRO channel that Tribute manages (Tribute adds payers and removes non-payers)."""
import logging
import time

from aiogram import Bot

from . import db
from .config import cfg

log = logging.getLogger(__name__)

MEMBER_STATUSES = {"creator", "administrator", "member"}
CACHE_SECONDS = 600

_cache: dict[int, tuple[bool, float]] = {}


def tribute_enabled() -> bool:
    return bool(cfg.tribute_url and cfg.pro_channel_id)


def forget(user_id: int) -> None:
    _cache.pop(user_id, None)


async def channel_member(bot: Bot, user_id: int) -> bool:
    if not tribute_enabled():
        return False
    hit = _cache.get(user_id)
    if hit and hit[1] > time.monotonic():
        return hit[0]
    try:
        m = await bot.get_chat_member(cfg.pro_channel_id, user_id)
        status = str(getattr(m.status, "value", m.status))
        member = status in MEMBER_STATUSES or (status == "restricted" and getattr(m, "is_member", False))
    except Exception:
        # Usually: the bot is not an admin of the channel, or the channel id is wrong.
        log.exception("Cannot check PRO channel membership for %s", user_id)
        return False  # don't cache errors
    _cache[user_id] = (member, time.monotonic() + CACHE_SECONDS)
    return member


async def is_active(bot: Bot, user_id: int) -> bool:
    return db.is_premium(user_id) or await channel_member(bot, user_id)
