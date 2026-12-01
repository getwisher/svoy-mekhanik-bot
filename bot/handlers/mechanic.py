"""«Спросить механика»: the LLM explains what the service said and how urgent it is.

Spend control:
- each question is sent alone (plus up to AI_FOLLOWUPS short follow-ups), never the whole chat history;
- monthly and daily question limits, a pause between questions, one answer at a time per user;
- off-topic questions are refused and not counted;
- a hard monthly budget for all AI calls (see llm.over_budget), with a one-time alert to the admin.
"""
import time
from datetime import date
from html import escape

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from .. import db, llm, maintenance, premium, ui
from ..config import cfg
from .garage import current_km

router = Router()

MAX_QUESTION_CHARS = 1500
OFFTOPIC = "OFFTOPIC"


class AskForm(StatesGroup):
    question = State()
    followup = State()


SYSTEM = f"""Ты — «Свой механик»: честный автомеханик, который объясняет простыми словами человеку, не разбирающемуся в машинах.
Правила:
0. Ты отвечаешь ТОЛЬКО на вопросы об автомобиле владельца: обслуживание, ремонт, симптомы, слова мастера, запчасти, эксплуатация. Если вопрос не про автомобиль — ответь ровно одним словом {OFFTOPIC} и ничего больше.
1. Начни строкой «Срочность: 🔴 срочно / 🟡 в ближайший месяц / 🟢 можно планово / ⚪ скорее не нужно» и одним предложением почему.
2. Объясни, что это за деталь или работа и зачем она нужна — 2–4 предложения без жаргона.
3. Дай 2–3 вопроса, которые стоит задать мастеру, чтобы проверить, что работа действительно нужна.
4. Если симптомы опасны (тормоза, рулевое, запах бензина, дым, перегрев, горит красная лампа) — прямо скажи не ехать и вызвать эвакуатор или мастера.
5. Не называй точные цены. Не выдумывай факты о конкретной модели; если не уверен — скажи об этом.
6. Если работа выглядит лишней или навязанной — посоветуй получить второе мнение в другом сервисе.
Пиши кратко, до 1200 символов, без markdown-заголовков. На уточняющие вопросы отвечай ещё короче, до 600 символов, без строки «Срочность», если она не изменилась."""

_last_ask: dict[int, float] = {}
_busy: set[int] = set()


def limits(is_pro: bool) -> tuple[int, int]:
    """(per month, per day)"""
    return ((cfg.premium_ai_per_month, cfg.premium_ai_per_day) if is_pro
            else (cfg.free_ai_per_month, cfg.free_ai_per_day))


async def car_context(user_id: int, car: dict) -> str:
    items = await maintenance.schedule_for(car)
    cur = current_km(user_id, car)
    sts = maintenance.statuses(items, db.last_log(user_id), cur)
    history = "; ".join(f"{s.item.title}: {s.state}" for s in sts if s.state != "ok") or "нет просрочек"
    return (f"Машина: {car['brand']} {car['model']} {car.get('year') or ''}, {car.get('fuel') or ''}, "
            f"КПП {car.get('gearbox') or ''}, пробег ≈ {cur} км. Состояние ТО: {history}.")


