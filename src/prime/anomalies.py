import math
import sqlite3
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from statistics import median

from prime.config import Settings, get_settings
from prime.db import LOCAL_DB_PATH, init_local_db
from prime.metrics import calculate_daily_metrics


@dataclass(frozen=True)
class Anomaly:
    rule: str
    event_date: date
    current_value: float
    baseline: float
    message: str

    @property
    def key(self) -> str:
        return f"{self.event_date.isoformat()}:{self.rule}"


def robust_zscore(value: float, history: list[float]) -> float | None:
    if len(history) < 2:
        return None
    center = median(history)
    mad = median([abs(item - center) for item in history])
    if mad == 0:
        if value == center:
            return 0.0
        return math.copysign(math.inf, value - center)
    return 0.6745 * (value - center) / mad


def _is_extreme(value: float, history: list[float], threshold: float, direction: str) -> bool:
    score = robust_zscore(value, history)
    if score is None:
        return False
    return score <= -threshold if direction == "low" else score >= threshold


def detect_anomalies(
    target_day: date,
    db_path: Path = LOCAL_DB_PATH,
    settings: Settings | None = None,
) -> list[Anomaly]:
    settings = settings or get_settings()
    init_local_db(db_path)
    current = calculate_daily_metrics(target_day, db_path)
    history_days = [
        target_day - timedelta(weeks=weeks)
        for weeks in range(1, 9)
        if target_day - timedelta(weeks=weeks) >= settings.source_start
    ]
    history = [calculate_daily_metrics(day, db_path) for day in history_days]
    if len(history) < settings.alert_min_history:
        return []

    revenue_history = [float(item["revenue"]) for item in history]
    canceled_history = [float(item["canceled_subs"]) for item in history]
    failure_history = [float(item["payment_failure_rate"]) for item in history]
    sessions_history = [float(item["sessions"]) for item in history]
    anomalies: list[Anomaly] = []

    revenue_baseline = median(revenue_history)
    if revenue_baseline > 0:
        change = current["revenue"] / revenue_baseline - 1
        if (
            change <= -settings.alert_relative_change
            and _is_extreme(current["revenue"], revenue_history, settings.alert_zscore, "low")
        ):
            anomalies.append(Anomaly(
                "revenue_drop",
                target_day,
                current["revenue"],
                revenue_baseline,
                (
                    f"Выручка {current['revenue']:,.2f} ₽, медиана того же дня недели "
                    f"{revenue_baseline:,.2f} ₽ ({change:.1%}). Проверьте оплаты и каналы привлечения."
                ).replace(",", " "),
            ))

    canceled_baseline = median(canceled_history)
    canceled_delta = current["canceled_subs"] - canceled_baseline
    if (
        canceled_delta >= max(3, canceled_baseline * settings.alert_relative_change)
        and _is_extreme(current["canceled_subs"], canceled_history, settings.alert_zscore, "high")
    ):
        channel_details = ""
        with sqlite3.connect(db_path) as conn:
            channel_rows = conn.execute(
                """
                SELECT channel, canceled_count
                FROM daily_subscriptions
                WHERE event_date = ? AND canceled_count > 0
                ORDER BY canceled_count DESC
                """,
                (target_day.isoformat(),),
            ).fetchall()
        if channel_rows:
            channel, channel_canceled = channel_rows[0]
            channel_share = channel_canceled / current["canceled_subs"]
            formatted_channel_canceled = f"{channel_canceled:,}".replace(",", " ")
            channel_details = (
                f" Основной канал: {channel} — {formatted_channel_canceled} "
                f"({channel_share:.1%} всех отмен)."
            )
        anomalies.append(Anomaly(
            "cancellations_spike",
            target_day,
            current["canceled_subs"],
            canceled_baseline,
            (
                f"Отмены подписок: {current['canceled_subs']}, обычно {canceled_baseline:.0f} "
                f"в этот день недели (+{canceled_delta:.0f}).{channel_details} "
                "Проверьте причины отмен и изменения тарифов."
            ),
        ))

    failure_baseline = median(failure_history)
    failure_delta = current["payment_failure_rate"] - failure_baseline
    if (
        failure_delta >= settings.alert_failed_rate_delta
        and _is_extreme(
            current["payment_failure_rate"], failure_history, settings.alert_zscore, "high"
        )
    ):
        anomalies.append(Anomaly(
            "payment_failure_spike",
            target_day,
            current["payment_failure_rate"],
            failure_baseline,
            (
                f"Доля неуспешных оплат выросла до {current['payment_failure_rate']:.1%} "
                f"при обычном уровне {failure_baseline:.1%}. Проверьте платежный шлюз."
            ),
        ))

    sessions_baseline = median(sessions_history)
    if sessions_baseline > 0:
        sessions_change = current["sessions"] / sessions_baseline - 1
        if (
            sessions_change <= -settings.alert_relative_change
            and _is_extreme(current["sessions"], sessions_history, settings.alert_zscore, "low")
        ):
            anomalies.append(Anomaly(
                "sessions_drop",
                target_day,
                current["sessions"],
                sessions_baseline,
                (
                    f"Сессии использования: {current['sessions']}, обычно {sessions_baseline:.0f} "
                    f"({sessions_change:.1%}). Проверьте доступность сервиса и мобильные клиенты."
                ),
            ))
    return anomalies


