"""Онбординг, настройки, нижняя клавиатура, /voice, /reset, /help."""
from __future__ import annotations

import logging

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message

from .. import keyboards as kb
from ..db import Database, Profile
from ..billing import login_code
from ..config import Config
from ..access import plan
from ..formatting import render_settings
from ..service import TeacherService
from .drill import cmd_drill
from .stats import cmd_mistakes, cmd_progress, cmd_words

log = logging.getLogger(__name__)

SKIP_WORDS = {"-", "—", "skip", "пропустить", "потом"}

HELP_TEXT = (
    "<b>Что я умею</b>\n"
    "Пиши или присылай голосовые на английском — я отвечаю, исправляю ошибки "
    "и разбираю произношение.\n\n"
    "По умолчанию Gemini получает запись через OpenRouter. В /settings можно выбрать GPT с расшифровкой на сервере.\n\n"
    "Под каждым моим ответом есть кнопки «Перевести» и «Подробнее».\n\n"
    "<b>Непонятное слово</b> — выдели его прямо в моём сообщении и нажми "
    "«Ответить». Разберу, покажу пример и положу в словарь; потом спрошу "
    "его на тренировке. Можно к выделенному дописать свой вопрос.\n\n"
    "/topic &lt;тема&gt; — начать разговор на тему\n"
    "/settings — преподаватель, уровень, интересы, голосовые ответы\n"
    "/mistakes — мои частые ошибки\n"
    "/passport — достижения, монеты и штампы\n"
    "/quests — задания дня, опыт и серия\n"
    "/progress — динамика произношения\n"
    "/plan — доступ и остаток ответов\n"
    "/cost — расходы за месяц\n"
    "/voice on|off — голосовые ответы\n"
    "/reset — очистить историю диалога"
)

ASK_INTERESTS = (
    "Напиши через запятую, что тебе интересно (например: travel, IT, football) — "
    "буду подбирать темы.\nИли отправь «-», чтобы пропустить."
)


class Onboarding(StatesGroup):
    interests = State()


class Settings(StatesGroup):
    interests = State()


async def _edit(callback: CallbackQuery, text: str, markup: InlineKeyboardMarkup) -> None:
    """Перерисовать сообщение, не падая на «message is not modified»."""
    if callback.message is None:
        return
    try:
        await callback.message.edit_text(text, reply_markup=markup)
    except TelegramBadRequest as exc:
        if "message is not modified" not in str(exc):
            raise


async def _show_settings(callback: CallbackQuery, db: Database) -> None:
    profile = await db.ensure_profile(callback.from_user.id)
    await _edit(callback, render_settings(profile), kb.settings_menu(profile))


# --- онбординг ---------------------------------------------------------


async def cmd_start(message: Message, db: Database, state: FSMContext, command: CommandObject) -> None:
    await state.clear()
    arg = command.args or ""
    invitation = arg[4:] if arg.startswith("ref_") else None
    await db.ensure_profile(message.from_user.id, invitation=invitation)
    await message.answer(
        "Hi! I'm your English tutor. Let's talk — I'll fix your mistakes as we go.",
        reply_markup=kb.main_keyboard(),
    )
    await message.answer("Сначала выбери свой уровень:", reply_markup=kb.onboarding_levels())


async def cmd_webcode(message: Message, db: Database, config: Config) -> None:
    if not config.billing_enabled or not config.site_url:
        await message.answer("Вход на сайт пока выключен.")
        return
    code = await login_code(db, message.from_user.id)
    await message.answer(f"Код входа на сайт <code>{code}</code>\n"
                         "Действует 5 минут. Не пересылай его другим людям.", protect_content=True)


async def cmd_plan(message: Message, db: Database, config: Config) -> None:
    from datetime import datetime
    from zoneinfo import ZoneInfo
    uid = message.from_user.id
    await db.ensure_profile(uid)
    access = await plan(db, uid, config)
    if not config.billing_enabled:
        text = "Занятия бесплатны. Количество ответов не ограничено."
    elif access["unlimited"]:
        text = "Владелец · без лимита"
    elif access["pro"]:
        until = datetime.fromtimestamp(access["until"], ZoneInfo(config.timezone))
        text = f"Pro до {until:%d.%m.%Y %H:%M} ({config.timezone})"
    else:
        text = f"Бесплатных ответов осталось {access['left']} из {access['free']}."
    await message.answer(text)


async def set_level(callback: CallbackQuery, db: Database, state: FSMContext) -> None:
    level = _payload(callback.data, kb.ONBOARD_LEVEL)
    if level not in kb.LEVELS:
        await callback.answer("Неизвестный уровень")
        return
    await db.ensure_profile(callback.from_user.id)
    await db.update_profile(callback.from_user.id, level=level)
    await callback.answer(f"Уровень {level}")
    if callback.message is not None:
        await callback.message.edit_text(f"Уровень: <b>{level}</b>\n\n{ASK_INTERESTS}")
    await state.set_state(Onboarding.interests)


