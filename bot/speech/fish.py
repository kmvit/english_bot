"""Fish Audio S3 Pro Free. У каждого языка свой голос и общая интонация."""
from __future__ import annotations

import asyncio
import logging
import re
from pathlib import Path

import httpx

from ..audio import _run_ffmpeg
from ..config import Config
from ..companions import EN_VOICES, RU_VOICES
from ..parsing import VOICE_TONES
from . import FISH, SpeechError

log = logging.getLogger(__name__)


class FishSynthesizer:
    name = FISH
    suffix = ".wav"

    def __init__(self, config: Config) -> None:
        self.config = config

    async def _part(self, client: httpx.AsyncClient, text: str, voice: str, tone: str) -> bytes:
        # Только разрешённые ремарки. Цитата ученика не должна управлять синтезом.
        line = text.replace("[", "").replace("]", "")
        if tone in VOICE_TONES and tone != "neutral":
            line = f"[{tone}] {line}"
        try:
            response = await client.post(
                "https://api.fish.audio/v1/tts",
                json={"text": line, "reference_id": voice, "format": "mp3"},
            )
            response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            raise SpeechError(f"Fish Audio HTTP {exc.response.status_code}") from exc
        except httpx.HTTPError as exc:
            raise SpeechError(f"Fish Audio: {type(exc).__name__}") from exc
        if not response.content or "json" in response.headers.get("content-type", ""):
            raise SpeechError("Fish Audio не вернул аудио")
        return response.content

    async def synthesize(
        self, text: str, out_path: Path, *, translation: str = "", tone: str = "neutral",
        voice_en: str = "sarah", voice_ru: str = "kira", speed: float = 1.0,
    ) -> int:
        cfg = self.config
        voice = EN_VOICES[voice_en][1] if voice_en in EN_VOICES and voice_en != "sarah" else cfg.fish_voice_en
        ru = RU_VOICES[voice_ru][1] if voice_ru in RU_VOICES and voice_ru != "kira" else cfg.fish_voice_ru
        if re.search("[А-Яа-яЁё]", text) and not re.search("[A-Za-z]", text):
            voice = ru
            speed = 1.0
            translation = ""
        async with httpx.AsyncClient(
            headers={"Authorization": f"Bearer {cfg.fish_api_key}", "model": "s3-pro-free"},
            proxy=cfg.proxy_url, timeout=25, trust_env=False,
        ) as client:
            parts = [self._part(client, text, voice, tone)]
            if translation:
                parts.append(self._part(client, translation, ru, tone))
            results = await asyncio.gather(*parts, return_exceptions=True)

        args = []
        chars = 0
        for index, result in enumerate(results):
            if isinstance(result, BaseException):
                if index == 0 or not isinstance(result, SpeechError):
                    raise result
                log.warning("Перевод остался без озвучки: %s", result)
                break
            source = out_path.with_suffix(f".{index}.mp3")
            source.write_bytes(result)
            args.extend(["-i", str(source)])
            chars += len(translation if index else text)
        # Меняем только английскую дорожку без изменения высоты голоса.
        if translation and isinstance(results[-1], bytes):
            args.extend(["-filter_complex",
                         f"[0:a]atempo={speed},apad=pad_dur=0.55[en];[en][1:a]concat=n=2:v=0:a=1"])
        elif speed != 1.0:
            args.extend(["-af", f"atempo={speed}"])
        await _run_ffmpeg(cfg.ffmpeg_bin, [*args, "-ac", "1", str(out_path)])
        return chars