def save_anomalies(anomalies: list[Anomaly], db_path: Path = LOCAL_DB_PATH) -> None:
    init_local_db(db_path)
    created_at = datetime.now(timezone.utc).isoformat()
    with sqlite3.connect(db_path) as conn:
        conn.executemany(
            """
            INSERT OR IGNORE INTO alerts(
                alert_key, event_date, rule, current_value, baseline, message, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    anomaly.key,
                    anomaly.event_date.isoformat(),
                    anomaly.rule,
                    anomaly.current_value,
                    anomaly.baseline,
                    anomaly.message,
                    created_at,
                )
                for anomaly in anomalies
            ],
        )


def filter_anomaly_repeats(
    anomalies: list[Anomaly],
    db_path: Path = LOCAL_DB_PATH,
    cooldown_days: int = 6,
) -> list[Anomaly]:
    init_local_db(db_path)
    filtered = []
    with sqlite3.connect(db_path) as conn:
        for anomaly in anomalies:
            previous = conn.execute(
                """
                SELECT 1 FROM alerts
                WHERE rule = ? AND event_date < ? AND event_date >= date(?, ?)
                LIMIT 1
                """,
                (
                    anomaly.rule,
                    anomaly.event_date.isoformat(),
                    anomaly.event_date.isoformat(),
                    f"-{cooldown_days} days",
                ),
            ).fetchone()
            if previous is None:
                filtered.append(anomaly)
    return filtered


def get_unsent_anomalies(
    target_day: date,
    db_path: Path = LOCAL_DB_PATH,
    cooldown_days: int = 6,
) -> list[Anomaly]:
    init_local_db(db_path)
    with sqlite3.connect(db_path) as conn:
        rows = conn.execute(
            """
            SELECT event_date, rule, current_value, baseline, message
            FROM alerts
            WHERE event_date = ? AND sent_at IS NULL
              AND NOT EXISTS (
                  SELECT 1 FROM alerts previous
                  WHERE previous.rule = alerts.rule
                    AND previous.event_date < alerts.event_date
                    AND previous.event_date >= date(alerts.event_date, ?)
              )
            ORDER BY rule
            """,
            (target_day.isoformat(), f"-{cooldown_days} days"),
        ).fetchall()
    return [Anomaly(row[1], date.fromisoformat(row[0]), row[2], row[3], row[4]) for row in rows]


def mark_alert_sent(anomaly: Anomaly, db_path: Path = LOCAL_DB_PATH) -> None:
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "UPDATE alerts SET sent_at = ? WHERE alert_key = ?",
            (datetime.now(timezone.utc).isoformat(), anomaly.key),
        )
