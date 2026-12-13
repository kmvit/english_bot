"""Игровой паспорт. Сумма операций — баланс, ключ события защищает от повторов."""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from .db import Database, utc_now
from .missions import LONDON


@dataclass(frozen=True)
class Badge:
    key: str
    title: str
    hint: str
    metric: str
    goal: int
    coins: int
    icon: str
    target: str


BADGES = (
    Badge("hello", "Первое слово", "Ответь по-английски", "turns", 1, 5, "talk", "chat"),
    Badge("mic", "В эфире", "Отправь голосовое на английском", "voices", 1, 5, "mic", "chat"),
    Badge("daily", "Всё успел", "Выполни три задания за день", "chests", 1, 10, "star", "quests"),
    Badge("regular", "Вошёл во вкус", "Занимайся три дня подряд", "best", 3, 15, "flame", "quests"),
    Badge("week", "Без выходных", "Собери серию из семи дней", "best", 7, 30, "flame", "quests"),
    Badge("radio", "Свой подкаст", "Запиши 25 разных голосовых", "voices", 25, 25, "mic", "chat"),
    Badge("words", "Слово за слово", "Собери 10 слов в словаре", "words", 10, 15, "book", "stats"),
    Badge("reader", "Ходячий словарь", "Собери 100 слов в словаре", "words", 100, 50, "book", "stats"),
    Badge("fly", "Первый рейс", "Пройди первую миссию в Лондоне", "scenes", 1, 10, "plane", "london"),
    Badge("perfect", "Чистая победа", "Получи три звезды за одну миссию", "top", 3, 15, "star", "london"),
    Badge("london", "Лондонский денди", "Пройди все пять миссий Лондона", "scenes", 5, 30, "tower", "london"),
    Badge("allstars", "Звезда Лондона", "Собери все 15 звёзд главы", "stars", 15, 50, "crown", "london"),
)
COVERS = {
    "pine": ("Сосновый лес", 0),
    "sea": ("Ла-Манш", 15),
    "red": ("Лондонский автобус", 35),
    "night": ("Полночь в Сохо", 60),
}
CHEST_COINS = 5
RESTORE_COST = 30


class Unavailable(Exception):
    """Недостаточно монет или условие покупки больше не выполнено."""


async def _entries(db, uid):
    async with db.conn.execute(
        "SELECT event, day, amount, title FROM coin_ledger WHERE user_id=? ORDER BY day DESC, rowid DESC",
        (uid,),
    ) as cur:
        return {r["event"]: dict(r) for r in await cur.fetchall()}


async def restored_days(db, uid):
    async with db.conn.execute(
        "SELECT event FROM coin_ledger WHERE user_id=? AND event LIKE 'restore:%'", (uid,)
    ) as cur:
        return {date.fromisoformat(r[0].split(":")[1]) for r in await cur.fetchall()}


