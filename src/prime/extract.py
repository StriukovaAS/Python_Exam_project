import pandas as pd
from sqlalchemy import text
from sqlalchemy.engine import Engine
from loguru import logger


def list_tables_with_counts(engine: Engine) -> list[tuple[str, int]]:
    """Возвращает список таблиц с количеством строк в каждой."""
    query = text("""
        SELECT table_name 
        FROM information_schema.tables 
        WHERE table_schema = 'public'
        ORDER BY table_name
    """)
    
    with engine.connect() as conn:
        tables = [row[0] for row in conn.execute(query)]
    
    result = []
    for table in tables:
        try:
            count_query = text(f"SELECT COUNT(*) FROM {table}")
            with engine.connect() as conn:
                count = conn.execute(count_query).scalar()
            result.append((table, count))
        except Exception as e:
            logger.warning(f"Не удалось посчитать строки в {table}: {e}")
            result.append((table, 0))
    
    return result


def extract_daily_data_safe(
    engine: Engine, 
    report_date: str, 
    table_name: str,
    date_column: str
) -> pd.DataFrame:
    """Безопасная выгрузка данных за дату."""
    check_query = text("""
        SELECT EXISTS (
            SELECT 1 FROM information_schema.tables 
            WHERE table_schema = 'public' AND table_name = :table_name
        )
    """)
    
    with engine.connect() as conn:
        exists = conn.execute(check_query, {"table_name": table_name}).scalar()
    
    if not exists:
        logger.error(f"Таблица {table_name} не найдена в базе")
        return pd.DataFrame()
    
    query = text(f"""
        SELECT *
        FROM {table_name}
        WHERE {date_column}::date = :report_date
    """)
    
    logger.info(f"Выгрузка из таблицы {table_name} за {report_date}")
    
    with engine.connect() as conn:
        df = pd.read_sql(query, conn, params={"report_date": report_date})
    
    logger.info(f"Загружено строк из БД: {len(df)}")
    return df