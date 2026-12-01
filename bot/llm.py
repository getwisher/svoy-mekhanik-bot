"""Thin wrapper over any OpenAI-compatible chat endpoint.

Every call is logged with its token usage and cost; once the monthly budget
(AI_MONTHLY_BUDGET_RUB) is spent, calls are refused until next month.
Functions return None when not configured, over budget, or on error.
"""
import logging

from openai import AsyncOpenAI, BadRequestError

from . import db
from .config import cfg

log = logging.getLogger(__name__)

_client: AsyncOpenAI | None = None
# Newer OpenAI models reject `max_tokens` / custom `temperature`; other providers may reject
# `max_completion_tokens`. Remember what the configured model accepts after the first failure.
_params: dict = {"limit_key": "max_completion_tokens", "temperature": True}


def enabled() -> bool:
    return bool(cfg.llm_base_url and cfg.llm_api_key and cfg.llm_model)


def over_budget() -> bool:
    return db.ai_month_cost() >= cfg.ai_monthly_budget_rub


def cost_rub(tokens_in: int, tokens_out: int) -> float:
    return (tokens_in * cfg.llm_price_in + tokens_out * cfg.llm_price_out) / 1_000_000


def _get() -> AsyncOpenAI:
    global _client
    if _client is None:
        _client = AsyncOpenAI(base_url=cfg.llm_base_url, api_key=cfg.llm_api_key, timeout=60)
    return _client


def _adapt(error: BadRequestError) -> bool:
    """Adjust request params from an 'unsupported parameter' error. True if a retry makes sense."""
    text = str(error)
    if "max_completion_tokens" in text and _params["limit_key"] != "max_completion_tokens":
        _params["limit_key"] = "max_completion_tokens"
        return True
    if "max_completion_tokens" in text or ("max_tokens" in text and _params["limit_key"] == "max_completion_tokens"
                                           and "Use 'max_tokens'" in text):
        _params["limit_key"] = "max_tokens"
        return True
    if "temperature" in text and _params["temperature"]:
        _params["temperature"] = False
        return True
    return False


async def chat(messages: list[dict], *, user_id: int = 0, kind: str = "question",
               max_tokens: int = 1000) -> str | None:
    if not enabled() or over_budget():
        return None
    for _ in range(3):
        kwargs = {"model": cfg.llm_model, "messages": messages, _params["limit_key"]: max_tokens}
        if _params["temperature"]:
            kwargs["temperature"] = 0.3
        try:
            resp = await _get().chat.completions.create(**kwargs)
        except BadRequestError as ex:
            if not _adapt(ex):
                log.exception("LLM request rejected")
                return None
            log.info("LLM params adjusted: %s", _params)
            continue
        except Exception:
            log.exception("LLM request failed")
            return None
        usage = resp.usage
        if usage:
            db.log_ai_usage(user_id, kind, usage.prompt_tokens, usage.completion_tokens,
                            cost_rub(usage.prompt_tokens, usage.completion_tokens))
        return (resp.choices[0].message.content or "").strip() or None
    return None


async def ask(system: str, user: str, *, user_id: int = 0, kind: str = "schedule",
              max_tokens: int = 1500) -> str | None:
    return await chat([{"role": "system", "content": system}, {"role": "user", "content": user}],
                      user_id=user_id, kind=kind, max_tokens=max_tokens)
