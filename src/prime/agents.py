import json
import logging
import re
import sqlite3
import subprocess
import os
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from collections import deque
from typing import Any
import requests

from prime.config import Settings

logger = logging.getLogger(__name__)

# Кратковременная память диалога по chat_id (хранит последние 8 сообщений)
_CHAT_MEMORY: dict[int, deque[dict[str, str]]] = {}

DB_SCHEMA_HINT = """
Таблицы локальной SQLite (data/prime_local.sqlite):
- daily_payments(event_date, channel, success_count, failed_count, revenue, max_paid_at)
- daily_subscriptions(event_date, channel, active_count, new_count, canceled_count)
- daily_activity(event_date, tx_count, tx_turnover, sessions_count, tickets_count)
- dq_results(report_date, event_date, check_name, passed, details)
- factor_results(report_date, event_date, payload, chart_path)
- external_data(event_date, payload)
- alerts(alert_key, event_date, rule, current_value, baseline, message, created_at)
"""


def _strip_thinking(text: str) -> str:
    """Удаляет блок рассуждений Qwen (<think>...</think>) и возможные английские черновики без тега."""
    if "</think>" in text:
        text = text.split("</think>", 1)[1]
    else:
        text = re.sub(r"<think>.*", "", text, flags=re.DOTALL)
    text = text.strip()
    # Защита на случай, если модель начала рассуждать по-английски без тега <think>
    if text.startswith(("?", "Okay", "Let's", "We need", "They ask", "First")):
        lines = [line for line in text.splitlines() if re.search(r"[а-яА-ЯёЁ]", line)]
        if lines:
            text = "\n".join(lines).strip()
    return text


def _chat_messages(
    messages: list[dict[str, str]],
    settings: Settings,
    temperature: float = 0.2,
) -> str:
    url = f"{settings.llm_base_url}/chat/completions"
    payload = {
        "model": settings.llm_model,
        "messages": messages,
        "temperature": temperature,
        "frequency_penalty": 0.35,
        "presence_penalty": 0.2,
    }
    resp = requests.post(url, json=payload, timeout=settings.llm_timeout)
    resp.raise_for_status()
    data = resp.json()
    msg = data["choices"][0]["message"]
    # Если Strata разделила reasoning_content и content, берём чистый content
    raw_content = msg.get("content") or ""
    return _strip_thinking(raw_content)

def _execute_readonly_sql(sql: str, settings: Settings) -> str:
    """Безопасное выполнение ТОЛЬКО SELECT-запросов к локальной SQLite."""
    cleaned = sql.strip().rstrip(";")
    if not re.match(r"^(SELECT|WITH)\b", cleaned, flags=re.IGNORECASE):
        return "ОШИБКА: разрешены только SELECT/WITH запросы."
    forbidden = r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|PRAGMA|ATTACH|REPLACE|CREATE)\b"
    if re.search(forbidden, cleaned, flags=re.IGNORECASE):
        return "ОШИБКА: обнаружено запрещённое SQL-слово."
    if not settings.db_path.exists():
        return "Локальная БД ещё не создана."

    try:
        uri = f"file:{settings.db_path.resolve()}?mode=ro"
        with sqlite3.connect(uri, uri=True) as conn:
            cursor = conn.execute(cleaned)
            cols = [d[0] for d in cursor.description] if cursor.description else []
            rows = cursor.fetchmany(30)
        if not rows:
            return "Запрос вернул 0 строк."
        result = [dict(zip(cols, row)) for row in rows]
        return json.dumps(result, ensure_ascii=False, default=str)[:3000]
    except Exception as exc:
        return f"Ошибка SQL: {exc}"