def followup_keyboard(left: int) -> InlineKeyboardMarkup:
    rows = []
    if left > 0:
        rows.append([InlineKeyboardButton(text=f"❓ Уточнить (осталось {left})", callback_data="ask:more")])
    rows.append([InlineKeyboardButton(text="🆕 Новый вопрос", callback_data="ask:new"),
                 InlineKeyboardButton(text="✅ Всё понятно", callback_data="ask:done")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def notify_budget(message: Message) -> None:
    key = f"budget:{date.today():%Y-%m}"
    if cfg.admin_id and db.reminder_due(0, key, 31):
        db.mark_reminded(0, key)
        try:
            await message.bot.send_message(
                cfg.admin_id,
                f"⚠️ ИИ-механик выключен до конца месяца: потрачен бюджет {cfg.ai_monthly_budget_rub:.0f} ₽ "
                f"(AI_MONTHLY_BUDGET_RUB). Поднимите лимит в .env и перезапустите бота, если нужно.",
            )
        except Exception:
            pass


async def precheck(message: Message, user_id: int) -> bool:
    """Cooldown, one-at-a-time, budget. Sends the explanation and returns False if blocked."""
    if user_id in _busy:
        await message.answer("Я ещё отвечаю на прошлый вопрос, секунду ⏳")
        return False
    wait = cfg.ai_cooldown_sec - (time.monotonic() - _last_ask.get(user_id, 0))
    if wait > 0:
        await message.answer(f"Слишком быстро 🙂 Подождите {int(wait) + 1} сек. и отправьте ещё раз.")
        return False
    if not llm.enabled():
        await message.answer("ИИ-механик ещё не подключён. Скоро заработает!", reply_markup=ui.MAIN_MENU)
        return False
    if llm.over_budget():
        await notify_budget(message)
        await message.answer("ИИ-механик временно недоступен, вернётся в начале месяца. "
                             "Остальные функции работают.", reply_markup=ui.MAIN_MENU)
        return False
    return True


@router.message(F.text == ui.BTN_ASK)
async def ask_start(message: Message, state: FSMContext) -> None:
    await state.clear()
    if not db.get_car(message.chat.id):
        await message.answer("Сначала расскажите о машине — отправьте /start.")
        return
    await prompt_question(message, state)


async def prompt_question(message: Message, state: FSMContext) -> None:
    await state.set_state(AskForm.question)
    await message.answer(
        "Напишите, что случилось или что сказали в сервисе. Например:\n"
        "• «Сказали менять ШРУС и стойки стабилизатора, это срочно?»\n"
        "• «Горит жёлтый значок мотора»\n"
        "• «Стучит спереди справа на кочках»",
        reply_markup=ui.REMOVE,
    )


@router.message(AskForm.question, F.text)
async def ask_answer(message: Message, state: FSMContext) -> None:
    user_id = message.from_user.id
    car = db.get_car(user_id)
    if not car or not await precheck(message, user_id):
        return
    is_pro = await premium.is_active(message.bot, user_id)
    per_month, per_day = limits(is_pro)
    if db.ai_questions_today(user_id) >= per_day:
        await state.clear()
        await message.answer(f"На сегодня вопросы закончились ({per_day} в день). Возвращайтесь завтра!",
                             reply_markup=ui.MAIN_MENU)
        return
    if db.ai_quota_use(user_id, per_month) is None:
        await state.clear()
        tail = "" if is_pro else (f" В подписке — {cfg.premium_ai_per_month} вопросов в месяц. "
                                  f"Нажмите «{ui.BTN_PREMIUM}».")
        await message.answer(f"Вопросы в этом месяце закончились.{tail}", reply_markup=ui.MAIN_MENU)
        return

    question = message.text[:MAX_QUESTION_CHARS]
    context = await car_context(user_id, car)
    messages = [{"role": "system", "content": SYSTEM},
                {"role": "user", "content": f"{context}\n\nВопрос владельца: {question}"}]
    answer = await run(message, user_id, messages, kind="question")
    if answer is None:
        db.ai_quota_refund(user_id)
        await state.clear()
        await message.answer("Не получилось ответить, попробуйте ещё раз чуть позже. Вопрос не списан.",
                             reply_markup=ui.MAIN_MENU)
        return
    if answer.strip().upper().startswith(OFFTOPIC):
        db.ai_quota_refund(user_id)
        db.relabel_last_usage(user_id, "offtopic")
        await message.answer("Я отвечаю только на вопросы про вашу машину 🔧 Этот вопрос не списан — "
                             "напишите, что беспокоит в автомобиле.")
        return  # stay in AskForm.question

    await state.set_state(AskForm.followup)
    await state.update_data(messages=messages + [{"role": "assistant", "content": answer}],
                            followups_left=cfg.ai_followups)
    month_left = db.ai_month_left(user_id, per_month)
    day_left = max(per_day - db.ai_questions_today(user_id), 0)
    await message.answer(
        escape(answer) +
        f"\n\n<i>Можно задать уточнение — просто напишите его. Осталось вопросов: "
        f"{min(month_left, day_left)} сегодня, {month_left} в этом месяце.</i>"
        "\n<i>Это подсказка, а не диагноз. Окончательное решение — после осмотра мастером.</i>",
        reply_markup=followup_keyboard(cfg.ai_followups),
    )


@router.message(AskForm.followup, F.text)
async def ask_followup(message: Message, state: FSMContext) -> None:
    user_id = message.from_user.id
    data = await state.get_data()
    left = data.get("followups_left", 0)
    if left <= 0:
        await message.answer("Уточнения по этому вопросу закончились. Нажмите «🆕 Новый вопрос» "
                             f"или «{ui.BTN_ASK}».", reply_markup=followup_keyboard(0))
        return
    if not await precheck(message, user_id):
        return
    messages = data["messages"] + [{"role": "user", "content": message.text[:MAX_QUESTION_CHARS // 2]}]
    answer = await run(message, user_id, messages, kind="followup", max_tokens=600)
    if answer is None:
        await message.answer("Не получилось ответить, попробуйте ещё раз чуть позже.")
        return
    if answer.strip().upper().startswith(OFFTOPIC):
        await message.answer("Я отвечаю только на вопросы про вашу машину 🔧")
        return
    left -= 1
    await state.update_data(messages=messages + [{"role": "assistant", "content": answer}], followups_left=left)
    await message.answer(escape(answer), reply_markup=followup_keyboard(left))


async def run(message: Message, user_id: int, messages: list[dict], kind: str, max_tokens: int = 1000) -> str | None:
    _busy.add(user_id)
    _last_ask[user_id] = time.monotonic()
    try:
        await message.bot.send_chat_action(message.chat.id, "typing")
        return await llm.chat(messages, user_id=user_id, kind=kind, max_tokens=max_tokens)
    finally:
        _busy.discard(user_id)


@router.message(Command("aistats"))
async def ai_stats(message: Message) -> None:
    if not cfg.admin_id or message.from_user.id != cfg.admin_id:
        return
    top = "\n".join(f"• {r['user_id']}: {r['calls']} запросов, {r['cost']:.2f} ₽" for r in db.ai_top_users()) or "—"
    await message.answer(
        f"ИИ в этом месяце: {db.ai_month_cost():.2f} ₽ из {cfg.ai_monthly_budget_rub:.0f} ₽.\n"
        f"Модель: {escape(cfg.llm_model or '—')}\n\nТоп по расходам (0 — системные запросы):\n{top}"
    )


@router.callback_query(F.data == "ask:more")
async def ask_more(cb: CallbackQuery, state: FSMContext) -> None:
    if await state.get_state() != AskForm.followup.state:
        await cb.answer("Задайте новый вопрос", show_alert=True)
        return
    await cb.message.answer("Напишите уточнение одним сообщением.")
    await cb.answer()


@router.callback_query(F.data == "ask:new")
async def ask_new(cb: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await prompt_question(cb.message, state)
    await cb.answer()


@router.callback_query(F.data == "ask:done")
async def ask_done(cb: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await cb.message.answer("Рад помочь! Если что-то ещё — «💬 Спросить механика».", reply_markup=ui.MAIN_MENU)
    await cb.answer()
