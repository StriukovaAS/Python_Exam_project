import argparse
import json
import logging
import os
import sys
import time
from datetime import date, timedelta
from pathlib import Path

from prime.config import Settings, get_settings
from prime.external import fetch_external_data
from prime.reporting import build_report
from prime.storage import get_next_replay_date, save_replay_state

logger = logging.getLogger(__name__)


def setup_logging(settings: Settings | None = None) -> None:
    settings = settings or get_settings()
    settings.log_path.parent.mkdir(parents=True, exist_ok=True)
    handler = logging.FileHandler(settings.log_path, encoding="utf-8")
    console = logging.StreamHandler()
    formatter = logging.Formatter("%(asctime)s UTC [%(levelname)s] %(name)s: %(message)s")
    formatter.converter = time.gmtime
    handler.setFormatter(formatter)
    console.setFormatter(formatter)
    logging.basicConfig(level=logging.INFO, handlers=[handler, console], force=True)
    logging.getLogger("urllib3").setLevel(logging.WARNING)


def _date(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("Ожидается дата YYYY-MM-DD") from exc


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="prime", description="Мониторинг подписки ПРАЙМ")
    commands = parser.add_subparsers(dest="command", required=True)

    report = commands.add_parser("report", help="Отчет за дату; анализируется предыдущий день")
    report.add_argument("--date", required=True, type=_date)
    report.add_argument("--no-telegram", action="store_true", help="Не отправлять в Telegram")
    report.add_argument("--no-llm", action="store_true", help="Отключить LLM-слой (детерминированный отчет)")
    report.add_argument("--output", type=Path, help="Дополнительный путь для текстового отчета")

    replay = commands.add_parser("replay", help="Обработать следующий необработанный отчет")
    replay.add_argument("--no-telegram", action="store_true", help="Не отправлять в Telegram")
    replay.add_argument("--no-llm", action="store_true", help="Отключить LLM-слой (детерминированный отчет)")

    backfill = commands.add_parser("backfill", help="Пересчитать даты событий без Telegram")
    backfill.add_argument("--start", required=True, type=_date)
    backfill.add_argument("--end", required=True, type=_date)
    backfill.add_argument("--no-llm", action="store_true", help="Отключить LLM-слой (детерминированный отчет)")

    external = commands.add_parser("external", help="Проверить внешние источники за дату событий")
    external.add_argument("--date", required=True, type=_date)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if getattr(args, "no_llm", False):
        os.environ["PRIME_LLM_FORCE_OFF"] = "1"

    settings = get_settings()
    setup_logging(settings)

    if args.command == "report":
        result = build_report(
            args.date,
            send_telegram=not args.no_telegram,
            output_path=args.output,
            settings=settings,
        )
        sys.stdout.write(result.text + f"\n\nФайл отчета: {result.text_path}\n")
        return 0

    if args.command == "replay":
        next_date = get_next_replay_date(settings, settings.db_path)
        if next_date is None:
            message = f"История обработана до {settings.history_end}.\n"
            logger.info(message.strip())
            sys.stdout.write(message)
            return 0
        result = build_report(
            next_date,
            send_telegram=not args.no_telegram,
            settings=settings,
        )
        save_replay_state(next_date, settings.db_path)
        sys.stdout.write(
            f"Обработан отчет {next_date}; следующий запуск продолжит последовательность.\n"
            f"Файл отчета: {result.text_path}\n"
        )
        return 0

    if args.command == "backfill":
        if args.end < args.start:
            raise ValueError("--end не может быть раньше --start")
        current = args.start
        processed = 0
        while current <= args.end:
            report_date = current + timedelta(days=1)
            logger.info("Backfill: события %s, отчет %s", current, report_date)
            build_report(report_date, send_telegram=False, settings=settings)
            current += timedelta(days=1)
            processed += 1
        sys.stdout.write(f"Backfill завершен: обработано дат {processed}, Telegram не использовался.\n")
        return 0

    if args.command == "external":
        payload = fetch_external_data(args.date, settings)
        sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
