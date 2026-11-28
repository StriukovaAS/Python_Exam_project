"""CLI мониторинга ПРАЙМ.

Поддерживает команды:
  report   — полный отчёт за конкретную дату
  replay   — обработка следующего дня из истории
  external — получение внешних данных (ЦБ и MOEX)
  backfill — пересчёт периода без отправки в Telegram
"""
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
from prime.metrics import get_metrics_summary
from prime.factors import factor_analysis_revenue, format_factor_analysis

STATE_FILE = Path("data/replay_state.json")
START_DATE = date(2026, 8, 28)
END_DATE = date(2026, 8, 31)


def setup_logging() -> None:
    """Настраивает логирование в файл и консоль."""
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
        df_p = pd.read_sql(
            "SELECT * FROM daily_payments WHERE event_date = ?",
            conn, params=(day_str,),
        )
        df_s = pd.read_sql(
            "SELECT * FROM daily_subscriptions WHERE event_date = ?",
            conn, params=(day_str,),
        )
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
    """Формирует полный отчёт за report_date (анализирует события report_date - 1 день)."""
    logger = logging.getLogger("prime.cli")
    target_day = report_date - timedelta(days=1)
    logger.info(
        "=== Запуск отчёта за %s (анализируемый день: %s, LLM=%s) ===",
        report_date, target_day, use_llm,
    )
    
    # 1. Выгрузка из учебной БД и сохранение в локальную SQLite
    raw_data = fetch_day_from_source(target_day)
    save_day_to_local(target_day, raw_data)
    
    # 2. Проверки качества данных (в т.ч. защита от неполного дня 31 августа)
    dq_ok, dq_results = run_quality_checks(target_day, raw_data)
    save_dq_results(report_date, target_day, dq_results)
    
    # 3. Внешние данные
    cbr = fetch_cbr_usd(target_day)
    moex = fetch_moex_imoex(target_day)
    
    # 4. Расчёт метрик (день + неделя)
    metrics = get_metrics_summary(target_day)
    daily = metrics["daily"]
    weekly = metrics["weekly"]
    
    # 5. Факторный анализ
    factors = factor_analysis_revenue(target_day)
    
    # 6. Вывод сводки в консоль
    print("\n" + "=" * 60)
    print(f"ОТЧЁТ ПРАЙМ за {report_date} (события {target_day} UTC)")
    print("=" * 60)
    
    if not dq_ok:
        print("⚠️ ВНИМАНИЕ: ПРОВЕРКА КАЧЕСТВА ДАННЫХ НЕ ПРОЙДЕНА!")
        for r in dq_results:
            if not r.passed:
                print(f"  - [{r.name}] {r.details}")
        print("Бизнес-алёрты заблокированы до исправления выгрузки.")
    else:
        print("✅ Качество данных: ОК")
    
    print(f"\n📈 Метрики за день ({target_day}):")
    print(f"  • Выручка:            {daily['revenue']:,.2f} ₽".replace(",", " "))
    print(f"  • Успешных оплат:     {daily['success_payments']}")
    print(f"  • Неуспешных оплат:   {daily['failed_payments']}")
    print(f"  • Средний платёж:     {daily['avg_payment']:.2f} ₽")
    print(f"  • Отмен подписок:     {daily['canceled_subs']}")
    print(f"  • Активных подписок:  {daily['active_subs']}")
    print(f"  • Новых подписок:     {daily['new_subs']}")
    print(f"  • Сессий:             {daily['sessions']}")
    print(f"  • Обращений в подд.:  {daily['tickets']}")
    print(f"  • MRR:                {daily['mrr']:,.2f} ₽".replace(",", " "))
    print(f"  • Churn rate:         {daily['churn_rate']:.2%}")
    
    print(f"\n📊 Метрики за неделю ({weekly['period']}):")
    print(f"  • Выручка:            {weekly['revenue']:,.2f} ₽".replace(",", " "))
    print(f"  • Успешных оплат:     {weekly['success_payments']}")
    print(f"  • Ср. дневная выручка:{weekly['avg_daily_revenue']:,.2f} ₽".replace(",", " "))
    print(f"  • Ср. дневных оплат:  {weekly['avg_daily_payments']}")
    print(f"  • Отмен подписок:     {weekly['canceled_subs']}")
    print(f"  • Новых подписок:     {weekly['new_subs']}")
    
    print("\n" + format_factor_analysis(factors))
    
    print(f"\n🌍 Внешний фон:")
    print(f"  • USD ЦБ РФ:        {cbr.get('usd_rate', 'ошибка')} ₽ (дата курса: {cbr.get('cbr_date', '-')})")
    print(f"  • Индекс IMOEX:     {moex.get('imoex_close', 'ошибка')} (торги: {moex.get('trade_date', '-')})")
    print("=" * 60 + "\n")


def get_next_replay_date() -> date | None:
    """Возвращает следующую дату для обработки в режиме replay."""
    if not STATE_FILE.exists():
        return START_DATE
    state = json.loads(STATE_FILE.read_text(encoding="utf-8"))
    next_day = date.fromisoformat(state["last_processed_date"]) + timedelta(days=1)
    return next_day if next_day <= END_DATE else None


def save_replay_state(processed_date: date) -> None:
    """Сохраняет состояние replay (какой день последний обработан)."""
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(
        json.dumps({"last_processed_date": processed_date.isoformat()}),
        encoding="utf-8",
    )
    tmp.replace(STATE_FILE)


def main() -> None:
    """Точка входа CLI."""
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
    
    p_back = sub.add_parser("backfill", help="Пересчитать период без отправки в Telegram")
    p_back.add_argument("--start", required=True, help="Начальная дата YYYY-MM-DD")
    p_back.add_argument("--end", required=True, help="Конечная дата YYYY-MM-DD")
    p_back.add_argument("--no-llm", action="store_true", help="Отключить AI-агентов")
    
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
    
    elif args.cmd == "backfill":
        start = date.fromisoformat(args.start)
        end = date.fromisoformat(args.end)
        current = start
        logger = logging.getLogger("prime.cli")
        while current <= end:
            logger.info("Backfill: обработка %s", current)
            run_report(current + timedelta(days=1), use_llm=not args.no_llm)
            current += timedelta(days=1)
        print(f"Backfill завершён: {start} — {end}")

if __name__ == "__main__":
    main()