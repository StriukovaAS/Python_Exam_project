import asyncio
import logging
import os
import subprocess
from pathlib import Path
from dotenv import load_dotenv
from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command
from aiogram.types import Message
from prime.config import Settings, get_settings
from prime.agents import get_latest_db_context, run_devops_agent
from prime.cli import setup_logging


logger = logging.getLogger(__name__)
load_dotenv()

TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")

bot: Bot | None = None
dp = Dispatcher()

ADMIN_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()
ALLOWED_CHAT_IDS = {
    cid.strip()
    for cid in os.getenv("TELEGRAM_ALLOWED_IDS", ADMIN_CHAT_ID).split(",")
    if cid.strip()
}

def is_authorized(message: Message) -> bool:
    if not ALLOWED_CHAT_IDS:
        return False
    return str(message.chat.id) in ALLOWED_CHAT_IDS


def _safe_cli_error(error: str, settings: Settings) -> str:
    for secret in (settings.dsn, settings.telegram_bot_token, settings.telegram_chat_id):
        if secret:
            error = error.replace(str(secret), "***")
    return error[-400:]


async def _notify_admin(message: Message, action_desc: str) -> None:
    """Отправляет тебе уведомление, если запрос инициировала коллега."""
    requester_id = str(message.chat.id)
    if bot is not None and ADMIN_CHAT_ID and requester_id != ADMIN_CHAT_ID:
        user_label = f"@{message.from_user.username}" if message.from_user and message.from_user.username else f"ID {requester_id}"
        await bot.send_message(
            ADMIN_CHAT_ID,
            f"📩 Запрос от коллеги ({user_label}): {action_desc}",
        )

async def _run_cli_for_user(message: Message, args: list[str]) -> tuple[int, str, str]:
    """Запускает CLI-команду с перенаправлением отчета и графика в чат автора запроса."""
    env = {**os.environ, "TELEGRAM_CHAT_ID": str(message.chat.id)}
    proc = await asyncio.create_subprocess_exec(
        "uv", "run", "prime", *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=env,
    )
    stdout, stderr = await proc.communicate()
    return proc.returncode, stdout.decode(), _safe_cli_error(stderr.decode(), get_settings())

from datetime import date, timedelta
from aiogram.types import FSInputFile

async def _send_cached_report_if_exists(message: Message, target_date: str) -> bool:
    """Если отчет за target_date уже есть в data/reports/, сразу отправляет его и график пользователю."""
    settings = get_settings()
    report_file = settings.reports_dir / f"report_{target_date}.txt"
    if not report_file.exists():
        return False

    text = report_file.read_text(encoding="utf-8")
    # Режем длинный текст по 4000 символов на случай ограничения Telegram
    for i in range(0, len(text), 4000):
        await message.answer(text[i : i + 4000])

    try:
        ev_date = (date.fromisoformat(target_date) - timedelta(days=1)).isoformat()
        chart_file = settings.reports_dir / f"waterfall_{ev_date}.png"
        if chart_file.exists():
            await message.answer_photo(
                FSInputFile(chart_file),
                caption=f"Факторный анализ выручки, {ev_date}",
            )
    except ValueError:
        pass
    return True


@dp.message(Command("start", "help"))
async def cmd_start(message: Message):
    if not is_authorized(message):
        return
    settings = get_settings()
    status_llm = "ВКЛ (Qwen 177B)" if settings.is_llm_active else "ВЫКЛ (Шаблон)"
    text = (
        "📊 **Система аналитики ПРАЙМ запущена**\n\n"
        "Доступные команды:\n"
        "• `/report 2026-08-24` — сформировать и прислать сводку за дату\n"
        "• `/replay` — продвинуть симуляцию потока на 1 шаг\n"
        "• `/status` — статус системы и свитча LLM\n"
        "• `/llm on` или `/llm off` — переключить режим генерации\n\n"
        f"Текущий режим LLM: **{status_llm}**"
    )
    await message.answer(text, parse_mode="Markdown")

@dp.message(Command("status"))
async def cmd_status(message: Message):
    if not is_authorized(message):
        return
    settings = get_settings()
    status_llm = "🟢 ВКЛ (Агентный слой)" if settings.is_llm_active else "⚪ ВЫКЛ (Детерминированное ядро)"
    db_exists = settings.db_path.exists()
    await message.answer(
        f"**Статус сервера:**\n"
        f"• Локальная БД SQLite: {'✅ найдена' if db_exists else '❌ не создана'}\n"
        f"• Свитч нейросети: {status_llm}",
        parse_mode="Markdown"
    )

@dp.message(Command("llm"))
async def cmd_llm_switch(message: Message):
    if not is_authorized(message):
        return
    parts = (message.text or "").split()
    if len(parts) < 2 or parts[1].lower() not in ("on", "off"):
        await message.answer("Использование: `/llm on` или `/llm off`", parse_mode="Markdown")
        return

    settings = get_settings()
    enabled = parts[1].lower() == "on"
    settings.set_llm_state(enabled)
    state = "🟢 ВКЛЮЧЕН" if enabled else "⚪ ВЫКЛЮЧЕН"
    await message.answer(f"Рубильник нейросети (сквозной): **{state}**", parse_mode="Markdown")


