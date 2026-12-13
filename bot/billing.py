"""Отдельный сайт оплаты. В Mini App нет платёжных страниц и методов выдачи доступа."""
from __future__ import annotations

import hashlib
import hmac
import secrets
import time
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from aiohttp import web

from .access import blocked, one, plan
from .config import Config
from .db import Database

SITE = Path(__file__).with_name("site")


async def login_code(db: Database, uid: int) -> str:
    await db.ensure_profile(uid)
    code = secrets.token_hex(8)
    await db.conn.execute("INSERT OR REPLACE INTO web_codes VALUES (?,?,?)",
                          (uid, hashlib.sha256(code.encode()).hexdigest(), int(time.time())+300))
    await db.conn.commit()
    return code


async def redeem(db, code):
    digest = hashlib.sha256(code.strip().lower().encode()).hexdigest()
    row = await one(db, "DELETE FROM web_codes WHERE digest=? AND expires>? RETURNING user_id",
                    (digest, int(time.time())))
    await db.conn.commit()
    if not row or await blocked(db, row[0]):
        raise web.HTTPUnauthorized()
    return row[0]


class Payments:
    def __init__(self, config: Config, db: Database):
        if not config.billing_enabled:
            raise ValueError("Платежи отключены")
        self.cfg, self.db = config, db
        self.origin = (config.site_url or "").rstrip("/")
        url = urlsplit(self.origin)
        if (url.scheme != "https" or not url.hostname or url.path or url.query or url.fragment
                or url.username or not config.shop_id or not config.shop_key):
            raise ValueError("Для сайта оплаты нужны HTTPS-адрес, ID магазина и секрет ЮKassa")

    async def api(self, path, **params):
        async with httpx.AsyncClient(base_url="https://api.yookassa.ru/v3/",
                auth=(self.cfg.shop_id, self.cfg.shop_key), timeout=15, trust_env=False) as client:
            response = await client.request("POST" if params else "GET", path, **params)
            response.raise_for_status()
            return response.json()

    async def checkout(self, uid):
        now = int(time.time())
        row = await one(self.db, """SELECT * FROM pro_orders WHERE user_id=? AND paid IS NULL
            AND canceled IS NULL AND created>? AND rub=? ORDER BY created DESC LIMIT 1""",
            (uid, now-3600, self.cfg.pro_rub))
        if row and row["confirmation"]:
            await self.sync(row["charge"])
            checked = await one(self.db, "SELECT * FROM pro_orders WHERE payload=?", (row["payload"],))
            if checked["paid"]:
                raise web.HTTPConflict(text="Этот заказ уже оплачен")
            if not checked["canceled"]:
                return row["confirmation"]
            row = None
        key = row["payload"] if row else secrets.token_hex(16)
        amount = row["rub"] if row else self.cfg.pro_rub
        if not row:
            await self.db.conn.execute(
                "INSERT INTO pro_orders(payload,user_id,rub,created) VALUES (?,?,?,?)",
                (key, uid, amount, now))
            await self.db.conn.commit()
        payment = await self.api("payments", headers={"Idempotence-Key": key}, json={
            "amount": {"currency": "RUB", "value": f"{amount}.00"},
            "capture": True, "confirmation": {"type": "redirect", "return_url": self.origin+"/"},
            "description": "На слух — Pro на 30 дней", "metadata": {"order": key},
        })
        url = payment["confirmation"]["confirmation_url"]
        if urlsplit(url).scheme != "https":
            raise ValueError("Некорректный адрес подтверждения")
        await self.db.conn.execute("UPDATE pro_orders SET charge=?,confirmation=? WHERE payload=?",
                                   (payment["id"], url, key))
        await self.db.conn.commit()
        return url

    async def sync(self, charge):
        row = await one(self.db, "SELECT * FROM pro_orders WHERE charge=?", (charge,))
        if not row:
            return False
        # Ни переход на return_url, ни содержимое webhook не подтверждают оплату.
        payment = await self.api("payments/"+charge)
        if (payment.get("id") != charge or payment.get("metadata", {}).get("order") != row["payload"]
                or payment.get("amount", {}).get("currency") != "RUB"
                or payment["amount"].get("value") != f"{row['rub']}.00"
                or payment.get("test") is not False):
            raise ValueError("Несовпадение параметров платежа")
        now = int(time.time())
        async with self.db.quota_lock:
            if payment.get("status") == "succeeded" and payment.get("paid") is True:
                refunded = payment.get("refunded_amount", {}).get("value") == f"{row['rub']}.00"
                await self.db.conn.execute(
                    "UPDATE pro_orders SET paid=? WHERE charge=? AND paid IS NULL", (now, charge))
                if refunded:
                    await self.db.conn.execute(
                        "UPDATE pro_orders SET refunded=? WHERE charge=? AND refunded IS NULL", (now, charge))
            elif payment.get("status") == "canceled":
                await self.db.conn.execute("UPDATE pro_orders SET canceled=? WHERE charge=?", (now, charge))
            await self.db.conn.commit()
        return True


