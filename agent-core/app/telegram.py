"""Telegram Bot API helpers (notifications + human-in-the-loop approvals).

Telegram is the single human touchpoint (CONTRACT.md §6.3, and
../PRoject-Plans/Arch/01-SYSTEM-ARCHITECTURE.md §5). These helpers post messages
via the Bot API using ``httpx``. If ``TELEGRAM_BOT_TOKEN`` (or chat id) is
missing they no-op with a warning log rather than raising, so the pipeline keeps
running in environments without Telegram configured.

Note: the *blocking* "Send and Wait for Response" approval gate lives in n8n
(WF-approval). :func:`send_approval` here posts an actionable approval card with
inline Approve/Reject buttons for the given ``application_id``; n8n owns the
callback wait. Both helpers are safe to call from async request handlers.
"""

from __future__ import annotations

import logging
from typing import Any

import httpx

from app.config import get_settings

logger = logging.getLogger(__name__)

_API_BASE = "https://api.telegram.org"
_TIMEOUT = 15.0


def _credentials() -> tuple[str, str] | None:
    """Return ``(bot_token, chat_id)`` if both are configured, else ``None``."""

    settings = get_settings()
    if not settings.telegram_bot_token or not settings.telegram_chat_id:
        return None
    return settings.telegram_bot_token, settings.telegram_chat_id


async def _post(method: str, payload: dict[str, Any]) -> dict[str, Any] | None:
    """POST ``payload`` to a Bot API ``method``; return parsed JSON or ``None``.

    No-ops (returns ``None``) when credentials are absent. Network/API errors are
    logged and swallowed so notification failures never break the caller.
    """

    creds = _credentials()
    if creds is None:
        logger.warning(
            "Telegram not configured (missing TELEGRAM_BOT_TOKEN/CHAT_ID); "
            "skipping %s.",
            method,
        )
        return None

    token, _ = creds
    url = f"{_API_BASE}/bot{token}/{method}"
    try:
        async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
            response = await client.post(url, json=payload)
            response.raise_for_status()
            return response.json()
    except httpx.HTTPError as exc:
        logger.error("Telegram %s failed: %s", method, exc)
        return None


async def send_message(text: str) -> dict[str, Any] | None:
    """Send a plain notification to the configured chat.

    Returns the Bot API response JSON, or ``None`` if unconfigured/failed.
    """

    creds = _credentials()
    if creds is None:
        logger.warning("Telegram not configured; dropping message: %s", text)
        return None

    _, chat_id = creds
    return await _post(
        "sendMessage",
        {
            "chat_id": chat_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        },
    )


async def send_approval(text: str, application_id: str) -> dict[str, Any] | None:
    """Post an approval card with Approve/Reject buttons for an application.

    The inline buttons carry callback data ``approve:<application_id>`` /
    ``reject:<application_id>`` so n8n's WF-approval can correlate the human's
    tap with the right application.

    Returns the Bot API response JSON, or ``None`` if unconfigured/failed.
    """

    creds = _credentials()
    if creds is None:
        logger.warning(
            "Telegram not configured; dropping approval for application %s.",
            application_id,
        )
        return None

    _, chat_id = creds
    reply_markup = {
        "inline_keyboard": [
            [
                {"text": "✅ Approve", "callback_data": f"approve:{application_id}"},
                {"text": "❌ Reject", "callback_data": f"reject:{application_id}"},
            ]
        ]
    }
    return await _post(
        "sendMessage",
        {
            "chat_id": chat_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
            "reply_markup": reply_markup,
        },
    )
