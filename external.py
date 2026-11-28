import logging
import time
import xml.etree.ElementTree as ET
from datetime import date, timedelta

import requests
import urllib3
logger = logging.getLogger(__name__)

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
def _get_with_retries(url: str, retries: int = 3, timeout: int = 10) -> requests.Response:
    """Выполняет HTTP GET с таймаутом и повторными попытками."""
    headers = {"User-Agent": "Mozilla/5.0 (PrimeMonitor/1.0)"}
    last_err = None
    for attempt in range(1, retries + 1):
        try:
            resp = requests.get(url, headers=headers, timeout=timeout, verify=False)
            resp.raise_for_status()
            return resp
        except requests.RequestException as exc:
            last_err = exc
            logger.warning("Ошибка запроса к %s (попытка %d/%d): %s", url, attempt, retries, exc)
            if attempt < retries:
                time.sleep(1.5 * attempt)
    raise RuntimeError(f"Не удалось получить данные от {url} после {retries} попыток") from last_err


def fetch_cbr_usd(target_day: date) -> dict:
    """Получает курс USD ЦБ РФ на дату target_day (в формате DD/MM/YYYY)."""
    date_str = target_day.strftime("%d/%m/%Y")
    cbr_host = "https://www." + "cbr.ru"
    cbr_path = f"/scripts/XML_daily.asp?date_req={date_str}"
    url = cbr_host + cbr_path
    try:
        resp = _get_with_retries(url)
        # ЦБ отдаёт XML в кодировке windows-1251
        xml_text = resp.content.decode("windows-1251")
        root = ET.fromstring(xml_text)
        actual_date = root.attrib.get("Date", date_str)

        for valute in root.findall("Valute"):
            char_code = valute.findtext("CharCode")
            if char_code == "USD":
                raw_val = valute.findtext("Value", "0").replace(",", ".")
                nominal = int(valute.findtext("Nominal", "1"))
                rate = float(raw_val) / nominal
                return {"status": "ok", "usd_rate": round(rate, 4), "cbr_date": actual_date}

        return {"status": "error", "error": "USD не найден в ответе ЦБ"}
    except Exception as exc:
        logger.error("Сбой загрузки курса ЦБ за %s: %s", target_day, exc)
        return {"status": "error", "error": str(exc)}


def fetch_moex_imoex(target_day: date) -> dict:
    """Получает последнее значение закрытия индекса IMOEX не позже target_day."""
    date_from = (target_day - timedelta(days=7)).isoformat()
    date_till = target_day.isoformat()
    host = "https://iss." + "moex.com"
    path = "/iss/history/engines/stock/markets/index/securities/IMOEX.json"
    query = f"?from={date_from}&till={date_till}&iss.meta=off&history.columns=TRADEDATE,CLOSE"
    url_m = host + path + query
    try:
        resp = _get_with_retries(url_m)
        payload = resp.json()
        rows = payload.get("history", {}).get("data", [])
        # Фильтруем строки, где есть цена закрытия
        valid_rows = [r for r in rows if len(r) >= 2 and r[1] is not None]
        if not valid_rows:
            return {"status": "error", "error": "Нет торговых данных IMOEX за последние 7 дней"}

        last_trade_date, close_val = valid_rows[-1][0], float(valid_rows[-1][1])
        return {"status": "ok", "imoex_close": round(close_val, 2), "trade_date": last_trade_date}
    except Exception as exc:
        logger.error("Сбой загрузки IMOEX за %s: %s", target_day, exc)
        return {"status": "error", "error": str(exc)}