def _render_custom_chart(chart_spec: dict[str, Any], settings: Settings) -> str | None:
    """Строит PNG-график (bar, line, pie, barh) по спецификации от агента."""
    labels = [str(x) for x in (chart_spec.get("labels") or [])]
    raw_values = chart_spec.get("values") or []
    if not labels or not raw_values or len(labels) != len(raw_values):
        return None

    try:
        values = [float(v) for v in raw_values]
    except (TypeError, ValueError):
        return None

    chart_type = str(chart_spec.get("type", "bar")).lower()
    title = chart_spec.get("title", "Аналитика ПРАЙМ")
    y_label = chart_spec.get("y_label", "Значение")

    settings.reports_dir.mkdir(parents=True, exist_ok=True)
    out_path = settings.reports_dir / "custom_agent_chart.png"

    fig, ax = plt.subplots(figsize=(9, 4.8))
    if chart_type == "line":
        ax.plot(labels, values, marker="o", linewidth=2.2, color="#2563eb")
        ax.set_ylabel(y_label)
        ax.grid(axis="y", linestyle="--", alpha=0.4)
        plt.xticks(rotation=25, ha="right")
    elif chart_type == "pie":
        ax.pie(values, labels=labels, autopct="%1.1f%%", startangle=140)
        ax.axis("equal")
    elif chart_type == "barh":
        bars = ax.barh(labels, values, color="#10b981")
        ax.bar_label(bars, fmt="%.0f", padding=3, fontsize=9)
        ax.set_xlabel(y_label)
        ax.grid(axis="x", linestyle="--", alpha=0.4)
    else:
        bars = ax.bar(labels, values, color="#3b82f6")
        ax.bar_label(bars, fmt="%.0f", padding=3, fontsize=9)
        ax.set_ylabel(y_label)
        ax.grid(axis="y", linestyle="--", alpha=0.4)
        plt.xticks(rotation=25, ha="right")

    ax.set_title(title, fontsize=12, fontweight="bold", pad=12)
    plt.tight_layout()
    fig.savefig(out_path, dpi=150)
    plt.close(fig)
    return str(out_path)

# 1. АГЕНТ-АНАЛИТИК (Root-Cause Analysis)
def run_analyst_agent(context_json: dict[str, Any], settings: Settings) -> str:
    system_prompt = (
        "You are the Root-Cause Analyst Agent for the PRIME subscription monitoring system. "
        "Think step-by-step in English inside your thinking block, then write the final response strictly in Russian.\n\n"
        "TASK:\n"
        "Analyze the JSON payload (daily/weekly metrics, factor decomposition, data quality dq_ok, "
        "external context USD CBR rate and IMOEX index, anomalies).\n"
        "RULES:\n"
        "- Final Russian output must be 3–4 concise bullet points (max 800 characters).\n"
        "- Never invent or recalculate numbers.\n"
        "- If dq_ok is false, state in one Russian sentence that business conclusions are blocked due to DQ checks."
    )
    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": json.dumps(context_json, ensure_ascii=False, indent=2)},
    ]
    return _chat_messages(messages, settings, temperature=0.1)


# 2. АГЕНТ-РЕДАКТОР (Executive Summary)
def run_editor_agent(
    base_report_text: str,
    analyst_insights: str,
    settings: Settings,
) -> str:
    system_prompt = (
        "You are the Executive Summary Editor Agent. "
        "Think in English inside your thinking block, then write the final response strictly in Russian.\n\n"
        "TASK:\n"
        "Based on the reference report and analyst insights, generate ONLY the '🧠 AI-ВЫВОДЫ И ПРИЧИНЫ' section "
        "(do NOT rewrite the reference report itself).\n\n"
        "FORMATTING RULES (in Russian):\n"
        "1. Write 4–5 lively, clear executive bullet points (max 900 characters total).\n"
        "2. Use directional emoji indicators:\n"
        "   • 🟢📈 — when revenue, subscriptions, USD rate, or IMOEX index went UP.\n"
        "   • 🔴📉 — when revenue, subscriptions, USD rate, or IMOEX index went DOWN (or churn spiked).\n"
        "   • 🟡➡️ — when there is no significant change or there is a data quality warning.\n"
        "3. Bold key numbers and takeaways (**текст**).\n"
        "4. Start the final output directly with: 🧠 **AI-ВЫВОДЫ И ПРИЧИНЫ**"
    )
    user_payload = (
        f"=== REFERENCE REPORT ===\n{base_report_text}\n\n"
        f"=== ANALYST INSIGHTS ===\n{analyst_insights}"
    )
    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_payload},
    ]
    ai_block = _chat_messages(messages, settings, temperature=0.25).replace("**", "")
    return f"{base_report_text.rstrip()}\n\n{'—' * 20}\n{ai_block}"


# 3. АГЕНТ-DEVOPS + ИССЛЕДОВАТЕЛЬ (Память + цикл вызова SQL и CLI)
def _fetch_date_via_cli(target_event_date: str) -> str:
    """Подгружает данные за закрытый день target_event_date в локальную SQLite через ядро."""
    try:
        from datetime import date, timedelta
        ev_date = date.fromisoformat(target_event_date)
        rep_date = (ev_date + timedelta(days=1)).isoformat()
    except ValueError:
        return f"Некорректный формат даты: {target_event_date}. Нужен YYYY-MM-DD."

    cmd = ["uv", "run", "prime", "report", "--date", rep_date, "--no-telegram"]
    logger.info("Агент-DevOps подгружает данные из источника: %s", " ".join(cmd))
    env = {**os.environ, "PRIME_LLM_FORCE_OFF": "1"}
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60, env=env)
        if proc.returncode == 0:
            return f"Данные за event_date={target_event_date} (отчёт {rep_date}) успешно загружены в SQLite."
        return f"Ошибка загрузки CLI (код {proc.returncode}): {proc.stderr[-500:]}"
    except Exception as exc:
        return f"Сбой вызова CLI: {exc}"

    
