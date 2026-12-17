import logging
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

from prime.anomalies import (
    Anomaly,
    detect_anomalies,
    filter_anomaly_repeats,
    get_unsent_anomalies,
    mark_alert_sent,
)
from prime.checks import CheckResult, run_quality_checks
from prime.config import Settings, get_settings
from prime.db import (
    extract_day,
    fetch_range_from_source,
    init_local_db,
    save_range_to_local,
)
from prime.external import fetch_external_data
from prime.factors import create_waterfall_chart, factor_analysis_revenue
from prime.metrics import (
    calculate_daily_metrics,
    get_metrics_summary,
    save_daily_metrics_for_range,
)
from prime.storage import (
    finish_run,
    is_delivered,
    mark_delivered,
    save_report_results,
    start_run,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ReportResult:
    report_date: date
    target_day: date
    text: str
    text_path: Path
    chart_path: Path
    dq_ok: bool
    anomalies: list[Anomaly]


def _money(value: float) -> str:
    return f"{value:,.2f} ₽".replace(",", " ")


def _change(current: float, previous: float) -> str:
    if previous == 0:
        return "н/д"
    return f"{current / previous - 1:+.1%}"


def _signed_int(value: int) -> str:
    return f"{value:+,}".replace(",", " ").replace("-", "−")


def _trend(change_pct: float | None) -> str:
    if change_pct is None:
        return "база сравнения недоступна"
    if change_pct > 0:
        return f"⬆️ +{change_pct:.2f}%"
    if change_pct < 0:
        return f"⬇️ {change_pct:.2f}%"
    return "➡️ 0.00%"


def _activity_rates(daily: dict) -> str:
    active = daily["active_subs"]
    if not active:
        return "• Сессии и обращения на активную подписку: н/д"
    return (
        f"• На активную подписку: {daily['sessions'] / active:.3f} сессии; "
        f"{daily['tickets'] / active * 1000:.2f} обращения на 1000 активных"
    )


def _external_section(external: dict) -> list[str]:
    lines = ["🌍 ВНЕШНИЙ ФОН"]
    cbr = external["cbr"]
    if cbr["status"] == "ok":
        lines.append(
            f"• USD ЦБ РФ: {cbr['usd_rate']:.4f} ₽ на {cbr['cbr_date']} "
            f"({_trend(cbr.get('change_pct'))} к предыдущему значению)"
        )
    else:
        lines.append(f"• USD ЦБ РФ: недоступно ({cbr['error']})")
    moex = external["moex"]
    if moex["status"] == "ok":
        lines.append(
            f"• IMOEX: {moex['imoex_close']:.2f} на {moex['trade_date']} "
            f"({_trend(moex.get('change_pct'))} к предыдущему закрытию)"
        )
    else:
        lines.append(f"• IMOEX: недоступно ({moex['error']})")
    lines.append("• USD и IMOEX описывают внешний фон и сами по себе не объясняют изменение выручки.")
    return lines


def _factor_explanation(factors: dict) -> list[str]:
    names = {
        "factor_active": "активные подписки",
        "factor_payments": "платежи на подписку",
        "factor_avg": "средний платеж",
    }
    delta = factors["delta_revenue"]
    if delta < 0:
        main = min(names, key=lambda key: factors[key])
        direction = "снижения"
    elif delta > 0:
        main = max(names, key=lambda key: factors[key])
        direction = "роста"
    else:
        main = max(names, key=lambda key: abs(factors[key]))
        direction = "изменения"
    opposite = sum(factors[key] for key in names if factors[key] * delta < 0)
    lines = [
        "",
        "💡 ИНТЕРПРЕТАЦИЯ",
        f"• Основной фактор {direction} — {names[main]}: {_money(factors[main])}.",
    ]
    if opposite:
        lines.append(
            f"• Факторы с противоположным знаком компенсировали часть изменения: {_money(opposite)}."
        )
    lines.append("• Расчет показывает вклад факторов, но не доказывает причину изменений.")
    return lines


def _recommendations(weekly: dict, anomalies: list[Anomaly]) -> list[str]:
    lines = [
        "",
        "🔎 ЧТО ПРОВЕРИТЬ ДОПОЛНИТЕЛЬНО",
        "• Разложить выручку, оплаты, новые и отмененные подписки по каналам привлечения.",
    ]
    if weekly["canceled_subs"] > weekly["new_subs"]:
        difference = f"{weekly['canceled_subs'] - weekly['new_subs']:,}".replace(",", " ")
        lines.append(
            f"• Отмены превысили новые подписки на {difference} за неделю: "
            "проверить тарифы, когорты и причины отмен."
        )
    if any(anomaly.rule == "payment_failure_spike" for anomaly in anomalies):
        lines.append("• Сопоставить всплеск ошибок оплаты с работой шлюза и банков-эмитентов.")
    lines.append(
        "• Сравнить сессии на активную подписку и обращения на 1000 активных с прошлыми неделями."
    )
    return lines


def format_report(
    report_date: date,
    target_day: date,
    daily: dict,
    previous_daily: dict,
    weekly: dict,
    factors: dict,
    dq_results: list[CheckResult],
    external: dict,
    anomalies: list[Anomaly],
) -> str:
    failed_checks = [result for result in dq_results if not result.passed]
    lines = [
        f"📊 ПРАЙМ — отчет за {report_date.isoformat()}",
        f"События: {target_day.isoformat()}, границы дня по UTC",
        "",
        ("✅" if not failed_checks else "⚠️")
        + " КАЧЕСТВО ДАННЫХ: " + ("ОК" if not failed_checks else "ЕСТЬ ПРОБЛЕМЫ"),
    ]
    if failed_checks:
        lines.extend(f"• {result.name}: {result.details}" for result in failed_checks)
        lines.append("Бизнес-показатели и факторный анализ недостоверны и скрыты до устранения ошибок DQ.")
        lines.append("")
        lines.extend(_external_section(external))
        return "\n".join(lines)

    lines.extend([
        "",
        f"📅 ДЕНЬ ({target_day.isoformat()})",
        f"• Выручка: {_money(daily['revenue'])} ({_change(daily['revenue'], previous_daily['revenue'])} ко вчера)",
        f"• Успешные оплаты: {daily['success_payments']} ({_change(daily['success_payments'], previous_daily['success_payments'])})",
        f"• Средний платеж: {_money(daily['avg_payment'])}",
        f"• Доля ошибок оплаты: {daily['payment_failure_rate']:.1%}",
        f"• Подписки: {daily['active_subs']} активных, +{daily['new_subs']} новых, −{daily['canceled_subs']} отмен",
        f"• Чистое изменение базы: {_signed_int(daily['new_subs'] - daily['canceled_subs'])}",
        f"• Дневной отток: {daily['churn_rate']:.2%}",
        f"• Сессии: {daily['sessions']}; обращения: {daily['tickets']}",
        _activity_rates(daily),
        "",
        f"🗓 НЕДЕЛЯ ({weekly['period']})",
        f"• Выручка: {_money(weekly['revenue'])} ({_change(weekly['revenue'], factors['revenue_period1'])} к прошлой неделе)",
        f"• Оплаты: {weekly['success_payments']}; средний платеж: {_money(weekly['avg_payment'])}",
        f"• Активные в конце: {weekly['active_subs']}; в среднем: {weekly['avg_active_subs']:.1f}",
        f"• Новые: {weekly['new_subs']}; отмены: {weekly['canceled_subs']}; отток: {weekly['churn_rate']:.2%}",
        f"• Чистое изменение базы за неделю: {_signed_int(weekly['new_subs'] - weekly['canceled_subs'])}",
        "",
        "🧮 ИЗМЕНЕНИЕ НЕДЕЛЬНОЙ ВЫРУЧКИ",
        f"• Активные подписки: {_money(factors['factor_active'])}",
        f"• Платежи на подписку: {_money(factors['factor_payments'])}",
        f"• Средний платеж: {_money(factors['factor_avg'])}",
        f"• Итого: {_money(factors['delta_revenue'])}",
        "",
        "📐 РАСШИФРОВКА ФАКТОРОВ",
        f"• Среднее число активных: {factors['avg_active_period1']:.2f} → {factors['avg_active_period2']:.2f} "
        f"({_change(factors['avg_active_period2'], factors['avg_active_period1'])})",
        f"• Платежей на активную: {factors['payments_per_sub_period1']:.4f} → {factors['payments_per_sub_period2']:.4f} "
        f"({_change(factors['payments_per_sub_period2'], factors['payments_per_sub_period1'])})",
        f"• Средний платеж: {_money(factors['avg_payment_period1'])} → {_money(factors['avg_payment_period2'])} "
        f"({_change(factors['avg_payment_period2'], factors['avg_payment_period1'])})",
        "",
    ])
    lines.extend(_external_section(external))
    if anomalies:
        lines.extend(["", "🚨 АНОМАЛИИ"])
        lines.extend(f"• {anomaly.message}" for anomaly in anomalies)
    else:
        lines.extend(["", "✅ Новых аномалий по настроенным правилам не обнаружено."])
    lines.extend(_factor_explanation(factors))
    lines.extend(_recommendations(weekly, anomalies))
    return "\n".join(lines)


def _write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(text, encoding="utf-8")
    temporary.replace(path)


def _safe_error(exc: Exception, settings: Settings) -> str:
    message = f"{type(exc).__name__}: {exc}"
    for secret in (settings.dsn, settings.telegram_bot_token, settings.telegram_chat_id):
        if secret:
            message = message.replace(secret, "***")
    return message[:4000]


def build_report(
    report_date: date,
    *,
    send_telegram: bool = False,
    output_path: Path | None = None,
    settings: Settings | None = None,
    sender=None,
) -> ReportResult:
    settings = settings or get_settings()
    init_local_db(settings.db_path)
    target_day = report_date - timedelta(days=1)
    run_id = start_run(report_date, target_day, settings.db_path)
    logger.info("Запуск run_id=%d, отчет=%s, события=%s", run_id, report_date, target_day)
    try:
        if target_day < settings.source_start:
            raise ValueError(f"Дата событий раньше доступной истории {settings.source_start}")
        if report_date > settings.history_end:
            raise ValueError(f"Дата отчета позже доступной истории {settings.history_end}")

        start_day = max(
            settings.source_start,
            target_day - timedelta(days=settings.history_days - 1),
        )
        raw_data = fetch_range_from_source(start_day, target_day, settings)
        save_range_to_local(start_day, target_day, raw_data, settings.db_path)
        current_data = extract_day(raw_data, target_day)
        dq_ok, dq_results = run_quality_checks(
            target_day, current_data, settings.db_path, settings
        )

        external = fetch_external_data(target_day, settings)
        save_daily_metrics_for_range(start_day, target_day, settings.db_path)
        metrics = get_metrics_summary(target_day, settings.db_path)
        previous_daily = calculate_daily_metrics(target_day - timedelta(days=1), settings.db_path)
        factors = factor_analysis_revenue(target_day, settings.db_path)
        chart_path = create_waterfall_chart(
            factors, settings.reports_dir / f"waterfall_{target_day.isoformat()}.png"
        )
        detected_anomalies = detect_anomalies(target_day, settings.db_path, settings) if dq_ok else []
        report_anomalies = filter_anomaly_repeats(
            detected_anomalies, settings.db_path, settings.alert_cooldown_days
        )
        text = format_report(
            report_date,
            target_day,
            metrics["daily"],
            previous_daily,
            metrics["weekly"],
            factors,
            dq_results,
            external,
            report_anomalies,
        )
        if settings.is_llm_active:
            try:
                from prime.agents import run_analyst_agent, run_editor_agent

                logger.info("LLM_ENABLED=True: запуск Агента-Аналитика и Агента-Редактора...")
                context_payload = {
                    "report_date": report_date.isoformat(),
                    "target_day": target_day.isoformat(),
                    "dq_ok": dq_ok,
                    "failed_checks": [
                        {"name": c.name, "details": c.details}
                        for c in dq_results
                        if not c.passed
                    ],
                    "daily": metrics["daily"],
                    "previous_daily": previous_daily,
                    "weekly": metrics["weekly"],
                    "factors": factors,
                    "external": external,
                    "anomalies": [a.message for a in report_anomalies],
                }
                insights = run_analyst_agent(context_payload, settings)
                text = run_editor_agent(text, insights, settings)
                logger.info("Мультиагентный отчет успешно сформирован")
            except Exception as llm_exc:
                logger.warning(
                    "Сбой LLM или таймаут API (%s) — сработал Fallback на шаблонный генератор",
                    _safe_error(llm_exc, settings),
                )
        save_report_results(
            report_date,
            target_day,
            dq_results,
            metrics["weekly"],
            factors,
            chart_path,
            external,
            detected_anomalies,
            settings.db_path,
        )
        text_path = output_path or settings.reports_dir / f"report_{report_date.isoformat()}.txt"
        _write_atomic(text_path, text + "\n")

        if send_telegram:
            if sender is None and not settings.telegram_configured:
                logger.warning("Telegram не настроен; отчет сохранен в файл")
            else:
                if sender is None:
                    from prime.telegram import TelegramSender

                    sender = TelegramSender(settings)
                report_key = report_date.isoformat()
                if not is_delivered("report", report_key, settings.db_path):
                    sender.send_message(text)
                    mark_delivered("report", report_key, settings.db_path)
                if not dq_ok and not is_delivered("quality", report_key, settings.db_path):
                    failed = [result for result in dq_results if not result.passed]
                    sender.send_message(
                        f"Качество данных ПРАЙМ за {target_day}:\n"
                        + "\n".join(f"• {result.details}" for result in failed)
                        + "\nБизнес-алерты заблокированы."
                    )
                    mark_delivered("quality", report_key, settings.db_path)
                if dq_ok and not is_delivered("chart", report_key, settings.db_path):
                    sender.send_photo(chart_path, f"Факторный анализ выручки, {target_day}")
                    mark_delivered("chart", report_key, settings.db_path)
                for anomaly in get_unsent_anomalies(
                    target_day, settings.db_path, settings.alert_cooldown_days
                ):
                    sender.send_message(f"Аномалия ПРАЙМ за {target_day}:\n{anomaly.message}")
                    mark_alert_sent(anomaly, settings.db_path)
                logger.info("Telegram: новые сообщения для %s обработаны", report_key)

        finish_run(
            run_id,
            "success",
            settings.db_path,
            telegram_sent=is_delivered("report", report_date.isoformat(), settings.db_path),
        )
        logger.info("Успешное завершение run_id=%d", run_id)
        return ReportResult(
            report_date, target_day, text, text_path, chart_path, dq_ok, detected_anomalies
        )
    except Exception as exc:
        error = _safe_error(exc, settings)
        finish_run(run_id, "failed", settings.db_path, error=error)
        logger.error("Ошибка run_id=%d: %s", run_id, error)
        raise
