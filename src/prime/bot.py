import asyncio
import os
import subprocess
from pathlib import Path
from dotenv import load_dotenv
from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command
from aiogram.types import Message

load_dotenv()

TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
ALLOWED_CHAT_ID = str(os.getenv("TELEGRAM_CHAT_ID", ""))
LLM_ENABLED = os.getenv("LLM_ENABLED", "false").lower() == "true"

bot = Bot(token=TOKEN)
dp = Dispatcher()

def is_authorized(message: Message) -> bool:
    return str(message.chat.id) == ALLOWED_CHAT_ID

@dp.message(Command("start", "help"))
async def cmd_start(message: Message):
    if not is_authorized(message):
        return
    status_llm = "ВКЛ (Qwen 130B)" if LLM_ENABLED else "ВЫКЛ (Шаблон)"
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
    status_llm = "🟢 ВКЛ (Агентный слой)" if LLM_ENABLED else "⚪ ВЫКЛ (Детерминированное ядро)"
    db_exists = Path("data/prime_local.sqlite").exists()
    await message.answer(
        f"**Статус сервера:**\n"
        f"• Локальная БД SQLite: {'✅ найдена' if db_exists else '❌ не создана'}\n"
        f"• Свитч нейросети: {status_llm}",
        parse_mode="Markdown"
    )

@dp.message(Command("llm"))
async def cmd_llm_switch(message: Message):
    global LLM_ENABLED
    if not is_authorized(message):
        return
    parts = (message.text or "").split()
    if len(parts) < 2 or parts[1].lower() not in ("on", "off"):
        await message.answer("Использование: `/llm on` или `/llm off`", parse_mode="Markdown")
        return

    LLM_ENABLED = parts[1].lower() == "on"
    state = "🟢 ВКЛЮЧЕН" if LLM_ENABLED else "⚪ ВЫКЛЮЧЕН"
    await message.answer(f"Рубильник нейросети: **{state}**", parse_mode="Markdown")

@dp.message(Command("report"))
async def cmd_report(message: Message):
    if not is_authorized(message):
        return
    parts = (message.text or "").split()
    if len(parts) < 2:
        await message.answer("Укажите дату. Пример: `/report 2026-08-24`", parse_mode="Markdown")
        return

    target_date = parts[1]
    await message.answer(f"⏳ Считаю отчёт за `{target_date}` (это может занять до 40 сек)...", parse_mode="Markdown")

    proc = await asyncio.create_subprocess_exec(
        "uv", "run", "prime", "report", "--date", target_date,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    _, stderr = await proc.communicate()

    if proc.returncode != 0:
        err_text = stderr.decode("utf-8", errors="ignore")[-500:]
        await message.answer(f"❌ Ошибка при формировании отчёта:\n`{err_text}`", parse_mode="Markdown")

@dp.message(Command("replay"))
async def cmd_replay(message: Message):
    if not is_authorized(message):
        return
    await message.answer("⏳ Запускаю шаг replay...")
    proc = await asyncio.create_subprocess_exec(
        "uv", "run", "prime", "replay",
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    stdout, stderr = await proc.communicate()
    if proc.returncode != 0:
        await message.answer(f"❌ Ошибка replay:\n`{stderr.decode()[-400:]}`", parse_mode="Markdown")
    else:
        out = stdout.decode().strip() or "Шаг выполнен."
        await message.answer(f"✅ Replay завершён:\n`{out[-400:]}`", parse_mode="Markdown")

@dp.message(F.text)
async def handle_free_text(message: Message):
    if not is_authorized(message):
        return
    if not LLM_ENABLED:
        await message.answer(
            "Нейросеть сейчас отключена (`LLM_ENABLED = OFF`).\n"
            "Используйте команды (`/help`) или включите свитч: `/llm on`.",
            parse_mode="Markdown"
        )
        return

    await message.answer(
        "🧠 *Запрос принят в агентный слой (Qwen 130B)...*\n"
        "_(Здесь будет вызов вашего пайплайна с контекстом из SQLite)_",
        parse_mode="Markdown"
    )

async def main():
    if not TOKEN:
        raise RuntimeError("Не задан TELEGRAM_BOT_TOKEN в .env")
    print("Бот запущен и слушает команды...")
    await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())
