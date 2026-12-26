"""Webhook alerts for problems that need the owner."""

from __future__ import annotations

from http import HTTPStatus

from aiohttp import ClientError, ClientSession, ClientTimeout

from chronoclip import ChronoclipError

ALERT_TIMEOUT = ClientTimeout(total=15)
MAX_ALERT_CHARACTERS = 1500  # Discord rejects messages over 2,000


async def send_alert(url: str, message: str) -> None:
    """Post one message in the field names Discord, Slack, Home Assistant, Gotify and ntfy templates read."""
    text = message[:MAX_ALERT_CHARACTERS]
    payload = {"title": "Chronoclip", "message": text, "text": text, "content": text}
    try:
        async with ClientSession(timeout=ALERT_TIMEOUT) as session, session.post(url, json=payload) as response:
            status = response.status
    except (ClientError, TimeoutError, ValueError) as exc:
        # The URL often contains a secret, and some of these errors quote it.
        error = f"Could not reach the alert webhook: {type(exc).__name__}"
        raise ChronoclipError(error) from None
    if status >= HTTPStatus.MULTIPLE_CHOICES:
        error = f"The alert webhook answered HTTP {status}"
        raise ChronoclipError(error)
