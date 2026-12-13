"""Опыт за практику. Сутки считаются по TIMEZONE, отдельно от уровня языка."""
from __future__ import annotations

import hashlib
import json
import re
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from .db import Database, utc_now
from .passport import restored_days

LEVEL_SIZE = 100
POINTS = {"text": 5, "voice": 10, "drill": 5}
REWARDS = {"turns": 15, "voices": 20, "words": 25}
BONUS = 20
DAY = timedelta(days=1)
STARTERS = (
    ("friend", "друг"), ("coffee", "кофе"), ("today", "сегодня"),
    ("home", "домой, дома"), ("like", "нравиться"), ("music", "музыка"),
    ("food", "еда"), ("happy", "счастливый"), ("time", "время"),
    ("morning", "утро"), ("weekend", "выходные"), ("work", "работа"),
)


def words_in(text: str) -> list[str]:
    return re.findall(r"[a-z]+(?:'[a-z]+)*", text.lower().replace("’", "'"))


def focus_words(saved, day: date, count: int) -> list[dict]:
    # Меняем порядок подсказок ежедневно. Для нового профиля есть резервные слова.
    options = {}
    for item in saved:
        word = item.word.lower().strip()
        if re.fullmatch(r"[a-z]{3,18}", word):
            options[word] = item.meaning or ""
    chosen = []
    for pool in (list(options.items()), list(STARTERS)):
        if not pool:
            continue
        offset = day.toordinal() % len(pool)
        for word, meaning in pool[offset:] + pool[:offset]:
            if word not in [w["word"] for w in chosen]:
                chosen.append({"word": word, "meaning": meaning})
            if len(chosen) == count:
                return chosen
    return chosen


async def _today(db: Database, uid: int, day: date):
    async def read():
        async with db.conn.execute(
            "SELECT * FROM game_days WHERE user_id=? AND day=?", (uid, day.isoformat())
        ) as cursor:
            return await cursor.fetchone()

    row = await read()
    if row is None or not row["xp"]:
        profile = await db.get_profile(uid) or await db.ensure_profile(uid)
        difficulty = {"B1": 2, "B2": 3, "C1": 3}.get(profile.level, 1)
        if row is not None and row["goal"] == difficulty:
            return row
        focus = focus_words(await db.recent_words(uid, 25), day, difficulty)
        await db.conn.execute(
            "INSERT INTO game_days(user_id,day,goal,focus) VALUES(?,?,?,?) "
            "ON CONFLICT(user_id,day) DO UPDATE SET goal=excluded.goal,focus=excluded.focus "
            "WHERE game_days.xp=0 AND game_days.goal!=excluded.goal",
            (uid, day.isoformat(), difficulty, json.dumps(focus, ensure_ascii=False)),
        )
        await db.conn.commit()
        row = await read()
    return row


def _tasks(goal, turns, voices, hits):
    return {
        key: {"count": min(n, target), "goal": target, "xp": REWARDS[key], "done": n >= target}
        for key, n, target in (
            ("turns", turns, goal + 2), ("voices", voices, goal), ("words", len(hits), goal)
        )
    }


def _completed(tasks):
    return {key for key, task in tasks.items() if task["done"]}


def _streaks(days: list[date], today: date) -> tuple[int, int]:
    streak = best = 0
    previous = None
    for day in days:
        streak = streak + 1 if previous == day - DAY else 1
        best = max(best, streak)
        previous = day
    return (streak if previous in (today, today - DAY) else 0), best


async def status(db: Database, uid: int, timezone: str, now: datetime | None = None) -> dict:
    local = (now or utc_now()).astimezone(ZoneInfo(timezone))
    day = local.date()
    row = await _today(db, uid, day)
    async with db.conn.execute(
        "SELECT day,xp FROM game_days WHERE user_id=? AND day<=? AND xp>0 ORDER BY day",
        (uid, day.isoformat()),
    ) as cur:
        history = {date.fromisoformat(r["day"]): r["xp"] for r in await cur.fetchall()}
    if row["xp"] != history.get(day, 0):
        row = await _today(db, uid, day)
        history[day] = row["xp"]
    async with db.conn.execute(
        "SELECT day, sum(xp) AS xp FROM london WHERE user_id=? AND day<=? GROUP BY day",
        (uid, day.isoformat()),
    ) as cur:
        async for mission in cur:
            played = date.fromisoformat(mission["day"])
            history[played] = history.get(played, 0) + mission["xp"]
    total = sum(history.values())
    restored = await restored_days(db, uid)
    streak, best = _streaks(sorted(set(history) | restored), day)
    missing = day - DAY
    repair = day in history and missing not in history and missing not in restored and day - 2 * DAY in history
    hits = set(json.loads(row["hits"]))
    tasks = _tasks(row["goal"], row["turns"], row["voices"], hits)
    return {
        "day": day.isoformat(), "reset": int((local.replace(hour=0, minute=0, second=0, microsecond=0) + DAY).timestamp()),
        "total": total, "level": total // LEVEL_SIZE + 1, "step": LEVEL_SIZE,
        "today": history.get(day, 0), "streak": streak, "best": best,
        "canRestore": repair,
        "week": [{"day": d.isoformat(), "xp": history.get(d, 0), "restored": d in restored}
                 for d in (day - DAY * n for n in range(6, -1, -1))],
        "tasks": tasks, "completed": len(_completed(tasks)), "bonus": BONUS,
        "focus": [dict(w, done=w["word"] in hits) for w in json.loads(row["focus"])],
        "points": POINTS,
    }


async def award(db: Database, uid: int, timezone: str, kind: str, content: str,
                now: datetime | None = None) -> dict | None:
    """Начислять за разные реплики. В таблице заданий нет текста диалогов."""
    day = (now or utc_now()).astimezone(ZoneInfo(timezone)).date()
    words = words_in(content)
    if kind != "drill" and (len(words) < 2 or len(set(words)) < 2):
        return None
    key = content if kind == "drill" else " ".join(words)
    fingerprint = hashlib.sha256(f"{uid}:{day}:{kind}:{key}".encode()).hexdigest()
    while True:
        row = await _today(db, uid, day)
        seen = json.loads(row["seen"])
        if fingerprint in seen:
            return None
        seen.append(fingerprint)
        goal = row["goal"]
        hits = set(json.loads(row["hits"]))
        before = _completed(_tasks(goal, row["turns"], row["voices"], hits))
        turns = row["turns"] + int(kind != "drill")
        voices = row["voices"] + int(kind == "voice")
        if kind != "drill":
            hits.update(w["word"] for w in json.loads(row["focus"]) if w["word"] in words)
        after = _completed(_tasks(goal, turns, voices, hits))
        added = sorted(after - before)
        bonus = BONUS if added and len(after) == len(REWARDS) else 0
        gain = POINTS[kind] + sum(REWARDS[k] for k in added) + bonus
        # xp растёт при каждом успешном ходе. Если параллельный ход успел первым,
        # перечитываем счётчики и не выдаём повторно награду за ту же цель.
        cur = await db.conn.execute(
            """UPDATE game_days SET turns=?,voices=?,hits=?,seen=?,xp=xp+?
               WHERE user_id=? AND day=? AND xp=?""",
            (turns, voices, json.dumps(sorted(hits)), json.dumps(seen), gain,
             uid, day.isoformat(), row["xp"]),
        )
        await db.conn.commit()
        if cur.rowcount:
            return {"gain": gain, "finished": added, "bonus": bonus}
