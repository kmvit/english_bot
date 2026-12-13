import asyncio
import json
from dataclasses import replace
from datetime import datetime, timezone, timedelta

import pytest
from aiohttp import web

from bot import game, missions, passport
from bot.db import utc_now
from bot.miniapp import create_app
from bot.service import TeacherService
from .fakes import FakeSpeech, FakeTeacher
from .test_miniapp import request
from .test_missions import finish

TZ = "Europe/Moscow"
NOW = datetime(2026, 12, 13, 12, tzinfo=timezone.utc)


async def book(db, uid=1, now=NOW):
    progress = await game.status(db, uid, TZ, now)
    return await passport.collect(db, uid, progress)


async def day_done(db, now=NOW):
    await db.ensure_profile(1)
    await db.add_words(1, [("tea", "чай", "Tea?")])
    word = (await game.status(db, 1, TZ, now))["focus"][0]["word"]
    await game.award(db, 1, TZ, "voice", "I like " + word, now)
    await game.award(db, 1, TZ, "text", "Where are you", now)
    await game.award(db, 1, TZ, "text", "Good morning", now)


async def test_chest_and_badges_read_many_times(db):
    await day_done(db)
    results = await asyncio.gather(*(book(db) for _ in range(8)))
    assert all(r["balance"] == 25 for r in results)
    earned = [b["key"] for b in results[0]["badges"] if b["day"]]
    assert earned == ["hello", "mic", "daily"]
    await db.clear_history(1)
    await db.close()
    await db.connect()
    assert (await book(db))["balance"] == 25
    assert (await book(db, 2))["balance"] == 0
    await day_done(db, NOW+game.DAY)
    later = await book(db, now=NOW+game.DAY)
    assert later["balance"] == 30
    assert sum(e["event"].startswith("chest:") for e in later["ledger"]) == 2


async def test_balance_cannot_be_overdrawn(db):
    await book(db)
    with pytest.raises(passport.Unavailable):
        await passport.spend(db, 1, "sea", TZ, NOW)
    await day_done(db)
    await book(db)
    await asyncio.gather(*(passport.spend(db, 1, "sea", TZ, NOW) for _ in range(6)))
    state = await book(db)
    assert state["balance"] == 10 and state["cover"] == "sea"
    await passport.spend(db, 1, "pine", TZ, NOW)
    await passport.spend(db, 1, "sea", TZ, NOW)
    assert (await book(db))["balance"] == 10
    assert (await book(db, 2))["cover"] == "pine"
    with pytest.raises(passport.Unavailable):
        await passport.spend(db, 2, "sea", TZ, NOW)


async def test_cannot_restore_when_yesterday_was_active(db):
    for i in range(3):
        await day_done(db, NOW-timedelta(days=i))
    before = await book(db)
    assert before["balance"] == 50
    result = await asyncio.gather(
        passport.spend(db, 1, "red", TZ, NOW),
        passport.spend(db, 1, "restore", TZ, NOW),
        return_exceptions=True,
    )
    assert isinstance(result[1], passport.Unavailable)
    assert (await book(db))["balance"] == 15


async def test_two_different_purchases_compete_for_funds(db):
    for i in [3, 2, 0]:
        await day_done(db, NOW-timedelta(days=i))
    g = await game.status(db, 1, TZ, NOW)
    assert g["canRestore"] and g["streak"] == 1
    assert (await book(db))["balance"] == 35
    result = await asyncio.gather(
        passport.spend(db, 1, "red", TZ, NOW),
        passport.spend(db, 1, "restore", TZ, NOW),
        return_exceptions=True,
    )
    assert sum(isinstance(x, passport.Unavailable) for x in result) == 1
    assert (await book(db))["balance"] >= 0


async def test_restore_keeps_xp_and_breaks_after_a_new_gap(db):
    for i in [3, 2, 0]:
        await day_done(db, NOW-timedelta(days=i))
    await book(db)
    before = await game.status(db, 1, TZ, NOW)
    await passport.spend(db, 1, "restore", TZ, NOW)
    with pytest.raises(passport.Unavailable):
        await passport.spend(db, 1, "restore", TZ, NOW)
    after = await game.status(db, 1, TZ, NOW)
    assert after["total"] == before["total"]
    assert after["streak"] == after["best"] == 4
    assert not after["canRestore"]
    assert after["week"][-2]["restored"] and after["week"][-2]["xp"] == 0
    assert (await book(db))["balance"] == 20  # 35 - 30 + 15 за серию
    later = await game.status(db, 1, TZ, NOW+timedelta(days=2))
    assert later["streak"] == 0 and later["best"] == 4


async def test_london_stamp_and_replay(db):
    for scene in missions.LONDON:
        rev, _ = await finish(db, scene.key, voice=True)
    state = await book(db, now=utc_now())
    assert state["londonDay"] and len(state["stamps"]) == 5
    assert all(item["stars"] == 3 for item in state["stamps"])
    assert state["balance"] == 58+10+15+30+50
    await missions.help_or_replay(db, 1, "passport", rev, "replay")
    assert (await book(db, now=utc_now()))["londonDay"] == state["londonDay"]
    await finish(db, "passport")
    assert (await book(db, now=utc_now()))["balance"] == state["balance"]


async def test_shop_only_accepts_catalogue_items(config, db):
    cfg = replace(config, public_access=True)
    app = create_app(cfg, db, TeacherService(cfg, db, FakeTeacher(), FakeSpeech()))
    with pytest.raises(web.HTTPUnauthorized):
        await request(app, cfg, "/api/shop", b'{"item":"red"}', auth=False)
    for payload in [{"item":"red","price":0},{"item":"red","uid":1},{"item":"unknown"},{"item":42}]:
        with pytest.raises(web.HTTPBadRequest):
            await request(app, cfg, "/api/shop", json.dumps(payload).encode())
    with pytest.raises(web.HTTPConflict):
        await request(app, cfg, "/api/shop", b'{"item":"red"}')
    assert (await request(app, cfg, "/api/state"))["passport"]["balance"] == 0
