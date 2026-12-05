import json
import sqlite3
from datetime import date, timedelta
from pathlib import Path

import pandas as pd

from prime.db import LOCAL_DB_PATH, init_local_db


def _sum(frame: pd.DataFrame, column: str) -> float:
    return float(frame[column].sum()) if not frame.empty else 0.0


def _daily_metrics(target_day: date, db_path: Path) -> dict:
    day_str = target_day.isoformat()
    with sqlite3.connect(db_path) as conn:
        payments = pd.read_sql(
            "SELECT * FROM daily_payments WHERE event_date = ?", conn, params=(day_str,)
        )
        subscriptions = pd.read_sql(
            "SELECT * FROM daily_subscriptions WHERE event_date = ?", conn, params=(day_str,)
        )
        activity = pd.read_sql(
            "SELECT * FROM daily_activity WHERE event_date = ?", conn, params=(day_str,)
        )

    revenue = _sum(payments, "revenue")
    successful = int(_sum(payments, "success_count"))
    failed = int(_sum(payments, "failed_count"))
    active = int(_sum(subscriptions, "active_count"))
    new = int(_sum(subscriptions, "new_count"))
    canceled = int(_sum(subscriptions, "canceled_count"))
    active_at_start = max(active + canceled - new, 0)
    attempts = successful + failed
    return {
        "event_date": day_str,
        "revenue": round(revenue, 2),
        "success_payments": successful,
        "failed_payments": failed,
        "avg_payment": round(revenue / successful, 2) if successful else 0.0,
        "payment_failure_rate": round(failed / attempts, 4) if attempts else 0.0,
        "active_subs": active,
        "new_subs": new,
        "canceled_subs": canceled,
        "churn_rate": round(canceled / active_at_start, 6) if active_at_start else 0.0,
        "sessions": int(_sum(activity, "sessions_count")),
        "tickets": int(_sum(activity, "tickets_count")),
    }


def calculate_daily_metrics(target_day: date, db_path: Path = LOCAL_DB_PATH) -> dict:
    init_local_db(db_path)
    return _daily_metrics(target_day, db_path)


def calculate_weekly_metrics(target_day: date, db_path: Path = LOCAL_DB_PATH) -> dict:
    init_local_db(db_path)
    start_day = target_day - timedelta(days=6)
    start_str, end_str = start_day.isoformat(), target_day.isoformat()
    with sqlite3.connect(db_path) as conn:
        payments = pd.read_sql(
            "SELECT * FROM daily_payments WHERE event_date >= ? AND event_date <= ?",
            conn,
            params=(start_str, end_str),
        )
        subscriptions = pd.read_sql(
            "SELECT * FROM daily_subscriptions WHERE event_date >= ? AND event_date <= ?",
            conn,
            params=(start_str, end_str),
        )
        activity = pd.read_sql(
            "SELECT * FROM daily_activity WHERE event_date >= ? AND event_date <= ?",
            conn,
            params=(start_str, end_str),
        )

    revenue = _sum(payments, "revenue")
    successful = int(_sum(payments, "success_count"))
    failed = int(_sum(payments, "failed_count"))
    canceled = int(_sum(subscriptions, "canceled_count"))
    new = int(_sum(subscriptions, "new_count"))

    calendar = pd.date_range(start_day, target_day, freq="D").strftime("%Y-%m-%d")
    daily_active = subscriptions.groupby("event_date")["active_count"].sum().reindex(calendar, fill_value=0)
    daily_new = subscriptions.groupby("event_date")["new_count"].sum().reindex(calendar, fill_value=0)
    daily_canceled = subscriptions.groupby("event_date")["canceled_count"].sum().reindex(calendar, fill_value=0)
    active_at_start = (daily_active + daily_canceled - daily_new).clip(lower=0)
    attempts = successful + failed
    return {
        "period": f"{start_str} — {end_str}",
        "start_date": start_str,
        "end_date": end_str,
        "revenue": round(revenue, 2),
        "success_payments": successful,
        "failed_payments": failed,
        "avg_payment": round(revenue / successful, 2) if successful else 0.0,
        "payment_failure_rate": round(failed / attempts, 6) if attempts else 0.0,
        "active_subs": int(daily_active.iloc[-1]),
        "avg_active_subs": round(float(daily_active.mean()), 2),
        "new_subs": new,
        "canceled_subs": canceled,
        "churn_rate": round(canceled / active_at_start.sum(), 6) if active_at_start.sum() else 0.0,
        "sessions": int(_sum(activity, "sessions_count")),
        "tickets": int(_sum(activity, "tickets_count")),
        "avg_daily_revenue": round(revenue / 7, 2),
        "avg_daily_payments": round(successful / 7, 1),
    }


def save_daily_metrics_for_range(
    start_day: date,
    end_day: date,
    db_path: Path = LOCAL_DB_PATH,
) -> None:
    init_local_db(db_path)
    rows = []
    current = start_day
    while current <= end_day:
        payload = _daily_metrics(current, db_path)
        rows.append((current.isoformat(), json.dumps(payload, ensure_ascii=False)))
        current += timedelta(days=1)
    with sqlite3.connect(db_path) as conn:
        conn.executemany(
            "INSERT OR REPLACE INTO daily_metrics(event_date, payload) VALUES (?, ?)", rows
        )


def save_weekly_metrics(
    report_date: date,
    target_day: date,
    payload: dict,
    db_path: Path = LOCAL_DB_PATH,
) -> None:
    init_local_db(db_path)
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "INSERT OR REPLACE INTO weekly_metrics VALUES (?, ?, ?)",
            (report_date.isoformat(), target_day.isoformat(), json.dumps(payload, ensure_ascii=False)),
        )


def get_metrics_summary(target_day: date, db_path: Path = LOCAL_DB_PATH) -> dict:
    return {
        "daily": calculate_daily_metrics(target_day, db_path),
        "weekly": calculate_weekly_metrics(target_day, db_path),
    }
