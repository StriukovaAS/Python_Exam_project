import logging
import os
import time
import xml.etree.ElementTree as ET
from datetime import date, timedelta

import certifi
import requests

from prime.config import PROJECT_ROOT, Settings, get_settings

logger = logging.getLogger(__name__)


def _ca_bundle() -> str:
    russian_root = PROJECT_ROOT / "src/prime/certs/russian_trusted_root_ca.pem"
    if not russian_root.exists():
        return certifi.where()
    bundle = PROJECT_ROOT / "data/prime_ca_bundle.pem"
    temporary = bundle.with_suffix(f".{os.getpid()}.tmp")
    try:
        if not bundle.exists() or bundle.stat().st_mtime < russian_root.stat().st_mtime:
            bundle.parent.mkdir(parents=True, exist_ok=True)
            temporary.write_text(
                certifi.contents() + "\n" + russian_root.read_text(encoding="utf-8"),
                encoding="utf-8",
            )
            temporary.replace(bundle)
    except OSError as exc:
        logger.warning("Не удалось обновить CA-bundle: %s", type(exc).__name__)
        return certifi.where()
    finally:
        temporary.unlink(missing_ok=True)
    return str(bundle)


def _change_pct(current: float, previous: float) -> float | None:
    if not previous:
        return None
    return round((current / previous - 1) * 100, 2)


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
            response = requests.get(
                url,
                params=params,
                headers={"User-Agent": "PrimeMonitor/1.0"},
                timeout=settings.request_timeout,
                verify=_ca_bundle(),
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
                "error": "Нет торговых данных IMOEX не позже даты отчета",
                "requested_date": target_day.isoformat(),
            }
        trade_date, close = valid_rows[-1]
        result = {
            "status": "ok",
            "imoex_close": round(float(close), 2),
            "trade_date": trade_date,
            "requested_date": target_day.isoformat(),
        }
        if len(valid_rows) >= 2:
            previous_trade_date, previous_close = valid_rows[-2]
            result.update({
                "previous_close": round(float(previous_close), 2),
                "previous_trade_date": previous_trade_date,
                "change_pct": _change_pct(float(close), float(previous_close)),
            })
        return result
    except Exception as exc:
        logger.error("MOEX за %s: %s", target_day, exc)
        return {"status": "error", "error": str(exc), "requested_date": target_day.isoformat()}


def fetch_external_data(target_day: date, settings: Settings | None = None) -> dict:
    cbr = fetch_cbr_usd(target_day, settings)
    if cbr["status"] == "ok":
        previous_cbr = fetch_cbr_usd(target_day - timedelta(days=1), settings)
        if previous_cbr["status"] == "ok":
            previous_rate = previous_cbr["usd_rate"]
            cbr.update({
                "previous_usd_rate": previous_rate,
                "previous_cbr_date": previous_cbr["cbr_date"],
                "change_pct": _change_pct(cbr["usd_rate"], previous_rate),
            })
    return {
        "cbr": cbr,
        "moex": fetch_moex_imoex(target_day, settings),
    }
