import logging
import sqlite3
from dataclasses import dataclass
from datetime import date, datetime, time, timezone
from pathlib import Path

import pandas as pd

from prime.config import Settings, get_settings
from prime.db import LOCAL_DB_PATH, init_local_db

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class CheckResult:
    name: str
    passed: bool
    details: str


def _sum(frame: pd.DataFrame, column: str) -> float:
    return float(frame[column].sum()) if not frame.empty else 0.0


def run_quality_checks(
    target_day: date,
    data: dict[str, pd.DataFrame],
    db_path: Path = LOCAL_DB_PATH,
    settings: Settings | None = None,
) -> tuple[bool, list[CheckResult]]:
    settings = settings or get_settings()
    results: list[CheckResult] = []
    payments = data["payments"]
    subscriptions = data["subscriptions"]
    activity = data["activity"]

    total_success = int(_sum(payments, "success_count"))
    total_failed = int(_sum(payments, "failed_count"))
    total_revenue = _sum(payments, "revenue")
    tx_count = int(_sum(activity, "tx_count"))
    sessions_count = int(_sum(activity, "sessions_count"))
    tickets_count = int(_sum(activity, "tickets_count"))

    if total_success == 0:
        results.append(CheckResult(
            "day_not_empty",
            False,
            f"За {target_day} нет успешных платежей; обращений в поддержку: {tickets_count}.",
        ))
    else:
        results.append(CheckResult("day_not_empty", True, f"Успешных платежей: {total_success}."))

    timestamps = pd.to_datetime(payments.get("max_paid_at"), errors="coerce", utc=True).dropna()
    if timestamps.empty:
        results.append(CheckResult(
            "day_completeness_time", False, "Нет временных меток платежей для проверки полноты дня."
        ))
    else:
        latest = timestamps.max()
        cutoff = datetime.combine(
            target_day, time(settings.dq_completeness_hour, 0), tzinfo=timezone.utc
        )
        passed = latest >= cutoff
        results.append(CheckResult(
            "day_completeness_time",
            passed,
            (
                f"Последний платеж: {latest.strftime('%H:%M UTC')}; "
                f"порог полноты: {settings.dq_completeness_hour:02d}:00 UTC."
            ),
        ))

    consistent = total_success == 0 or (tx_count > 0 and sessions_count > 0)
    results.append(CheckResult(
        "cross_table_consistency",
        consistent,
        f"Платежи={total_success}, успешные транзакции={tx_count}, сессии={sessions_count}.",
    ))

    volume_passed = True
    volume_details = "Недостаточно истории для сравнения объема."
    if db_path.exists():
        init_local_db(db_path)
        with sqlite3.connect(db_path) as conn:
            history = pd.read_sql(
                """
                SELECT event_date, SUM(success_count) AS cnt
                FROM daily_payments
                WHERE event_date < ?
                GROUP BY event_date
                ORDER BY event_date DESC
                LIMIT 28
                """,
                conn,
                params=(target_day.isoformat(),),
            )
        history = history.loc[history["cnt"] > 0]
        if len(history) >= settings.dq_min_history:
            median_count = float(history["cnt"].median())
            if median_count > 0:
                ratio = total_success / median_count
                volume_passed = ratio >= settings.dq_volume_ratio
                volume_details = (
                    f"Платежей: {total_success}; медиана предыдущих дней: {median_count:.0f}; "
                    f"доля: {ratio:.0%}; минимум: {settings.dq_volume_ratio:.0%}."
                )
    results.append(CheckResult("volume_vs_median", volume_passed, volume_details))

    numeric_columns = ("success_count", "failed_count", "revenue")
    invalid_numbers = any(
        (payments[column] < 0).any() for column in numeric_columns if column in payments
    )
    activity_columns = ("tx_count", "tx_turnover", "sessions_count", "tickets_count")
    invalid_numbers = invalid_numbers or any(
        (activity[column] < 0).any() for column in activity_columns if column in activity
    )
    attempts = total_success + total_failed
    fail_rate = total_failed / attempts if attempts else 0.0
    values_passed = not invalid_numbers and fail_rate <= settings.dq_max_fail_rate
    results.append(CheckResult(
        "values_and_fail_rate",
        values_passed,
        (
            f"Отрицательные значения: {'да' if invalid_numbers else 'нет'}; "
            f"доля неуспешных оплат: {fail_rate:.1%}; "
            f"максимум: {settings.dq_max_fail_rate:.0%}."
        ),
    ))

    subscription_columns = ("active_count", "new_count", "canceled_count")
    invalid_subscriptions = any(
        (subscriptions[column] < 0).any()
        for column in subscription_columns
        if column in subscriptions
    )
    results.append(CheckResult(
        "subscription_values",
        not invalid_subscriptions,
        "Количества подписок неотрицательны." if not invalid_subscriptions
        else "Обнаружены отрицательные количества подписок.",
    ))

    for result in results:
        logger.log(
            logging.INFO if result.passed else logging.WARNING,
            "DQ %s %s: %s",
            "OK" if result.passed else "FAIL",
            result.name,
            result.details,
        )
    return all(result.passed for result in results), results


def save_dq_results(
    report_date: date,
    target_day: date,
    results: list[CheckResult],
    db_path: Path = LOCAL_DB_PATH,
) -> None:
    init_local_db(db_path)
    report_str = report_date.isoformat()
    with sqlite3.connect(db_path) as conn:
        conn.execute("DELETE FROM dq_results WHERE report_date = ?", (report_str,))
        conn.executemany(
            "INSERT INTO dq_results VALUES (?, ?, ?, ?, ?)",
            [
                (report_str, target_day.isoformat(), result.name, int(result.passed), result.details)
                for result in results
            ],
        )
