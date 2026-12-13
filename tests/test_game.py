import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from bot import game
from bot.assessment import Assessment
from bot.llm import LLMError
from bot.service import TeacherService
from .fakes import FakeSpeech, FakeTeacher

TZ = "Europe/Moscow"
NOW = datetime(2026, 12, 13, 20, 59, tzinfo=timezone.utc)


async def test_daily_rewards_streak_and_level_are_independent(db):
    await db.ensure_profile(1)
    await db.update_profile(1, level="A1")
    await db.add_words(1, [("friend", "друг", "my friend")])
    start = await game.status(db, 1, TZ, NOW)
    assert start["total"] == start["streak"] == start["best"] == 0
    assert start["focus"] == [{"word":"friend", "meaning":"друг", "done":False}]
    assert start["day"] == "2026-12-13"
    assert start["reset"] == int(NOW.timestamp()) + 60
    await game.award(db, 1, TZ, "text", "My friends live here.", NOW)
    assert (await game.status(db, 1, TZ, NOW))["completed"] == 0
    assert not await game.award(db, 1, TZ, "text", "MY FRIENDS live here!", NOW)
    earned = await game.award(db, 1, TZ, "voice", "My friend lives here.", NOW)
    assert earned == {"gain":55,"finished":["voices","words"],"bonus":0}
    earned = await game.award(db, 1, TZ, "text", "Yes, I do.", NOW)
    assert earned == {"gain":40,"finished":["turns"],"bonus":20}
    current = await game.status(db, 1, TZ, NOW)
    assert current["completed"] == 3 and current["total"] == current["today"] == 100
    assert current["level"] == 2 and (await db.get_profile(1)).level == "A1"
    next_turn = await game.award(db, 1, TZ, "text", "I like pizza", NOW)
    assert next_turn == {"gain":5, "finished":[], "bonus":0}
    await db.clear_history(1)
    await db.close()
    await db.connect()
    tomorrow = NOW + timedelta(minutes=1)
    fresh = await game.status(db, 1, TZ, tomorrow)
    assert fresh["day"] == "2026-12-14"
    assert fresh["today"] == fresh["completed"] == 0
    assert fresh["total"] == 105 and fresh["streak"] == 1
    await game.award(db, 1, TZ, "text", "I like pizza", tomorrow)
    assert (await game.status(db, 1, TZ, tomorrow))["streak"] == 2
    after_gap = tomorrow + timedelta(days=2)
    inactive = await game.status(db, 1, TZ, after_gap)
    assert inactive["best"] == 2 and inactive["streak"] == 0
    await game.award(db, 1, TZ, "text", "I like pizza", after_gap)
    resumed = await game.status(db, 1, TZ, after_gap)
    assert resumed["streak"] == 1 and resumed["best"] == 2
    assert resumed["total"] == 115
    assert (await game.status(db, 2, TZ, NOW))["total"] == 0


async def test_concurrent_rewards_once(db):
    await db.ensure_profile(1)
    await db.add_words(1, [("coffee","кофе","a coffee")])
    await game.award(db, 1, TZ, "text", "I like cats", NOW)
    await game.award(db, 1, TZ, "text", "I like tea", NOW)
    rewards = await asyncio.gather(*[
        game.award(db, 1, TZ, "voice", "I like coffee", NOW) for _ in range(8)
    ])
    assert sum(r["gain"] for r in rewards if r) == 90
    assert (await game.status(db, 1, TZ, NOW))["total"] == 100
    await asyncio.gather(*[
        game.award(db, 1, TZ, "text", "I like "+word, NOW)
        for word in ["lions", "dogs", "birds", "mice"]
    ])
    assert (await game.status(db, 1, TZ, NOW))["total"] == 120


@pytest.mark.parametrize("level,goal", [("A1",1),("A2",1),("B1",2),("B2",3),("C1",3)])
async def test_daily_targets_and_fallback_vocabulary(db,level,goal):
    await db.ensure_profile(1)
    await db.update_profile(1,level=level)
    info=await game.status(db,1,TZ,NOW)
    assert len(info["focus"])==goal
    assert info["tasks"]["turns"]["goal"]==goal+2
    assert info["tasks"]["voices"]["goal"]==goal
    assert len({x["word"] for x in info["focus"]})==goal
    next_day=await game.status(db,1,TZ,NOW+timedelta(days=1))
    assert next_day["focus"]!=info["focus"]


async def test_game_counts_only_student_practice(db,config):
    teacher = FakeTeacher()
    service = TeacherService(config, db, teacher, FakeSpeech())
    for text in ["Hello", "Привет мир", "ha ha", "..."]:
        assert not (await service.handle_turn(1, text, text)).reward
    assert not (await service.handle_turn(1,"topic","Let's talk about music",topic_request=True)).reward
    await service.daily_question(1)
    teacher.fail = True
    with pytest.raises(LLMError):
        await service.handle_turn(1,"test","This should not count")
    teacher.fail = False
    assert (await service.game_status(1))["total"] == 0
    choice = await service.game_status(1)
    text = "I love " + choice["focus"][0]["word"]
    turn = await service.handle_turn(1,text,text,Assessment(text))
    assert turn.reward["gain"] == 55
    assert (await service.game_status(1))["tasks"]["voices"]["done"]
    await db.record_errors(1,[("grammar","articles")])
    error=(await db.top_errors(1))[0]
    ex=dict(error_id=error.id,sentence="I like cat",answer="I like cats",focus="cat")
    teacher.drill_correct=False
    await service.check_drill_answer(1,ex,"I like cat")
    assert (await service.game_status(1))["total"]==55
    teacher.drill_correct=True
    for _ in range(2):
        await service.check_drill_answer(1,ex,"I like cats")
    assert (await service.game_status(1))["total"]==60


async def test_level_change_before_but_not_during_practice(db):
    assert (await game.status(db, 1, TZ, NOW))["tasks"]["turns"]["goal"] == 3
    await db.update_profile(1, level="B2")
    assert (await game.status(db, 1, TZ, NOW))["tasks"]["turns"]["goal"] == 5
    await game.award(db, 1, TZ, "text", "Hello world", NOW)
    await db.update_profile(1, level="A1")
    assert (await game.status(db, 1, TZ, NOW))["tasks"]["turns"]["goal"] == 5
    tomorrow = NOW + timedelta(days=1)
    assert (await game.status(db, 1, TZ, tomorrow))["tasks"]["turns"]["goal"] == 3
