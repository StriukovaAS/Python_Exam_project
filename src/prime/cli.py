from datetime import date
import typer
from loguru import logger
from prime.config import Settings
from prime.db import get_engine, check_connection, get_tables
from prime.logging_setup import setup_logging
from prime.extract import extract_daily_data_safe, list_tables_with_counts
from prime.storage import save_daily_data, load_daily_data

app = typer.Typer(help="Система мониторинга ПРАЙМ")


@app.command()
def report(report_date: date = typer.Option(..., help="Дата отчёта в формате ГГГГ-ММ-ДД")) -> None:
    """Полный отчёт за конкретную дату."""
    setup_logging()
    settings = Settings()
    logger.info(f"Запуск report за дату {report_date}")
    typer.echo(f"✅ Отчёт за {report_date} сформирован (заглушка).")


@app.command()
def replay() -> None:
    """Обработка следующего дня из истории."""
    setup_logging()
    settings = Settings()
    logger.info("Запуск replay")
    typer.echo("✅ Replay выполнен (заглушка).")


@app.command()
def backfill(start: date = typer.Option(...), end: date = typer.Option(...)) -> None:
    """Пересчёт периода без отправки в Telegram."""
    setup_logging()
    settings = Settings()
    logger.info(f"Запуск backfill с {start} по {end}")
    typer.echo(f"✅ Backfill {start} → {end} выполнен (заглушка).")


@app.command()
def check_db() -> None:
    """Проверка подключения к базе данных ПРАЙМ."""
    setup_logging()
    settings = Settings()
    logger.info("Проверка подключения к базе ПРАЙМ")
    
    engine = get_engine(settings)
    
    if check_connection(engine):
        typer.echo("✅ Подключение к базе ПРАЙМ успешно")
        tables = get_tables(engine)
        if tables:
            typer.echo(f"📊 Найдено таблиц: {len(tables)}")
            for table in tables[:10]:
                typer.echo(f"  - {table}")
    else:
        typer.echo("❌ Ошибка подключения к базе данных")
        raise typer.Exit(code=1)


@app.command()
def list_tables() -> None:
    """Показать список таблиц с количеством строк."""
    setup_logging()
    settings = Settings()
    engine = get_engine(settings)
    
    typer.echo("📋 Таблицы в базе ПРАЙМ:")
    typer.echo("-" * 50)
    
    tables_with_counts = list_tables_with_counts(engine)
    for table_name, count in tables_with_counts:
        typer.echo(f"  {table_name}: {count:,} строк")
    
    typer.echo("-" * 50)
    typer.echo(f"Всего таблиц: {len(tables_with_counts)}")


@app.command()
def extract(
    extract_date: date = typer.Option(..., help="Дата выгрузки в формате ГГГГ-ММ-ДД"),
    table: str = typer.Option("transactions", help="Имя таблицы для выгрузки"),
    date_col: str = typer.Option("created_at", help="Имя столбца с датой"),
) -> None:
    """Выгрузка данных из БД за дату и сохранение в локальный Parquet."""
    setup_logging()
    settings = Settings()
    logger.info(f"Запуск extract за дату {extract_date}")
    
    engine = get_engine(settings)
    
    # Выгружаем из БД
    df = extract_daily_data_safe(engine, str(extract_date), table, date_col)
    
    if df.empty:
        typer.echo(f"⚠️  Данных за {extract_date} в таблице {table} не найдено")
        typer.echo("💡 Попробуй другую таблицу или столбец даты")
        typer.echo("💡 Посмотри список таблиц: uv run prime list-tables")
    else:
        # Сохраняем локально
        save_daily_data(df, str(extract_date), settings.data_dir)
        typer.echo(f"✅ Выгружено и сохранено {len(df)} строк за {extract_date}")
        typer.echo(f"📊 Столбцы: {', '.join(df.columns[:5])}{'...' if len(df.columns) > 5 else ''}")