async def set_interests(message: Message, db: Database, state: FSMContext) -> None:
    interests = (message.text or "").strip()
    await state.clear()
    await db.ensure_profile(message.from_user.id)
    if interests.lower() in SKIP_WORDS:
        await message.answer(
            "Хорошо, спрошу про интересы по ходу разговора. Пиши или присылай голосовое.",
            reply_markup=kb.main_keyboard(),
        )
        return
    await db.update_profile(message.from_user.id, interests=interests[:500])
    await message.answer(
        "Готово. Пиши или присылай голосовое — начинаем.\n"
        "Подсказка: /topic travel, чтобы я задал тему сам.",
        reply_markup=kb.main_keyboard(),
    )


# --- настройки ---------------------------------------------------------


async def cmd_settings(message: Message, db: Database, state: FSMContext) -> None:
    await state.clear()
    profile = await db.ensure_profile(message.from_user.id)
    await message.answer(render_settings(profile), reply_markup=kb.settings_menu(profile))


async def cfg_root(callback: CallbackQuery, db: Database, state: FSMContext) -> None:
    await state.clear()
    await _show_settings(callback, db)
    await callback.answer()


async def cfg_level(callback: CallbackQuery, db: Database) -> None:
    profile = await db.ensure_profile(callback.from_user.id)
    await _edit(callback, "Выбери уровень:", kb.settings_levels(profile.level))
    await callback.answer()


def _payload(data: str | None, prefix: str) -> str:
    """Хвост callback_data после префикса.

    Резать по последнему двоеточию нельзя: значение само бывает с ним —
    например время «09:00».
    """
    data = data or ""
    return data[len(prefix):] if data.startswith(prefix) else ""


async def cfg_level_set(callback: CallbackQuery, db: Database) -> None:
    level = _payload(callback.data, kb.CFG_LEVEL_SET)
    if level not in kb.LEVELS:
        await callback.answer("Неизвестный уровень")
        return
    await db.ensure_profile(callback.from_user.id)
    await db.update_profile(callback.from_user.id, level=level)
    await callback.answer(f"Уровень {level}")
    await _show_settings(callback, db)


