import json
import shutil
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from bot.audio import wav_duration
from bot.db import Profile, month_start
from bot.levels import LEVELS, guidance, rules
from bot.llm import LLMError
from bot.parsing import TeacherReply
from bot.prompts import build_system_messages
from bot.service import TeacherService
from bot.speech import build_speech
from tests.fakes import FakeSpeech, FakeTeacher
from tests.test_llm import build, completion


@pytest.mark.parametrize("level,cap,speed", [
    ("A1", 10, .78), ("A2", 18, .85), ("B1", 30, .92), ("B2", 45, .97), ("C1", None, 1),
])
def test_level_guide_and_limits(level, cap, speed):
    spec = rules(level)
    assert spec.speed == speed
    if cap:
        assert not spec.fits("word " * (cap + 1))
        assert spec.fits("I drink tea. " * (cap // 3))
    else:
        assert spec.fits("word " * 100)
    for model in (True, False):
        messages = build_system_messages(
            Profile(1, level=level, tutor_style="custom", custom_style="Use irony"), gemini=model
        )
        assert guidance(level) in messages[1]["content"]
        assert "Use irony" in messages[1]["content"]


def test_a1_constructions():
    assert rules("A1").fits("Damn! What's your dog's name?")
    assert not rules("A1").fits("I'm old enough to know better.")
    assert not rules("A1").fits("Why? Are you really sure?")
    assert not rules("A1").fits("Can you tell me more about your day?")
    assert rules("A2").fits("Can you tell me more about your day?")


@pytest.mark.parametrize("model", ["gemini", "gpt"])
async def test_retry_before_saving_and_speaking(config, db, model):
    await db.ensure_profile(1)
    await db.update_profile(1, teacher_model=model, level="A1", tutor_style="savage")
    first = dict(reply="Although it's late, we could go somewhere if you want to.",
                 reply_ru="Старый перевод", transcript="Hi", tone="amused",
                 corrections=[dict(original="Hi", corrected="Hello", note="test")],
                 new_words=[dict(word="although", meaning="хотя", example="Although")])
    second = dict(reply="Damn, it's late! Are you tired?", reply_ru="Чёрт, уже поздно! Ты устал?")
    teacher, calls = build(config, [completion(json.dumps(item)) for item in (first, second)])
    service = TeacherService(config, db, teacher, FakeSpeech())
    turn = await service.handle_turn(1, "Hi", "Hi")
    assert len(calls.calls) == 2
    assert "English level A1" in calls.calls[1]["messages"][0]["content"]
    assert "sarcastic" in calls.calls[1]["messages"][0]["content"]
    assert turn.spoken_text == second["reply"] and turn.spoken_translation == second["reply_ru"]
    assert turn.tone == "amused" and "Hello" in turn.feedback
    assert (await db.get_history(1, 3))[-1]["content"] == second["reply"]
    assert not await db.recent_words(1)
    assert (await db.usage_since(1, month_start()))[0]["calls"] == 2
    assert (await db.get_profile(1)).messages_total == 1


async def test_retry_failure_stays_short(config, db):
    await db.ensure_profile(1)
    await db.update_profile(1, level="A1", translate_replies=False)
    teacher = FakeTeacher(TeacherReply(reply="too long " * 10))
    teacher.simplify = AsyncMock(side_effect=LLMError("unavailable"))
    service = TeacherService(config, db, teacher, FakeSpeech())
    turn = await service.handle_turn(1, "Hi", "Hi")
    assert rules("A1").fits(turn.spoken_text) and not turn.spoken_translation


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg unavailable")
async def test_real_audio_tempo_without_slowing_translation(config, tmp_path, monkeypatch):
    speech = build_speech(replace(config, tts_backend="fish", fish_api_key="test"))
    folder = Path(__file__).parents[1] / "bot" / "web"

    async def part(self, client, text, voice, tone):
        return (folder / ("sarah.mp3" if text=="Hello" else "kira.mp3")).read_bytes()

    monkeypatch.setattr("bot.speech.fish.FishSynthesizer._part", part)
    path = tmp_path / "test.wav"
    await speech.synthesize("Привет", path)
    ru = wav_duration(path)
    await speech.synthesize("Hello", path)
    en = wav_duration(path)
    for level, spec in LEVELS.items():
        await speech.synthesize("Hello", path, speed=spec.speed)
        slow = wav_duration(path)
        await speech.synthesize("Hello", path, speed=spec.speed, translation="Привет")
        delta = wav_duration(path) - slow
        print(level, round(slow, 2), round(delta, 2))
        assert slow == pytest.approx(en / spec.speed, abs=.07)
        assert delta == pytest.approx(ru + .55, abs=.06)
