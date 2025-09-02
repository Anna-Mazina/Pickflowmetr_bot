import os
import csv
import io
from datetime import datetime, date, time, timedelta
from html import escape

import pytz
from dotenv import load_dotenv
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, InputFile
from telegram.constants import ParseMode
from telegram.ext import (
    Application, CommandHandler, MessageHandler, CallbackQueryHandler,
    ContextTypes, filters
)
import logging

import db

# ---------------------------------
# Конфиг и глобальные
# ---------------------------------
load_dotenv()
BOT_TOKEN = os.getenv("BOT_TOKEN")
assert BOT_TOKEN, "BOT_TOKEN is missing in .env"

PENDING_KEY = "pending_daypart"  # 'morning' | 'evening'

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# ---------------------------------
# Утилиты времени
# ---------------------------------
def parse_hhmm(text: str) -> time:
    return datetime.strptime(text, "%H:%M").time()

def now_utc() -> datetime:
    # всегда tz-aware
    return datetime.utcnow().replace(tzinfo=pytz.UTC)

def local_today(tz_name: str) -> date:
    tz = pytz.timezone(tz_name)
    return datetime.now(tz).date()

def to_local(dt_utc: datetime, tz_name: str) -> datetime:
    return dt_utc.astimezone(pytz.timezone(tz_name))

def hhmm_in_user_tz(next_at: time, tz_name: str) -> datetime:
    tz = pytz.timezone(tz_name)
    today_local = datetime.now(tz).date()
    candidate = tz.localize(datetime.combine(today_local, next_at))
    if candidate < datetime.now(tz):
        candidate += timedelta(days=1)
    return candidate.astimezone(pytz.UTC)

# ---------------------------------
# Клавиатуры
# ---------------------------------
def measurement_keyboard(daypart: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[
        InlineKeyboardButton(text="Записать измерение", callback_data=f"measure:{daypart}")
    ]])

# ---------------------------------
# Планирование напоминаний
# ---------------------------------
async def schedule_user_jobs(app: Application, user_row):
    """Переустанавливает джобы для конкретного пользователя."""
    if app.job_queue is None:
        # Требуется установка extras: pip install 'python-telegram-bot[job-queue]==21.4'
        logger.warning("JobQueue is not available. Install PTB with [job-queue].")
        return

    user_id = user_row["user_id"]
    tz = user_row["tz"]
    morning = parse_hhmm(user_row["morning_time"])
    evening = parse_hhmm(user_row["evening_time"])

    # удалить старые джобы пользователя
    for job in app.job_queue.get_jobs_by_name(f"remind:{user_id}:morning"):
        job.schedule_removal()
    for job in app.job_queue.get_jobs_by_name(f"remind:{user_id}:evening"):
        job.schedule_removal()
    for job in app.job_queue.get_jobs_by_name(f"weekly:{user_id}"):
        job.schedule_removal()

    # ближайшие UTC-моменты
    first_morning_utc = hhmm_in_user_tz(morning, tz)
    first_evening_utc = hhmm_in_user_tz(evening, tz)

    # ежедневные напоминания
    app.job_queue.run_repeating(
        callback=reminder_job,
        interval=timedelta(days=1),
        first=first_morning_utc,
        name=f"remind:{user_id}:morning",
        data={"user_id": user_id, "daypart": "morning"}
    )
    app.job_queue.run_repeating(
        callback=reminder_job,
        interval=timedelta(days=1),
        first=first_evening_utc,
        name=f"remind:{user_id}:evening",
        data={"user_id": user_id, "daypart": "evening"}
    )

    # еженедельный отчёт: ближайшее воскресенье 20:00 локально
    weekly_local = time(hour=20, minute=0)
    first_weekly_utc = hhmm_in_user_tz(weekly_local, tz)
    local_dt = to_local(first_weekly_utc, tz)
    while local_dt.weekday() != 6:  # 6 = воскресенье
        local_dt += timedelta(days=1)
    first_weekly_utc = local_dt.astimezone(pytz.UTC)

    app.job_queue.run_repeating(
        callback=weekly_report_job,
        interval=timedelta(weeks=1),
        first=first_weekly_utc,
        name=f"weekly:{user_id}",
        data={"user_id": user_id}
    )

# ---------------------------------
# Джобы
# ---------------------------------
async def reminder_job(context: ContextTypes.DEFAULT_TYPE):
    user_id = context.job.data["user_id"]
    daypart = context.job.data["daypart"]
    text = (
        "Напоминание: измерьте пикфлоуметром "
        + ("утром" if daypart == "morning" else "вечером")
        + " и запишите значение."
    )
    await context.bot.send_message(
        chat_id=user_id,
        text=text,
        reply_markup=measurement_keyboard(daypart)
    )

async def weekly_report_job(context: ContextTypes.DEFAULT_TYPE):
    user_id = context.job.data["user_id"]
    await send_report_for_last_days(context.bot, user_id, days=7)

