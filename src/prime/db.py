import logging
import sqlite3
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

import pandas as pd
from sqlalchemy import text

from prime.config import get_engine

logger = logging.getLogger(__name__)

LOCAL_DB_PATH = Path("data/prime_local.sqlite")


def init_local_db(db_path: Path = LOCAL_DB_PATH) -> None:
    """Создаёт таблицы в локальной SQLite, если их ещё нет."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(db_path) as conn:
        conn.executescript("""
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
        """)


def _utc_bounds(target_day: date) -> tuple[datetime, datetime]:
    """Возвращает полуоткрытый интервал [00:00 UTC, 00:00 UTC след. дня)."""
    start_dt = datetime.combine(target_day, time.min, tzinfo=timezone.utc)
    end_dt = start_dt + timedelta(days=1)
    return start_dt, end_dt


def fetch_day_from_source(target_day: date) -> dict[str, pd.DataFrame]:
    """Делает 3 параметризованных SQL-запроса к учебной базе ПРАЙМ за день target_day."""
    start_dt, end_dt = _utc_bounds(target_day)
    engine = get_engine()

    try:
        with engine.connect() as conn:
            conn.execute(text("SET TIME ZONE 'UTC'"))

            # Запрос 1: Платежи (выручка, успешные/неуспешные, время последнего платежа)
            sql_payments = text("""
                SELECT
                    COALESCE(c.acquisition_channel, 'без канала') AS channel,
                    COUNT(*) FILTER (WHERE p.status = 'success') AS success_count,
                    COUNT(*) FILTER (WHERE p.status = 'failed') AS failed_count,
                    COALESCE(SUM(p.amount) FILTER (WHERE p.status = 'success'), 0) AS revenue,
                    MAX(p.paid_at) AS max_paid_at
                FROM prime.payments p
                JOIN prime.subscriptions s ON s.subscription_id = p.subscription_id
                JOIN prime.clients c ON c.client_id = s.owner_client_id
                WHERE p.paid_at >= :start_dt AND p.paid_at < :end_dt
                GROUP BY 1
            """)
            df_payments = pd.read_sql(sql_payments, conn, params={"start_dt": start_dt, "end_dt": end_dt})

            # Запрос 2: Подписки (активные на конец дня, новые, отменённые — строго без заглядывания в будущее!)
            sql_subs = text("""
                SELECT
                    COALESCE(c.acquisition_channel, 'без канала') AS channel,
                    COUNT(*) FILTER (
                        WHERE s.started_at < :end_dt
                          AND (s.ended_at IS NULL OR s.ended_at >= :end_dt)
                    ) AS active_count,
                    COUNT(*) FILTER (
                        WHERE s.started_at >= :start_dt AND s.started_at < :end_dt
                    ) AS new_count,
                    COUNT(*) FILTER (
                        WHERE s.ended_at >= :start_dt AND s.ended_at < :end_dt
                    ) AS canceled_count
                FROM prime.subscriptions s
                JOIN prime.clients c ON c.client_id = s.owner_client_id
                WHERE s.started_at < :end_dt
                  AND (s.ended_at IS NULL OR s.ended_at >= :start_dt)
                GROUP BY 1
            """)
            df_subs = pd.read_sql(sql_subs, conn, params={"start_dt": start_dt, "end_dt": end_dt})

            # Запрос 3: Смежные таблицы (транзакции, сессии, поддержка) для метрик и проверки полноты дня
            sql_activity = text("""
                SELECT
                    (SELECT COUNT(*) FROM prime.transactions
                     WHERE occurred_at >= :start_dt AND occurred_at < :end_dt AND status = 'success') AS tx_count,
                    (SELECT COALESCE(SUM(amount), 0) FROM prime.transactions
                     WHERE occurred_at >= :start_dt AND occurred_at < :end_dt AND status = 'success' AND amount > 0) AS tx_turnover,
                    (SELECT COUNT(*) FROM prime.service_usage
                     WHERE started_at >= :start_dt AND started_at < :end_dt) AS sessions_count,
                    (SELECT COUNT(*) FROM prime.support_tickets
                     WHERE created_at >= :start_dt AND created_at < :end_dt) AS tickets_count
            """)
            df_activity = pd.read_sql(sql_activity, conn, params={"start_dt": start_dt, "end_dt": end_dt})

        logger.info(
            "Загружены данные за %s: платежей (строк агрегата)=%d, подписок=%d",
            target_day, len(df_payments), len(df_subs)
        )
        return {
            "payments": df_payments,
            "subscriptions": df_subs,
            "activity": df_activity,
        }
    finally:
        engine.dispose()


def save_day_to_local(target_day: date, data: dict[str, pd.DataFrame], db_path: Path = LOCAL_DB_PATH) -> None:
    """Атомарно (в одной транзакции) перезаписывает данные за target_day в локальную SQLite."""
    init_local_db(db_path)
    day_str = target_day.isoformat()

    with sqlite3.connect(db_path) as conn:
        # 1. Удаляем старые записи за этот день (защита от дублей при повторном запуске)
        conn.execute("DELETE FROM daily_payments WHERE event_date = ?", (day_str,))
        conn.execute("DELETE FROM daily_subscriptions WHERE event_date = ?", (day_str,))
        conn.execute("DELETE FROM daily_activity WHERE event_date = ?", (day_str,))

        # 2. Вставляем свежие данные
        df_p = data["payments"].copy()
        if not df_p.empty:
            df_p.insert(0, "event_date", day_str)
            df_p["max_paid_at"] = df_p["max_paid_at"].astype(str)
            df_p.to_sql("daily_payments", conn, if_exists="append", index=False)

        df_s = data["subscriptions"].copy()
        if not df_s.empty:
            df_s.insert(0, "event_date", day_str)
            df_s.to_sql("daily_subscriptions", conn, if_exists="append", index=False)

        df_a = data["activity"].copy()
        if not df_a.empty:
            df_a.insert(0, "event_date", day_str)
            df_a.to_sql("daily_activity", conn, if_exists="append", index=False)

    logger.info("Данные за %s успешно сохранены в %s", day_str, db_path)