def run_devops_agent(
    user_message: str,
    settings: Settings,
    chat_id: int = 0,
) -> dict[str, Any]:
    history = _CHAT_MEMORY.setdefault(chat_id, deque(maxlen=8))
    history.append({"role": "user", "content": user_message})

    system_prompt = (
        "Ты — автономный Агент-DevOps и аналитик данных проекта ПРАЙМ. "
        "Ты помнишь контекст диалога, можешь сам проверять данные в SQLite, подгружать даты и строить графики.\n"
        f"{DB_SCHEMA_HINT}\n"
        "ВАЖНОЕ ПРАВИЛО ДАТ:\n"
        "- В таблицах БД колонка event_date — это дата фактических событий (платежей, подписок).\n"
        "- Отчёт за дату report_date формируется по событиям за предыдущий день (event_date = report_date - 1 день).\n"
        "- Если SQL-запрос по event_date вернул 0 строк, ты МОЖЕШЬ сам подгрузить эту дату из внешней БД "
        "с помощью action='fetch_date' (указав в поле date нужный event_date в формате YYYY-MM-DD), а затем повторить SQL.\n\n"
        "Отвечай СТРОГО одним валидным JSON без markdown-обёрток:\n"
        '{"action": "sql|fetch_date|report|replay|external|status|reply", "sql": "SELECT ... или null", '
        '"date": "YYYY-MM-DD или null", "reply": "ответ пользователю или пояснение шага", '
        '"chart": {"type": "bar|line", "title": "Заголовок", "y_label": "Ось Y", "labels": ["A", "B"], "values":} или null}\n\n'
        "Правила выбора action:\n"
        "- Если нужно проверить метрики, каналы или причины аномалий -> action='sql' с точным SELECT-запросом.\n"
        "- Если в SQLite пусто (0 строк) за нужный event_date -> action='fetch_date', date='YYYY-MM-DD' (дата событий).\n"
        "- Если просят сформировать и прислать в чат полный отчёт за дату отчёта -> action='report', date='YYYY-MM-DD'.\n"
        "- Если просят продвинуть симуляцию / следующий день -> action='replay'.\n"
        "- Если просят курсы валют / биржу за дату -> action='external', date='YYYY-MM-DD'.\n"
        "- Если спрашивают статус сервера/БД -> action='status'.\n"
        "- Если просят построить график или диаграмму: сначала получи цифры через action='sql', а затем верни "
        "action='reply' с выводом в 'reply' и заполненным объектом 'chart' (массивы labels и values одинаковой длины, "
        "values — только числа). Если график не просили, ставь chart=null."
    )

    working_messages: list[dict[str, str]] = [{"role": "system", "content": system_prompt}]
    working_messages.extend(list(history))

    # Агентный цикл (до 5 шагов: проверка SQL -> подгрузка при пустоте -> повторный SQL -> вывод)