# ---------------------------------
# Отчёты
# ---------------------------------
def rows_to_csv_file(rows, filename="report.csv") -> InputFile:
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(["date", "period", "value_lpm", "note"])
    for r in rows:
        period = {"morning": "morning", "evening": "evening"}.get(r["daypart"], "manual")
        writer.writerow([r["local_date"], period, r["value"], r["note"] or ""])
    bio = io.BytesIO(out.getvalue().encode("utf-8"))
    bio.name = filename
    return InputFile(bio, filename)

def build_table(rows):
    # HTML <pre> с экранированием, чтобы не страдать от MarkdownV2
    if not rows:
        return "<i>Нет данных за период.</i>"
    widths = [10, 9, 6, 20]  # дата, период, значение, комментарий
    header = f"{'Дата':<{widths[0]}} {'Период':<{widths[1]}} {'Л/мин':<{widths[2]}} {'Комментарий':<{widths[3]}}"
    sep = "-" * (sum(widths) + 3)
    lines = [header, sep]
    for r in rows:
        period = 'утро' if r['daypart'] == 'morning' else ('вечер' if r['daypart'] == 'evening' else 'вручн.')
        note = r['note'] or ''
        lines.append(f"{r['local_date']:<{widths[0]}} {period:<{widths[1]}} {r['value']:<{widths[2]}} {note:<{widths[3]}}")
    body = "\n".join(lines)
    return "<pre>" + escape(body) + "</pre>"

async def send_report_for_last_days(bot, user_id: int, days: int):
    user = db.get_user(user_id)
    if not user:
        return
    tz = user["tz"]
    today = local_today(tz)
    date_from = (today - timedelta(days=days-1)).isoformat()
    date_to = today.isoformat()
    rows = db.get_measurements(user_id, date_from, date_to)
    text = f"Отчёт за {date_from} — {date_to}\n" + build_table(rows)
    await bot.send_message(chat_id=user_id, text=text, parse_mode=ParseMode.HTML)
    if rows:
        await bot.send_document(chat_id=user_id, document=rows_to_csv_file(rows, filename=f"report_{date_from}_{date_to}.csv"))

# ---------------------------------
# Команды
# ---------------------------------
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    u = update.effective_user
    db.upsert_user(u.id)  # по умолчанию Asia/Tbilisi, 08:00/20:00
    await schedule_user_jobs(context.application, db.get_user(u.id))
    await update.message.reply_text(
        "Готово! Я буду напоминать утром и вечером.\n\n"
        "Команды:\n"
        "/set_times 08:00 20:00 — задать время напоминаний\n"
        "/set_timezone Europe/Moscow — часовой пояс\n"
        "/measure 450 [комментарий] — записать измерение\n"
        "/week — отчёт за 7 дней\n"
        "/report YYYY-MM-DD YYYY-MM-DD — отчёт за период\n"
        "/help — помощь"
    )

async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "Пример:\n"
        "/set_times 07:30 21:15\n"
        "/set_timezone Asia/Tbilisi\n"
        "/measure 480 после пробежки\n"
        "/report 2025-08-01 2025-08-28"
    )

