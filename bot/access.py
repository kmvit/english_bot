"""Общий лимит чата и Mini App, доступ к Pro и статистика владельца."""
from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone
from functools import wraps
from zoneinfo import ZoneInfo

from .config import Config
from .db import Database, utc_now


class AccessDenied(Exception):
    pass


EXHAUSTED = "Пробные ответы закончились. Для продолжения нужен Pro."
BLOCKED = "Доступ к занятиям приостановлен."


async def one(db, sql, args=()):
    async with db.conn.execute(sql, args) as cur:
        return await cur.fetchone()


async def blocked(db: Database, uid: int) -> bool:
    row = await one(db, "SELECT blocked FROM profile WHERE user_id=?", (uid,))
    return bool(row and row[0])


async def plan(db: Database, uid: int, config: Config) -> dict:
    row = await one(db, """SELECT ref_code, blocked, max(paid_until,gift_until) AS expires,
        (SELECT coalesce(sum(trial),0) FROM daily_usage WHERE user_id=?) AS spent,
        (SELECT count(*) FROM profile WHERE referred_by=?) AS invited
        FROM profile WHERE user_id=?""", (uid, uid, uid))
    if row["blocked"]:
        raise AccessDenied(BLOCKED)
    is_owner = uid == config.allowed_user_id
    return dict(admin=is_owner, billing=config.billing_enabled, pro=row["expires"] > time.time(), until=row["expires"],
                left=max(0, config.free_answers-row["spent"]), free=config.free_answers,
                invited=row["invited"], code=row["ref_code"], unlimited=is_owner or not config.billing_enabled)


def metered(method):
    """Одно действие ученика — одна резервация, включая повторы через другую модель."""
    @wraps(method)
    async def call(self, user_id, *args, **kwargs):
        db, cfg = self._db, self._config
        await db.ensure_profile(user_id)
        now = utc_now()
        day = now.astimezone(ZoneInfo(cfg.timezone)).date().isoformat()
        # Вся проверка остатка и списание выполняются одной командой SQLite.
        sql = """INSERT INTO daily_usage(user_id,day,used,trial)
            SELECT user_id,?,1,CASE WHEN user_id=? OR max(gift_until,paid_until)>? THEN 0 ELSE 1 END
            FROM profile WHERE user_id=? AND blocked=0 AND
              (user_id=? OR max(gift_until,paid_until)>? OR
                (SELECT coalesce(sum(trial),0) FROM daily_usage WHERE user_id=?)<?)
            ON CONFLICT(user_id,day) DO UPDATE SET used=used+1,trial=trial+excluded.trial"""
        owner = cfg.allowed_user_id if cfg.billing_enabled else user_id
        ts = int(now.timestamp())
        async with db.quota_lock:
            profile = await one(db, "SELECT max(gift_until,paid_until) FROM profile WHERE user_id=?", (user_id,))
            trial = int(user_id != owner and profile[0] <= ts)
            cur = await db.conn.execute(sql, (day, owner, ts, user_id, owner, ts, user_id, cfg.free_answers))
            await db.conn.commit()
            if cur.rowcount != 1:
                raise AccessDenied(BLOCKED if await blocked(db, user_id) else EXHAUSTED)
        keep = False
        try:
            result = await method(self, user_id, *args, **kwargs)
            keep = bool(result)
            return result
        finally:
            if not keep:
                await db.conn.execute(
                    "UPDATE daily_usage SET used=used-1,trial=trial-? WHERE user_id=? AND day=?",
                    (trial, user_id, day))
                await db.conn.commit()
    return call


async def manage(db: Database, owner: int, uid: int, action: str) -> None:
    if type(uid) is not int or uid <= 0 or uid >= 2**63 or uid == owner:
        raise ValueError
    actions = {"block": "blocked=1", "unblock": "blocked=0",
               "grant": "gift_until=unixepoch()+2592000", "revoke": "gift_until=0"}
    if not isinstance(action, str) or action not in actions:
        raise ValueError
    async with db.quota_lock:
        cur = await db.conn.execute(f"UPDATE profile SET {actions[action]} WHERE user_id=?", (uid,))
        await db.conn.commit()
        if not cur.rowcount:
            raise ValueError


async def overview(db, cfg, search="", page=0):
    today = utc_now().astimezone(ZoneInfo(cfg.timezone)).date()
    days = [(today - timedelta(days=i)).isoformat() for i in reversed(range(7))]
    start = datetime.fromisoformat(days[0]).replace(tzinfo=ZoneInfo(cfg.timezone)).astimezone(timezone.utc)
    now = int(time.time())
    summary = await one(db, """SELECT count(*) AS users, count(referred_by) AS referrals,
        count(CASE WHEN max(paid_until,gift_until)>? THEN 1 END) AS pro,
        count(CASE WHEN created_at>=? THEN 1 END) AS joined FROM profile""", (now, start.isoformat()))
    activity = await one(db, """SELECT count(*) AS active, count(CASE WHEN n>=2 THEN 1 END) AS "returning",
        coalesce(sum(total),0) AS answers FROM (SELECT user_id,count(*) AS n,sum(used) AS total
        FROM daily_usage WHERE day>=? AND used>0 GROUP BY user_id)""", (days[0],))
    cost = await one(db, "SELECT coalesce(sum(cost_usd),0) FROM usage_log WHERE created_at>=?", (start.isoformat(),))
    revenue = await one(db, "SELECT coalesce(sum(rub),0) FROM pro_orders WHERE paid>=? AND refunded IS NULL",
                        (int(start.timestamp()),))
    async with db.conn.execute("""SELECT day,count(*) FROM daily_usage WHERE day>=? AND used>0
                                  GROUP BY day""", (days[0],)) as cur:
        counts = dict(await cur.fetchall())
    async with db.conn.execute("""SELECT user_id AS id,display_name AS name,level,blocked,gift_until,
            paid_until,created_at, referred_by,
            (SELECT sum(used) FROM daily_usage WHERE user_id=p.user_id) AS answers,
            (SELECT max(day) FROM daily_usage WHERE user_id=p.user_id AND used>0) AS last_day,
            (SELECT count(*) FROM profile WHERE referred_by=p.user_id) AS invited,
            (SELECT sum(cost_usd) FROM usage_log WHERE user_id=p.user_id) AS cost
            FROM profile p WHERE instr(casefold(coalesce(display_name,'')),casefold(?))>0 OR
            instr(cast(user_id AS TEXT),?)>0 ORDER BY created_at DESC,user_id DESC LIMIT 21 OFFSET ?""",
            (search, search, page*20)) as cur:
        rows = [dict(row) for row in await cur.fetchall()]
    return {**dict(summary), **dict(activity), "cost": cost[0], "revenue": revenue[0],
            "days": [{"day": d, "count": counts.get(d, 0)} for d in days],
            "people": rows[:20], "more": len(rows)>20, "owner": cfg.allowed_user_id}
