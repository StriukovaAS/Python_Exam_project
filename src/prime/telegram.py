import logging
import time
from pathlib import Path

import requests

from prime.config import Settings, get_settings

logger = logging.getLogger(__name__)


def split_message(text: str, limit: int = 4096) -> list[str]:
    if limit < 1:
        raise ValueError("Лимит сообщения должен быть положительным")
    parts = []
    remaining = text
    while len(remaining) > limit:
        split_at = remaining.rfind("\n", 0, limit)
        if split_at >= 0:
            parts.append(remaining[: split_at + 1])
            remaining = remaining[split_at + 1 :]
        else:
            parts.append(remaining[:limit])
            remaining = remaining[limit:]
    if remaining:
        parts.append(remaining)
    return parts or [""]


class TelegramSender:
    def __init__(self, settings: Settings | None = None):
        self.settings = settings or get_settings()
        if not self.settings.telegram_configured:
            raise RuntimeError("Telegram не настроен: проверьте TELEGRAM_BOT_TOKEN и TELEGRAM_CHAT_ID")

    def _request(
        self,
        method: str,
        data: dict,
        photo_path: Path | None = None,
    ) -> None:
        url = f"https://api.telegram.org/bot{self.settings.telegram_bot_token}/{method}"
        last_error: Exception | None = None
        for attempt in range(1, self.settings.request_retries + 1):
            files = None
            try:
                if photo_path is not None:
                    files = {"photo": (photo_path.name, photo_path.open("rb"), "image/png")}
                response = requests.post(
                    url,
                    data=data,
                    files=files,
                    timeout=self.settings.request_timeout,
                )
                response.raise_for_status()
                payload = response.json()
                if not payload.get("ok"):
                    raise RuntimeError("Telegram API вернул ok=false")
                logger.info("Telegram: метод %s выполнен", method)
                return
            except (requests.RequestException, RuntimeError, ValueError) as exc:
                last_error = exc
                logger.warning(
                    "Telegram: метод %s, попытка %d/%d, ошибка %s",
                    method,
                    attempt,
                    self.settings.request_retries,
                    type(exc).__name__,
                )
                if attempt < self.settings.request_retries:
                    time.sleep(0.5 * attempt)
            finally:
                if files is not None:
                    files["photo"][1].close()
        raise RuntimeError(f"Не удалось выполнить Telegram {method}") from last_error

    def send_message(self, text: str) -> None:
        for part in split_message(text):
            self._request(
                "sendMessage",
                {
                    "chat_id": self.settings.telegram_chat_id,
                    "text": part,
                    "disable_web_page_preview": "true",
                },
            )

    def send_photo(self, photo_path: Path, caption: str = "") -> None:
        if not photo_path.exists():
            raise FileNotFoundError(photo_path)
        self._request(
            "sendPhoto",
            {"chat_id": self.settings.telegram_chat_id, "caption": caption[:1024]},
            photo_path,
        )