async def collect(db: Database, uid: int, game: dict) -> dict:
    day = game["day"]
    entries = await _entries(db, uid)
    awards = []

    def earn(event, amount, title, earned_on=day):
        if event not in entries:
            awards.append((uid, event, earned_on, amount, title))

    async with db.conn.execute(
        """SELECT day, turns, voices, goal, hits FROM game_days
           WHERE user_id=? AND day<=? AND xp>0 ORDER BY day""", (uid, day)
    ) as cur:
        days = await cur.fetchall()
    chests = 0
    for row in days:
        if (row["voices"] >= row["goal"] and row["turns"] >= row["goal"] + 2
                and len(json.loads(row["hits"])) >= row["goal"]):
            chests += 1
            earn("chest:"+row["day"], CHEST_COINS, "Сундук дня", row["day"])

    async with db.conn.execute(
        "SELECT scene,day,best FROM london WHERE user_id=? AND best>0 AND day<=?", (uid, day)
    ) as cur:
        done = {r["scene"]: r for r in await cur.fetchall()}
    stamps = []
    for scene in LONDON:
        entry = done.get(scene.key)
        amount = scene.xp // 5
        if entry:
            earn("scene:"+scene.key, amount, scene.title, entry["day"])
        stamps.append(dict(key=scene.key, title=scene.title, coins=amount,
                           day=entry["day"] if entry else None, stars=entry["best"] if entry else 0))
    metrics = {
        "turns": sum(r["turns"] for r in days), "voices": sum(r["voices"] for r in days),
        "chests": chests, "best": game["best"], "words": await db.words_total(uid),
        "scenes": len(done), "stars": sum(s["stars"] for s in stamps),
        "top": max(s["stars"] for s in stamps),
    }
    for b in BADGES:
        if metrics[b.metric] >= b.goal:
            earn("badge:"+b.key, b.coins, b.title)
    if awards:
        await db.conn.executemany(
            "INSERT OR IGNORE INTO coin_ledger(user_id,event,day,amount,title) VALUES(?,?,?,?,?)", awards
        )
        await db.conn.commit()
        entries = await _entries(db, uid)

    badges = []
    for b in BADGES:
        unlocked = entries.get("badge:"+b.key)
        badges.append(dict(key=b.key, title=b.title, hint=b.hint, icon=b.icon, coins=b.coins,
                           target=b.target, goal=b.goal, day=unlocked["day"] if unlocked else None,
                           count=b.goal if unlocked else min(metrics[b.metric], b.goal)))
    async with db.conn.execute("SELECT cover,created_at FROM profile WHERE user_id=?", (uid,)) as cur:
        profile = await cur.fetchone()
    return {
        "balance": sum(r["amount"] for r in entries.values()),
        "ledger": list(entries.values())[:30],
        "cover": profile["cover"], "since": profile["created_at"],
        "covers": [dict(key=k, name=name, price=price, owned=not price or "cover:"+k in entries)
                   for k, (name, price) in COVERS.items()],
        "badges": badges, "stamps": stamps, "chest": CHEST_COINS,
        "londonDay": max(r["day"] for r in done.values()) if len(done) == len(LONDON) else None,
        "restoreCost": RESTORE_COST,
    }


async def spend(db: Database, uid: int, item: str, tz: str, now: datetime | None = None):
    today = (now or utc_now()).astimezone(ZoneInfo(tz)).date()
    if item == "restore":
        missing = (today - timedelta(days=1)).isoformat()
        previous = (today - timedelta(days=2)).isoformat()
        async with db.conn.execute(
            """SELECT day FROM game_days WHERE user_id=? AND xp>0 AND day>=? AND day<=?
               UNION SELECT day FROM london WHERE user_id=? AND xp>0 AND day>=? AND day<=?""",
            (uid,previous,today.isoformat(),uid,previous,today.isoformat()),
        ) as cur:
            practiced = {r[0] for r in await cur.fetchall()}
        if practiced != {previous, today.isoformat()}:
            raise Unavailable()
        event, price, title = "restore:"+missing, RESTORE_COST, "Восстановление серии"
    elif item in COVERS:
        title, price = COVERS[item]
        event = "cover:"+item
    else:
        raise ValueError("Unknown item")

    # Проверка баланса и само списание выполняются одним запросом SQLite.
    if price:
        cur = await db.conn.execute(
            """INSERT OR IGNORE INTO coin_ledger(user_id,event,day,amount,title)
               SELECT ?,?,?,?,? WHERE
                 (SELECT coalesce(sum(amount),0) FROM coin_ledger WHERE user_id=?)>=?""",
            (uid, event, today.isoformat(), -price, title, uid, price),
        )
    if item in COVERS:
        cur = await db.conn.execute(
            """UPDATE profile SET cover=? WHERE user_id=? AND
               (?=0 OR EXISTS (SELECT 1 FROM coin_ledger WHERE user_id=? AND event=?))""",
            (item, uid, price, uid, event),
        )
    await db.conn.commit()
    if not cur.rowcount:
        raise Unavailable()
