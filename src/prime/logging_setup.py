import sys
from pathlib import Path
from loguru import logger


def setup_logging() -> None:
    """Настраивает логирование в файл и консоль."""
    # Убираем стандартный обработчик
    logger.remove()
    
    # Создаём папку для логов
    logs_dir = Path("logs")
    logs_dir.mkdir(exist_ok=True)
    
    # Логирование в файл (всё, включая DEBUG)
    logger.add(
        logs_dir / "prime.log",
        rotation="10 MB",      # Новый файл каждые 10 МБ
        retention="30 days",   # Хранить 30 дней
        level="DEBUG",
        format="{time:YYYY-MM-DD HH:mm:ss} | {level: <8} | {module}:{function}:{line} | {message}",
    )
    
    # Логирование в консоль (только INFO и выше)
    logger.add(
        sys.stderr,
        level="INFO",
        format="<level>{level: <8}</level> | {message}",
    )
    
    logger.info("Логирование настроено")