import logging
import sqlite3
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

import pandas as pd
from sqlalchemy import text

from prime.config import PROJECT_ROOT, Settings, get_engine, get_settings

logger = logging.getLogger(__name__)

LOCAL_DB_PATH = PROJECT_ROOT / "data/prime_local.sqlite"


def init_local_db(db_path: Path = LOCAL_DB_PATH) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(db_path) as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS daily_payments (
                event_date TEXT NOT NULL,
                channel TEXT NOT NULL,
                success_count INTEGER NOT NULL,
                failed_count INTEGER NOT NULL,
                revenue REAL NOT NULL,
                max_paid_at TEXT,
                PRIMARY KEY (event_date, channel)
            );
            CREATE TABLE IF NOT EXISTS daily_subscriptions (
                event_date TEXT NOT NULL,
                channel TEXT NOT NULL,
                active_count INTEGER NOT NULL,
                new_count INTEGER NOT NULL,
                canceled_count INTEGER NOT NULL,
                PRIMARY KEY (event_date, channel)
            );
            CREATE TABLE IF NOT EXISTS daily_activity (
                event_date TEXT PRIMARY KEY,
                tx_count INTEGER NOT NULL,
                tx_turnover REAL NOT NULL,
                sessions_count INTEGER NOT NULL,
                tickets_count INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS dq_results (
                report_date TEXT NOT NULL,
                event_date TEXT NOT NULL,
                check_name TEXT NOT NULL,
                passed INTEGER NOT NULL,
                details TEXT,
                PRIMARY KEY (report_date, check_name)
            );
            CREATE TABLE IF NOT EXISTS daily_metrics (
                event_date TEXT PRIMARY KEY,
                payload TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS weekly_metrics (
                report_date TEXT PRIMARY KEY,
                event_date TEXT NOT NULL,
                payload TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS factor_results (
                report_date TEXT PRIMARY KEY,
                event_date TEXT NOT NULL,
                payload TEXT NOT NULL,
                chart_path TEXT
            );
            CREATE TABLE IF NOT EXISTS external_data (
                event_date TEXT PRIMARY KEY,
                payload TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS alerts (
                alert_key TEXT PRIMARY KEY,
                event_date TEXT NOT NULL,
                rule TEXT NOT NULL,
                current_value REAL NOT NULL,
                baseline REAL NOT NULL,
                message TEXT NOT NULL,
                created_at TEXT NOT NULL,
                sent_at TEXT
            );
            CREATE TABLE IF NOT EXISTS report_runs (
                run_id INTEGER PRIMARY KEY AUTOINCREMENT,
                report_date TEXT NOT NULL,
                event_date TEXT NOT NULL,
                status TEXT NOT NULL,
                started_at TEXT NOT NULL,
                finished_at TEXT,
                error TEXT,
                telegram_sent INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS deliveries (
                kind TEXT NOT NULL,
                delivery_key TEXT NOT NULL,
                delivered_at TEXT NOT NULL,
                PRIMARY KEY (kind, delivery_key)
            );
            CREATE TABLE IF NOT EXISTS replay_state (
                state_id INTEGER PRIMARY KEY CHECK (state_id = 1),
                last_processed_report_date TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_alerts_event_date ON alerts(event_date);
            CREATE INDEX IF NOT EXISTS idx_runs_started_at ON report_runs(started_at);
            """
        )


def _utc_bounds(target_day: date) -> tuple[datetime, datetime]:
    start_dt = datetime.combine(target_day, time.min, tzinfo=timezone.utc)
    return start_dt, start_dt + timedelta(days=1)


def _schema_sql(settings: Settings) -> str:
    settings.validate()
    return f'"{settings.schema}"'


def fetch_range_from_source(
    start_day: date,
    end_day: date,
    settings: Settings | None = None,
) -> dict[str, pd.DataFrame]:
    if end_day < start_day:
        raise ValueError("end_day не может быть раньше start_day")
    settings = settings or get_settings()
    start_dt, _ = _utc_bounds(start_day)
    _, end_dt = _utc_bounds(end_day)
    schema = _schema_sql(settings)
    engine = get_engine(settings)
    params = {"start_dt": start_dt, "end_dt": end_dt}

    payments_sql = text(
        f"""
        SELECT
            p.paid_at::date AS event_date,
            COALESCE(c.acquisition_channel, 'без канала') AS channel,
            COUNT(*) FILTER (WHERE p.status = 'success') AS success_count,
            COUNT(*) FILTER (WHERE p.status = 'failed') AS failed_count,
            COALESCE(SUM(p.amount) FILTER (WHERE p.status = 'success'), 0) AS revenue,
            MAX(p.paid_at) AS max_paid_at
        FROM {schema}.payments p
        JOIN {schema}.subscriptions s ON s.subscription_id = p.subscription_id
        JOIN {schema}.clients c ON c.client_id = s.owner_client_id
        WHERE p.paid_at >= :start_dt AND p.paid_at < :end_dt
        GROUP BY 1, 2
        ORDER BY 1, 2
        """
    )
    subscriptions_sql = text(
        f"""
        WITH days AS (
            SELECT generate_series(
                :start_dt,
                :end_dt - interval '1 day',
                interval '1 day'
            ) AS day_start
        ),
        channels AS (
            SELECT DISTINCT COALESCE(c.acquisition_channel, 'без канала') AS channel
            FROM {schema}.subscriptions s
            JOIN {schema}.clients c ON c.client_id = s.owner_client_id
        ),
        grid AS (
            SELECT d.day_start, c.channel
            FROM days d CROSS JOIN channels c
        ),
        starts AS (
            SELECT s.started_at::date AS event_date,
                   COALESCE(c.acquisition_channel, 'без канала') AS channel,
                   COUNT(*) AS cnt
            FROM {schema}.subscriptions s
            JOIN {schema}.clients c ON c.client_id = s.owner_client_id
            WHERE s.started_at < :end_dt
            GROUP BY 1, 2
        ),
        ends AS (
            SELECT s.ended_at::date AS event_date,
                   COALESCE(c.acquisition_channel, 'без канала') AS channel,
                   COUNT(*) AS cnt
            FROM {schema}.subscriptions s
            JOIN {schema}.clients c ON c.client_id = s.owner_client_id
            WHERE s.ended_at < :end_dt
            GROUP BY 1, 2
        ),
        prior AS (
            SELECT COALESCE(c.acquisition_channel, 'без канала') AS channel,
                   COUNT(*) FILTER (WHERE s.started_at < :start_dt) AS started_before,
                   COUNT(*) FILTER (WHERE s.ended_at < :start_dt) AS ended_before
            FROM {schema}.subscriptions s
            JOIN {schema}.clients c ON c.client_id = s.owner_client_id
            GROUP BY 1
        )
        SELECT
            g.day_start::date AS event_date,
            g.channel,
            COALESCE(p.started_before, 0)
                + COALESCE(SUM(st.cnt) OVER (
                    PARTITION BY g.channel ORDER BY g.day_start
                    ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW
                ), 0)
                - COALESCE(p.ended_before, 0)
                - COALESCE(SUM(en.cnt) OVER (
                    PARTITION BY g.channel ORDER BY g.day_start
                    ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW
                ), 0) AS active_count,
            COALESCE(st.cnt, 0) AS new_count,
            COALESCE(en.cnt, 0) AS canceled_count
        FROM grid g
        LEFT JOIN prior p ON p.channel = g.channel
        LEFT JOIN starts st ON st.event_date = g.day_start::date AND st.channel = g.channel
        LEFT JOIN ends en ON en.event_date = g.day_start::date AND en.channel = g.channel
        ORDER BY 1, 2
        """
    )
    activity_sql = text(
        f"""
        WITH days AS (
            SELECT generate_series(
                :start_dt,
                :end_dt - interval '1 day',
                interval '1 day'
            ) AS day_start
        ),
        tx AS (
            SELECT occurred_at::date AS event_date,
                   COUNT(*) FILTER (WHERE status = 'success') AS tx_count,
                   COALESCE(SUM(amount) FILTER (
                       WHERE status = 'success' AND amount > 0
                   ), 0) AS tx_turnover
            FROM {schema}.transactions
            WHERE occurred_at >= :start_dt AND occurred_at < :end_dt
            GROUP BY 1
        ),
        sessions AS (
            SELECT started_at::date AS event_date, COUNT(*) AS sessions_count
            FROM {schema}.service_usage
            WHERE started_at >= :start_dt AND started_at < :end_dt
            GROUP BY 1
        ),
        tickets AS (
            SELECT created_at::date AS event_date, COUNT(*) AS tickets_count
            FROM {schema}.support_tickets
            WHERE created_at >= :start_dt AND created_at < :end_dt
            GROUP BY 1
        )
        SELECT d.day_start::date AS event_date,
               COALESCE(tx.tx_count, 0) AS tx_count,
               COALESCE(tx.tx_turnover, 0) AS tx_turnover,
               COALESCE(sessions.sessions_count, 0) AS sessions_count,
               COALESCE(tickets.tickets_count, 0) AS tickets_count
        FROM days d
        LEFT JOIN tx ON tx.event_date = d.day_start::date
        LEFT JOIN sessions ON sessions.event_date = d.day_start::date
        LEFT JOIN tickets ON tickets.event_date = d.day_start::date
        ORDER BY 1
        """
    )

    try:
        with engine.connect() as conn:
            conn.execute(text("SET TIME ZONE 'UTC'"))
            payments = pd.read_sql(payments_sql, conn, params=params)
            subscriptions = pd.read_sql(subscriptions_sql, conn, params=params)
            activity = pd.read_sql(activity_sql, conn, params=params)
    finally:
        engine.dispose()

    logger.info(
        "Источник: период %s—%s, строк: платежи=%d, подписки=%d, активность=%d",
        start_day,
        end_day,
        len(payments),
        len(subscriptions),
        len(activity),
    )
    return {"payments": payments, "subscriptions": subscriptions, "activity": activity}


def extract_day(data: dict[str, pd.DataFrame], target_day: date) -> dict[str, pd.DataFrame]:
    day_str = target_day.isoformat()
    result = {}
    for name, frame in data.items():
        dates = pd.to_datetime(frame["event_date"]).dt.strftime("%Y-%m-%d")
        result[name] = frame.loc[dates == day_str].reset_index(drop=True).copy()
    return result


def fetch_day_from_source(target_day: date) -> dict[str, pd.DataFrame]:
    return fetch_range_from_source(target_day, target_day)


def _prepare_frame(frame: pd.DataFrame, start_day: date, end_day: date) -> pd.DataFrame:
    prepared = frame.copy()
    if "event_date" in prepared:
        prepared["event_date"] = pd.to_datetime(prepared["event_date"]).dt.strftime("%Y-%m-%d")
    if "max_paid_at" in prepared:
        timestamps = pd.to_datetime(prepared["max_paid_at"], errors="coerce", utc=True)
        prepared["max_paid_at"] = timestamps.map(
            lambda value: value.isoformat() if pd.notna(value) else None
        )
    if not prepared.empty:
        dates = prepared["event_date"]
        prepared = prepared.loc[(dates >= start_day.isoformat()) & (dates <= end_day.isoformat())]
    return prepared


def save_range_to_local(
    start_day: date,
    end_day: date,
    data: dict[str, pd.DataFrame],
    db_path: Path = LOCAL_DB_PATH,
) -> None:
    init_local_db(db_path)
    start_str, end_str = start_day.isoformat(), end_day.isoformat()
    tables = {
        "payments": "daily_payments",
        "subscriptions": "daily_subscriptions",
        "activity": "daily_activity",
    }
    with sqlite3.connect(db_path) as conn:
        for table in tables.values():
            conn.execute(
                f"DELETE FROM {table} WHERE event_date >= ? AND event_date <= ?",
                (start_str, end_str),
            )
        for key, table in tables.items():
            frame = _prepare_frame(data[key], start_day, end_day)
            if not frame.empty:
                frame.to_sql(table, conn, if_exists="append", index=False)
    logger.info("SQLite: атомарно сохранен период %s—%s", start_str, end_str)


def save_day_to_local(
    target_day: date,
    data: dict[str, pd.DataFrame],
    db_path: Path = LOCAL_DB_PATH,
) -> None:
    save_range_to_local(target_day, target_day, data, db_path)


def load_raw_day(target_day: date, db_path: Path = LOCAL_DB_PATH) -> dict[str, pd.DataFrame]:
    day_str = target_day.isoformat()
    with sqlite3.connect(db_path) as conn:
        return {
            "payments": pd.read_sql(
                "SELECT * FROM daily_payments WHERE event_date = ?", conn, params=(day_str,)
            ),
            "subscriptions": pd.read_sql(
                "SELECT * FROM daily_subscriptions WHERE event_date = ?", conn, params=(day_str,)
            ),
            "activity": pd.read_sql(
                "SELECT * FROM daily_activity WHERE event_date = ?", conn, params=(day_str,)
            ),
        }
