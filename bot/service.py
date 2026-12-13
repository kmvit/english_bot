"""Ход диалога: собрать контекст, спросить модель, записать результат, озвучить."""
from __future__ import annotations

import asyncio
import logging
import re
from datetime import timedelta
from dataclasses import dataclass
from typing import Any
from pathlib import Path

from . import game, memory, missions
from .access import metered
from .assessment import Assessment
from .config import Config
from .costs import LLM, STT, TTS, TokenUsage, llm_cost, stt_cost, tts_cost
from .db import Database, Profile, utc_now
from .levels import rules
from .formatting import LOOKUP_HINT, render_reply, render_weekly_digest
from .parsing import Lookup, TeacherReply
from .prompts import (
    DAILY_QUESTION_SYSTEM,
    EXPLAIN_SYSTEM,
    TRANSLATE_SYSTEM,
    build_daily_turn,
    build_explain_turn,
    build_voice_turn,
    is_short_answer,
    voice_guidance,
)
from .llm import LLMError, Teacher
from .speech import FISH, Speech, SpeechError
from .audio import AudioError, to_ogg_opus

log = logging.getLogger(__name__)


def _interleave(
    first: list[dict[str, Any]], second: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Перемешать два списка заданий через одно, начиная с первого.

    Вперемешку, а не блоками: пять однотипных заданий подряд читаются как
    список, и ученик перестаёт вдумываться уже на третьем.
    """
    mixed: list[dict[str, Any]] = []
    for index in range(max(len(first), len(second))):
        if index < len(first):
            mixed.append(first[index])
        if index < len(second):
            mixed.append(second[index])
    return mixed


def _mentions(text: str, word: str) -> bool:
    """Слово встретилось в тексте как отдельное слово, а не частью другого."""
    if not word:
        return False
    return re.search(rf"\b{re.escape(word)}\b", text, re.IGNORECASE) is not None

#: Сколько ранее введённых слов показывать модели, чтобы она их переиспользовала.
KNOWN_WORDS_IN_PROMPT = 25
#: Сколько слов из словаря попадает в одну тренировку рядом с ошибками.
WORDS_PER_DRILL = 2
#: На каком по счёту сообщении подсказать про разбор выделенного фрагмента.
#: Не на первом: сначала нужно увидеть, как бот вообще отвечает.
HINT_AT_MESSAGE = 3
#: Длиннее этого выделенный фрагмент разбирать бессмысленно — это уже абзац.
MAX_LOOKUP_CHARS = 200


@dataclass
class TurnResult:
    text: str
    spoken_text: str
    voice_enabled: bool
    #: Разговорная часть ушла в голосовое, текстом остались только исправления.
    voice_only: bool = False
    #: Перевод уже показан — кнопка «Перевести» не нужна.
    translated: bool = False
    #: Разовая подсказка вдогонку ответу. Пусто, когда подсказывать нечего.
    hint: str = ""
    spoken_translation: str = ""
    tone: str = "neutral"
    reward: dict | None = None
    mission: dict | None = None
    student_text: str = ""
    feedback: str = ""


class NoSpeech(SpeechError):
    """В записи не удалось разобрать ни одного слова."""


def _spoken_words(text: str) -> str:
    text = text.casefold().replace("’", "'")
    text = text.replace("can't", "can not").replace("won't", "will not")
    return " ".join(re.findall(r"\w+", text.replace("n't", " not")))


def _clean_gemini(reply: TeacherReply, student: str, *, audio: bool, short_limit: int) -> None:
    # Исправление должно ссылаться на эту реплику и действительно менять слова.
    source = f" {_spoken_words(student)} "
    # Убираем только пустое вступление, если за ним уже есть вопрос.
    match = re.match(
        r"^(?:That sounds|It sounds|That's) (?:like )?(?:really |very )?"
        r"(?:fun|nice|interesting|great|exciting|wonderful|lovely|a lot of fun)[!.] +(.+\?)$",
        reply.reply, re.IGNORECASE,
    )
    if match and not reply.reply_ru:
        reply.reply = match[1]
    reply.corrections = [
        c for c in reply.corrections
        if _spoken_words(c.original) and _spoken_words(c.corrected)
        and f" {_spoken_words(c.original)} " in source
        and _spoken_words(c.original) != _spoken_words(c.corrected)
    ][:3]
    reply.pronunciation = [
        tip for tip in reply.pronunciation
        if audio and f" {_spoken_words(tip.word)} " in source and tip.phoneme and tip.tip
    ][:1]
    reply.new_errors = [
        err for err in reply.new_errors if reply.corrections and err.type != "pronunciation"
    ]
    if not is_short_answer(student, short_limit):
        reply.expand = ""


class TeacherService:
    def __init__(
        self,
        config: Config,
        db: Database,
        teacher: Teacher,
        speech: Speech,
    ) -> None:
        self._config = config
        self._db = db
        self._teacher = teacher
        self._speech = speech

    async def game_status(self, user_id: int) -> dict:
        return await game.status(self._db, user_id, self._config.timezone)

    async def _fit_reply(self, profile: Profile, reply: TeacherReply, *, daily: bool = False) -> None:
        spec = rules(profile.level)
        if not reply.reply or spec.fits(reply.reply):
            return
        translate = profile.translate_replies and not daily
        reply.new_words.clear()
        try:
            en, ru, usage, model = await self._teacher.for_profile(profile).simplify(
                profile, reply.reply, translate
            )
            await self._log_llm(profile.user_id, usage, model)
            if spec.fits(en) and (ru or not translate):
                reply.reply, reply.reply_ru = en, ru if translate else ""
                return
        except LLMError:
            log.warning("Не удалось упростить реплику для %s", profile.level)
        # Не режем предложение посередине и не отправляем устаревший перевод.
        if daily:
            reply.reply, reply.reply_ru = "Hi! How are you today?", ""
        else:
            en, ru = {
                "savage": ("Damn. Tell me more. What happened?", "Блин. Расскажи ещё. Что случилось?"),
                "casual": ("Hey, tell me more. What happened?", "Слушай, расскажи ещё. Что случилось?"),
                "strict": ("Please say that again. Can you?", "Повтори, пожалуйста. Можешь?"),
            }.get(profile.tutor_style, ("Can you tell me more?", "Можешь рассказать подробнее?"))
            reply.reply, reply.reply_ru = en, ru if translate else ""
            reply.tone = "curious"

    @metered
    async def handle_turn(
        self,
        user_id: int,
        llm_turn: str,
        history_entry: str,
        assessment: Assessment | None = None,
        *,
        prompt: str | None = None,
        topic_request: bool = False,
        mission: missions.Run | None = None,
        wav_path: Path | None = None,
        duration: float = 0.0,
    ) -> TurnResult:
        """Один ход диалога. Бросает LLMError, если модель недоступна."""
        profile = await self._db.ensure_profile(user_id)
        recurring = await self._db.top_errors(user_id, limit=5)
        extra = {}
        if mission:
            if mission.uid != user_id:
                raise missions.MissionConflict()
            history = [{"role": "assistant", "content": mission.scene.opening}, *mission.history]
            extra["scene"] = mission.instruction()
        else:
            friendship = await memory.load(self._db, user_id, self._config.timezone)
            history = await self._db.get_history(user_id, self._config.history_limit, after=friendship.cutoff)
            if not prompt and not topic_request:
                friendship.topic = history_entry
                extra["friendship"] = friendship
        known = await self._db.recent_words(user_id, limit=KNOWN_WORDS_IN_PROMPT)

        if prompt:
            history.append({"role": "assistant", "content": prompt})
        teacher = self._teacher.for_profile(profile)
        words = [w.word for w in known]
        result = None
        if teacher.gemini:
            audio = await asyncio.to_thread(wav_path.read_bytes) if wav_path else None
            try:
                candidate = await teacher.reply(
                    profile, recurring, history, llm_turn, words, audio=audio, **extra
                )
            except LLMError:
                log.warning("Gemini недоступен, пробую GPT")
            else:
                await self._log_llm(user_id, candidate.usage, candidate.model)
                if (candidate.reply.raw_json_ok and candidate.reply.reply
                        and (not mission or candidate.evidence is not None)
                        and (wav_path is None or candidate.transcript)):
                    result = candidate
                    if wav_path is not None:
                        history_entry = result.transcript
                        count = len(history_entry.split())
                        fluency = {"words": count, "wpm": 60 * count / duration} if duration else {}
                        assessment = Assessment(history_entry, duration_sec=duration, fluency=fluency)
                        await self._db.add_usage(user_id, kind=STT, cost_usd=0, audio_seconds=duration)
                    _clean_gemini(result.reply, history_entry, audio=wav_path is not None,
                                  short_limit=self._config.short_answer_words)
                else:
                    log.warning("Неполный ответ Gemini, пробую GPT")

        if result is None:
            if wav_path is not None:
                assessment = await self.transcribe(wav_path, user_id, duration)
                if assessment.is_empty:
                    raise NoSpeech()
                history_entry = assessment.transcript
                short = is_short_answer(history_entry, self._config.short_answer_words)
                llm_turn = build_voice_turn(assessment, short)
            result = await self._teacher.reply(profile, recurring, history, llm_turn, words, **extra)
            await self._log_llm(user_id, result.usage, result.model)

        reply = result.reply
        if mission and reply.reply and not rules(profile.level).fits(reply.reply):
            # Упрощение общего диалога может увести персонажа с маршрута.
            passed = missions.evidence_matches(result.evidence or "", history_entry)
            cue = mission.step if passed else mission.step - 1
            if cue < 0:
                reply.reply, reply.reply_ru = mission.scene.opening, ""
            else:
                reply.reply, reply.reply_ru = missions.LINES[mission.scene.key][cue]
            reply.new_words.clear()
        else:
            await self._fit_reply(profile, reply)
        if not profile.translate_replies:
            reply.reply_ru = ""
        outcome = None
        if mission:
            if not reply.raw_json_ok or not reply.reply or result.evidence is None:
                raise LLMError("Нет ответа персонажа или оценки цели")
            outcome = await missions.advance(
                self._db, mission, history_entry, result.evidence, reply,
                assessment is not None, self._config.timezone,
            )
        else:
            if prompt:
                await self._db.add_message(user_id, "assistant", prompt)
            await self._db.add_message(user_id, "user", history_entry)
            if reply.reply:
                await self._db.add_message(user_id, "assistant", reply.reply)
                if not prompt and not topic_request and reply.raw_json_ok and history_entry.strip():
                    await memory.record(self._db, user_id, self._config.timezone, friendship,
                                        history_entry.strip(), result.memory)

        if reply.new_errors:
            await self._db.record_errors(
                user_id,
                [(error.type, error.description) for error in reply.new_errors],
                example=history_entry[:300],
            )

        reward = None
        if not topic_request and reply.reply and reply.raw_json_ok:
            reward = await game.award(
                self._db, user_id, self._config.timezone,
                "voice" if assessment is not None else "text", history_entry,
            )

        if reply.new_words:
            await self._db.add_words(
                user_id,
                [(w.word, w.meaning, w.example) for w in reply.new_words],
            )
        # Слово, которое ученик употребил сам, засчитываем как встреченное:
        # по этому счётчику видно, что прижилось, а что осталось в списке.
        reused = [w.word for w in known if _mentions(history_entry, w.word)]
        if reused:
            await self._db.mark_words_seen(user_id, reused)

        # Баллов произношения может не быть (локальный Whisper), а темп речи
        # есть всегда — запись нужна и ради одной беглости.
        if assessment is not None and (assessment.scores or assessment.fluency):
            await self._db.add_pronunciation(
                user_id,
                assessment.scores,
                assessment.duration_sec,
                assessment.fluency,
            )

        total = await self._db.bump_messages_total(user_id)

        # Без работающей озвучки режим «только голос» оставил бы ученика
        # вообще без ответа, поэтому он включается лишь вместе с ней.
        voice_enabled = profile.voice_replies and self._speech.can_speak
        voice_only = profile.voice_only and voice_enabled and bool(reply.reply)
        return TurnResult(
            text=render_reply(reply, include_conversation=not voice_only),
            student_text=history_entry,
            reward=reward,
            mission=outcome,
            feedback=render_reply(reply, include_conversation=False),
            spoken_text=reply.reply,
            spoken_translation=reply.reply_ru if profile.translate_replies else "",
            tone=reply.tone,
            voice_enabled=profile.voice_replies,
            voice_only=voice_only,
            translated=bool(reply.reply_ru) and not voice_only,
            hint=LOOKUP_HINT if total == HINT_AT_MESSAGE else "",
        )

    async def _log_llm(self, user_id: int, usage: TokenUsage, model: str) -> None:
        await self._db.add_usage(
            user_id,
            kind=LLM,
            model=model,
            cost_usd=llm_cost(usage, self._config.prices),
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            cache_read=usage.cached_tokens,
        )

    # --- действия по кнопкам под ответом --------------------------------

    @metered
    async def translate_reply(self, user_id: int, reply_text: str) -> str:
        """Перевести ответ учителя на русский. Бросает LLMError."""
        profile = await self._db.ensure_profile(user_id)
        text, usage, model = await self._teacher.for_profile(profile).plain(TRANSLATE_SYSTEM, reply_text)
        await self._log_llm(user_id, usage, model)
        return text

    @metered
    async def explain_reply(self, user_id: int, reply_text: str) -> str:
        """Разобрать исправления подробнее. Бросает LLMError."""
        profile = await self._db.ensure_profile(user_id)
        text, usage, model = await self._teacher.for_profile(profile).plain(
            EXPLAIN_SYSTEM, build_explain_turn(reply_text, profile.level)
        )
        await self._log_llm(user_id, usage, model)
        return text

    # --- разбор выделенного фрагмента -----------------------------------

    @metered
    async def lookup(
        self, user_id: int, fragment: str, context: str = "", question: str = ""
    ) -> tuple[Lookup, int] | None:
        """Разобрать фрагмент и сразу положить его в словарь.

        Возвращает карточку и id сохранённого слова — по нему ученик может
        передумать и убрать слово. None — если модель ответила не по делу.
        """
        profile = await self._db.ensure_profile(user_id)
        card, usage, model = await self._teacher.for_profile(profile).lookup(
            fragment, context, question, level=profile.level
        )
        await self._log_llm(user_id, usage, model)
        if card is None:
            return None
        word_id = await self._db.save_word(
            user_id,
            card.term,
            meaning=card.translation or None,
            example=card.example or None,
            source="asked",
        )
        return card, word_id

    async def forget_word(self, user_id: int, word_id: int) -> str | None:
        """Убрать слово, сохранённое по ошибке. Возвращает само слово."""
        return await self._db.delete_word(user_id, word_id)

    # --- инициатива бота -------------------------------------------------

    @metered
    async def daily_question(self, user_id: int) -> str:
        """Сгенерировать утренний вопрос с опорой на последние разговоры."""
        profile = await self._db.ensure_profile(user_id)
        friendship = await memory.load(self._db, user_id, self._config.timezone)
        recent = await self._db.recent_topics(user_id, limit=6, after=friendship.cutoff)
        text, usage, model = await self._teacher.for_profile(profile).plain(
            DAILY_QUESTION_SYSTEM + "\n" + voice_guidance(profile) + "\n" + friendship.context(),
            build_daily_turn(profile.level, profile.interests, recent),
            max_tokens=256,
        )
        await self._log_llm(user_id, usage, model)
        question = TeacherReply(reply=text.strip())
        await self._fit_reply(profile, question, daily=True)
        text = question.reply
        if text:
            # Вопрос — часть беседы: без записи в историю ответ ученика
            # прилетит модели без контекста, на который он отвечает.
            await self._db.add_message(user_id, "assistant", text)
            await memory.record(self._db, user_id, self._config.timezone, friendship)
        return text

    async def weekly_digest(self, user_id: int) -> str | None:
        """Итоги недели. None — если заниматься было нечем, сводка бы только мешала."""
        since = utc_now() - timedelta(days=7)
        activity = await self._db.activity_since(user_id, since)
        if not activity["messages"]:
            return None
        return render_weekly_digest(
            activity=activity,
            errors=await self._db.top_errors(user_id, limit=3),
            week=await self._db.fluency_progress(user_id, days=7),
            previous=await self._db.fluency_progress(user_id, days=30),
            words_total=await self._db.words_total(user_id),
        )

    # --- тренировка ошибок ----------------------------------------------

    @metered
    async def start_drill(self, user_id: int, limit: int = 3) -> list[dict[str, Any]]:
        """Составить задания: ошибки, которые пора повторить, и слова из словаря.

        Пустой список означает, что повторять нечего: либо материала ещё нет,
        либо всё отлёживает срок после верных ответов.
        """
        errors = await self._db.errors_due_for_drill(user_id, limit=limit)
        words = await self._db.words_due_for_drill(user_id, limit=WORDS_PER_DRILL)
        if not errors and not words:
            return []
        profile = await self._db.ensure_profile(user_id)

        error_tasks: list[dict[str, Any]] = []
        if errors:
            exercises, usage, model = await self._teacher.for_profile(profile).make_drill(
                profile, [error.description for error in errors]
            )
            await self._log_llm(user_id, usage, model)
            error_tasks = [
                {
                    **exercise,
                    "kind": "error",
                    "error_id": error.id,
                    "description": error.description,
                }
                for exercise, error in zip(exercises, errors)
            ]

        word_tasks: list[dict[str, Any]] = []
        if words:
            try:
                exercises, usage, model = await self._teacher.for_profile(profile).make_word_drill(
                    profile, [(w.word, w.meaning or "") for w in words]
                )
            except LLMError:
                # Слова — добавка к разбору ошибок. Если задания на них не
                # составились, тренировка всё равно должна состояться.
                if not error_tasks:
                    raise
                log.warning("Задания на слова не составились, оставляю только ошибки")
            else:
                await self._log_llm(user_id, usage, model)
                word_tasks = [
                    {**exercise, "kind": "word", "word_id": word.id, "word": word.word}
                    for exercise, word in zip(exercises, words)
                ]

        return _interleave(error_tasks, word_tasks)

    @metered
    async def check_drill_answer(
        self, user_id: int, exercise: dict[str, Any], student_answer: str
    ) -> tuple[bool, str]:
        profile = await self._db.ensure_profile(user_id)
        correct, feedback, usage, model = await self._teacher.for_profile(profile).check_drill(
            exercise.get("sentence", ""),
            exercise.get("answer", ""),
            student_answer,
            exercise.get("focus", ""),
        )
        await self._log_llm(user_id, usage, model)
        if exercise.get("word_id"):
            await self._db.record_word_drill_result(user_id, int(exercise["word_id"]), correct)
        elif exercise.get("error_id"):
            await self._db.record_drill_result(user_id, int(exercise["error_id"]), correct)
        if correct:
            for key in ("word_id", "error_id"):
                if exercise.get(key):
                    await game.award(self._db, user_id, self._config.timezone,
                                     "drill", f"{key}:{exercise[key]}")
                    break
        return correct, feedback

    # --- голос ----------------------------------------------------------

    @property
    def assesses_pronunciation(self) -> bool:
        return self._speech.assesses_pronunciation

    async def transcribe(self, wav_path: Path, user_id: int, duration: float) -> Assessment:
        assessment = await self._speech.assess(wav_path, duration)
        # Локальный Whisper бесплатен — пишем секунды, но не стоимость.
        cost = (
            stt_cost(duration, self._config.prices)
            if self._speech.stt_is_billable
            else 0.0
        )
        await self._db.add_usage(
            user_id, kind=STT, cost_usd=cost, audio_seconds=duration
        )
        return assessment

    async def voice_answer(
        self, user_id: int, text: str, workdir: Path, *, translation: str = "", tone: str = "neutral"
    ) -> Path | None:
        """Озвучить разговорную часть ответа. None — если озвучка не удалась."""
        text = (text or "").strip()
        if not text or not self._speech.can_speak:
            return None
        raw_path = workdir / f"answer{self._speech.tts_suffix}"
        ogg_path = workdir / "answer.ogg"
        try:
            profile = await self._db.ensure_profile(user_id)
            chars = await self._speech.synthesize(
                text, raw_path, translation=translation, tone=tone,
                voice_en=profile.voice_en, voice_ru=profile.voice_ru,
                speed=rules(profile.level).speed,
            )
            # Fish уже изменил темп до добавления русского перевода.
            tempo = 1.0 if self._speech.synthesizer_name == FISH else rules(profile.level).speed
            await to_ogg_opus(raw_path, ogg_path, self._config.ffmpeg_bin, speed=tempo)
        except (SpeechError, AudioError, OSError) as exc:
            log.error("Озвучка не удалась: %s", exc)
            return None
        cost = (
            tts_cost(chars, self._config.prices) if self._speech.tts_is_billable else 0.0
        )
        await self._db.add_usage(user_id, kind=TTS, cost_usd=cost, chars=chars)
        return ogg_path
