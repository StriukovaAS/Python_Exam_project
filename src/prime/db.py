from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from loguru import logger

from prime.config import Settings


def get_engine(settings: Settings) -> Engine:
    """Создаёт движок SQLAlchemy для подключения к базе ПРАЙМ."""
    engine = create_engine(
        settings.prime_db_dsn,
        pool_pre_ping=True,  # Проверяет соединение перед использованием
        pool_size=5,         # Максимум 5 соединений в пуле
        max_overflow=10,     # Можно временно открыть ещё 10
        pool_timeout=30,     # Ждать соединение не больше 30 секунд
    )
    logger.info("Движок SQLAlchemy создан")
    return engine


def check_connection(engine: Engine) -> bool:
    """Проверяет, что подключение к базе работает."""
    try:
        with engine.connect() as conn:
            result = conn.execute(text("SELECT 1"))
            logger.info("Подключение к базе ПРАЙМ успешно")
            return True
    except Exception as e:
        logger.error(f"Ошибка подключения к базе: {e}")
        return False


def get_tables(engine: Engine) -> list[str]:
    """Возвращает список таблиц в базе данных."""
    try:
        with engine.connect() as conn:
            result = conn.execute(
                text("""
                    SELECT table_name 
                    FROM information_schema.tables 
                    WHERE table_schema = 'public'
                    ORDER BY table_name
                """)
            )
            tables = [row[0] for row in result]
            logger.info(f"Найдено таблиц: {len(tables)}")
            return tables
    except Exception as e:
        logger.error(f"Ошибка получения списка таблиц: {e}")
        return []