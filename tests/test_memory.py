import json
from dataclasses import replace
from datetime import date, timedelta

import pytest
from aiohttp import web

from bot import memory, missions
from bot.miniapp import create_app
from bot.service import TeacherService
from tests.fakes import FakeSpeech, FakeTeacher
from tests.test_llm import build, completion
from tests.test_miniapp import request

TZ = "Europe/Moscow"
PLAN = "I have an interview tomorrow."


async def enable(db, uid=1):
    await db.ensure_profile(uid)
    await memory.change(db, uid, TZ, {"enabled": True})
    return await memory.load(db, uid, TZ)


async def say(db, text, kind="interest", **kwargs):
    f = await memory.load(db, 1, TZ)
    await memory.record(db, 1, TZ, f, text, dict(kind=kind, quote=text, **kwargs))
    return await memory.load(db, 1, TZ)


@pytest.mark.parametrize("model", ["gemini", "gpt"])
async def test_real_request_and_later_follow_up(db, config, monkeypatch, model, tmp_path):
    day = date(2026, 12, 31)
    monkeypatch.setattr(memory, "today", lambda tz: day)
    await enable(db)
    await db.update_profile(1, teacher_model=model, level="B1", partner_name="Alex", tutor_style="casual")
    teacher, api = build(config, [
        completion(json.dumps(dict(reply="What role?", transcript=PLAN,
                                   memory=dict(kind="plan", quote=PLAN, replaces=0, used=0)))),
        completion(json.dumps(dict(reply="How did the interview go?",
                                   memory=dict(kind="none", quote="", replaces=0, used=2)))),
    ])
    service = TeacherService(replace(config, history_limit=20), db, teacher, FakeSpeech())
    if model == "gemini":
        wav = tmp_path / "test.wav"
        wav.write_bytes(b"mock")
        await service.handle_turn(1, "", "", wav_path=wav, duration=3)
    else:
        await service.handle_turn(1, PLAN, PLAN)
    assert "memory" in api.calls[0]["response_format"]["json_schema"]["schema"]["required"]
    for _ in range(25):
        await db.add_message(1, "user", "Other topic")
    day += timedelta(days=2)
    await service.handle_turn(1, "Hello", "Hello")
    messages = api.calls[1]["messages"]
    assert PLAN not in str(messages[2:])
    profile = messages[1]["content"]
    assert PLAN in profile and "Alex" in profile and "B1" in profile
    assert "due=2027-01-01" in profile and "ask how it went" in profile
    assert PLAN not in (await memory.load(db, 1, TZ)).context()
    await service.handle_turn(2, "Hi", "Hi")
    assert PLAN not in str(api.calls[-1])
    assert "memory" not in api.calls[-1]["response_format"]["json_schema"]["schema"]["properties"]


async def test_control_and_history_boundary(config, db):
    cfg = replace(config, public_access=True)
    teacher = FakeTeacher()
    service = TeacherService(cfg, db, teacher, FakeSpeech())
    app = create_app(cfg, db, service)

    async def post(user=1, **body):
        return (await request(app, cfg, "/api/memory", json.dumps(body).encode(), user=user))["friendship"]

    assert (await post(enabled=True))["enabled"]
    note = (await say(db, PLAN, "plan")).notes[0]
    await db.add_message(1, "user", PLAN)
    await post(2, enabled=True)
    for bad in (dict(id=note["id"]), dict(user_id=1, enabled=False), dict(enabled=1), dict(id=True)):
        with pytest.raises(web.HTTPBadRequest):
            await post(2, **bad)
    new = await post(id=note["id"], text="I have an exam tomorrow.")
    assert len(new["notes"]) == 1
    await service.handle_turn(1, "Hi", "Hi")
    assert PLAN not in str(teacher.calls)
    assert "exam" in teacher.calls[0]["friendship"].context()
    assert not (await post(id=new["notes"][0]["id"]))["notes"]
    await service.daily_question(1)
    assert "exam" not in str(teacher.plain_calls) and PLAN not in str(teacher.plain_calls)
    assert PLAN in str(await db.get_history(1, 10))
    await say(db, "I love chess.")
    assert not (await post(action="clear"))["notes"]
    before = await say(db, "I love music.")
    assert not (await post(enabled=False))["notes"]
    await post(enabled=True)
    await db.add_message(1, "assistant", "Do you still love music?")
    await memory.record(db, 1, TZ, before, PLAN, dict(kind="plan", quote=PLAN))
    assert not (await memory.load(db, 1, TZ)).notes
    await service.handle_turn(1, "Hi", "Hi")
    assert not teacher.calls[-1]["history"]