def website(pay: Payments, *, demo=False) -> web.Application:
    secret = secrets.token_bytes(32)
    pending = set()

    def sign(value):
        return hmac.digest(secret, value.encode(), "sha256").hex()

    @web.middleware
    async def guard(request, handler):
        if request.method == "POST" and request.path != "/notify":
            if request.headers.get("Origin") != pay.origin:
                raise web.HTTPForbidden()
        if request.path.startswith("/me"):
            try:
                raw, sig = request.cookies.get("billing", "").rsplit(".", 1)
                uid, expires = map(int, raw.split("."))
                if not hmac.compare_digest(sig, sign(raw)) or expires <= time.time():
                    raise ValueError
            except (TypeError, ValueError):
                raise web.HTTPUnauthorized() from None
            if await blocked(pay.db, uid):
                raise web.HTTPForbidden()
            request["uid"] = uid
        try:
            response = await handler(request)
        except (ValueError, KeyError, httpx.HTTPError):
            raise web.HTTPBadGateway() from None
        response.headers.update({"Cache-Control":"no-store", "Referrer-Policy":"no-referrer",
            "Content-Security-Policy":"default-src 'self'; frame-ancestors 'none'; base-uri 'none'"})
        return response

    app = web.Application(middlewares=[guard], client_max_size=65536)

    async def static(request):
        return web.FileResponse(SITE / (request.path[1:] or "index.html"))

    async def login(request):
        uid = await redeem(pay.db, await request.text())
        raw = f"{uid}.{int(time.time())+1800}"
        res = web.json_response({"ok": True})
        res.set_cookie("billing", raw+"."+sign(raw), max_age=1800, httponly=True,
                       secure=not demo, samesite="Lax")
        return res

    async def logout(request):
        res = web.json_response({"ok": True})
        res.del_cookie("billing")
        return res

    async def status(request):
        uid = request["uid"]
        row = await one(pay.db, """SELECT charge FROM pro_orders WHERE user_id=? AND paid IS NULL
            AND canceled IS NULL AND charge IS NOT NULL ORDER BY created DESC LIMIT 1""", (uid,))
        if row:
            await pay.sync(row["charge"])
        access = await plan(pay.db, uid, pay.cfg)
        profile = await pay.db.get_profile(uid)
        return web.json_response(dict(until=access["until"], price=pay.cfg.pro_rub, demo=demo,
                                      name=profile.display_name or f"Ученик · {uid}", left=access["left"]))

    async def checkout(request):
        uid = request["uid"]
        if uid in pending:
            raise web.HTTPConflict()
        pending.add(uid)
        try:
            return web.json_response({"url":await pay.checkout(uid)})
        finally:
            pending.discard(uid)

    async def notify(request):
        body = await request.json()
        if not isinstance(body, dict) or not isinstance(body.get("object"), dict):
            raise web.HTTPBadRequest()
        event = body.get("event")
        if event in ("payment.succeeded", "payment.canceled", "refund.succeeded"):
            charge = body["object"]["payment_id" if event == "refund.succeeded" else "id"]
            if not isinstance(charge,str) or not await pay.sync(charge):
                raise web.HTTPNotFound()
        return web.Response(status=200)

    for path in ("/", "/site.js", "/site.css"):
        app.router.add_get(path, static)
    app.router.add_post("/login", login)
    app.router.add_post("/logout", logout)
    app.router.add_get("/me", status)
    app.router.add_post("/me/checkout", checkout)
    app.router.add_post("/notify", notify)
    return app
