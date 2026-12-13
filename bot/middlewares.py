"""Доступ к кабинету только в личной переписке с ботом."""
from __future__ import annotations

import logging
from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware

from .access import AccessDenied, BLOCKED, blocked
from aiogram.types import CallbackQuery, Message, TelegramObject, User

log = logging.getLogger(__name__)

DENIED = "Это личный бот. Доступ закрыт."


class AllowedUserMiddleware(BaseMiddleware):
    def __init__(self, allowed_user_id: int, *, public: bool = False) -> None:
        self.public = public
        self.allowed_user_id = allowed_user_id

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        user: User | None = data.get("event_from_user")
        message = event.message if isinstance(event, CallbackQuery) else event
        chat = getattr(message, "chat", None)
        if not user or user.is_bot or not chat or chat.type != "private" or chat.id != user.id:
            if isinstance(event, CallbackQuery):
                await event.answer("Открой личный чат с ботом.", show_alert=True)
            return None
        if not self.public and user.id != self.allowed_user_id:
            log.warning(
                "Отказано в доступе: user_id=%s", getattr(user, "id", None)
            )
            if isinstance(event, Message):
                await event.answer(DENIED)
            elif isinstance(event, CallbackQuery):
                await event.answer(DENIED, show_alert=True)
            return None
        try:
            if await blocked(data["db"], user.id):
                raise AccessDenied(BLOCKED)
            return await handler(event, data)
        except AccessDenied as exc:
            await message.answer(str(exc))
            return None
