import json
from dataclasses import replace
from unittest.mock import AsyncMock

import pytest
from aiohttp import web

from bot.companions import EN_VOICES, RU_VOICES, CHARACTERS
from bot.miniapp import WEB, create_app
from bot.service import TeacherService
from bot.prompts import build_system_messages
from bot.db import Profile
from tests.fakes import FakeTeacher, FakeSpeech
from tests.test_miniapp import request


async def test_custom_partner_is_personal_and_persistent(config, db):
    cfg = replace(config, public_access=True)
    app = create_app(cfg, db, TeacherService(cfg, db, FakeTeacher(), FakeSpeech()))
    choice = dict(name="Max", en="ethan", ru="egor", style="custom", custom="Короткие шутки")
    await request(app, cfg, "/api/partner", json.dumps(choice).encode(), user=2)
    await db.close()
    await db.connect()
    user = await request(app, cfg, "/api/state", user=2)
    assert user["style"] == "custom"
    assert user["partner"] == {k:v for k,v in choice.items() if k != "style"}
    for gemini in [True, False]:
        system, profile = build_system_messages(await db.get_profile(2), gemini=gemini)
        assert "Sarah" not in system["content"]
        assert "Max" in profile["content"] and "Короткие шутки" in profile["content"]
    other = await request(app, cfg, "/api/state", user=1)
    assert other["style"] == "neutral"
    assert other["partner"] == dict(name="", custom="", en="sarah", ru="kira")
    for invalid in [dict(user_id=1), dict(custom=" "), dict(en="unknown"), dict(ru="alex"),
                    dict(custom="X"*301), dict(name=123), dict(style="missing")]:
        with pytest.raises(web.HTTPBadRequest):
            await request(app, cfg, "/api/partner", json.dumps({**choice, **invalid}).encode(), user=2)
    assert (await db.get_profile(2)).voice_en == "ethan"


@pytest.mark.parametrize("style", CHARACTERS)
def test_style_has_its_own_role(style):
    from bot.prompts import STYLE_ROLES
    assert build_system_messages(Profile(1, tutor_style=style))[0]["content"].startswith(STYLE_ROLES[style])


def test_all_voice_examples_available():
    library = json.loads((WEB / "samples/waves.json").read_text())
    assert set(library) == set(EN_VOICES) | set(RU_VOICES)
    for voice, examples in library.items():
        assert set(examples) == (set(CHARACTERS) - {"custom"}) | {"trip", "peak"}
        for item in examples.values():
            assert (WEB / item["src"].lstrip("/")).stat().st_size > 4500
            if voice in EN_VOICES:
                assert len(item["bars"]) == 62


async def test_voice_selection_reaches_synthesizer(config, db, tmp_path, monkeypatch):
    speech = FakeSpeech()
    speech.synthesize = AsyncMock(return_value=4)
    monkeypatch.setattr("bot.service.to_ogg_opus", AsyncMock())
    await db.ensure_profile(1)
    await db.update_profile(1, voice_en="emma", voice_ru="egor")
    service = TeacherService(config, db, FakeTeacher(), speech)
    await service.voice_answer(1, "Hi", tmp_path, translation="Привет")
    assert speech.synthesize.await_args.kwargs == dict(
        translation="Привет", tone="neutral", voice_en="emma", voice_ru="egor", speed=0.85
    )
