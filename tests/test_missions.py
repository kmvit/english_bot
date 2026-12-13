import asyncio
import json
from dataclasses import replace

import pytest
from aiohttp import web

from bot import game, missions
from bot.levels import rules
from bot.miniapp import create_app
from bot.parsing import TeacherReply
from bot.service import TeacherService
from tests.fakes import FakeSpeech
from tests.test_llm import build, completion
from tests.test_miniapp import request

TZ = "Europe/Moscow"


def test_cues_fit_beginner_level():
    for s in missions.LONDON:
        assert len(missions.LINES[s.key]) == len(s.steps)
        assert rules("A1").fits(s.opening)
        assert all(rules("A1").fits(line) for line, _ in missions.LINES[s.key])


async def finish(db, key, *, voice=False, hints=False):
    scene = missions.SCENES[key]
    item = next(i for i in (await missions.chapter(db, 1))["items"] if i["id"] == key)
    rev = item["revision"]
    if hints:
        hint = await missions.help_or_replay(db, 1, key, rev, "hint")
        assert hint == scene.steps[0][2]
        rev += 1
    for i, (_, _, line) in enumerate(scene.steps):
        run = await missions.load(db, 1, key, rev)
        assert run.step == i
        outcome = await missions.advance(db, run, line, line, TeacherReply("OK"), voice, TZ)
        rev += 1
    return rev, outcome


async def test_complete_chapter_once(db):
    initial = await missions.chapter(db, 1)
    assert [i["unlocked"] for i in initial["items"]] == [True,False,False,False,False]
    with pytest.raises(missions.MissionConflict):
        await missions.load(db, 1, "taxi", 0)
    for s in missions.LONDON:
        rev, outcome = await finish(db, s.key, voice=True)
        assert outcome == {"passed": True, "stars": 3, "bonus": s.xp}
        with pytest.raises(missions.MissionConflict):
            await missions.load(db, 1, s.key, rev)
    await db.close()
    await db.connect()
    chapter = await missions.chapter(db, 1)
    assert chapter["stars"] == 15 and chapter["passed"] == 5
    assert (await missions.chapter(db, 2))["passed"] == 0
    assert (await game.status(db, 1, TZ))["total"] == 290
    await missions.help_or_replay(db, 1, "passport", rev, "replay")
    _, outcome = await finish(db, "passport", hints=True)
    assert outcome["stars"] == 1 and outcome["bonus"] == 0
    assert (await missions.chapter(db, 1))["stars"] == 15
    assert (await game.status(db, 1, TZ))["total"] == 290


async def test_replay_improves_stars_and_keeps_next_unlocked(db):
    rev, result = await finish(db, "airport", hints=True)
    assert result["stars"] == 1
    await missions.help_or_replay(db, 1, "airport", rev, "replay")
    assert (await missions.chapter(db, 1))["items"][1]["unlocked"]
    _, result = await finish(db, "airport", voice=True)
    assert result["stars"] == 3
    assert (await game.status(db, 1, TZ))["total"] == 30


async def test_stale_request_and_failed_voice_do_not_win_star(db):
    attempts = [await missions.load(db, 1, "airport", 0) for _ in range(2)]
    results = await asyncio.gather(*(
        missions.advance(db, run, "I like coffee", "lost bag", TeacherReply("Sorry?"), True, TZ)
        for run in attempts
    ), return_exceptions=True)
    assert sum(isinstance(r, missions.MissionConflict) for r in results) == 1
    run = await missions.load(db, 1, "airport", 1)
    assert run.step == 0 and not run.voiced
    assert len(run.history) == 2
    with pytest.raises(missions.MissionConflict):
        await missions.help_or_replay(db, 1, "airport", 1, "replay")


@pytest.mark.parametrize("model", ["gemini", "gpt"])
async def test_app_mission_flow_without_chat_leak(config, db, model):
    cfg = replace(config, public_access=True)
    await db.ensure_profile(1)
    await db.update_profile(1, teacher_model=model, level="A1", voice_replies=False)
    await db.add_message(1, "user", "private ordinary conversation")
    answer = completion(json.dumps({
        "reply":"I can help. What colour is it?", "evidence":"bag is missing",
        "reply_ru":"Какого цвета сумка?", "tone":"curious",
    }))
    teacher, api = build(cfg, [answer])
    app = create_app(cfg, db, TeacherService(cfg, db, teacher, FakeSpeech()))
    headers = {"X-Mission":"airport", "X-Revision":"0"}
    with pytest.raises(web.HTTPConflict):
        await request(app, cfg, "/api/turn", b"skip", {**headers,"X-Mission":"passport"})
    with pytest.raises(web.HTTPForbidden):
        await request(app, cfg, "/api/opening", b'{"id":"taxi"}')
    result = await request(app, cfg, "/api/turn", b"My bag is missing", headers)
    assert result["mission"]["passed"]
    assert result["reward"]["gain"] >= 5
    assert result["london"]["items"][0]["step"] == 1
    assert "private ordinary conversation" not in str(api.calls)
    assert "London roleplay" in api.calls[0]["messages"][0]["content"]
    assert "evidence" in api.calls[0]["response_format"]["json_schema"]["schema"]["required"]
    assert len(await db.get_history(1,10)) == 1
    with pytest.raises(web.HTTPConflict):
        await request(app,cfg,"/api/turn",b"Replay",headers)
    other = await request(app,cfg,"/api/state",user=2)
    assert not other["london"]["items"][0]["history"]
    assert other["game"]["total"] == 0
    hint = await request(app,cfg,"/api/mission",b'{"id":"airport","revision":1,"action":"hint"}')
    assert "blue" in hint["hint"]
    assert hint["london"]["items"][0]["hinted"]
    assert len(api.calls)==1
