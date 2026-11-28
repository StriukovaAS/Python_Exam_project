import logging
import sqlite3
from dataclasses import dataclass
from datetime import date, datetime, time, timezone
from pathlib import Path

import pandas as pd

from prime.db import LOCAL_DB_PATH

logger = logging.getLogger(__name__)


@dataclass
class CheckResult:
    name: str
    passed: bool
    details: str


def run_quality_checks(
    target_day: date,
    data: dict[str, pd.DataFrame],
    db_path: Path = LOCAL_DB_PATH,
) -> tuple[bool, list[CheckResult]]:
    """
    Выполняет 5 проверок качества данных за target_day.
    Возвращает (all_passed: bool, results: list[CheckResult]).
    Если all_passed == False, бизнес-алёрты запускать нельзя!
    """
    results: list[CheckResult] = []
    df_p = data["payments"]
    df_a = data["activity"]

    total_success = int(df_p["success_count"].sum()) if not df_p.empty else 0
    total_failed = int(df_p["failed_count"].sum()) if not df_p.empty else 0
    total_revenue = float(df_p["revenue"].sum()) if not df_p.empty else 0.0

    tx_count = int(df_a["tx_count"].iloc[0]) if not df_a.empty else 0
    sessions_count = int(df_a["sessions_count"].iloc[0]) if not df_a.empty else 0
    tickets_count = int(df_a["tickets_count"].iloc[0]) if not df_a.empty else 0

    # 1. Проверка наличия данных за день (ловит 14-15 апреля)
    if total_success == 0:
        results.append(CheckResult(
            name="day_not_empty",
            passed=False,
            details=f"За {target_day} отсутствуют успешные платежи (тикеты поддержки: {tickets_count})."
        ))
    else:
        results.append(CheckResult(
            name="day_not_empty",
            passed=True,
            details=f"Успешных платежей: {total_success}."
        ))

    # 2. Проверка полноты суток по времени последнего платежа (ловит 30 августа / отчёт 31 августа)
    if not df_p.empty and df_p["max_paid_at"].notna().any():
        max_ts = pd.to_datetime(df_p["max_paid_at"], utc=True).max()
        cutoff_ts = datetime.combine(target_day, time(21, 0), tzinfo=timezone.utc)
        if max_ts < cutoff_ts:
            results.append(CheckResult(
                name="day_completeness_time",
                passed=False,
                details=f"Неполный день: последний платёж в {max_ts.strftime('%H:%M UTC')} (ожидалось после 21:00 UTC)."
            ))
        else:
            results.append(CheckResult(
                name="day_completeness_time",
                passed=True,
                details=f"Последний платёж в {max_ts.strftime('%H:%M UTC')}."
            ))
    else:
        results.append(CheckResult(
            name="day_completeness_time",
            passed=False,
            details="Нет временных меток платежей для проверки полноты дня."
        ))

    # 3. Согласованность таблиц (платежи vs транзакции и сессии)
    if total_success > 0 and (tx_count == 0 or sessions_count == 0):
        results.append(CheckResult(
            name="cross_table_consistency",
            passed=False,
            details=f"Рассинхрон выгрузки: платежей {total_success}, но транзакций={tx_count}, сессий={sessions_count}."
        ))
    else:
        results.append(CheckResult(
            name="cross_table_consistency",
            passed=True,
            details=f"Таблицы согласованы (tx={tx_count}, sessions={sessions_count})."
        ))

    # 4. Проверка объёма относительно исторической медианы из локальной БД
    volume_passed = True
    volume_msg = "Недостаточно истории в локальной БД для сравнения объёма."
    if db_path.exists():
        with sqlite3.connect(db_path) as conn:
            hist = pd.read_sql(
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
        if len(hist) >= 5:
            median_cnt = float(hist["cnt"].median())
            if median_cnt > 0 and total_success < median_cnt * 0.65:
                volume_passed = False
                volume_msg = (
                    f"Подозрительно низкий объём платежей: {total_success} "
                    f"против медианы {median_cnt:.0f} (-{(1 - total_success / median_cnt):.0%})."
                )
            else:
                volume_msg = f"Объём в норме: {total_success} (медиана {median_cnt:.0f})."

    results.append(CheckResult(name="volume_vs_median", passed=volume_passed, details=volume_msg))

    # 5. Инвариант корректности значений и доли ошибок шлюза
    total_attempts = total_success + total_failed
    fail_rate = (total_failed / total_attempts) if total_attempts > 0 else 0.0
    if total_revenue < 0 or fail_rate > 0.30:
        results.append(CheckResult(
            name="values_and_fail_rate",
            passed=False,
            details=f"Аномальные значения: revenue={total_revenue:.2f}, доля failed={fail_rate:.1%}."
        ))
    else:
        results.append(CheckResult(
            name="values_and_fail_rate",
            passed=True,
            details=f"Значения корректны (доля failed={fail_rate:.1%})."
        ))

    all_passed = all(r.passed for r in results)
    for r in results:
        level = logging.INFO if r.passed else logging.WARNING
        logger.log(level, "DQ [%s] %s: %s", "OK" if r.passed else "FAIL", r.name, r.details)

    return all_passed, results


def save_dq_results(
    report_date: date,
    target_day: date,
    results: list[CheckResult],
    db_path: Path = LOCAL_DB_PATH,
) -> None:
    """Сохраняет результаты проверок качества в локальную БД (для дашборда и логов)."""
    rep_str = report_date.isoformat()
    with sqlite3.connect(db_path) as conn:
        conn.execute("DELETE FROM dq_results WHERE report_date = ?", (rep_str,))
        rows = [
            (rep_str, target_day.isoformat(), r.name, int(r.passed), r.details)
            for r in results
        ]
        conn.executemany(
            "INSERT INTO dq_results (report_date, event_date, check_name, passed, details) VALUES (?, ?, ?, ?, ?)",
            rows,
        )
