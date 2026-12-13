import asyncio
from dataclasses import replace
import hashlib
import hmac
import io
import json
import shutil
import time
import wave
from urllib.parse import urlencode

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from unittest.mock import AsyncMock

from bot.assessment import Assessment
from bot.miniapp import authenticate, create_app, dashboard, decode_voice
from bot.service import TeacherService
from tests.fakes import FakeSpeech, FakeTeacher


def signed(config, user=1, age=0):
    params = {"auth_date": str(int(time.time()) - age), "user": json.dumps(
        {"id": user, "first_name": "Test", "language_code": "ru"})}
    secret = hmac.digest(b"WebAppData", config.telegram_token.encode(), "sha256")
    check = "\n".join(f"{k}={params[k]}" for k in sorted(params))
    params["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    return urlencode(params)


def test_only_signed_recent_owner(config):
    assert authenticate(config, signed(config)).id == 1
    for bad in ("", signed(config, age=3602), signed(config, age=-100), signed(config)+"x"):
        with pytest.raises(web.HTTPUnauthorized):
            authenticate(config, bad)
    with pytest.raises(web.HTTPForbidden):
        authenticate(config, signed(config, user=10))


async def request(app, config, path, body=None, extra=None, auth=True, user=1):
    headers = {"Content-Type": "text/plain", **(extra or {})}
    if auth:
        headers["X-Telegram-Init-Data"] = signed(config, user=user)
    req = make_mocked_request("GET" if body is None else "POST", path, headers=headers, app=app)
    if body is not None:
        req.read = AsyncMock(return_value=body)
    app.freeze()
    response = await app._handle(req)
    assert response.headers["Cache-Control"] == "no-store"
    return json.loads(response.text)


async def test_miniapp_shares_profile_and_context(config, db):
    teacher = FakeTeacher()
    app = create_app(config, db, TeacherService(config, db, teacher, FakeSpeech()))
    with pytest.raises(web.HTTPUnauthorized):
        await request(app, config, "/api/state", auth=False)
    with pytest.raises(web.HTTPBadRequest):
        await request(app, config, "/api/settings", b'{"messages_total":777}')
    await request(app, config, "/api/settings", b'{"teacher_model":"gpt"}')
    await request(app, config, "/api/settings", b'{"voice_replies":false}')
    assert (await db.get_profile(1)).teacher_model == "gpt"
    result = await request(app, config, "/api/turn", b"I went alone", {"X-Practice": "trip"})
    assert result["student"] == "I went alone"
    assert not result["audio"]
    assert "on your own" in teacher.calls[0]["history"][-1]["content"]
    state = await request(app, config, "/api/state")
    assert len(state["history"]) == 3
    assert state["total"] == 1
    assert state["days"][-1]["count"] == 0
    assert len(state["days"]) == 7


def audio(seconds):
    f = io.BytesIO()
    with wave.open(f, "wb") as wav:
        wav.setparams((1, 2, 16000, 0, "NONE", "NONE"))
        wav.writeframes(bytes(32000 * seconds))
    return f.getvalue()


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg unavailable")
async def test_voice_progress_and_limits(config, db, tmp_path):
    speech = FakeSpeech(Assessment("hello there", fluency={"words": 2, "wpm": 120}))
    service = TeacherService(config, db, FakeTeacher(), speech)
    app = create_app(config, db, service)
    await db.ensure_profile(1)
    await db.update_profile(1, voice_replies=False)
    result = await request(app, config, "/api/turn", audio(1), {"Content-Type":"audio/wav"})
    assert result["student"] == "hello there"
    assert (await dashboard(db, 1, config))["days"][-1]["count"] == 1
    with pytest.raises(web.HTTPBadRequest):
        await decode_voice(audio(62), "audio/wav", tmp_path, config)
    with pytest.raises(web.HTTPUnsupportedMediaType):
        await decode_voice(b"bad", "text/html", tmp_path, config)


async def test_public_accounts_isolated(config, db):
    config = replace(config, public_access=True)
    teacher = FakeTeacher()
    app = create_app(config, db, TeacherService(config, db, teacher, FakeSpeech()))
    app.freeze()
    with pytest.raises(web.HTTPUnauthorized):
        await request(app, config, "/api/state", auth=False)
    with pytest.raises(web.HTTPUnauthorized):
        authenticate(config, signed(config, 2).replace("%3A+2", "%3A+1"))
    for user in [1, 2]:
        body = {"name": f"Student {user}", "level": "A1" if user == 1 else "C1",
                "interests": f"Topic {user}"}
        await request(app, config, "/api/account", json.dumps(body).encode(), user=user)
        await request(app, config, "/api/settings", b'{"voice_replies":false}', user=user)
        await db.add_words(user, [(f"word{user}", "meaning", "example")])
        await db.record_errors(user, [("grammar", f"error{user}")])
        await db.add_pronunciation(user, {}, 2, {"wpm": user * 50})
    await request(app, config, "/api/settings", b'{"teacher_model":"gpt"}', user=2)
    for user in [1, 2]:
        await request(app, config, "/api/turn", f"Phrase {user}".encode(), user=user)
        assert teacher.calls[-1]["history"] == []
        assert teacher.calls[-1]["known_words"] == [f"word{user}"]
    with pytest.raises(web.HTTPBadRequest):
        await request(app, config, "/api/account", json.dumps(dict(body, user_id=1)).encode(), user=2)
    with pytest.raises(web.HTTPBadRequest):
        await request(app, config, "/api/settings", b'{"user_id":1}', user=2)
    await db.close()
    await db.connect()
    for user in [1, 2]:
        s = await request(app, config, "/api/state", user=user)
        assert s["name"] == f"Student {user}" and s["interests"] == f"Topic {user}"
        assert s["level"] == ("A1" if user == 1 else "C1")
        assert s["model"] == ("gemini" if user == 1 else "gpt")
        assert s["total"] == 1 and len(s["history"]) == 2
        assert s["history"][0]["content"] == f"Phrase {user}"
        assert s["words"] == [{"word": f"word{user}", "meaning": "meaning"}]
        assert s["errors"] == [{"text": f"error{user}", "count": 1}]
        assert s["wpm"] == user * 50
    empty = await request(app, config, "/api/state", user=3)
    assert not empty["history"] and not empty["words"] and not empty["errors"]


async def test_parallel_accounts_and_duplicate_turn(config, db):
    config = replace(config, public_access=True)
    teacher = FakeTeacher()
    original = teacher.reply
    started, release = asyncio.Event(), asyncio.Event()

    async def stalled(profile, *args, **kwargs):
        if profile.user_id == 1:
            started.set()
            await release.wait()
        return await original(profile, *args, **kwargs)

    teacher.reply = stalled
    app = create_app(config, db, TeacherService(config, db, teacher, FakeSpeech()))
    for uid in (1, 2):
        await db.ensure_profile(uid)
        await db.update_profile(uid, voice_replies=False)
    pending = asyncio.create_task(request(app, config, "/api/turn", b"first"))
    try:
        await asyncio.wait_for(started.wait(), 2)
        with pytest.raises(web.HTTPTooManyRequests):
            await request(app, config, "/api/turn", b"duplicate")
        res = await asyncio.wait_for(request(app, config, "/api/turn", b"second", user=2), 2)
        assert res["student"] == "second"
    finally:
        release.set()
        await pending
