import logging
import time
import xml.etree.ElementTree as ET
from datetime import date, timedelta

import requests
import urllib3
from requests.exceptions import SSLError

from prime.config import Settings, get_settings

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
logger = logging.getLogger(__name__)


def _get_with_retries(
    url: str,
    *,
    params: dict | None = None,
    settings: Settings | None = None,
) -> requests.Response:
    settings = settings or get_settings()
    last_error: requests.RequestException | None = None
    for attempt in range(1, settings.request_retries + 1):
        try:
            try:
                response = requests.get(
                    url,
                    params=params,
                    headers={"User-Agent": "PrimeMonitor/1.0"},
                    timeout=settings.request_timeout,
                )
            except SSLError:
                logger.info("HTTP GET %s: сработал SSL-fallback (отсутствуют сертификаты Минцифры РФ)", url)
                response = requests.get(
                    url,
                    params=params,
                    headers={"User-Agent": "PrimeMonitor/1.0"},
                    timeout=settings.request_timeout,
                    verify=False,
                )
            response.raise_for_status()
            return response
        except requests.RequestException as exc:
            last_error = exc
            logger.warning(
                "HTTP GET %s: попытка %d/%d не удалась (%s)",
                url,
                attempt,
                settings.request_retries,
                type(exc).__name__,
            )
            if attempt < settings.request_retries:
                time.sleep(0.5 * attempt)
    raise RuntimeError(f"Внешний источник недоступен: {url}") from last_error


def fetch_cbr_usd(target_day: date, settings: Settings | None = None) -> dict:
    try:
        response = _get_with_retries(
            "https://www.cbr.ru/scripts/XML_daily.asp",
            params={"date_req": target_day.strftime("%d/%m/%Y")},
            settings=settings,
        )
        root = ET.fromstring(response.content)
        for valute in root.findall("Valute"):
            if valute.findtext("CharCode") == "USD":
                nominal = int(valute.findtext("Nominal", "1"))
                value = float(valute.findtext("Value", "0").replace(",", "."))
                return {
                    "status": "ok",
                    "usd_rate": round(value / nominal, 4),
                    "cbr_date": root.attrib.get("Date", target_day.strftime("%d/%m/%Y")),
                    "requested_date": target_day.isoformat(),
                }
        return {"status": "error", "error": "USD не найден в ответе ЦБ РФ"}
    except Exception as exc:
        logger.error("ЦБ РФ за %s: %s", target_day, exc)
        return {"status": "error", "error": str(exc), "requested_date": target_day.isoformat()}


def fetch_moex_imoex(target_day: date, settings: Settings | None = None) -> dict:
    try:
        response = _get_with_retries(
            "https://iss.moex.com/iss/history/engines/stock/markets/index/securities/IMOEX.json",
            params={
                "from": (target_day - timedelta(days=10)).isoformat(),
                "till": target_day.isoformat(),
                "iss.meta": "off",
                "history.columns": "TRADEDATE,CLOSE",
            },
            settings=settings,
        )
        rows = response.json().get("history", {}).get("data", [])
        valid_rows = sorted(
            (row for row in rows if len(row) >= 2 and row[0] and row[1] is not None),
            key=lambda row: row[0],
        )
        if not valid_rows:
            return {
                "status": "error",
                "error": "Нет торговых данных IMOEX не позже даты отчёта",
                "requested_date": target_day.isoformat(),
            }
        trade_date, close = valid_rows[-1]
        return {
            "status": "ok",
            "imoex_close": round(float(close), 2),
            "trade_date": trade_date,
            "requested_date": target_day.isoformat(),
        }
    except Exception as exc:
        logger.error("MOEX за %s: %s", target_day, exc)
        return {"status": "error", "error": str(exc), "requested_date": target_day.isoformat()}


def fetch_external_data(target_day: date, settings: Settings | None = None) -> dict:
    return {
        "cbr": fetch_cbr_usd(target_day, settings),
        "moex": fetch_moex_imoex(target_day, settings),
    }
