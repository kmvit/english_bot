"""Telegram Mini App. Сервис и SQLite общие с чатом."""
from __future__ import annotations

import asyncio
import base64
import logging
import re
import tempfile
import time
from datetime import timedelta
from html import unescape
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from aiogram.types import MenuButtonWebApp, WebAppInfo
from aiogram.utils.web_app import WebAppUser, safe_parse_webapp_init_data
from aiohttp import web

from . import game, memory, missions, passport
from .access import AccessDenied, blocked, manage, overview, plan
from .audio import AudioError, _run_ffmpeg, wav_duration
from .config import Config
from .companions import CHARACTERS, EN_VOICES, RU_VOICES
from .db import Database, utc_now
from .llm import LLMError
from .levels import LEVELS, rules
from .prompts import build_text_turn, is_short_answer
from .service import NoSpeech, TeacherService
from .speech import SpeechError

WEB = Path(__file__).with_name("web")
log = logging.getLogger(__name__)


def authenticate(config: Config, raw: str) -> WebAppUser:
    try:
        session = safe_parse_webapp_init_data(config.telegram_token, raw)
        age = time.time() - session.auth_date.timestamp()
    except (ValueError, TypeError, OverflowError, OSError):
        raise web.HTTPUnauthorized() from None
    if not -30 <= age <= 3600 or not session.user:
        raise web.HTTPUnauthorized()
    if session.user.id <= 0 or session.user.is_bot:
        raise web.HTTPForbidden()
    if not config.public_access and session.user.id != config.allowed_user_id:
        raise web.HTTPForbidden()
    return session.user


async def dashboard(db: Database, uid: int, config: Config) -> dict:
    profile = await db.ensure_profile(uid)
    tz = ZoneInfo(config.timezone)
    today = utc_now().astimezone(tz).replace(hour=0, minute=0, second=0, microsecond=0)
    week = [(today - timedelta(days=n)) for n in range(6, -1, -1)]
    counts = await db.voice_days(uid, week[0], tz)
    fluency = await db.fluency_progress(uid, 7)
    words = await db.recent_words(uid, 8)
    progress = await game.status(db, uid, config.timezone)
    return {
        "london": await missions.chapter(db, uid),
        "game": progress,
        "friendship": (await memory.load(db, uid, config.timezone)).public(),
        "passport": await passport.collect(db, uid, progress),
        "access": await plan(db, uid, config),
        "name": profile.display_name, "interests": profile.interests or "",
        "speed": rules(profile.level).speed,
        "level": profile.level, "model": profile.teacher_model,
        "partner": {"name": profile.partner_name, "custom": profile.custom_style,
                    "en": profile.voice_en, "ru": profile.voice_ru},
        "choices": {"en": {k: v[0] for k, v in EN_VOICES.items()},
                    "ru": {k: v[0] for k, v in RU_VOICES.items()},
                    "styles": CHARACTERS, "fish": config.tts_backend == "fish" and bool(config.fish_api_key)},
        "style": profile.tutor_style, "translation": profile.translate_replies,
        "voice": profile.voice_replies, "only": profile.voice_only,
        "limit": config.max_voice_seconds,
        "days": [{"day": d.date().isoformat(), "count": counts.get(d.date().isoformat(), 0)}
                 for d in week],
        "total": profile.messages_total, "wpm": fluency.wpm,
        "vocabulary": await db.words_total(uid),
        "words": [{"word": w.word, "meaning": w.meaning} for w in words],
        "errors": [{"text": e.description, "count": e.count}
                   for e in await db.top_errors(uid, 5)],
        "history": await db.get_history(uid, config.history_limit),
    }


async def decode_voice(payload: bytes, media: str, folder: Path, config: Config) -> tuple[Path, float]:
    demux = {"audio/webm": "matroska", "audio/mp4": "mov", "audio/ogg": "ogg",
             "audio/wav": "wav", "video/mp4": "mov"}.get(media)
    if not demux:
        raise web.HTTPUnsupportedMediaType()
    src, wav = folder / "upload", folder / "student.wav"
    src.write_bytes(payload)
    await _run_ffmpeg(config.ffmpeg_bin, [
        "-nostdin", "-protocol_whitelist", "file", "-f", demux, "-i", str(src),
        "-map", "0:a:0", "-t", str(config.max_voice_seconds + 1), "-ar", "16000",
        "-ac", "1", "-c:a", "pcm_s16le", str(wav),
    ])
    seconds = wav_duration(wav)
    if seconds < 0.25 or seconds > config.max_voice_seconds + 0.5:
        raise web.HTTPBadRequest()
    return wav, seconds


