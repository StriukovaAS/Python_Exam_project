import pandas as pd
from pathlib import Path
from loguru import logger

def save_daily_data(df: pd.DataFrame, date: str, data_dir: str = "data") -> Path:
    """Сохраняет данные за день в Parquet. Перезаписывает файл, если он уже есть (защита от дубликатов)."""
    data_path = Path(data_dir)
    data_path.mkdir(exist_ok=True)
    
    file_path = data_path / f"prime_data_{date}.parquet"
    df.to_parquet(file_path, index=False)
    logger.info(f"Сохранено {len(df)} строк в {file_path}")
    return file_path

def load_daily_data(date: str, data_dir: str = "data") -> pd.DataFrame:
    """Загружает данные за день из локального Parquet."""
    file_path = Path(data_dir) / f"prime_data_{date}.parquet"
    if not file_path.exists():
        logger.warning(f"Файл {file_path} не найден")
        return pd.DataFrame()
    
    df = pd.read_parquet(file_path)
    logger.info(f"Загружено {len(df)} строк из {file_path}")
    return df