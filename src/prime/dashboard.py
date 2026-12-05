import json
import sqlite3
from datetime import timedelta
from pathlib import Path

import pandas as pd
import streamlit as st

from prime.config import get_settings
from prime.db import init_local_db

METRIC_NAMES = {
    "revenue": "Выручка, ₽",
    "success_payments": "Успешные оплаты",
    "avg_payment": "Средний платёж, ₽",
    "payment_failure_rate": "Доля ошибок оплаты",
    "active_subs": "Активные подписки",
    "new_subs": "Новые подписки",
    "canceled_subs": "Отмены подписок",
    "churn_rate": "Дневной отток",
    "sessions": "Сессии",
    "tickets": "Обращения в поддержку",
}


@st.cache_data(ttl=30)
def load_daily_metrics(db_path: str, modified_at: float) -> pd.DataFrame:
    with sqlite3.connect(db_path) as conn:
        rows = conn.execute("SELECT event_date, payload FROM daily_metrics ORDER BY event_date").fetchall()
    records = [json.loads(payload) for _, payload in rows]
    if not records:
        return pd.DataFrame()
    frame = pd.DataFrame(records)
    frame["event_date"] = pd.to_datetime(frame["event_date"])
    return frame.set_index("event_date")


@st.cache_data(ttl=30)
def load_table(db_path: str, modified_at: float, table: str) -> pd.DataFrame:
    allowed = {"dq_results", "alerts", "factor_results", "report_runs"}
    if table not in allowed:
        raise ValueError("Неизвестная таблица")
    with sqlite3.connect(db_path) as conn:
        return pd.read_sql(f"SELECT * FROM {table}", conn)


def main() -> None:
    st.set_page_config(page_title="ПРАЙМ — мониторинг", layout="wide")
    st.title("ПРАЙМ — мониторинг подписки")
    settings = get_settings()
    init_local_db(settings.db_path)
    modified_at = settings.db_path.stat().st_mtime
    metrics = load_daily_metrics(str(settings.db_path), modified_at)
    if metrics.empty:
        st.info("Нет сохранённых метрик. Сначала выполните `uv run prime report --date 2026-08-24 --no-telegram`.")
        st.stop()

    min_date = metrics.index.min().date()
    max_date = metrics.index.max().date()
    default_start = max(min_date, max_date - timedelta(days=29))
    selected_dates = st.sidebar.date_input(
        "Период",
        value=(default_start, max_date),
        min_value=min_date,
        max_value=max_date,
    )
    if not isinstance(selected_dates, tuple) or len(selected_dates) != 2:
        st.stop()
    start_date, end_date = selected_dates
    filtered = metrics.loc[
        (metrics.index.date >= start_date) & (metrics.index.date <= end_date)
    ]

    st.caption("Все графики используют сохранённые результаты; учебная база не вызывается.")
    latest = metrics.iloc[-1]
    columns = st.columns(4)
    columns[0].metric("Выручка последнего дня", f"{latest['revenue']:,.0f} ₽".replace(",", " "))
    columns[1].metric("Активные подписки", f"{latest['active_subs']:,.0f}".replace(",", " "))
    columns[2].metric("Отмены", f"{latest['canceled_subs']:,.0f}".replace(",", " "))
    columns[3].metric("Ошибки оплаты", f"{latest['payment_failure_rate']:.1%}")

    selected_metric = st.selectbox(
        "Метрика",
        options=list(METRIC_NAMES),
        format_func=lambda key: METRIC_NAMES[key],
    )
    st.subheader(METRIC_NAMES[selected_metric])
    st.line_chart(filtered[[selected_metric]], use_container_width=True)

    quality_tab, anomalies_tab, factors_tab, runs_tab = st.tabs([
        "Качество данных", "Аномалии", "Факторный анализ", "Запуски"
    ])
    with quality_tab:
        quality = load_table(str(settings.db_path), modified_at, "dq_results")
        if quality.empty:
            st.info("Проверки ещё не сохранены.")
        else:
            quality["passed"] = quality["passed"].map({1: "OK", 0: "FAIL"})
            st.dataframe(
                quality.sort_values(["report_date", "check_name"], ascending=[False, True]),
                use_container_width=True,
                hide_index=True,
            )
    with anomalies_tab:
        alerts = load_table(str(settings.db_path), modified_at, "alerts")
        if alerts.empty:
            st.info("Аномалии не обнаружены.")
        else:
            st.dataframe(
                alerts[["event_date", "rule", "message", "created_at", "sent_at"]].sort_values(
                    "event_date", ascending=False
                ),
                use_container_width=True,
                hide_index=True,
            )
    with factors_tab:
        factors = load_table(str(settings.db_path), modified_at, "factor_results")
        if factors.empty:
            st.info("Факторный анализ ещё не рассчитан.")
        else:
            report_date = st.selectbox(
                "Дата отчёта", factors["report_date"].sort_values(ascending=False).tolist()
            )
            selected = factors.loc[factors["report_date"] == report_date].iloc[0]
            payload = json.loads(selected["payload"])
            values = {
                "Активные подписки": payload["factor_active"],
                "Платежи на подписку": payload["factor_payments"],
                "Средний платёж": payload["factor_avg"],
            }
            st.write(f"Периоды: {payload['period1']} и {payload['period2']}")
            st.write(f"Изменение выручки: {payload['delta_revenue']:+,.2f} ₽".replace(",", " "))
            chart_path = Path(selected["chart_path"])
            if chart_path.exists():
                st.image(str(chart_path), use_container_width=True)
            else:
                st.bar_chart(pd.Series(values))
    with runs_tab:
        runs = load_table(str(settings.db_path), modified_at, "report_runs")
        st.dataframe(
            runs.sort_values("started_at", ascending=False),
            use_container_width=True,
            hide_index=True,
        )


if __name__ == "__main__":
    main()
