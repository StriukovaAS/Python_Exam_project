"""Расчёт бизнес-метрик ПРАЙМ."""
import logging
import sqlite3
from datetime import date, timedelta
from pathlib import Path
import pandas as pd

from prime.db import LOCAL_DB_PATH

logger = logging.getLogger(__name__)


def calculate_daily_metrics(target_day: date, db_path: Path = LOCAL_DB_PATH) -> dict:
    """Считает метрики за один день.
    
    Метрики:
    1. revenue — выручка (сумма успешных платежей)
    2. success_payments — количество успешных оплат
    3. avg_payment — средний платёж
    4. canceled_subs — отмены подписок
    5. active_subs — активные подписки на конец дня
    6. new_subs — новые подписки за день
    7. sessions — сессии использования сервиса
    8. tickets — обращения в поддержку
    9. mrr — Monthly Recurring Revenue (активные × средний платёж)
    10. churn_rate — доля оттока (отмены / активные)
    """
    day_str = target_day.isoformat()
    with sqlite3.connect(db_path) as conn:
        df_p = pd.read_sql(
            "SELECT * FROM daily_payments WHERE event_date = ?",
            conn, params=(day_str,),
        )
        df_s = pd.read_sql(
            "SELECT * FROM daily_subscriptions WHERE event_date = ?",
            conn, params=(day_str,),
        )
        df_a = pd.read_sql(
            "SELECT * FROM daily_activity WHERE event_date = ?",
            conn, params=(day_str,),
        )
    
    revenue = float(df_p["revenue"].sum()) if not df_p.empty else 0.0
    payments = int(df_p["success_count"].sum()) if not df_p.empty else 0
    failed = int(df_p["failed_count"].sum()) if not df_p.empty else 0
    avg_check = round(revenue / payments, 2) if payments > 0 else 0.0
    canceled = int(df_s["canceled_count"].sum()) if not df_s.empty else 0
    active = int(df_s["active_count"].sum()) if not df_s.empty else 0
    new_subs = int(df_s["new_count"].sum()) if not df_s.empty else 0
    sessions = int(df_a["sessions_count"].iloc[0]) if not df_a.empty else 0
    tickets = int(df_a["tickets_count"].iloc[0]) if not df_a.empty else 0
    
    # MRR (Monthly Recurring Revenue) = активные подписки × средний платёж
    mrr = round(active * avg_check, 2)
    
    # Churn rate = отмены / активные на конец дня
    churn_rate = round(canceled / active, 4) if active > 0 else 0.0
    
    return {
        "event_date": day_str,
        "revenue": round(revenue, 2),
        "success_payments": payments,
        "failed_payments": failed,
        "avg_payment": avg_check,
        "canceled_subs": canceled,
        "active_subs": active,
        "new_subs": new_subs,
        "sessions": sessions,
        "tickets": tickets,
        "mrr": mrr,
        "churn_rate": churn_rate,
    }


def calculate_weekly_metrics(target_day: date, db_path: Path = LOCAL_DB_PATH) -> dict:
    """Считает метрики за неделю (7 дней, заканчивающихся target_day)."""
    start_day = target_day - timedelta(days=6)
    start_str = start_day.isoformat()
    end_str = target_day.isoformat()
    
    with sqlite3.connect(db_path) as conn:
        df_p = pd.read_sql(
            "SELECT * FROM daily_payments WHERE event_date >= ? AND event_date <= ?",
            conn, params=(start_str, end_str),
        )
        df_s = pd.read_sql(
            "SELECT * FROM daily_subscriptions WHERE event_date >= ? AND event_date <= ?",
            conn, params=(start_str, end_str),
        )
        df_a = pd.read_sql(
            "SELECT * FROM daily_activity WHERE event_date >= ? AND event_date <= ?",
            conn, params=(start_str, end_str),
        )
    
    revenue = float(df_p["revenue"].sum()) if not df_p.empty else 0.0
    payments = int(df_p["success_count"].sum()) if not df_p.empty else 0
    avg_check = round(revenue / payments, 2) if payments > 0 else 0.0
    canceled = int(df_s["canceled_count"].sum()) if not df_s.empty else 0
    active = int(df_s["active_count"].sum()) if not df_s.empty else 0
    new_subs = int(df_s["new_count"].sum()) if not df_s.empty else 0
    sessions = int(df_a["sessions_count"].sum()) if not df_a.empty else 0
    tickets = int(df_a["tickets_count"].sum()) if not df_a.empty else 0
    
    # Средние дневные значения за неделю
    avg_daily_revenue = round(revenue / 7, 2)
    avg_daily_payments = round(payments / 7, 1)
    
    return {
        "period": f"{start_str} — {end_str}",
        "revenue": round(revenue, 2),
        "success_payments": payments,
        "avg_payment": avg_check,
        "canceled_subs": canceled,
        "active_subs": active,
        "new_subs": new_subs,
        "sessions": sessions,
        "tickets": tickets,
        "avg_daily_revenue": avg_daily_revenue,
        "avg_daily_payments": avg_daily_payments,
    }


def get_metrics_summary(target_day: date, db_path: Path = LOCAL_DB_PATH) -> dict:
    """Возвращает сводку: метрики за день + за неделю."""
    daily = calculate_daily_metrics(target_day, db_path)
    weekly = calculate_weekly_metrics(target_day, db_path)
    return {"daily": daily, "weekly": weekly}