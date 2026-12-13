"""Локальный запуск без Telegram. Только loopback и отдельная тестовая БД."""
from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import time
from dataclasses import replace
from pathlib import Path
from urllib.parse import urlencode

from aiohttp import web

from bot.config import load_config
from bot.billing import Payments, login_code, website
from bot.access import one
from bot.db import Database
from bot.llm import Teacher
from bot.miniapp import WEB, create_app
from bot.service import TeacherService
from bot.speech import build_speech

HOST = "127.0.0.1"
PORT = 18439
DEMO_ORIGIN = "http://127.0.0.1:18440"


class DemoPayments(Payments):
    """Только локальная БД. Никаких запросов к платёжной системе."""
    def __init__(self, cfg, db):
        self.cfg, self.db, self.origin = cfg, db, DEMO_ORIGIN
        self.confirmed = set()

    async def api(self, path, **params):
        if params:
            key = params["headers"]["Idempotence-Key"]
            return {"id": key, "confirmation": {"confirmation_url": "https://demo.invalid/"+key}}
        key = path.split("/")[-1]
        row = await one(self.db, "SELECT rub FROM pro_orders WHERE payload=?", (key,))
        ok = key in self.confirmed
        return dict(id=key, status="succeeded" if ok else "pending", paid=ok,
                    amount=dict(value=f"{row[0]}.00", currency="RUB"), test=False,
                    metadata={"order": key})

    async def checkout(self, uid):
        url = await super().checkout(uid)
        self.confirmed.add(url.split("/")[-1])
        return DEMO_ORIGIN+"/"


def demo_site(cfg, db):
    app = website(DemoPayments(cfg, db), demo=True)

    @web.middleware
    async def local_only(request, handler):
        if request.host != "127.0.0.1:18440" or request.headers.get("Sec-Fetch-Site")=="cross-site":
            raise web.HTTPForbidden()
        res = await handler(request)
        if request.path == "/":
            from bot.billing import SITE
            page = (SITE/"index.html").read_text().replace(
                '<p id="demo" hidden>', '<p id="demo">').replace(
                "Отправь <b>/webcode</b> в личный чат с ботом и введи код в течение пяти минут.",
                "Проверка для Марии. Введи одноразовый код <b>"+(await login_code(db, 2))+"</b>.")
            return web.Response(text=page, content_type="text/html", headers=res.headers)
        return res

    app.middlewares.insert(0, local_only)
    return app


def signed_session(token, uid=1):
    data = {"auth_date": str(int(time.time())),
            "user": json.dumps({"id": uid, "first_name": {1: "Андрей", 2: "Мария", 3: "Алексей"}[uid]})}
    secret = hmac.digest(b"WebAppData", token.encode(), "sha256")
    check = "\n".join(f"{k}={v}" for k, v in sorted(data.items()))
    data["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    return urlencode(data)


async def preview():
    cfg = replace(load_config(), telegram_token=secrets.token_hex(32),
                  allowed_user_id=1, public_access=True, db_path=Path("data/miniapp/local.db"), miniapp_url=None)
    db = Database(cfg.db_path)
    await db.connect()
    teacher = Teacher(cfg)
    service = TeacherService(cfg, db, teacher, build_speech(cfg))
    app = create_app(cfg, db, service)

    runner = None
    if cfg.billing_enabled:
        runner = web.AppRunner(demo_site(cfg, db), access_log=None)
        await runner.setup()
        await web.TCPSite(runner, HOST, 18440).start()

    @web.middleware
    async def local(request, handler):
        if request.host != f"{HOST}:{PORT}":
            raise web.HTTPForbidden()
        if request.headers.get('Sec-Fetch-Site') == 'cross-site':
            raise web.HTTPForbidden()
        response = await handler(request)
        if request.path == "/":
            page = (WEB / "index.html").read_text()
            demo = int(request.query["demo"]) if request.query.get("demo") in ("2","3") else 1
            page = page.replace("https://telegram.org/js/telegram-web-app.js?59", f"/local.js?demo={demo}")
            response = web.Response(text=page, content_type="text/html", headers=response.headers)
            response.headers["Content-Security-Policy"] = response.headers["Content-Security-Policy"].replace(
                "https://web.telegram.org", "").replace("https://telegram.org", "")
        return response

    async def bootstrap(request):
        uid = int(request.query["demo"]) if request.query.get("demo") in ("2","3") else 1
        return web.Response(text="window.localInit="+json.dumps(signed_session(cfg.telegram_token, uid)),
                            content_type="application/javascript")

    async def cleanup(app):
        if runner:
            await runner.cleanup()
        await service.wait_background()
        await db.close()
        await teacher.close()

    app.middlewares.insert(0, local)
    app.router.add_get("/local.js", bootstrap)
    app.on_cleanup.append(cleanup)
    return app


if __name__ == "__main__":
    web.run_app(preview(), host=HOST, port=PORT, access_log=None)