@dp.message(Command("report"))
async def cmd_report(message: Message):
    if not is_authorized(message):
        return
    parts = (message.text or "").split()
    if len(parts) < 2:
        await message.answer("Укажите дату. Пример: `/report 2026-08-24`", parse_mode="Markdown")
        return

    target_date = parts[1]
    await _notify_admin(message, f"команда /report {target_date}")
    if await _send_cached_report_if_exists(message, target_date):
        await message.answer(f"📂 Отправил готовый отчет за `{target_date}` из архива `data/reports/`.", parse_mode="Markdown")
        return

    await message.answer(f"⚙️ Формирую новый отчет за `{target_date}`...", parse_mode="Markdown")
    code, _, err = await _run_cli_for_user(message, ["report", "--date", target_date])
    if code != 0:
        await message.answer(f"❌ Ошибка при формировании отчета:\n`{err[-400:]}`", parse_mode="Markdown")

@dp.message(Command("replay"))
async def cmd_replay(message: Message):
    if not is_authorized(message):
        return
    await _notify_admin(message, "команда /replay")
    await message.answer("⏳ Запускаю шаг replay...")
    code, out, err = await _run_cli_for_user(message, ["replay"])
    if code != 0:
        await message.answer(f"❌ Ошибка replay:\n`{err[-400:]}`", parse_mode="Markdown")
    else:
        out_text = out.strip() or "Шаг выполнен."
        await message.answer(f"✅ Replay завершен:\n`{out_text[-400:]}`", parse_mode="Markdown")


@dp.message(F.text)
async def handle_free_text(message: Message):
    if not is_authorized(message):
        return
    settings = get_settings()
    if not settings.is_llm_active:
        await message.answer(
            "Нейросеть сейчас отключена (`LLM_ENABLED = OFF`).\n"
            "Используйте команды (`/help`) или включите свитч: `/llm on`.",
            parse_mode="Markdown",
        )
        return

    await message.answer("🧠 *Агент-DevOps анализирует запрос...*", parse_mode="Markdown")
    loop = asyncio.get_running_loop()
    try:
        decision = await loop.run_in_executor(
            None, run_devops_agent, message.text, settings, message.chat.id
        )

    except Exception as exc:
        await message.answer(
            f"⚠️ Сбой нейросети: `{type(exc).__name__}: {exc}`\n"
            "Используйте прямые команды: `/report YYYY-MM-DD`, `/replay`, `/status`.",
            parse_mode="Markdown",
        )
        return

    
    action = decision.get("action")
    target_date = decision.get("date")

    if action == "report" and target_date:
        await _notify_admin(message, f"запрос отчета за {target_date}")
        if await _send_cached_report_if_exists(message, target_date):
            await message.answer(f"📂 Отправил готовый отчет за `{target_date}` из архива.", parse_mode="Markdown")
            return

        await message.answer(f"⚙️ Запускаю `prime report --date {target_date}`...", parse_mode="Markdown")
        code, _, err = await _run_cli_for_user(message, ["report", "--date", target_date])
        if code != 0:
            await message.answer(f"❌ Ошибка:\n`{err[-400:]}`", parse_mode="Markdown")

    elif action == "replay":
        await _notify_admin(message, "запуск replay")
        await message.answer("⚙️ Запускаю `prime replay`...", parse_mode="Markdown")
        code, out, err = await _run_cli_for_user(message, ["replay"])
        if code == 0:
            await message.answer(f"✅ Готово:\n`{out[-400:]}`", parse_mode="Markdown")
        else:
            await message.answer(f"❌ Ошибка:\n`{err[-400:]}`", parse_mode="Markdown")

    elif action == "external" and target_date:
        await _notify_admin(message, f"внешний фон за {target_date}")
        code, out, _ = await _run_cli_for_user(message, ["external", "--date", target_date])
        await message.answer(f"🌐 Внешний фон за {target_date}:\n```json\n{out[:3500]}\n```", parse_mode="Markdown")

    elif action == "status":
        db_info = get_latest_db_context(settings)
        await message.answer(f"🖥 **Статус системы:**\n{db_info}", parse_mode="Markdown")

    else:
        await _notify_admin(message, f"вопрос к агенту: «{message.text[:60]}»")
        await message.answer(decision.get("reply", "Не удалось распознать команду."))
        chart_path = decision.get("chart_path")
        if chart_path and Path(chart_path).exists():
            await message.answer_photo(FSInputFile(chart_path))

async def main():
    global bot
    if not TOKEN:
        raise RuntimeError("Не задан TELEGRAM_BOT_TOKEN в .env")
    settings = get_settings()
    setup_logging(settings)
    bot = Bot(token=TOKEN)
    logger.info("Бот запущен и слушает команды")
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