async def cfg_interests(callback: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(Settings.interests)
    if callback.message is not None:
        await callback.message.answer(ASK_INTERESTS)
    await callback.answer()


async def edit_interests(message: Message, db: Database, state: FSMContext) -> None:
    await state.clear()
    profile = await db.ensure_profile(message.from_user.id)
    text = (message.text or "").strip()
    if text.lower() not in SKIP_WORDS:
        await db.update_profile(message.from_user.id, interests=text[:500])
        profile = await db.ensure_profile(message.from_user.id)
    await message.answer(render_settings(profile), reply_markup=kb.settings_menu(profile))


async def cfg_daily(callback: CallbackQuery, db: Database) -> None:
    profile = await db.ensure_profile(callback.from_user.id)
    await _edit(
        callback,
        "Во сколько писать утренний вопрос?\n"
        "Бот напишет первым и предложит тему — так занятия не забываются.",
        kb.daily_times(profile.daily_time),
    )
    await callback.answer()


async def cfg_daily_set(callback: CallbackQuery, db: Database) -> None:
    value = _payload(callback.data, kb.CFG_DAILY_SET)
    await db.ensure_profile(callback.from_user.id)
    if value == "off":
        await db.update_profile(callback.from_user.id, daily_time=None)
        await callback.answer("По утрам не пишу")
    elif value in kb.DAILY_PRESETS:
        # Сбрасываем отметку об отправке: иначе при смене времени в тот же
        # день вопрос не придёт до завтра.
        await db.update_profile(
            callback.from_user.id, daily_time=value, daily_last_sent=None
        )
        await callback.answer(f"Буду писать в {value}")
    else:
        await callback.answer("Не понял время")
        return
    await _show_settings(callback, db)


async def cfg_translate(callback: CallbackQuery, db: Database) -> None:
    profile = await db.ensure_profile(callback.from_user.id)
    await db.update_profile(
        callback.from_user.id, translate_replies=not profile.translate_replies
    )
    await callback.answer(
        "Перевод выключен" if profile.translate_replies else "Перевод включён"
    )
    await _show_settings(callback, db)


async def cfg_model(callback: CallbackQuery, db: Database) -> None:
    model = (callback.data or "").removeprefix(kb.CFG_MODEL)
    if model not in kb.TEACHER_MODELS:
        await callback.answer("Неизвестная модель")
        return
    user_id = callback.from_user.id
    await db.ensure_profile(user_id)
    await db.update_profile(user_id, teacher_model=model)
    await callback.answer(f"Преподаватель — {kb.TEACHER_MODELS[model]}")
    await _show_settings(callback, db)


async def cfg_style(callback: CallbackQuery, db: Database) -> None:
    """Манера переключается по кругу: вариантов три, отдельного экрана не нужно."""
    profile = await db.ensure_profile(callback.from_user.id)
    current = profile.tutor_style if profile.tutor_style in kb.STYLES else "neutral"
    nxt = kb.STYLES[(kb.STYLES.index(current) + 1) % len(kb.STYLES)]
    await db.update_profile(callback.from_user.id, tutor_style=nxt)
    await callback.answer(kb.STYLE_LABELS[nxt])
    await _show_settings(callback, db)


async def cfg_voice_only(callback: CallbackQuery, db: Database) -> None:
    profile = await db.ensure_profile(callback.from_user.id)
    await db.update_profile(callback.from_user.id, voice_only=not profile.voice_only)
    await callback.answer(
        "Текст вернул" if profile.voice_only else "Теперь только голос"
    )
    await _show_settings(callback, db)


async def cfg_voice(callback: CallbackQuery, db: Database) -> None:
    profile = await db.ensure_profile(callback.from_user.id)
    await db.update_profile(callback.from_user.id, voice_replies=not profile.voice_replies)
    await callback.answer("Голос включён" if not profile.voice_replies else "Голос выключен")
    await _show_settings(callback, db)


# --- команды -----------------------------------------------------------


async def cmd_help(message: Message) -> None:
    await message.answer(HELP_TEXT, reply_markup=kb.main_keyboard())


async def cmd_voice(message: Message, command: CommandObject, db: Database) -> None:
    arg = (command.args or "").strip().lower()
    profile: Profile = await db.ensure_profile(message.from_user.id)
    if arg not in ("on", "off"):
        state = "включены" if profile.voice_replies else "выключены"
        await message.answer(
            f"Голосовые ответы {state}. Переключить: /voice on или /voice off"
        )
        return
    await db.update_profile(message.from_user.id, voice_replies=(arg == "on"))
    await message.answer(
        "Буду присылать голосовые ответы." if arg == "on" else "Только текст, без голоса."
    )


async def cmd_reset(message: Message, db: Database, state: FSMContext) -> None:
    await state.clear()
    await db.clear_history(message.from_user.id)
    await message.answer("История диалога очищена. Профиль, ошибки и баллы на месте. Заметки можно удалить в профиле в разделе «Память и дружба».")


# --- нижняя клавиатура -------------------------------------------------


async def btn_mistakes(message: Message, db: Database) -> None:
    await cmd_mistakes(message, db)


async def btn_progress(message: Message, db: Database, service: TeacherService) -> None:
    await cmd_progress(message, db, service)


async def btn_settings(message: Message, db: Database, state: FSMContext) -> None:
    await cmd_settings(message, db, state)


async def btn_words(message: Message, db: Database) -> None:
    await cmd_words(message, db)


async def btn_drill(message: Message, service, state: FSMContext) -> None:
    await cmd_drill(message, service, state)


def build() -> Router:
    """Свежий роутер на каждый вызов — так его можно поднимать в тестах."""
    router = Router(name="common")
    router.message.register(cmd_start, CommandStart())
    router.message.register(cmd_webcode, Command("webcode"))
    router.message.register(cmd_plan, Command("plan"))
    router.callback_query.register(set_level, F.data.startswith(kb.ONBOARD_LEVEL))

    router.callback_query.register(cfg_root, F.data == kb.CFG_ROOT)
    router.callback_query.register(cfg_level, F.data == kb.CFG_LEVEL)
    router.callback_query.register(cfg_level_set, F.data.startswith(kb.CFG_LEVEL_SET))
    router.callback_query.register(cfg_interests, F.data == kb.CFG_INTERESTS)
    router.callback_query.register(cfg_voice, F.data == kb.CFG_VOICE)
    router.callback_query.register(cfg_voice_only, F.data == kb.CFG_VOICE_ONLY)
    router.callback_query.register(cfg_translate, F.data == kb.CFG_TRANSLATE)
    router.callback_query.register(cfg_model, F.data.startswith(kb.CFG_MODEL))
    router.callback_query.register(cfg_style, F.data == kb.CFG_STYLE)
    router.callback_query.register(cfg_daily, F.data == kb.CFG_DAILY)
    router.callback_query.register(cfg_daily_set, F.data.startswith(kb.CFG_DAILY_SET))

    # Ввод интересов: команды и кнопки не должны попадать в профиль как текст.
    free_text = F.text & ~F.text.startswith("/") & ~F.text.in_(kb.BOTTOM_BUTTONS)
    router.message.register(set_interests, Onboarding.interests, free_text)
    router.message.register(edit_interests, Settings.interests, free_text)

    router.message.register(btn_drill, F.text == kb.BTN_DRILL)
    router.message.register(btn_mistakes, F.text == kb.BTN_MISTAKES)
    router.message.register(btn_words, F.text == kb.BTN_WORDS)
    router.message.register(btn_progress, F.text == kb.BTN_PROGRESS)
    router.message.register(btn_settings, F.text == kb.BTN_SETTINGS)

    router.message.register(cmd_settings, Command("settings"))
    router.message.register(cmd_help, Command("help"))
    router.message.register(cmd_voice, Command("voice"))
    router.message.register(cmd_reset, Command("reset"))
    return router
