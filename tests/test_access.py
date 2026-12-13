import asyncio
import time
from dataclasses import replace
from unittest.mock import AsyncMock

import pytest
from aiohttp import web

from bot.access import AccessDenied, manage, overview, plan
from bot.billing import Payments, login_code, redeem
from bot.llm import LLMError
from bot.miniapp import create_app
from bot.service import TeacherService
from .fakes import FakeSpeech, FakeTeacher
from .test_miniapp import request


async def test_trial_shared_reset_failure_and_races(db, config):
    config = replace(config, public_access=True, billing_enabled=True, level_check_every=100)
    teacher = FakeTeacher()
    service = TeacherService(config, db, teacher, FakeSpeech())
    app = create_app(config, db, service)
    await db.ensure_profile(2)
    await db.update_profile(2, voice_replies=False)
    teacher.fail = True
    with pytest.raises(LLMError):
        await service.handle_turn(2, "Hello", "Hello")
    teacher.fail = False
    assert (await plan(db, 2, config))["left"] == 5
    await request(app,config,"/api/turn", b"Hi", user=2)
    await db.clear_history(2)
    await db.conn.execute("UPDATE daily_usage SET day='2025-01-01' WHERE user_id=2")
    await db.conn.commit()
    assert (await plan(db, 2, config))["left"] == 4
    results = await asyncio.gather(*(service.translate_reply(2, "hello") for _ in range(10)),
                                   return_exceptions=True)
    assert sum(isinstance(x,AccessDenied) for x in results) == 6
    assert (await plan(db, 2, config))["left"] == 0
    with pytest.raises(web.HTTPPaymentRequired):
        await request(app,config,"/api/turn", b"More",user=2)
    await manage(db,1,2,"grant")
    await service.translate_reply(2,"yes")
    await manage(db,1,2,"revoke")
    assert (await plan(db,2,config))["left"] == 0
    await db.close()
    await db.connect()
    assert (await plan(db,2,config))["left"] == 0


async def test_admin_and_referral(db, config):
    cfg = replace(config, public_access=True)
    app = create_app(cfg,db,TeacherService(cfg,db,FakeTeacher(),FakeSpeech()))
    await db.ensure_profile(1)
    code = (await plan(db,1,cfg))["code"]
    await db.ensure_profile(2,invitation=code)
    await db.ensure_profile(2,invitation=code)
    await db.ensure_profile(1,invitation=code)
    assert (await plan(db,1,cfg))["invited"]==1
    await db.add_message(2,"user","sensitive")
    with pytest.raises(web.HTTPForbidden):
        await request(app,cfg,"/api/admin",user=2)
    with pytest.raises(web.HTTPForbidden):
        await request(app,cfg,"/api/admin",b'{"id":2,"action":"grant"}',user=2)
    with pytest.raises(web.HTTPBadRequest):
        await request(app,cfg,"/api/admin",b'{"id":1,"action":"block"}')
    await request(app,cfg,"/api/admin",b'{"id":2,"action":"block"}')
    with pytest.raises(web.HTTPForbidden):
        await request(app,cfg,"/api/state",user=2)
    await request(app,cfg,"/api/admin",b'{"id":2,"action":"unblock"}')
    data = await request(app,cfg,"/api/admin")
    assert data["referrals"]==1 and "sensitive" not in str(data)
    await request(app,cfg,"/api/state",user=2)


async def test_login_code_one_time(db):
    code = await login_code(db,2)
    assert await redeem(db,code)==2
    with pytest.raises(web.HTTPUnauthorized):
        await redeem(db,code)
    code = await login_code(db,2)
    await db.conn.execute("UPDATE web_codes SET expires=0")
    with pytest.raises(web.HTTPUnauthorized):
        await redeem(db,code)


async def test_yookassa_verified_once_and_refund(db,config):
    cfg=replace(config,billing_enabled=True,site_url="https://example.org",shop_id="fake",shop_key="test")
    await db.ensure_profile(2)
    pay=Payments(cfg,db)
    pay.api=AsyncMock(return_value={"id":"abc","confirmation":{"confirmation_url":"https://example.org/pay"}})
    await pay.checkout(2)
    body=pay.api.call_args.kwargs["json"]
    pay.api.return_value=dict(id="abc", status="pending", paid=False, test=False,
                              amount=body["amount"], metadata=body["metadata"])
    assert await pay.checkout(2) == "https://example.org/pay"
    assert pay.api.call_args.args == ("payments/abc",)
    assert body["amount"]=={"value":"299.00","currency":"RUB"}
    assert not (await plan(db,2,cfg))["pro"]
    payment=dict(id="abc",metadata=body["metadata"],status="succeeded",paid=True,
                 amount=body["amount"],test=False)
    for invalid in [dict(test=True),dict(amount={"currency":"RUB","value":"1.00"}),
                    dict(metadata={"order":"not-ours"})]:
        pay.api.return_value={**payment,**invalid}
        with pytest.raises(ValueError):
            await pay.sync("abc")
    assert not (await plan(db,2,cfg))["pro"]
    pay.api.return_value=payment
    await asyncio.gather(pay.sync("abc"),pay.sync("abc"))
    state=await plan(db,2,cfg)
    assert abs(state["until"]-time.time()-30*86400)<5
    assert (await overview(db,cfg))["revenue"]==299
    pay.api.return_value=dict(payment,refunded_amount=payment["amount"])
    await pay.sync("abc")
    await pay.sync("abc")
    assert not (await plan(db,2,cfg))["pro"]
    assert (await overview(db,cfg))["revenue"]==0


async def test_pro_expiry_and_retention(config, db):
    cfg = replace(config, public_access=True, billing_enabled=True)
    await db.ensure_profile(2)
    await db.update_profile(2, display_name="Мария")
    teacher = TeacherService(cfg, db, FakeTeacher(), FakeSpeech())
    for i in range(5):
        await teacher.translate_reply(2, "Hello")
    await manage(db, 1, 2, "grant")
    await teacher.translate_reply(2, "Hello")
    assert (await overview(db, cfg, search="мария"))["people"][0]["id"] == 2
    await db.conn.execute("UPDATE profile SET gift_until=1 WHERE user_id=2")
    await db.conn.commit()
    with pytest.raises(AccessDenied):
        await teacher.translate_reply(2, "Hello")


async def test_free_mode_removes_paywall_for_existing_and_new_users(config, db):
    cfg = replace(config, public_access=True)
    assert not cfg.billing_enabled
    await db.ensure_profile(2)
    await db.conn.execute("INSERT INTO daily_usage VALUES (2,'2026-01-01',5,5)")
    await db.conn.commit()
    service = TeacherService(cfg, db, FakeTeacher(), FakeSpeech())
    app = create_app(cfg, db, service)
    for uid in (2, 3):
        for _ in range(7):
            assert await service.translate_reply(uid, "Hi")
        access = await plan(db, uid, cfg)
        assert access["unlimited"] and not access["admin"]
        assert access["left"] == (0 if uid == 2 else 5)
    assert (await overview(db, cfg))["answers"] == 14
    with pytest.raises(web.HTTPBadRequest):
        await request(app, cfg, "/api/admin", b'{"id":2,"action":"grant"}')
    with pytest.raises(ValueError, match="отключены"):
        Payments(cfg, db)
    await manage(db, 1, 2, "block")
    with pytest.raises(AccessDenied):
        await service.translate_reply(2, "Hi")
