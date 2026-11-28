import argparse
import json
import logging
import sqlite3
from datetime import date, timedelta
from pathlib import Path

import pandas as pd

from prime.checks import run_quality_checks, save_dq_results
from prime.db import LOCAL_DB_PATH, fetch_day_from_source, save_day_to_local
from prime.external import fetch_cbr_usd, fetch_moex_imoex

STATE_FILE = Path("data/replay_state.json")
START_DATE = date(2026, 8, 28)
END_DATE = date(2026, 8, 31)


def setup_logging() -> None:
    Path("logs").mkdir(exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        handlers=[
            logging.FileHandler("logs/prime.log", encoding="utf-8"),
            logging.StreamHandler(),
        ],
    )
    logging.getLogger("urllib3").setLevel(logging.WARNING)


def calculate_basic_metrics(target_day: date, db_path: Path = LOCAL_DB_PATH) -> dict:
    """Считает 3 базовые метрики из локальной SQLite за target_day."""
    day_str = target_day.isoformat()
    with sqlite3.connect(db_path) as conn:
        df_p = pd.read_sql("SELECT * FROM daily_payments WHERE event_date = ?", conn, params=(day_str,))
        df_s = pd.read_sql("SELECT * FROM daily_subscriptions WHERE event_date = ?", conn, params=(day_str,))

    revenue = float(df_p["revenue"].sum()) if not df_p.empty else 0.0
    payments = int(df_p["success_count"].sum()) if not df_p.empty else 0
    avg_check = round(revenue / payments, 2) if payments > 0 else 0.0
    canceled = int(df_s["canceled_count"].sum()) if not df_s.empty else 0

    return {
        "event_date": day_str,
        "revenue": round(revenue, 2),
        "success_payments": payments,
        "avg_payment": avg_check,
        "canceled_subs": canceled,
    }


def run_report(report_date: date, use_llm: bool = True) -> None:
    logger = logging.getLogger("prime.cli")
    target_day = report_date - timedelta(days=1)
    logger.info("=== Запуск отчёта за %s (анализируемый день: %s, LLM=%s) ===", report_date, target_day, use_llm)

    # 1. Выгрузка из учебной БД и сохранение в локальную SQLite
    raw_data = fetch_day_from_source(target_day)
    save_day_to_local(target_day, raw_data)

    # 2. Проверки качества данных (в т.ч. защита от неполного дня 31 августа)
    dq_ok, dq_results = run_quality_checks(target_day, raw_data)
    save_dq_results(report_date, target_day, dq_results)

    # 3. Внешние данные
    cbr = fetch_cbr_usd(target_day)
    moex = fetch_moex_imoex(target_day)

    # 4. Расчёт метрик
    metrics = calculate_basic_metrics(target_day)

    # 5. Вывод сводки в консоль (позже здесь подключится Qwen 130B и Discord)
    print("\n" + "=" * 50)
    print(f"ОТЧЁТ ПРАЙМ за {report_date} (события {target_day} UTC)")
    print("=" * 50)
    if not dq_ok:
        print("⚠️ ВНИМАНИЕ: ПРОВЕРКА КАЧЕСТВА ДАННЫХ НЕ ПРОЙДЕНА!")
        for r in dq_results:
            if not r.passed:
                print(f"  - [{r.name}] {r.details}")
        print("Бизнес-алёрты заблокированы до исправления выгрузки.")
    else:
        print("✅ Качество данных: ОК")

    print(f"\nМетрики за {target_day}:")
    print(f"  • Выручка:          {metrics['revenue']:,.2f} ₽".replace(",", " "))
    print(f"  • Успешных оплат:   {metrics['success_payments']}")
    print(f"  • Средний платёж:   {metrics['avg_payment']:.2f} ₽")
    print(f"  • Отмен подписок:   {metrics['canceled_subs']}")

    print("\nВнешний фон:")
    print(f"  • USD ЦБ РФ:        {cbr.get('usd_rate', 'ошибка')} ₽ (дата курса: {cbr.get('cbr_date', '-')})")
    print(f"  • Индекс IMOEX:     {moex.get('imoex_close', 'ошибка')} (торги: {moex.get('trade_date', '-')})")
    print("=" * 50 + "\n")


def get_next_replay_date() -> date | None:
    if not STATE_FILE.exists():
        return START_DATE
    state = json.loads(STATE_FILE.read_text(encoding="utf-8"))
    next_day = date.fromisoformat(state["last_processed_date"]) + timedelta(days=1)
    return next_day if next_day <= END_DATE else None


def save_replay_state(processed_date: date) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps({"last_processed_date": processed_date.isoformat()}), encoding="utf-8")
    tmp.replace(STATE_FILE)


def main() -> None:
    setup_logging()
    parser = argparse.ArgumentParser(prog="prime", description="CLI мониторинга ПРАЙМ")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_rep = sub.add_parser("report", help="Сформировать отчёт за конкретную дату")
    p_rep.add_argument("--date", required=True, help="Дата в формате YYYY-MM-DD")
    p_rep.add_argument("--no-llm", action="store_true", help="Отключить AI-агентов")

    p_play = sub.add_parser("replay", help="Обработать следующий день из истории")
    p_play.add_argument("--no-llm", action="store_true", help="Отключить AI-агентов")

    p_ext = sub.add_parser("external", help="Получить внешние данные (ЦБ и MOEX)")
    p_ext.add_argument("--date", required=True, help="Дата в формате YYYY-MM-DD")

    args = parser.parse_args()

    if args.cmd == "report":
        run_report(date.fromisoformat(args.date), use_llm=not args.no_llm)

    elif args.cmd == "replay":
        next_day = get_next_replay_date()
        if next_day is None:
            print("История завершена (достигнут конец 2026-08-31). Обрабатывать нечего.")
            return
        run_report(next_day, use_llm=not args.no_llm)
        save_replay_state(next_day)

    elif args.cmd == "external":
        d = date.fromisoformat(args.date)
        print("ЦБ РФ:", fetch_cbr_usd(d))
        print("MOEX: ", fetch_moex_imoex(d))


if __name__ == "__main__":
    main()
