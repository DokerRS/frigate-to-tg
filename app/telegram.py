"""Клиент Telegram Bot API (HTTP) с поддержкой прокси через httpx."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any

import httpx

from .config import TelegramConfig

log = logging.getLogger(__name__)

# После стольких сетевых ошибок подряд клиент пересоздаётся вместе с пулом соединений.
# Нужно для работы через прокси: полумёртвый keep-alive TCP к прокси может бесконечно
# уходить в таймаут, а новый клиент гарантированно поднимает свежее соединение.
RECREATE_AFTER_ERRORS = 3

# Загрузка видео (до VIDEO_MAX_MB) через прокси может идти долго — не обрываем её.
UPLOAD_HARD_TIMEOUT = 900.0


class TelegramError(Exception):
    """Ошибка Telegram Bot API."""

    def __init__(self, message: str, code: int | None = None):
        super().__init__(message)
        self.code = code


class TelegramBot:
    def __init__(self, cfg: TelegramConfig):
        self._cfg = cfg
        self._client = self._new_client()
        self._net_errors = 0
        self.last_ok_monotonic = time.monotonic()

    def _new_client(self) -> httpx.AsyncClient:
        cfg = self._cfg
        kwargs: dict[str, Any] = {
            "base_url": f"{cfg.api_base}/bot{cfg.bot_token}",
            "timeout": httpx.Timeout(cfg.timeout, read=cfg.poll_timeout + 10),
        }
        if cfg.proxy_url:
            kwargs["proxy"] = cfg.proxy_url
        return httpx.AsyncClient(**kwargs)

    async def close(self) -> None:
        await self._client.aclose()

    async def recreate_client(self) -> None:
        """Пересоздаёт клиент (и пул соединений к прокси), не роняя текущие вызовы."""
        old, self._client = self._client, self._new_client()
        log.warning("Пересоздаю HTTP-клиент Telegram (прокси недоступен)")
        try:
            await old.aclose()
        except Exception:  # noqa: BLE001 - best effort, новый клиент уже рабочий
            pass

    async def _on_network_error(self, what: str) -> None:
        self._net_errors += 1
        log.warning("Telegram: %s (подряд ошибок: %d)", what, self._net_errors)
        if self._net_errors >= RECREATE_AFTER_ERRORS:
            self._net_errors = 0
            await self.recreate_client()

    async def _call(
        self,
        method: str,
        *,
        data: dict | None = None,
        files: dict | None = None,
        hard_timeout: float | None = None,
    ) -> Any:
        """POST к Bot API. hard_timeout — жёсткий потолок запроса на случай зависания
        соединения (таймауты httpx считаются на операцию чтения, поэтому медленный
        стриминг может тянуться вечно)."""
        if hard_timeout is None:
            hard_timeout = self._cfg.timeout + 15
        try:
            resp = await asyncio.wait_for(
                self._client.post(f"/{method}", data=data, files=files), timeout=hard_timeout
            )
        except asyncio.TimeoutError:
            await self._on_network_error(f"{method} завис (больше {hard_timeout:.0f}с)")
            raise TelegramError(f"Telegram: запрос {method} превысил {hard_timeout:.0f}с") from None
        except httpx.HTTPError as exc:
            await self._on_network_error(f"сетевая ошибка {method}: {exc}")
            raise TelegramError(f"Сетевая ошибка Telegram ({method}): {exc}") from exc
        self._net_errors = 0
        self.last_ok_monotonic = time.monotonic()
        try:
            payload = resp.json()
        except ValueError:
            raise TelegramError(f"Telegram вернул не-JSON для {method}: HTTP {resp.status_code}") from None
        if not payload.get("ok"):
            raise TelegramError(
                f"{method}: {payload.get('description', 'unknown error')}",
                code=payload.get("error_code"),
            )
        return payload["result"]

    async def get_me(self) -> dict:
        return await self._call("getMe")

    async def get_updates(self, offset: int | None) -> list[dict]:
        data = {
            "timeout": int(self._cfg.poll_timeout),
            "allowed_updates": '["message","callback_query"]',
        }
        if offset:
            data["offset"] = offset
        # long poll: жёсткий потолок чуть больше серверного ожидания
        return await self._call(
            "getUpdates", data=data, hard_timeout=self._cfg.poll_timeout + 20
        )

    async def send_message(
        self,
        chat_id: int,
        text: str,
        thread_id: int | None = None,
        reply_to_message_id: int | None = None,
    ) -> dict:
        data: dict[str, Any] = {
            "chat_id": chat_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": "true",
        }
        if thread_id:
            data["message_thread_id"] = thread_id
        if reply_to_message_id:
            data["reply_to_message_id"] = reply_to_message_id
        return await self._call("sendMessage", data=data)

    async def send_photo(
        self,
        chat_id: int,
        photo: bytes,
        caption: str,
        thread_id: int | None = None,
        reply_markup: dict | None = None,
    ) -> dict:
        data: dict[str, Any] = {"chat_id": chat_id, "caption": caption, "parse_mode": "HTML"}
        if thread_id:
            data["message_thread_id"] = thread_id
        if reply_markup:
            data["reply_markup"] = json.dumps(reply_markup)
        files = {"photo": ("snapshot.jpg", photo, "image/jpeg")}
        return await self._call("sendPhoto", data=data, files=files, hard_timeout=180.0)

    async def send_video(
        self,
        chat_id: int,
        video: bytes,
        caption: str = "",
        thread_id: int | None = None,
        reply_to_message_id: int | None = None,
    ) -> dict:
        data: dict[str, Any] = {"chat_id": chat_id, "caption": caption, "parse_mode": "HTML"}
        if thread_id:
            data["message_thread_id"] = thread_id
        if reply_to_message_id:
            data["reply_to_message_id"] = reply_to_message_id
        files = {"video": ("clip.mp4", video, "video/mp4")}
        return await self._call("sendVideo", data=data, files=files, hard_timeout=UPLOAD_HARD_TIMEOUT)

    async def send_document(
        self,
        chat_id: int,
        document: bytes,
        caption: str = "",
        thread_id: int | None = None,
        reply_to_message_id: int | None = None,
    ) -> dict:
        data: dict[str, Any] = {"chat_id": chat_id, "caption": caption, "parse_mode": "HTML"}
        if thread_id:
            data["message_thread_id"] = thread_id
        if reply_to_message_id:
            data["reply_to_message_id"] = reply_to_message_id
        files = {"document": ("clip.mp4", document, "video/mp4")}
        return await self._call("sendDocument", data=data, files=files, hard_timeout=UPLOAD_HARD_TIMEOUT)

    async def answer_callback(self, callback_id: str, text: str | None = None, show_alert: bool = False) -> None:
        data: dict[str, Any] = {"callback_query_id": callback_id}
        if text:
            data["text"] = text
            data["show_alert"] = "true" if show_alert else "false"
        try:
            await self._call("answerCallbackQuery", data=data)
        except TelegramError as exc:
            log.debug("answerCallbackQuery: %s", exc)

    async def edit_reply_markup(self, chat_id: int, message_id: int, reply_markup: dict) -> None:
        data = {"chat_id": chat_id, "message_id": message_id, "reply_markup": json.dumps(reply_markup)}
        await self._call("editMessageReplyMarkup", data=data)
