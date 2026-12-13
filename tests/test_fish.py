from dataclasses import replace
import json

import httpx
import pytest

from bot.parsing import parse_teacher_reply
from bot.service import TeacherService
from bot.speech import SpeechError, build_speech
from tests.fakes import FakeTeacher


@pytest.fixture
def fish(config, monkeypatch):
    cfg = replace(config, tts_backend="fish", fish_api_key="test-fish-secret")
    requests = []

    async def post(client, url, *, json):
        assert url == "https://api.fish.audio/v1/tts"
        assert client.headers["model"] == "s3-pro-free"
        assert client.headers["Authorization"] == "Bearer test-fish-secret"
        requests.append(json)
        code = 429 if "fail" in json["text"] else 200
        return httpx.Response(code, content=b"audio", request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    return cfg, build_speech(cfg), requests


def test_fish_without_key(config):
    assert not build_speech(replace(config, tts_backend="fish")).can_speak


@pytest.mark.parametrize("translate", [True, False])
async def test_context_and_translation(fish, db, tmp_path, monkeypatch, translate):
    cfg, speech, requests = fish
    assert "test-fish-secret" not in repr(cfg)
    assert not speech.tts_is_billable
    await db.ensure_profile(1)
    await db.update_profile(1, translate_replies=translate)
    reply = parse_teacher_reply(json.dumps(dict(reply="Really?", reply_ru="Правда?", tone="curious")))
    service = TeacherService(cfg, db, FakeTeacher(reply), speech)
    turn = await service.handle_turn(1, "I did it!", "I did it!")
    assert "curious" not in turn.text

    async def convert(binary, args):
        assert ("-filter_complex" in args) == translate

    monkeypatch.setattr("bot.speech.fish._run_ffmpeg", convert)
    count = await speech.synthesize(turn.spoken_text, tmp_path / "test.wav",
                                    tone=turn.tone, translation=turn.spoken_translation)
    assert count == len("Really?") + (len("Правда?") if translate else 0)
    expected = {cfg.fish_voice_en: "[curious] Really?"}
    if translate:
        expected[cfg.fish_voice_ru] = "[curious] Правда?"
    assert {q["reference_id"]: q["text"] for q in requests} == expected


async def test_russian_and_untrusted_tone(fish, tmp_path, monkeypatch):
    cfg, speech, requests = fish

    async def convert(binary, args):
        assert "-filter_complex" not in args

    monkeypatch.setattr("bot.speech.fish._run_ffmpeg", convert)
    reply = parse_teacher_reply('{"reply":"Привет!", "tone":"[shout]"}')
    assert reply.tone == "neutral"
    await speech.synthesize(reply.reply, tmp_path / "test.wav", tone=reply.tone)
    assert requests[0]["reference_id"] == cfg.fish_voice_ru
    assert requests[0]["text"] == "Привет!"


async def test_fish_errors(fish, tmp_path, monkeypatch):
    _, speech, _ = fish

    async def convert(binary, args):
        assert args.count("-i") == 1

    monkeypatch.setattr("bot.speech.fish._run_ffmpeg", convert)
    path = tmp_path / "test.wav"
    assert await speech.synthesize("Hello", path, translation="fail") == 5
    with pytest.raises(SpeechError, match="429"):
        await speech.synthesize("fail", path)


async def test_voice_only_returns_text_when_fish_is_down(monkeypatch):
    from contextlib import nullcontext
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from bot.handlers.chat import _reply_turn
    from bot.service import TurnResult

    monkeypatch.setattr("bot.handlers.chat.ChatActionSender", SimpleNamespace(
        typing=lambda **kwargs: nullcontext(),
        record_voice=lambda **kwargs: nullcontext(),
    ))
    turn = TurnResult(text="", spoken_text="You & me?", voice_enabled=True,
                      voice_only=True, spoken_translation="Ты и я?", tone="curious")
    service = SimpleNamespace(handle_turn=AsyncMock(return_value=turn),
                              voice_answer=AsyncMock(return_value=None))
    message = SimpleNamespace(bot=None, chat=SimpleNamespace(id=1), answer=AsyncMock())
    await _reply_turn(message, service, "Hi", "Hi", user_id=1)
    assert service.voice_answer.await_args.kwargs == {"translation": "Ты и я?", "tone": "curious"}
    message.answer.assert_awaited_once_with("You &amp; me?\n\n🇷🇺 Ты и я?")


async def test_fish_uses_selected_voice_pair(fish, tmp_path, monkeypatch):
    from unittest.mock import AsyncMock
    from bot.companions import EN_VOICES, RU_VOICES
    cfg, speech, requests = fish
    monkeypatch.setattr("bot.speech.fish._run_ffmpeg", AsyncMock())
    await speech.synthesize("Hello", tmp_path / "pair.wav", translation="Привет",
                            voice_en="alex", voice_ru="egor")
    assert {q["reference_id"] for q in requests} == {EN_VOICES["alex"][1], RU_VOICES["egor"][1]}
    await speech.synthesize("Hello", tmp_path / "default.wav")
    assert requests[-1]["reference_id"] == cfg.fish_voice_en
