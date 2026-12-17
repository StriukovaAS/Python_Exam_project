import os
import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy import Engine, create_engine

PROJECT_ROOT = Path(__file__).resolve().parents[2]
load_dotenv(PROJECT_ROOT / ".env")


def _env_date(name: str, default: str) -> date:
    return date.fromisoformat(os.getenv(name, default))


def _env_path(name: str, default: str) -> Path:
    path = Path(os.getenv(name, default)).expanduser()
    return path if path.is_absolute() else PROJECT_ROOT / path


@dataclass(frozen=True)
class Settings:
    dsn: str | None
    schema: str
    db_path: Path
    log_path: Path
    reports_dir: Path
    replay_start: date
    history_end: date
    source_start: date
    history_days: int
    request_timeout: float
    request_retries: int
    telegram_bot_token: str | None
    telegram_chat_id: str | None
    dq_completeness_hour: int
    dq_volume_ratio: float
    dq_max_fail_rate: float
    dq_min_history: int
    alert_min_history: int
    alert_zscore: float
    alert_relative_change: float
    alert_failed_rate_delta: float
    alert_cooldown_days: int
    llm_enabled: bool
    llm_base_url: str
    llm_model: str
    llm_timeout: float
    llm_state_file: Path

    @classmethod
    def from_env(cls) -> "Settings":
        settings = cls(
            dsn=os.getenv("PRIME_DSN"),
            schema=os.getenv("PRIME_SCHEMA", "prime"),
            db_path=_env_path("PRIME_DB_PATH", "data/prime_local.sqlite"),
            log_path=_env_path("PRIME_LOG_PATH", "logs/prime.log"),
            reports_dir=_env_path("PRIME_REPORTS_DIR", "data/reports"),
            replay_start=_env_date("PRIME_REPLAY_START", "2026-08-10"),
            history_end=_env_date("PRIME_HISTORY_END", "2026-08-31"),
            source_start=_env_date("PRIME_SOURCE_START", "2025-01-06"),
            history_days=int(os.getenv("PRIME_HISTORY_DAYS", "70")),
            request_timeout=float(os.getenv("PRIME_HTTP_TIMEOUT", "10")),
            request_retries=int(os.getenv("PRIME_HTTP_RETRIES", "3")),
            telegram_bot_token=os.getenv("TELEGRAM_BOT_TOKEN"),
            telegram_chat_id=os.getenv("TELEGRAM_CHAT_ID"),
            dq_completeness_hour=int(os.getenv("PRIME_DQ_COMPLETENESS_HOUR", "21")),
            dq_volume_ratio=float(os.getenv("PRIME_DQ_VOLUME_RATIO", "0.65")),
            dq_max_fail_rate=float(os.getenv("PRIME_DQ_MAX_FAIL_RATE", "0.30")),
            dq_min_history=int(os.getenv("PRIME_DQ_MIN_HISTORY", "5")),
            alert_min_history=int(os.getenv("PRIME_ALERT_MIN_HISTORY", "4")),
            alert_zscore=float(os.getenv("PRIME_ALERT_ZSCORE", "3.5")),
            alert_relative_change=float(os.getenv("PRIME_ALERT_RELATIVE_CHANGE", "0.20")),
            alert_failed_rate_delta=float(os.getenv("PRIME_ALERT_FAILED_RATE_DELTA", "0.10")),
            alert_cooldown_days=int(os.getenv("PRIME_ALERT_COOLDOWN_DAYS", "6")),
            llm_enabled=os.getenv("LLM_ENABLED", "false").lower() == "true",
            llm_base_url=os.getenv("LLM_BASE_URL", "http://localhost:8080/v1").rstrip("/"),
            llm_model=os.getenv("LLM_MODEL", "Qwen3.8-Flash-Next"),
            llm_timeout=float(os.getenv("LLM_TIMEOUT", "90")),
            llm_state_file=_env_path("PRIME_LLM_STATE_FILE", "data/llm_switch.txt"),
        )
        settings.validate()
        return settings

    @property
    def is_llm_active(self) -> bool:
        if os.getenv("PRIME_LLM_FORCE_OFF") == "1":
            return False
        if self.llm_state_file.exists():
            return self.llm_state_file.read_text(encoding="utf-8").strip().lower() == "true"
        return self.llm_enabled

    def set_llm_state(self, enabled: bool) -> None:
        self.llm_state_file.parent.mkdir(parents=True, exist_ok=True)
        self.llm_state_file.write_text("true" if enabled else "false", encoding="utf-8")

    @property
    def telegram_configured(self) -> bool:
        placeholders = {"", "your_bot_token_here", "your_chat_id_here"}
        return (
            self.telegram_bot_token not in placeholders
            and self.telegram_chat_id not in placeholders
            and self.telegram_bot_token is not None
            and self.telegram_chat_id is not None
        )

    def validate(self) -> None:
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", self.schema):
            raise ValueError("PRIME_SCHEMA должна быть корректным именем схемы SQL")
        if self.history_days < 56:
            raise ValueError("PRIME_HISTORY_DAYS должна быть не меньше 56")
        if self.alert_cooldown_days < 0:
            raise ValueError("PRIME_ALERT_COOLDOWN_DAYS не может быть отрицательной")
        if self.request_retries < 1 or self.request_timeout <= 0:
            raise ValueError("Некорректные настройки HTTP")
        if self.history_end <= self.source_start:
            raise ValueError("PRIME_HISTORY_END должна быть позже PRIME_SOURCE_START")
        if not self.source_start < self.replay_start <= self.history_end:
            raise ValueError("PRIME_REPLAY_START должна входить в доступную историю")


def get_settings() -> Settings:
    return Settings.from_env()


def get_engine(settings: Settings | None = None) -> Engine:
    settings = settings or get_settings()
    if not settings.dsn:
        raise RuntimeError(
            "Не найдена переменная PRIME_DSN. Скопируйте .env.example в .env "
            "и укажите строку подключения из бота курса."
        )
    return create_engine(settings.dsn, pool_pre_ping=True)
