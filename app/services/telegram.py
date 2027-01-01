import logging

import httpx

from app.config import Settings
from app.models import Event

logger = logging.getLogger(__name__)

MAX_MESSAGE_LENGTH = 4096


class TelegramNotifier:
    def __init__(
        self, token: str, chat_id: str, http_client: httpx.AsyncClient | None = None
    ) -> None:
        self._url = f"https://api.telegram.org/bot{token}/sendMessage"
        self._chat_id = chat_id
        self._client = http_client or httpx.AsyncClient(timeout=10)

    async def send_alert(self, event: Event) -> None:
        """Send an alert. Failures are logged, never raised: the triage result stands anyway."""
        text = (
            f"[{event.priority.upper()}] {event.category}: {event.subject}\n"
            f"From: {event.sender} via {event.source}\n\n"
            f"{event.summary}\n\n"
            f"Event {event.id}"
        )
        try:
            # No parse_mode: event text is untrusted and must not be read as markup.
            response = await self._client.post(
                self._url, json={"chat_id": self._chat_id, "text": text[:MAX_MESSAGE_LENGTH]}
            )
        except httpx.HTTPError as exc:
            # httpx messages can contain the URL, and with it the bot token: log the type only.
            logger.warning("Telegram alert for %s failed: %s", event.id, type(exc).__name__)
            return
        if response.is_error:
            logger.warning("Telegram alert for %s failed: HTTP %s", event.id, response.status_code)

    async def aclose(self) -> None:
        await self._client.aclose()


def build_notifier(settings: Settings) -> TelegramNotifier | None:
    if settings.telegram_bot_token is None or settings.telegram_chat_id is None:
        return None
    return TelegramNotifier(
        settings.telegram_bot_token.get_secret_value(), settings.telegram_chat_id
    )