async def set_times(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if len(context.args) != 2:
        await update.message.reply_text("Формат: /set_times HH:MM HH:MM")
        return
    try:
        _ = parse_hhmm(context.args[0])
        _ = parse_hhmm(context.args[1])
    except ValueError:
        await update.message.reply_text("Неверный формат времени. Пример: 08:00 20:00")
        return
    uid = update.effective_user.id
    db.set_times(uid, context.args[0], context.args[1])
    await schedule_user_jobs(context.application, db.get_user(uid))
    await update.message.reply_text(f"Напоминания установлены: {context.args[0]} и {context.args[1]}.")

async def set_timezone(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if len(context.args) != 1:
        await update.message.reply_text("Формат: /set_timezone Europe/Moscow")
        return
    tz_name = context.args[0]
    if tz_name not in pytz.all_timezones:
        await update.message.reply_text("Неизвестный часовой пояс. Пример: Asia/Tbilisi")
        return
    uid = update.effective_user.id
    db.set_tz(uid, tz_name)
    await schedule_user_jobs(context.application, db.get_user(uid))
    await update.message.reply_text(f"Часовой пояс обновлён: {tz_name}")

async def measure_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        await update.message.reply_text("Формат: /measure 450 [комментарий]")
        return
    try:
        value = int(context.args[0])
    except ValueError:
        await update.message.reply_text("Значение должно быть целым числом (л/мин). Пример: /measure 480")
        return
    note = " ".join(context.args[1:]).strip() if len(context.args) > 1 else None

    user = db.get_user(update.effective_user.id)
    if not user:
        await update.message.reply_text("Нажмите /start для регистрации.")
        return

    # если только что нажимали кнопку напоминалки — используем её период (утро/вечер)
    pending = context.user_data.pop(PENDING_KEY, None)

    tz = user["tz"]
    ts_utc = now_utc()
    local = to_local(ts_utc, tz)

    daypart = "manual"
    if pending in ("morning", "evening"):
        daypart = pending
    else:
        # запасная логика по близости ко времени напоминаний
        try:
            m_time = parse_hhmm(user["morning_time"])
            e_time = parse_hhmm(user["evening_time"])
            if abs((local - local.replace(hour=m_time.hour, minute=m_time.minute, second=0, microsecond=0)).total_seconds()) <= 2*3600:
                daypart = "morning"
            elif abs((local - local.replace(hour=e_time.hour, minute=e_time.minute, second=0, microsecond=0)).total_seconds()) <= 2*3600:
                daypart = "evening"
        except Exception:
            pass

    db.add_measure(
        user_id=user["user_id"],
        ts_utc=ts_utc.isoformat(),
        local_date=local.date().isoformat(),
        daypart=daypart,
        value=value,
        note=note
    )
    pretty = 'утро' if daypart == 'morning' else ('вечер' if daypart == 'evening' else 'вручную')
    await update.message.reply_text(f"Сохранил: {value} л/мин ({pretty}).")

async def on_button(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    data = query.data
    if data.startswith("measure:"):
        daypart = data.split(":")[1]  # 'morning' или 'evening'
        context.user_data[PENDING_KEY] = daypart
        await query.message.reply_text(
            "Введите значение одной строкой, например: 470 или 470 после ингаляции.\n"
            "Можно также: /measure 470 [комментарий]"
        )

async def handle_measure_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    # реагируем только если ждём ввод после нажатия кнопки
    if PENDING_KEY not in context.user_data:
        return

    text = (update.message.text or "").strip()
    if not text:
        return

    parts = text.split(maxsplit=1)
    try:
        value = int(parts[0])
    except ValueError:
        await update.message.reply_text("Введите число л/мин, например: 470")
        return

    note = parts[1] if len(parts) > 1 else None
    daypart = context.user_data.pop(PENDING_KEY)  # 'morning'/'evening'

    user = db.get_user(update.effective_user.id)
    if not user:
        await update.message.reply_text("Нажмите /start для регистрации.")
        return

    tz = user["tz"]
    ts_utc = now_utc()
    local = to_local(ts_utc, tz)

    db.add_measure(
        user_id=user["user_id"],
        ts_utc=ts_utc.isoformat(),
        local_date=local.date().isoformat(),
        daypart=daypart,
        value=value,
        note=note
    )
    pretty = "утро" if daypart == "morning" else "вечер"
    await update.message.reply_text(f"Сохранил: {value} л/мин ({pretty}).")

async def week_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await send_report_for_last_days(context.bot, update.effective_user.id, days=7)

async def report_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if len(context.args) != 2:
        await update.message.reply_text("Формат: /report YYYY-MM-DD YYYY-MM-DD")
        return
    date_from, date_to = context.args
    try:
        _ = datetime.strptime(date_from, "%Y-%m-%d")
        _ = datetime.strptime(date_to, "%Y-%m-%d")
    except ValueError:
        await update.message.reply_text("Даты в формате YYYY-MM-DD.")
        return
    rows = db.get_measurements(update.effective_user.id, date_from, date_to)
    text = f"Отчёт за {date_from} — {date_to}\n" + build_table(rows)
    await update.message.reply_text(text, parse_mode=ParseMode.HTML)
    if rows:
        await update.message.reply_document(document=rows_to_csv_file(rows, filename=f"report_{date_from}_{date_to}.csv"))

async def unknown(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("Не понял. Введите /help для списка команд.")

# ---------------------------------
# Ошибки
# ---------------------------------
async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE):
    logger.exception("Unhandled error: %s", context.error)

# ---------------------------------
# Запуск
# ---------------------------------
async def on_startup(app: Application):
    # при старте перезапланировать напоминания для всех
    for u in db.list_users():
        await schedule_user_jobs(app, u)

def main():
    db.init_db()
    app = Application.builder().token(BOT_TOKEN).post_init(on_startup).build()

    # Handlers (порядок важен)
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("help", help_cmd))
    app.add_handler(CommandHandler("set_times", set_times))
    app.add_handler(CommandHandler("set_timezone", set_timezone))
    app.add_handler(CommandHandler("measure", measure_cmd))
    app.add_handler(CommandHandler("week", week_cmd))
    app.add_handler(CommandHandler("report", report_cmd))

    app.add_handler(CallbackQueryHandler(on_button))

    # Текст после кнопки «Записать измерение»
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_measure_text))

    # В самом конце — неизвестные команды
    app.add_handler(MessageHandler(filters.COMMAND, unknown))

    # Обработчик ошибок
    app.add_error_handler(on_error)

    print("Bot is running…")
    app.run_polling()

if __name__ == "__main__":
    main()