@pytest.mark.parametrize("text,quote", [
    ("Hi", PLAN), ("I do not like tea.", "I like tea."), ("I love tea?", "I love tea?"),
    ("My phone is 12345678.", "My phone is 12345678."), ("Hi", None),
    ("Imagine I am in London.", "Imagine I am in London."),
    ("Don't save this. I love tea.", "I love tea."),
])
async def test_untrusted_or_private_extraction(db, text, quote):
    f = await enable(db)
    await memory.record(db, 1, TZ, f, text, dict(kind="interest", quote=quote))
    assert not (await memory.load(db, 1, TZ)).notes


async def test_expiry_duplicate_replacement_and_relationship(db, monkeypatch):
    day = date(2026, 10, 1)
    monkeypatch.setattr(memory, "today", lambda tz: day)
    await enable(db)
    await say(db, PLAN, "plan")
    f = await say(db, PLAN, "plan")
    assert len(f.notes) == 1
    assert memory.due_date("on 2026-10-04", day) == date(2026, 10, 4)
    f = await say(db, "I got the job.", "event", replaces=f.notes[0]["id"])
    assert len(f.notes) == 1 and PLAN not in f.context()
    await say(db, "I like sailing.")
    await say(db, "I travel on 2026-10-04.", "plan")
    assert len((await memory.load(db, 1, TZ)).notes) == 3
    for _ in range(55):
        f = await say(db, "Hello", "none")
    assert f.stage == 0
    for d in range(1, 12):
        day += timedelta(days=1)
        f = await say(db, "Hello", "none")
        assert f.stage == (1 if d < 4 else 2 if d < 11 else 3)
    assert len(f.notes) == 2 and "inside jokes" in f.context()
    day += timedelta(days=50)
    assert len((await memory.load(db, 1, TZ)).notes) == 1
    day += timedelta(days=180)
    assert not (await memory.load(db, 1, TZ)).notes


async def test_mission_practice_and_daily_are_separate(db, config, monkeypatch):
    day = date(2026, 10, 1)
    monkeypatch.setattr(memory, "today", lambda tz: day)
    await enable(db)
    await say(db, PLAN, "plan")
    teacher, api = build(config, [completion(json.dumps(dict(
        reply="What colour?", evidence="bag", memory=dict(kind="event", quote="I lost my bag.")
    )))])
    service = TeacherService(config, db, teacher, FakeSpeech())
    run = await missions.load(db, 1, "airport", 0)
    await service.handle_turn(1, "I lost my bag.", "I lost my bag.", mission=run)
    await service.handle_turn(1, "Great", "Great", prompt="How did it go?")
    assert PLAN not in str(api.calls)
    day += timedelta(days=2)
    api.script.append(completion("Hi! How was the interview?"))
    assert await service.daily_question(1) == "Hi! How was the interview?"
    assert PLAN in str(api.calls[-1]) and "I lost my bag" not in str(api.calls[-1])
    f = await memory.load(db, 1, TZ)
    assert f.turns == 1 and len(f.notes) == 1 and not f.selected()


async def test_bound_and_relevance(db):
    await enable(db)
    for i in range(25):
        f = await say(db, f"I enjoy hobby{i}.")
    assert len(f.notes) == memory.MAX_NOTES
    assert "hobby0." not in str(f.notes)
    assert "hobby1." not in f.context()
    f.topic = "Can we talk about hobby1?"
    assert "hobby1." in f.context()
    f = await say(db, "I plan to travel on 9999-12-31.", "plan")
    assert not any(n["kind"] == "plan" for n in f.notes)
