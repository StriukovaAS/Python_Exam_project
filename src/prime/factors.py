"""Факторный анализ изменения выручки."""
import logging
import sqlite3
from datetime import date, timedelta
from pathlib import Path
import pandas as pd

from prime.db import LOCAL_DB_PATH

logger = logging.getLogger(__name__)


def factor_analysis_revenue(
    target_day: date,
    db_path: Path = LOCAL_DB_PATH,
) -> dict:
    """
    Разложение изменения выручки по формуле:
    Выручка = Активные подписки × Платежей на подписку × Средний платёж
    
    Сравнивает последние 7 дней с предыдущими 7 днями.
    Использует метод цепных подстановок.
    """
    # Период 1: предыдущие 7 дней
    period1_end = target_day - timedelta(days=7)
    period1_start = period1_end - timedelta(days=6)
    
    # Период 2: последние 7 дней
    period2_start = target_day - timedelta(days=6)
    period2_end = target_day
    
    def get_period_metrics(start: date, end: date) -> dict:
        start_str = start.isoformat()
        end_str = end.isoformat()
        with sqlite3.connect(db_path) as conn:
            df_p = pd.read_sql(
                "SELECT * FROM daily_payments WHERE event_date >= ? AND event_date <= ?",
                conn, params=(start_str, end_str),
            )
            df_s = pd.read_sql(
                "SELECT * FROM daily_subscriptions WHERE event_date >= ? AND event_date <= ?",
                conn, params=(start_str, end_str),
            )
        
        revenue = float(df_p["revenue"].sum()) if not df_p.empty else 0.0
        payments = int(df_p["success_count"].sum()) if not df_p.empty else 0
        active = int(df_s["active_count"].sum()) if not df_s.empty else 0
        
        avg_active = active / 7 if active > 0 else 0
        payments_per_sub = payments / avg_active if avg_active > 0 else 0
        avg_payment = revenue / payments if payments > 0 else 0
        
        return {
            "revenue": revenue,
            "avg_active": avg_active,
            "payments_per_sub": payments_per_sub,
            "avg_payment": avg_payment,
        }
    
    m1 = get_period_metrics(period1_start, period1_end)
    m2 = get_period_metrics(period2_start, period2_end)
    
    # Факторный анализ (цепные подстановки)
    revenue1 = m1["revenue"]
    revenue2 = m2["revenue"]
    delta_revenue = revenue2 - revenue1
    
    # Влияние изменения активных подписок
    factor_active = (m2["avg_active"] - m1["avg_active"]) * m1["payments_per_sub"] * m1["avg_payment"]
    
    # Влияние изменения платежей на подписку
    factor_payments = m2["avg_active"] * (m2["payments_per_sub"] - m1["payments_per_sub"]) * m1["avg_payment"]
    
    # Влияние изменения среднего платежа
    factor_avg = m2["avg_active"] * m2["payments_per_sub"] * (m2["avg_payment"] - m1["avg_payment"])
    
    return {
        "period1": f"{period1_start.isoformat()} — {period1_end.isoformat()}",
        "period2": f"{period2_start.isoformat()} — {period2_end.isoformat()}",
        "revenue_period1": round(revenue1, 2),
        "revenue_period2": round(revenue2, 2),
        "delta_revenue": round(delta_revenue, 2),
        "avg_active_period1": round(m1["avg_active"], 1),
        "avg_active_period2": round(m2["avg_active"], 1),
        "payments_per_sub_period1": round(m1["payments_per_sub"], 2),
        "payments_per_sub_period2": round(m2["payments_per_sub"], 2),
        "avg_payment_period1": round(m1["avg_payment"], 2),
        "avg_payment_period2": round(m2["avg_payment"], 2),
        "factor_active": round(factor_active, 2),
        "factor_payments": round(factor_payments, 2),
        "factor_avg": round(factor_avg, 2),
    }


def format_factor_analysis(factors: dict) -> str:
    """Форматирует факторный анализ для вывода в консоль/Telegram."""
    lines = [
        "📊 Факторный анализ выручки",
        "=" * 50,
        f"Период 1: {factors['period1']}",
        f"  Выручка: {factors['revenue_period1']:,.2f} ₽".replace(",", " "),
        f"Период 2: {factors['period2']}",
        f"  Выручка: {factors['revenue_period2']:,.2f} ₽".replace(",", " "),
        "",
        f"Изменение выручки: {factors['delta_revenue']:+,.2f} ₽".replace(",", " "),
        "",
        "Вклад факторов:",
        f"  • Активные подписки: {factors['factor_active']:+,.2f} ₽".replace(",", " "),
        f"  • Платежей на подписку: {factors['factor_payments']:+,.2f} ₽".replace(",", " "),
        f"  • Средний платёж: {factors['factor_avg']:+,.2f} ₽".replace(",", " "),
        "=" * 50,
    ]
    return "\n".join(lines)