import json
import sqlite3
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from prime.anomalies import Anomaly
from prime.checks import CheckResult
from prime.config import Settings
from prime.db import LOCAL_DB_PATH, init_local_db


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def start_run(
    report_date: date,
    target_day: date,
    db_path: Path = LOCAL_DB_PATH,
) -> int:
    init_local_db(db_path)
    with sqlite3.connect(db_path) as conn:
        cursor = conn.execute(
            """
            INSERT INTO report_runs(report_date, event_date, status, started_at)
            VALUES (?, ?, 'running', ?)
            """,
            (report_date.isoformat(), target_day.isoformat(), _now()),
        )
        return int(cursor.lastrowid)


def finish_run(
    run_id: int,
    status: str,
    db_path: Path = LOCAL_DB_PATH,
    error: str | None = None,
    telegram_sent: bool = False,
) -> None:
    if status not in {"success", "failed"}:
        raise ValueError("Статус запуска должен быть success или failed")
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """
            UPDATE report_runs
            SET status = ?, finished_at = ?, error = ?, telegram_sent = ?
            WHERE run_id = ?
            """,
            (status, _now(), error, int(telegram_sent), run_id),
        )


def save_report_results(
    report_date: date,
    target_day: date,
    dq_results: list[CheckResult],
    weekly_metrics: dict,
    factors: dict,
    chart_path: Path,
    external: dict,
    anomalies: list[Anomaly],
    db_path: Path = LOCAL_DB_PATH,
) -> None:
    init_local_db(db_path)
    created_at = _now()
    with sqlite3.connect(db_path) as conn:
        conn.execute("DELETE FROM dq_results WHERE report_date = ?", (report_date.isoformat(),))
        conn.executemany(
            "INSERT INTO dq_results VALUES (?, ?, ?, ?, ?)",
            [
                (
                    report_date.isoformat(),
                    target_day.isoformat(),
                    result.name,
                    int(result.passed),
                    result.details,
                )
                for result in dq_results
            ],
        )
        conn.execute(
            "INSERT OR REPLACE INTO weekly_metrics VALUES (?, ?, ?)",
            (
                report_date.isoformat(),
                target_day.isoformat(),
                json.dumps(weekly_metrics, ensure_ascii=False),
            ),
        )
        conn.execute(
            "INSERT OR REPLACE INTO factor_results VALUES (?, ?, ?, ?)",
            (
                report_date.isoformat(),
                target_day.isoformat(),
                json.dumps(factors, ensure_ascii=False),
                str(chart_path),
            ),
        )
        conn.execute(
            "INSERT OR REPLACE INTO external_data VALUES (?, ?)",
            (target_day.isoformat(), json.dumps(external, ensure_ascii=False)),
        )
        conn.executemany(
            """
            INSERT OR IGNORE INTO alerts(
                alert_key, event_date, rule, current_value, baseline, message, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    anomaly.key,
                    target_day.isoformat(),
                    anomaly.rule,
                    anomaly.current_value,
                    anomaly.baseline,
                    anomaly.message,
                    created_at,
                )
                for anomaly in anomalies
            ],
        )


def is_delivered(kind: str, delivery_key: str, db_path: Path = LOCAL_DB_PATH) -> bool:
    init_local_db(db_path)
    with sqlite3.connect(db_path) as conn:
        row = conn.execute(
            "SELECT 1 FROM deliveries WHERE kind = ? AND delivery_key = ?",
            (kind, delivery_key),
        ).fetchone()
    return row is not None


def mark_delivered(kind: str, delivery_key: str, db_path: Path = LOCAL_DB_PATH) -> None:
    init_local_db(db_path)
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "INSERT OR REPLACE INTO deliveries VALUES (?, ?, ?)",
            (kind, delivery_key, _now()),
        )


def get_next_replay_date(
    settings: Settings,
    db_path: Path = LOCAL_DB_PATH,
) -> date | None:
    init_local_db(db_path)
    with sqlite3.connect(db_path) as conn:
        row = conn.execute(
            "SELECT last_processed_report_date FROM replay_state WHERE state_id = 1"
        ).fetchone()
    next_day = (
        date.fromisoformat(row[0]) + timedelta(days=1) if row else settings.replay_start
    )
    return next_day if next_day <= settings.history_end else None


def save_replay_state(report_date: date, db_path: Path = LOCAL_DB_PATH) -> None:
    init_local_db(db_path)
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "INSERT OR REPLACE INTO replay_state VALUES (1, ?)", (report_date.isoformat(),)
        )
