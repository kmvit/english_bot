import base64
import json
from unittest.mock import AsyncMock

import pytest

from bot.assessment import Assessment
from bot.db import Database, month_start
from bot.service import TeacherService, NoSpeech
from .fakes import FakeSpeech
from .test_llm import api_error, build, completion


def answer(**changes):
    payload = dict(
        transcript="Yesterday I go to a park", reply="Who went with you?",
        reply_ru="Кто с тобой ходил?", tone="curious",
        pronunciation=[], corrections=[], new_errors=[], new_words=[], expand="",
    )
    return completion(json.dumps({**payload, **changes}))


async def test_audio_default_and_switch(config, db, tmp_path):
    voice = tmp_path / "voice.wav"
    voice.write_bytes(b"test waveform")
    db_profile = await db.ensure_profile(1)
    assert db_profile.teacher_model == "gemini"
    teacher, api = build(config, [answer(), answer(), answer()])
    speech = FakeSpeech(Assessment("My friend"), billable=False)
    speech.assess = AsyncMock(wraps=speech.assess)
    service = TeacherService(config, db, teacher, speech)
    turn = await service.handle_turn(1, "", "", wav_path=voice, duration=3)
    speech.assess.assert_not_called()
    assert turn.spoken_translation == "Кто с тобой ходил?"
    assert turn.tone == "curious"
    req = api.calls[0]
    assert req["model"] == config.gemini_model
    assert req["extra_body"]["reasoning"] == {"effort": "minimal"}
    assert "transcript" in req["response_format"]["json_schema"]["schema"]["required"]
    assert "Transcribe the recording verbatim" in req["messages"][0]["content"]
    audio = req["messages"][-1]["content"][1]["input_audio"]
    assert base64.b64decode(audio["data"]) == voice.read_bytes()
    assert (await db.fluency_progress(1, 7)).wpm == 120
    await db.update_profile(1, teacher_model="gpt")
    await service.handle_turn(1, "", "", wav_path=voice, duration=1)
    speech.assess.assert_awaited_once()
    assert api.calls[1]["model"] == config.llm_model
    assert "Yesterday I go to a park" in str(api.calls[1]["messages"])
    assert "input_audio" not in str(api.calls[1])
    assert "transcript" not in api.calls[1]["response_format"]["json_schema"]["schema"]["required"]
    assert [r["content"] for r in (await db.get_history(1, 5))[::2]] == [
        "Yesterday I go to a park", "My friend",
    ]
    await db.close()
    await db.connect()
    assert (await db.get_profile(1)).teacher_model == "gpt"


@pytest.mark.parametrize("failure", [api_error(429), api_error(400), completion("bad json"),
                                     answer(transcript=""), answer(reply="")])
async def test_gemini_voice_failure_retries_without_audio(config, db, tmp_path, failure):
    voice = tmp_path / "v.wav"
    voice.write_bytes(b"voice")
    teacher, api = build(config, [failure, answer()])
    service = TeacherService(config, db, teacher, FakeSpeech(Assessment("Actual speech")))
    await service.handle_turn(1, "", "", wav_path=voice, duration=1)
    assert [c["model"] for c in api.calls] == [config.gemini_model, config.llm_model]
    assert "Actual speech" in api.calls[1]["messages"][-1]["content"]
    assert "input_audio" not in str(api.calls[1])
    assert (await db.get_profile(1)).messages_total == 1
    assert (await db.get_profile(1)).teacher_model == "gemini"
    assert len(await db.get_history(1, 10)) == 2
    rows = {r["kind"]: r for r in await db.usage_since(1, month_start())}
    assert rows["stt"]["seconds"] == 1
    assert rows["llm"]["calls"] == (1 if isinstance(failure, Exception) else 2)


async def test_silence_no_history(config, db, tmp_path):
    voice = tmp_path / "v.wav"
    voice.write_bytes(b"silence")
    teacher, api = build(config, [answer(transcript="", reply="")])
    service = TeacherService(config, db, teacher, FakeSpeech(Assessment("")))
    with pytest.raises(NoSpeech):
        await service.handle_turn(1, "", "", wav_path=voice, duration=1)
    assert await db.get_history(1, 10) == []
    assert len(api.calls) == 1


async def test_gemini_guards_and_text_fallback(config, db):
    teacher, api = build(config, [answer(
        corrections=[
            dict(original="He did not", corrected="He didn't", note="style"),
            dict(original="Now", corrected="now.", note="case"),
            dict(original="Old message", corrected="older", note="history"),
        ],
        pronunciation=[dict(word="now", phoneme="n", tip="wrong", example="no")],
        new_errors=[dict(type="grammar", description="false alarm")],
        expand="Too short",
    ), api_error(500), answer()])
    service = TeacherService(config, db, teacher, FakeSpeech())
    await db.ensure_profile(1)
    await db.update_profile(1, translate_replies=False, tutor_style="casual")
    line = "He did not come back now"
    turn = await service.handle_turn(1, line, line)
    assert turn.text == "Who went with you?"
    assert not turn.spoken_translation
    assert await db.top_errors(1, limit=5) == []
    assert "How you talk" in api.calls[0]["messages"][0]["content"]
    await service.handle_turn(1, "Hi", "Hi")
    assert [r["model"] for r in api.calls] == [config.gemini_model]*2 + [config.llm_model]


async def test_selection_for_helpers(config, db):
    teacher, api = build(config, [completion("Да"), completion("Нет")])
    service = TeacherService(config, db, teacher, FakeSpeech())
    await service.translate_reply(1, "Yes")
    await db.update_profile(1, teacher_model="gpt")
    await service.translate_reply(1, "No")
    assert [r["model"] for r in api.calls] == [config.gemini_model, config.llm_model]


async def test_existing_profile_migrates_to_gemini(tmp_path):
    import sqlite3
    from bot.db import SCHEMA

    path = tmp_path / "old.db"
    with sqlite3.connect(path) as old:
        old.executescript(SCHEMA)
        old.execute(
            "INSERT INTO profile(user_id, level, messages_total, created_at, updated_at) "
            "VALUES (1, 'B1', 17, 'old', 'old')"
        )
    db = Database(path)
    await db.connect()
    try:
        p = await db.get_profile(1)
        assert (p.teacher_model, p.level, p.messages_total) == ("gemini", "B1", 17)
    finally:
        await db.close()


async def test_gemini_voice_feedback_and_context(config, db, tmp_path):
    teacher, api = build(config, [answer(
        transcript="I sink about it",
        corrections=[dict(original="sink", corrected="think", note="Проверь звук")],
        pronunciation=[
            dict(word="ghost", phoneme="g", tip="old", example="go"),
            dict(word="sink", phoneme="θ", tip="Проверь звук", example="three"),
        ],
    )])
    await db.ensure_profile(1)
    await db.update_profile(1, tutor_style="savage")
    await db.add_message(1, "assistant", "What do you think about?")
    voice = tmp_path / "test.wav"
    voice.write_bytes(b"synthetic test")
    turn = await TeacherService(config, db, teacher, FakeSpeech()).handle_turn(
        1, "", "", wav_path=voice, duration=2,
    )
    assert "three" in turn.text and "ghost" not in turn.text
    assert "When he gets it wrong" in api.calls[0]["messages"][0]["content"]
    assert api.calls[0]["messages"][-2]["content"] == "What do you think about?"
