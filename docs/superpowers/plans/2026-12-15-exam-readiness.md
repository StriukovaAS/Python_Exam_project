# Exam Readiness Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Исправить найденные нарушения требований преподавателя и проверить систему на реальных контрольных датах.

**Architecture:** Сохраняем существующий CLI и SQLite-конвейер. Детерминированное ядро остается обязательным и не зависит от LLM. Внешние сравнения добавляются в payload, форматирование и бизнес-интерпретация остаются в `reporting.py`, правила и атрибуция каналов — в `anomalies.py`.

**Tech Stack:** Python 3.11+, uv, PostgreSQL/SQLAlchemy, SQLite, pandas, requests, Matplotlib, Streamlit, aiogram.

## Global Constraints

- Не добавлять тестовые файлы: в проекте нет тестового набора; проверки выполняются через изолированные `uv run python` сценарии.
- Не включать Telegram во время тестов; использовать `--no-telegram` или имитацию отправителя.
- Не выводить и не записывать секреты из `.env`.
- Не создавать коммиты без отдельной просьбы пользователя.
- Все бизнес-выводы блокируются при failed DQ.

---

### Task 1: Регрессии конфигурации, DQ и аномалий

**Files:**
- Modify: `src/prime/config.py`
- Modify: `src/prime/checks.py`
- Modify: `src/prime/anomalies.py`

- [ ] Запустить inline-проверки: `telegram_configured is False` без секретов; отрицательные `tx_turnover/tickets_count` должны дать failed DQ; восстановленная аномалия должна сохранять `message/current_value/baseline`; сообщение об отменах должно содержать фактический основной канал.
- [ ] Подтвердить FAIL на текущем коде.
- [ ] Вернуть `@property`, расширить `values_and_fail_rate` на числовые поля активности, исправить порядок столбцов в `get_unsent_anomalies` и добавить канал через агрегированный запрос к `daily_subscriptions`.
- [ ] Повторить проверки и подтвердить PASS.

### Task 2: Отчет и внешние тренды

**Files:**
- Modify: `src/prime/reporting.py`
- Modify: `src/prime/external.py`

- [ ] Проверить, что текущий отчет не содержит новые показатели, эмодзи, интерпретацию и стрелки; подтвердить FAIL ожидаемых строк.
- [ ] Добавить чистое изменение базы, сессии/активную подписку, обращения/1000 активных, расшифровку драйверов, интерпретацию и рекомендации.
- [ ] При failed DQ вернуть только качество данных, внешний фон и запрет бизнес-интерпретации; не отправлять waterfall в Telegram.
- [ ] Добавить `change_pct`: ЦБ сравнивается с предыдущим календарным днем, MOEX — с предыдущим закрытием из того же ответа.
- [ ] Проверить положительный, отрицательный, нулевой и отсутствующий тренд, а также деградацию каждого API без остановки отчета.

### Task 3: Повторы продолжающихся инцидентов

**Files:**
- Modify: `src/prime/anomalies.py`
- Modify: `src/prime/reporting.py`

- [ ] На временной SQLite создать одинаковое правило на двух соседних датах и подтвердить повтор в текущем отчете.
- [ ] Добавить фильтр аномалий для текста отчета по `alert_cooldown_days`, сохраняя полный список в истории и не меняя повторный отчет той же даты.
- [ ] Проверить первый инцидент, подавление на следующий день, повторную обработку той же даты и новое событие после cooldown.

### Task 4: SQL и оценка шума

**Files:**
- Modify: `src/prime/db.py`
- Modify: `README.md`

- [ ] Использовать зафиксированный `statement timeout` полного диапазона как failing performance check.
- [ ] Заменить декартово соединение дней со всеми подписками на календарную сетку каналов и нарастающие суммы начал/окончаний с учетом базы до `start_day`.
- [ ] Сравнить старые сохраненные агрегаты с новыми на контрольных датах и проверить UTC-границы.
- [ ] Загрузить всю историю во временную SQLite, посчитать DQ и алерты по правилам, записать фактические результаты в README.

### Task 5: Бот, конфигурация и документация

**Files:**
- Modify: `src/prime/agents.py`
- Modify: `src/prime/bot.py`
- Modify: `.env.example`
- Modify: `README.md`

- [ ] Удалить первую перезаписываемую версию `run_devops_agent`.
- [ ] Запретить доступ при пустом allowlist, заменить `print` логированием и очищать ошибки CLI от секретов перед Telegram.
- [ ] Исправить `LLM_BASE_URL`, убрать дубли и документировать запуск бота и LLM-настройки.
- [ ] Добавить обоснование порогов, результаты контрольных дат, разделы VPS deployment/update и требование семидневного журнала без ложных утверждений о развертывании.

### Task 6: Локальная эксплуатация

**Files:**
- Modify permissions: `.env`
- Generated locally: `$HOME/Library/LaunchAgents/com.prime.monitor.replay.plist`

- [ ] Выполнить `chmod 600 .env` и проверить `stat`.
- [ ] Выполнить `bash scripts/install_launchd.sh`; если macOS блокирует Desktop, зафиксировать ошибку как оставшееся ручное действие.
- [ ] Проверить `launchctl print`, журнал и отсутствие пропусков `replay_state`. Не считать расписание работающим без фактического автоматического запуска.

### Task 7: Финальная проверка

**Files:**
- Verify generated reports and SQLite; no source files created by tests.

- [ ] Выполнить `uv sync`, `uv run python -m compileall -q src`, `bash -n` для скриптов и `git diff --check`.
- [ ] Запустить 15/16 апреля, 2 марта, 24 августа, 31 августа и 10 июня с `PRIME_LLM_FORCE_OFF=1` и без Telegram.
- [ ] Повторить отчет и сравнить строки `daily_payments/daily_subscriptions/daily_activity/dq_results/alerts`.
- [ ] Запустить Streamlit и проверить браузером заголовок, метрики, график и переключатель.
- [ ] Отдельно перечислить ФИО/GitHub, персональную декларацию, collaborator/submit, реальный Telegram и VPS/7-дневный журнал как ручные действия, если их нельзя подтвердить локально.
