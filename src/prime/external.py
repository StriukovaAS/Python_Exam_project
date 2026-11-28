"""Запросы к внешним API: ЦБ РФ и MOEX ISS."""
import logging
from datetime import date
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
import xml.etree.ElementTree as ET

logger = logging.getLogger(__name__)


def _get_session() -> requests.Session:
    """Создаёт сессию с retry-логикой."""
    session = requests.Session()
    retry = Retry(
        total=3,
        backoff_factor=1,
        status_forcelist=[500, 502, 503, 504],
    )
    adapter = HTTPAdapter(max_retries=retry)
    session.mount("http://", adapter)
    session.mount("https://", adapter)
    return session


def fetch_cbr_usd(target_day: date) -> dict:
    """Получает курс USD от ЦБ РФ за target_day."""
    url = f"https://www.cbr.ru/scripts/XML_daily.asp?date_req={target_day.strftime('%d/%m/%Y')}"
    
    try:
        session = _get_session()
        response = session.get(url, timeout=10)
        response.raise_for_status()
        
        root = ET.fromstring(response.content)
        
        for valute in root.findall("Valute"):
            if valute.find("CharCode").text == "USD":
                value_str = valute.find("Value").text.replace(",", ".")
                return {
                    "usd_rate": float(value_str),
                    "cbr_date": target_day.isoformat(),
                }
        
        logger.warning("USD не найден в ответе ЦБ РФ за %s", target_day)
        return {"usd_rate": None, "cbr_date": target_day.isoformat(), "error": "USD not found"}
    
    except Exception as e:
        logger.error("Ошибка получения курса USD от ЦБ РФ: %s", e)
        return {"usd_rate": None, "cbr_date": target_day.isoformat(), "error": str(e)}


def fetch_moex_imoex(target_day: date) -> dict:
    """Получает закрытие индекса IMOEX с Мосбиржи за target_day."""
    url = "https://iss.moex.com/iss/history.json"
    params = {
        "iss.only": "history",
        "history.board_id": "IDX",
        "history.securities": "IMOEX",
        "history.from": target_day.isoformat(),
        "history.till": target_day.isoformat(),
    }
    
    try:
        session = _get_session()
        response = session.get(url, params=params, timeout=10)
        response.raise_for_status()
        
        data = response.json()
        history = data.get("history", {})
        columns = history.get("columns", [])
        data_rows = history.get("data", [])
        
        if not data_rows:
            logger.warning("Нет данных IMOEX за %s", target_day)
            return {"imoex_close": None, "trade_date": target_day.isoformat(), "error": "No data"}
        
        close_idx = columns.index("CLOSE") if "CLOSE" in columns else None
        date_idx = columns.index("TRADEDATE") if "TRADEDATE" in columns else None
        
        if close_idx is None or date_idx is None:
            return {"imoex_close": None, "trade_date": target_day.isoformat(), "error": "Columns not found"}
        
        close_value = data_rows[0][close_idx]
        trade_date = data_rows[0][date_idx]
        
        return {
            "imoex_close": float(close_value) if close_value else None,
            "trade_date": trade_date,
        }
    
    except Exception as e:
        logger.error("Ошибка получения IMOEX с MOEX: %s", e)
        return {"imoex_close": None, "trade_date": target_day.isoformat(), "error": str(e)}