# 3. АГЕНТ-DEVOPS + ИССЛЕДОВАТЕЛЬ (Память + цикл вызова SQL, CLI и графиков)
def run_devops_agent(
    user_message: str,
    settings: Settings,
    chat_id: int = 0,
) -> dict[str, Any]:
    history = _CHAT_MEMORY.setdefault(chat_id, deque(maxlen=8))
    history.append({"role": "user", "content": user_message})

    system_prompt = (
        "Ты — автономный Агент-DevOps и аналитик данных проекта ПРАЙМ. "
        "Ты помнишь контекст диалога, можешь сам проверять данные в SQLite, подгружать даты и строить графики.\n"
        f"{DB_SCHEMA_HINT}\n"
        "ВАЖНОЕ ПРАВИЛО ДАТ:\n"
        "- В таблицах БД колонка event_date — это дата фактических событий (платежей, подписок).\n"
        "- Отчёт за дату report_date формируется по событиям за предыдущий день (event_date = report_date - 1 день).\n"
        "- Если SQL-запрос по event_date вернул 0 строк, ты МОЖЕШЬ сам подгрузить эту дату из внешней БД "
        "с помощью action='fetch_date' (указав в поле date нужный event_date в формате YYYY-MM-DD), а затем повторить SQL.\n\n"
        "Отвечай СТРОГО одним валидным JSON без markdown-обёрток:\n"
        '{"action": "sql|fetch_date|report|replay|external|status|reply", "sql": "SELECT ... или null", '
        '"date": "YYYY-MM-DD или null", "reply": "ответ пользователю или пояснение шага", '
        '"chart": {"type": "bar|line|pie|barh", "title": "Заголовок", "y_label": "Ось значений", '
        '"labels": ["A", "B"], "values":} или null}\n\n'
        "Правила выбора action и графиков:\n"
        "- Если нужно проверить метрики, каналы или причины аномалий -> action='sql' с точным SELECT-запросом.\n"
        "- Если в SQLite пусто (0 строк) за нужный event_date -> action='fetch_date', date='YYYY-MM-DD' (дата событий).\n"
        "- Если просят сформировать и прислать в чат полный отчёт за дату отчёта -> action='report', date='YYYY-MM-DD'.\n"
        "- Если просят продвинуть симуляцию / следующий день -> action='replay'.\n"
        "- Если просят курсы валют / биржу за дату -> action='external', date='YYYY-MM-DD'.\n"
        "- Если спрашивают статус сервера/БД -> action='status'.\n"
        "- Построение графиков (поле 'chart'): строй график ВСЕГДА, когда пользователь просит визуализацию, а также "
        "по своей инициативе, если в ответе сравниваются 3+ категории или показывается тренд за несколько дней. "
        "Выбирай тип сам: 'line' — для динамики по датам, 'pie' — для долей в процентах, 'barh' — для 6+ категорий "
        "или длинных названий, 'bar' — для сравнения 2–5 категорий. Массивы labels и values должны быть одинаковой длины."
    )

    working_messages: list[dict[str, str]] = [{"role": "system", "content": system_prompt}]
    working_messages.extend(list(history))

    for _step in range(5):
        raw = _chat_messages(working_messages, settings, temperature=0.1)
        cleaned = re.sub(r"^```(?:json)?|```$", "", raw.strip(), flags=re.MULTILINE).strip()
        try:
            decision = json.loads(cleaned)
        except json.JSONDecodeError:
            history.append({"role": "assistant", "content": raw})
            return {"action": "reply", "date": None, "reply": raw}

        action = decision.get("action")
        if action == "sql" and decision.get("sql"):
            sql_query = str(decision["sql"])
            logger.info("Агент-DevOps выполняет SQL: %s", sql_query)
            sql_result = _execute_readonly_sql(sql_query, settings)
            working_messages.append({"role": "assistant", "content": cleaned})
            working_messages.append(
                {
                    "role": "user",
                    "content": f"Результат SQL-запроса:\n{sql_result}\n"
                               "Если 0 строк и дату ещё не подгружали — вызови action='fetch_date' с нужным event_date. "
                               "Если данные есть — верни action='reply' с анализом (и заполни 'chart', если просили график).",
                }
            )
            continue

        if action == "fetch_date" and decision.get("date"):
            target_ev_date = str(decision["date"])
            fetch_status = _fetch_date_via_cli(target_ev_date)
            working_messages.append({"role": "assistant", "content": cleaned})
            working_messages.append(
                {
                    "role": "user",
                    "content": f"Результат подгрузки: {fetch_status}\n"
                               "Теперь повтори свой SELECT-запрос к SQLite и дай финальный ответ (action='reply').",
                }
            )
            continue

        if decision.get("chart"):
            chart_path = _render_custom_chart(decision["chart"], settings)
            decision["chart_path"] = chart_path

        reply_text = decision.get("reply") or f"Выполняю действие: {action}"
        history.append({"role": "assistant", "content": reply_text})
        return decision

    fallback_msg = "Выполнил 5 шагов поиска, но не смог завершить анализ. Уточните дату или вопрос."
    history.append({"role": "assistant", "content": fallback_msg})
    return {"action": "reply", "date": None, "reply": fallback_msg}




def get_latest_db_context(settings: Settings) -> str:
    """Читает последние сводки из локальной SQLite для статуса."""
    if not settings.db_path.exists():
        return "Локальная база SQLite ещё не создана."
    with sqlite3.connect(settings.db_path) as conn:
        rows = conn.execute(
            "SELECT report_date, event_date, status FROM report_runs ORDER BY run_id DESC LIMIT 5"
        ).fetchall()
    return f"Последние запуски в БД: {rows}"
