import json
import sqlite3
from datetime import date, timedelta
from pathlib import Path

import pandas as pd

from prime.db import LOCAL_DB_PATH, init_local_db


def chain_substitution(before: dict, after: dict) -> dict:
    revenue_before = before["avg_active"] * before["payments_per_sub"] * before["avg_payment"]
    revenue_after = after["avg_active"] * after["payments_per_sub"] * after["avg_payment"]
    factor_active = (
        (after["avg_active"] - before["avg_active"])
        * before["payments_per_sub"]
        * before["avg_payment"]
    )
    factor_payments = (
        after["avg_active"]
        * (after["payments_per_sub"] - before["payments_per_sub"])
        * before["avg_payment"]
    )
    factor_avg = (
        after["avg_active"]
        * after["payments_per_sub"]
        * (after["avg_payment"] - before["avg_payment"])
    )
    return {
        "revenue_period1": revenue_before,
        "revenue_period2": revenue_after,
        "delta_revenue": revenue_after - revenue_before,
        "factor_active": factor_active,
        "factor_payments": factor_payments,
        "factor_avg": factor_avg,
    }


def factor_analysis_revenue(target_day: date, db_path: Path = LOCAL_DB_PATH) -> dict:
    init_local_db(db_path)
    previous_end = target_day - timedelta(days=7)
    previous_start = previous_end - timedelta(days=6)
    current_start = target_day - timedelta(days=6)

    def period_metrics(start_day: date, end_day: date) -> dict:
        start_str, end_str = start_day.isoformat(), end_day.isoformat()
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
        revenue = float(payments["revenue"].sum()) if not payments.empty else 0.0
        successful = int(payments["success_count"].sum()) if not payments.empty else 0
        calendar = pd.date_range(start_day, end_day).strftime("%Y-%m-%d")
        active = subscriptions.groupby("event_date")["active_count"].sum().reindex(
            calendar, fill_value=0
        )
        avg_active = float(active.mean())
        return {
            "avg_active": avg_active,
            "payments_per_sub": successful / avg_active if avg_active else 0.0,
            "avg_payment": revenue / successful if successful else 0.0,
        }

    before = period_metrics(previous_start, previous_end)
    after = period_metrics(current_start, target_day)
    factors = chain_substitution(before, after)
    rounded = {key: round(value, 2) for key, value in factors.items()}
    rounded.update({
        "period1": f"{previous_start.isoformat()} — {previous_end.isoformat()}",
        "period2": f"{current_start.isoformat()} — {target_day.isoformat()}",
        "avg_active_period1": round(before["avg_active"], 2),
        "avg_active_period2": round(after["avg_active"], 2),
        "payments_per_sub_period1": round(before["payments_per_sub"], 4),
        "payments_per_sub_period2": round(after["payments_per_sub"], 4),
        "avg_payment_period1": round(before["avg_payment"], 2),
        "avg_payment_period2": round(after["avg_payment"], 2),
    })
    rounded["rounding_residual"] = round(
        rounded["delta_revenue"]
        - rounded["factor_active"]
        - rounded["factor_payments"]
        - rounded["factor_avg"],
        2,
    )
    return rounded


def create_waterfall_chart(factors: dict, chart_path: Path) -> Path:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    chart_path.parent.mkdir(parents=True, exist_ok=True)
    labels = ["Прошлая\nнеделя", "Активные\nподписки", "Платежи\nна подписку", "Средний\nплатёж", "Текущая\nнеделя"]
    changes = [factors["factor_active"], factors["factor_payments"], factors["factor_avg"]]
    values = [factors["revenue_period1"], *changes, factors["revenue_period2"]]
    bottoms = [0.0]
    running = factors["revenue_period1"]
    for change in changes:
        bottoms.append(running if change >= 0 else running + change)
        running += change
    bottoms.append(0.0)
    colors = ["#4c78a8", *("#59a14f" if change >= 0 else "#e15759" for change in changes), "#4c78a8"]

    fig, ax = plt.subplots(figsize=(9, 4.8))
    bars = ax.bar(labels, [abs(value) for value in values], bottom=bottoms, color=colors)
    for bar, value in zip(bars, values):
        ax.text(
            bar.get_x() + bar.get_width() / 2,
            bar.get_y() + bar.get_height(),
            f"{value:+,.0f}" if bar is bars[1] or bar is bars[2] or bar is bars[3] else f"{value:,.0f}",
            ha="center",
            va="bottom",
            fontsize=9,
        )
    ax.set_title("Факторный анализ выручки, ₽")
    ax.set_ylabel("Выручка, ₽")
    ax.grid(axis="y", alpha=0.2)
    ax.spines[["top", "right"]].set_visible(False)
    fig.tight_layout()
    fig.savefig(chart_path, dpi=150, bbox_inches="tight")
    plt.close(fig)
    return chart_path


def save_factor_results(
    report_date: date,
    target_day: date,
    payload: dict,
    chart_path: Path,
    db_path: Path = LOCAL_DB_PATH,
) -> None:
    init_local_db(db_path)
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "INSERT OR REPLACE INTO factor_results VALUES (?, ?, ?, ?)",
            (
                report_date.isoformat(),
                target_day.isoformat(),
                json.dumps(payload, ensure_ascii=False),
                str(chart_path),
            ),
        )


def format_factor_analysis(factors: dict) -> str:
    return "\n".join([
        "Факторный анализ выручки",
        f"Прошлая неделя: {factors['revenue_period1']:,.2f} ₽".replace(",", " "),
        f"Текущая неделя: {factors['revenue_period2']:,.2f} ₽".replace(",", " "),
        f"Изменение: {factors['delta_revenue']:+,.2f} ₽".replace(",", " "),
        f"Активные подписки: {factors['factor_active']:+,.2f} ₽".replace(",", " "),
        f"Платежи на подписку: {factors['factor_payments']:+,.2f} ₽".replace(",", " "),
        f"Средний платёж: {factors['factor_avg']:+,.2f} ₽".replace(",", " "),
    ])