def create_app(config: Config, db: Database, service: TeacherService, *, bot_name: str = "") -> web.Application:
    active: set[int] = set()
    introductions: dict[tuple, str] = {}
    opening_lock = asyncio.Lock()
    capacity = asyncio.Semaphore(4)

    @web.middleware
    async def guard(request, handler):
        if request.path.startswith("/api/"):
            user = authenticate(config, request.headers.get("X-Telegram-Init-Data", ""))
            request["uid"] = user.id
            request["first_name"] = user.first_name
            if await blocked(db, user.id):
                raise web.HTTPForbidden()
            if request.path.startswith("/api/admin") and user.id != config.allowed_user_id:
                raise web.HTTPForbidden()
        try:
            result = await handler(request)
        except missions.MissionConflict:
            raise web.HTTPConflict() from None
        except AccessDenied as exc:
            raise web.HTTPPaymentRequired(text=str(exc)) from None
        result.headers.update({
            "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
            "Content-Security-Policy": "default-src 'self'; script-src 'self' https://telegram.org; "
            "style-src 'self' 'unsafe-inline'; media-src 'self' data: blob:; "
            "object-src 'none'; base-uri 'none'; frame-ancestors 'self' https://web.telegram.org",
        })
        return result

    app = web.Application(middlewares=[guard], client_max_size=5 * 1024 * 1024)

    async def page(request):
        return web.FileResponse(WEB / (request.path[1:] or "index.html"))

    async def state(request):
        if config.public_access and request.query.get("ref"):
            await db.ensure_profile(request["uid"], invitation=request.query["ref"])
        data = await dashboard(db, request["uid"], config)
        code = data["access"].pop("code")
        if config.public_access:
            data["invite"] = f"https://t.me/{bot_name}?start=ref_{code}" if bot_name else code
        data["firstName"] = request["first_name"]
        return web.json_response(data)

    async def admin(request):
        try:
            page = int(request.query.get("page", "0"))
        except ValueError:
            raise web.HTTPBadRequest() from None
        if not 0 <= page <= 100000:
            raise web.HTTPBadRequest()
        return web.json_response(await overview(db, config, request.query.get("q", "")[:80], page))

    async def admin_change(request):
        try:
            action = await request.json()
            if not isinstance(action, dict):
                raise ValueError
            if not config.billing_enabled and action.get("action") in ("grant", "revoke"):
                raise web.HTTPBadRequest()
            await manage(db, config.allowed_user_id, action.get("id"), action.get("action"))
        except ValueError:
            raise web.HTTPBadRequest() from None
        return web.json_response({"ok": True})

    async def account(request):
        try:
            body = await request.json()
        except ValueError:
            raise web.HTTPBadRequest() from None
        if not isinstance(body, dict) or set(body) != {"name", "interests", "level"}:
            raise web.HTTPBadRequest()
        if not all(isinstance(value, str) for value in body.values()):
            raise web.HTTPBadRequest()
        name = " ".join(body["name"].split())
        topics = " ".join(body["interests"].split())
        if len(name) > 48 or len(topics) > 500 or body["level"] not in LEVELS:
            raise web.HTTPBadRequest()
        uid = request["uid"]
        await db.ensure_profile(uid)
        await db.update_profile(uid, display_name=name or None, interests=topics or None, level=body["level"])
        return await state(request)

    async def partner(request):
        try:
            choice = await request.json()
        except ValueError:
            raise web.HTTPBadRequest() from None
        if not isinstance(choice, dict) or set(choice) != {"name", "style", "custom", "en", "ru"}:
            raise web.HTTPBadRequest()
        if not all(isinstance(v, str) for v in choice.values()):
            raise web.HTTPBadRequest()
        name = " ".join(choice["name"].split())
        custom = " ".join(choice["custom"].split())
        if (len(name) > 32 or len(custom) > 300 or choice["en"] not in EN_VOICES
                or choice["ru"] not in RU_VOICES or choice["style"] not in CHARACTERS
                or (choice["style"] == "custom" and not custom)):
            raise web.HTTPBadRequest()
        uid = request["uid"]
        await db.ensure_profile(uid)
        await db.update_profile(uid, partner_name=name, voice_en=choice["en"], voice_ru=choice["ru"],
                                tutor_style=choice["style"], custom_style=custom)
        return await state(request)

    async def manage_memory(request):
        uid = request["uid"]
        try:
            body = await request.json()
            await db.ensure_profile(uid)
            await memory.change(db, uid, config.timezone, body)
        except ValueError:
            raise web.HTTPBadRequest() from None
        return await state(request)

    async def settings(request):
        values = {"teacher_model": ("gemini", "gpt"), "tutor_style": tuple(k for k in CHARACTERS if k != "custom"),
                  "level": tuple(LEVELS)}
        try:
            body = await request.json()
        except ValueError:
            raise web.HTTPBadRequest() from None
        if not isinstance(body, dict) or len(body) != 1:
            raise web.HTTPBadRequest()
        name, value = next(iter(body.items()))
        if name in ("voice_replies", "translate_replies", "voice_only"):
            if type(value) is not bool:
                raise web.HTTPBadRequest()
        elif value not in values.get(name, ()):
            raise web.HTTPBadRequest()
        uid = request["uid"]
        await db.ensure_profile(uid)
        await db.update_profile(uid, **body)
        return await state(request)

    async def shop(request):
        uid = request["uid"]
        try:
            body = await request.json()
            if not isinstance(body, dict) or set(body) != {"item"} or not isinstance(body["item"], str):
                raise web.HTTPBadRequest()
            await db.ensure_profile(uid)
            await passport.spend(db, uid, body["item"], config.timezone)
        except ValueError:
            raise web.HTTPBadRequest() from None
        except passport.Unavailable:
            raise web.HTTPConflict() from None
        return await state(request)

    async def mission_action(request):
        uid = request["uid"]
        if uid in active:
            raise web.HTTPTooManyRequests()
        try:
            data = await request.json()
        except ValueError:
            raise web.HTTPBadRequest() from None
        if not isinstance(data, dict) or data.get("action") not in ("hint", "replay"):
            raise web.HTTPBadRequest()
        hint = await missions.help_or_replay(
            db, uid, data.get("id"), data.get("revision"), data["action"]
        )
        return web.json_response({"hint": hint, "london": await missions.chapter(db, uid)})

    async def turn(request):
        uid = request["uid"]
        if uid in active:
            raise web.HTTPTooManyRequests()
        active.add(uid)
        try:
            async with capacity:
                return await process_turn(request, uid)
        finally:
            active.discard(uid)

    async def voice_mp3(uid, text, folder, translation="", tone="neutral"):
        try:
            voice = await service.voice_answer(uid, text, folder, translation=translation, tone=tone)
            if voice:
                mp3 = folder / "response.mp3"
                await _run_ffmpeg(config.ffmpeg_bin, ["-i", str(voice), "-b:a", "80k", str(mp3)])
                return base64.b64encode(mp3.read_bytes()).decode("ascii")
        except (AudioError, OSError, SpeechError):
            log.warning("Mini App: озвучка недоступна")
        return None

    async def opening(request):
        uid = request["uid"]
        try:
            body = await request.json()
        except ValueError:
            raise web.HTTPBadRequest() from None
        key = body.get("id") if isinstance(body, dict) else None
        if not isinstance(key, str) or key not in missions.SCENES:
            raise web.HTTPBadRequest()
        chapter = await missions.chapter(db, uid)
        item = next(s for s in chapter["items"] if s["id"] == key)
        if not item["unlocked"]:
            raise web.HTTPForbidden()
        profile = await db.ensure_profile(uid)
        cache_key = (key, profile.voice_en, profile.level)
        async with opening_lock:
            if cache_key not in introductions:
                with tempfile.TemporaryDirectory(prefix="opening-") as tmp:
                    sound = await voice_mp3(uid, item["opening"], Path(tmp))
                    if not sound:
                        raise web.HTTPServiceUnavailable()
                    introductions[cache_key] = sound
            return web.json_response({"audio": introductions[cache_key]})

    async def process_turn(request, uid):
        mission = None
        if "X-Mission" in request.headers:
            try:
                revision = int(request.headers.get("X-Revision", ""))
            except ValueError:
                raise web.HTTPBadRequest() from None
            mission = await missions.load(db, uid, request.headers["X-Mission"], revision)
        payload = await request.read()
        with tempfile.TemporaryDirectory(prefix="mini-") as tmp:
            folder = Path(tmp)
            context = {
                "trip": "Wait, really? You went there on your own? How did it go?",
                "peak": "You did it! How did you feel when you finally got there?",
            }.get(request.headers.get("X-Practice")) if not mission else None
            try:
                if request.content_type == "text/plain":
                    text = payload.decode("utf-8", errors="replace").strip()
                    if not 1 <= len(text) <= 2000:
                        raise web.HTTPBadRequest()
                    short = is_short_answer(text, config.short_answer_words)
                    result = await service.handle_turn(uid, build_text_turn(text, short), text, prompt=context, mission=mission)
                else:
                    wav, duration = await decode_voice(payload, request.content_type, folder, config)
                    result = await service.handle_turn(uid, "", "", wav_path=wav, duration=duration, prompt=context, mission=mission)
            except (NoSpeech, AudioError, SpeechError):
                raise web.HTTPUnprocessableEntity() from None
            except LLMError:
                raise web.HTTPServiceUnavailable() from None
            sound = None
            if result.voice_enabled:
                sound = await voice_mp3(uid, result.spoken_text, folder,
                                        result.spoken_translation, result.tone)
            return web.json_response({
                "london": await missions.chapter(db, uid) if mission else None,
                "mission": result.mission,
                "reward": result.reward,
                "student": result.student_text, "reply": result.spoken_text,
                "translation": result.spoken_translation, "only": result.voice_only,
                "feedback": unescape(re.sub(r"<[^>]+>", "", result.feedback)),
                "audio": sound, "voiceEnabled": result.voice_enabled,
            })
    for route in ("/", "/app.css", "/app.js", "/passport.js", "/passport.css", "/game.js", "/london.js", "/london.css", "/london.svg", "/trip.svg", "/sarah.mp3", "/kira.mp3", "/peak-en.mp3", "/peak-ru.mp3"):
        app.router.add_get(route, page)
    for style in ("neutral", "casual", "savage"):
        for lang in ("en", "ru"):
            app.router.add_get(f"/friend-{style}-{lang}.mp3", page)
    app.router.add_get("/samples/{file:[a-z-]+[.]mp3}", page)
    app.router.add_get("/samples/waves.json", page)
    app.router.add_post("/api/partner", partner)
    app.router.add_get("/api/state", state)
    app.router.add_get("/api/admin", admin)
    app.router.add_post("/api/admin", admin_change)
    app.router.add_post("/api/account", account)
    app.router.add_post("/api/settings", settings)
    app.router.add_post("/api/memory", manage_memory)
    app.router.add_post("/api/shop", shop)
    app.router.add_post("/api/mission", mission_action)
    app.router.add_post("/api/opening", opening)
    app.router.add_post("/api/turn", turn)
    return app


async def start_miniapp(bot: Bot, config: Config, db: Database, service: TeacherService):
    url = config.miniapp_url
    if not url or urlsplit(url).scheme != "https" or not urlsplit(url).hostname:
        raise ValueError("MINIAPP_URL должен быть HTTPS-адресом")
    runner = web.AppRunner(create_app(config, db, service, bot_name=(await bot.me()).username), access_log=None)
    await runner.setup()
    try:
        await web.TCPSite(runner, "0.0.0.0", 8080).start()
        try:
            await bot.set_chat_menu_button(
                chat_id=None if config.public_access else config.allowed_user_id,
                menu_button=MenuButtonWebApp(text="Болтай", web_app=WebAppInfo(url=url)),
            )
            log.info("Кнопка Mini App установлена, общий доступ: %s", config.public_access)
        except TelegramAPIError:
            log.error("Не удалось установить кнопку Mini App, чат продолжает работать")
    except Exception:
        await runner.cleanup()
        raise
    return runner
