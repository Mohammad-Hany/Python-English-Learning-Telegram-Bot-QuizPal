import json
import asyncio
from datetime import datetime, time as dt_time
from flask import Flask, request
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    Application,
    CommandHandler,
    PollAnswerHandler,
    MessageHandler,
    filters,
    ContextTypes,
    CallbackQueryHandler,
)

# imports from your project
from config import logger, TELEGRAM_TOKEN
from quiz_manager import QuizManager
from polls_manager import PollsManager
from anki_manager import anki_add_command, send_daily_reviews, AnkiManager

from utilities import (
    send_poll_to_user_and_channel,
    read_puzzles_from_file,
    DatabaseManager,
    AIDictionary
)

WEBHOOK_URL = "https://quizpal.f5f102.site/telegram_webhook"

# -------------------- global app (required for passenger_wsgi) --------------------
app = Flask(__name__)  # باید در سطح global باشد تا passenger_wsgi بتواند آن را import کند
loop = asyncio.new_event_loop()
asyncio.set_event_loop(loop)
# -------------------- bot-related globals --------------------
ai_chatbot = AIDictionary()
quiz_manager = QuizManager()
_polls_db = PollsManager()
anki_manager = AnkiManager()

try:
    db_manager = DatabaseManager()
except Exception as e:
    logger.critical(f"Failed to initialize DatabaseManager: {e}. Bot cannot start properly.", exc_info=True)
    # exit or keep running with db_manager = None? در اینجا exit چون بدون DB کار اصلی ناقص است
    raise SystemExit(1)


# -------------------- handlers (همان کدهای قبلی شما) --------------------
async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Show a short, clear, human-like help text for users."""
    help_text = (
        "🧭 *How to use this bot:*\n\n"
        "💬 Just send me any *English word or sentence* — I’ll turn it into a fun quiz instantly!\n"
        "📚 Use */anki word1, word2...* to save words and get daily reviews.\n"
        "⚙️ Use */settings* to change your level or daily quiz settings.\n"
        "🧩 Every morning at *8 AM*, I’ll send you a short review quiz.\n\n"
        "🚀 Stay consistent and I’ll make English learning feel like a game!"
    )
    await update.message.reply_text(help_text, parse_mode="Markdown")


async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Send a welcome message and ask for language level."""
    user = update.effective_user
    chat_id = update.effective_chat.id
    logger.info(f"Start command received from user {user.id} ({user.username or 'N/A'}) in chat {chat_id}.")

    db_manager.add_or_update_user(user_id=user.id, username=user.username)
    
    user_data = db_manager.get_user(user.id)

    if user_data and user_data.get("level") and user_data.get("mother_language"):
        await update.message.reply_text(
            f"👋 Welcome back, {user.first_name or 'friend'}!\n"
            f"Your level: *{user_data['level']}*\n"
            f"Your mother language: *{user_data['mother_language']}*\n\n"
            "You’re all set! 🎯 Just send me an English word or sentence, and I’ll quiz you on it 🧠",
            parse_mode="Markdown"
        )
        return

    welcome_text = (
        "🎉 Welcome to the Quiz Bot! 🎉\n"
        "I'm here to turn your notes into fun quizzes! 📚\n\n"
        "First, please select your English language level:"
    )

    keyboard = [
        [InlineKeyboardButton("A1", callback_data='level_A1'), InlineKeyboardButton("A2", callback_data='level_A2')],
        [InlineKeyboardButton("B1", callback_data='level_B1'), InlineKeyboardButton("B2", callback_data='level_B2')],
        [InlineKeyboardButton("C1", callback_data='level_C1'), InlineKeyboardButton("C2", callback_data='level_C2')]
    ]
    reply_markup = InlineKeyboardMarkup(keyboard)

    message_to_reply = update.message or (update.callback_query and update.callback_query.message)
    if message_to_reply:
        await message_to_reply.reply_text(welcome_text, reply_markup=reply_markup)
    else:
        logger.warning(f"Could not find a message to reply to for user {user.id}")

async def poll_answer_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    Called when a user answers a poll. We look up the poll by poll_id,
    determine correctness, save the answer, and send feedback (explanation + meaning/sentence if available).
    """
    try:
        poll_answer = update.poll_answer  # telegram.PollAnswer
        poll_id = poll_answer.poll_id
        user = poll_answer.user
        selected_options = poll_answer.option_ids  # list of ints

        logger.info(f"Received PollAnswer for poll_id={poll_id} from user {user.id}, options={selected_options}")

        record = _polls_db.get_poll_by_poll_id(poll_id)
        if not record:
            logger.warning(f"No DB record for poll_id {poll_id}. Ignoring.")
            return

        correct_idx = record.get("correct_option_id")
        is_correct = (correct_idx in selected_options) if correct_idx is not None else False

        # save answer
        _polls_db.save_poll_answer(poll_id, user.id, selected_options, is_correct)

        meta = record.get("meta")
        if isinstance(meta, str):
            try:
                meta = json.loads(meta)
            except Exception:
                meta = None

        if meta and isinstance(meta, dict) and meta.get("source") == "anki_review":
            word_id = meta.get("word_id")
            if word_id:
                success = anki_manager.update_review(word_id, is_correct)
                logger.info(f"Updated Anki word_id={word_id}, success={success}")

        # build reply text
        reply_lines = []
        reply_lines.append(f"📌 Review saved: {'✅ Correct' if is_correct else '❌ Wrong'}")

        # explanation (from stored poll)
        if record.get("explanation"):
            reply_lines.append("\nℹ️ Explanation:")
            reply_lines.append(record["explanation"])

        feedback_text = "\n".join(reply_lines)

        if record.get("chat_id") and record.get("message_id"):
            await context.bot.send_message(
                chat_id=record["chat_id"],
                text=feedback_text,
                parse_mode="Markdown",
                reply_to_message_id=record["message_id"]
            )
        else:
            await context.bot.send_message(chat_id=user.id, text=feedback_text, parse_mode="Markdown")


    except Exception as e:
        logger.error(f"poll_answer_handler error: {e}", exc_info=True)

async def settings_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Display and edit user's settings"""
    user = update.effective_user
    chat_id = update.effective_chat.id
    logger.info(f"Settings commandreceived from user {user.id} ({user.username or 'N/A'}) in chat {chat_id}.")

    user_data = db_manager.get_user(user.id)
    daily_puzzle = '✅' if user_data['daily_puzzle'] else '❌'

    user_status = f"🌎 English Level: *{user_data['level']}*\n🤶 Mother Language: *{user_data['mother_language']}*\n🧩 Sending Daily Puzzle: *{daily_puzzle}*"

    settings_text = (
        "⚙️ *Bot Settings* ⚙️\n\n"
        "📝 Currently Status:\n" + user_status
    )

    keyboard = [
        [InlineKeyboardButton("🌎 English Level", callback_data='settings_english_level')],
        [InlineKeyboardButton("🤶 Mother Language", callback_data='settings_mother_language')],
        [InlineKeyboardButton("🧩 Daily Puzzle", callback_data='settings_daily_puzzle')]
    ]
    reply_markup = InlineKeyboardMarkup(keyboard)

    message_to_reply = update.message or (update.callback_query and update.callback_query.message)
    if message_to_reply:
        await message_to_reply.reply_text(settings_text, reply_markup=reply_markup, parse_mode="Markdown")
    else:
        logger.warning(f"Could not find a message to reply to for user {user.id}")

async def settings_choice_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle settings."""

    # callback handeler
    if update.callback_query:
        user = update.effective_user
        chat_id = update.effective_chat.id
        logger.info(f"Settings, CallBackQuery command received from user {user.id} ({user.username or 'N/A'}) in chat {chat_id}.")

        query = update.callback_query
        data = query.data
        await query.answer()

        if data == "settings_english_level":
            keyboard = [
                [InlineKeyboardButton("A1", callback_data='level_A1'), InlineKeyboardButton("A2", callback_data='level_A2')],
                [InlineKeyboardButton("B1", callback_data='level_B1'), InlineKeyboardButton("B2", callback_data='level_B2')],
                [InlineKeyboardButton("C1", callback_data='level_C1'), InlineKeyboardButton("C2", callback_data='level_C2')]
            ]
            await query.edit_message_reply_markup(reply_markup=InlineKeyboardMarkup(keyboard))
            return
        
        elif data == "settings_mother_language":
            keyboard = [
                [
                    InlineKeyboardButton("🇮🇷 Persian", callback_data='lang_Persian'),
                    InlineKeyboardButton("🇹🇷 Turkish", callback_data='lang_Turkish')
                ],
                [
                    InlineKeyboardButton("🇪🇸 Spanish", callback_data='lang_Spanish'),
                    InlineKeyboardButton("🇫🇷 French", callback_data='lang_French')
                ],
                [
                    InlineKeyboardButton("🇩🇪 German", callback_data='lang_German'),
                    InlineKeyboardButton("🇮🇳 Hindi", callback_data='lang_Hindi')
                ]
            ]
            await query.edit_message_text(
                text=f"Choose your *mother language* 🌍",
                parse_mode="Markdown",
                reply_markup=InlineKeyboardMarkup(keyboard)
            )

        elif data == "settings_daily_puzzle":
            keyboard = [
                [InlineKeyboardButton("✅ Active", callback_data='settingsـdaily_active')],
                [InlineKeyboardButton("❌ Deactive", callback_data='settingsـdaily_deactive')],
            ]
            await query.edit_message_reply_markup(reply_markup=InlineKeyboardMarkup(keyboard))
            return
        elif data in ["settingsـdaily_active", "settingsـdaily_deactive"]:
            logger.debug(f"User choice daily settings")

            if data == "settingsـdaily_deactive":
                db_manager.add_or_update_user(chat_id, daily_puzzle=False)
                daily_puzzle_text = (
                    "Your daily puzzle has been successfully deactivated. ✅\n\n"
                    "But daily quiz puzzle is so helpful and fun, don't you wanna activate it again😢?\n"
                    "Although I still here to turn your notes to fun quiz😉. Just send me!"
                )
                message_to_reply = update.message or (update.callback_query and update.callback_query.message)
                await message_to_reply.reply_text(daily_puzzle_text)

            elif data == "settingsـdaily_active":
                db_manager.add_or_update_user(chat_id, daily_puzzle=True)
                daily_puzzle_text = (
                    "Your daily puzzle has been successfully activated. ✅\n\n"
                    "Daily quiz puzzle is so fun and can improve your English significantly\n"
                    "As a strong start, in addition to the daily quiz, send notes to be turned into quizzes😉"
                )
                message_to_reply = update.message or (update.callback_query and update.callback_query.message)
                await message_to_reply.reply_text(daily_puzzle_text)


async def level_choice_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    user = update.effective_user
    chosen_level = query.data.split('_')[1]

    logger.info(f"User {user.id} chose level: {chosen_level}")
    success = db_manager.add_or_update_user(user_id=user.id, username=user.username, level=chosen_level)

    if success:
        keyboard = [
            [
                InlineKeyboardButton("🇮🇷 Persian", callback_data='lang_Persian'),
                InlineKeyboardButton("🇹🇷 Turkish", callback_data='lang_Turkish')
            ],
            [
                InlineKeyboardButton("🇪🇸 Spanish", callback_data='lang_Spanish'),
                InlineKeyboardButton("🇫🇷 French", callback_data='lang_French')
            ],
            [
                InlineKeyboardButton("🇩🇪 German", callback_data='lang_German'),
                InlineKeyboardButton("🇮🇳 Hindi", callback_data='lang_Hindi')
            ]
        ]
        await query.edit_message_text(
            text=f"✅ Level set to {chosen_level}.\nNow choose your *mother language* 🌍",
            parse_mode="Markdown",
            reply_markup=InlineKeyboardMarkup(keyboard)
        )
    else:
        await query.edit_message_text("❌ Something went wrong while saving your level.")

async def language_choice_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    user = update.effective_user
    chosen_lang = query.data.split('_')[1]

    logger.info(f"User {user.id} chose mother language: {chosen_lang}")

    success = db_manager.add_or_update_user(user_id=user.id, mother_language=chosen_lang)
    if success:
        await query.edit_message_text(
            text=f"🌎 Your mother language is set to *{chosen_lang}*.\n"
                 f"You're all set! 🎯 Now send me a word or phrase, and I'll make a quiz for you! 🚀",
            parse_mode="Markdown"
        )
    else:
        await query.edit_message_text("❌ Couldn't save your language. Please try again.")


async def daily_quiz_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    """Scheduled job to send a daily quiz puzzle."""
    logger.info("Executing daily quiz job...")
    puzzle_data = read_puzzles_from_file() # Using the file-based puzzle reader

    if not puzzle_data:
        logger.warning("Daily quiz job: No puzzle data found to send.")
        return

    all_user_ids = db_manager.get_users_with_daily_puzzle_enabled()
    if not all_user_ids:
        logger.info("Daily quiz job: No users found in the database to send puzzles to.")
        return

    for user in all_user_ids:
        user_id = user['user_id']
        try:
            await context.bot.send_message(chat_id=user_id, text="It's time for your daily English puzzle! 🧩🏫")
            for data in puzzle_data:
                await send_poll_to_user_and_channel(
                    context,
                    user_id,
                    data['question'],
                    data['options'],
                    data['answer_index'],
                    explanation=data['explanation'] if data.get('explanation') else "This was your daily challenge! Keep it up! 💪"
                )
            logger.info(f"Sent daily puzzle to user {user_id}")
        except Exception as e:
            logger.error(f"Failed to send daily puzzle to user {user_id}: {e}", exc_info=True)
            # Consider how to handle users who have blocked the bot or other errors

async def error_handler_telegram(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Log Errors caused by Updates and send a user-friendly message."""
    # context.error might be an Exception or something else depending on ptb internals
    logger.error(f"Update {update} caused error: {getattr(context, 'error', 'Unknown')}", exc_info=getattr(context, 'error', None))
    if isinstance(update, Update) and update.effective_message:
        try:
            await update.effective_message.reply_text(
                "😥 Oh no, something went a bit sideways on my end! "
                "I've noted it down. Please try again in a moment or use /start to reset. Let's keep the fun going! 🎈"
            )
        except Exception as e:
            logger.error(f"Error sending error message to user: {e}")


# -------------------- Application setup (global) --------------------
# Build the Application globally so we can use it from the Flask route
application = Application.builder().token(TELEGRAM_TOKEN).build()

# Register handlers (again) on the global application
application.add_handler(CommandHandler("help", help_command))
application.add_handler(CommandHandler("start", start_command))
application.add_handler(CommandHandler("settings", settings_command))
application.add_handler(CallbackQueryHandler(level_choice_callback, pattern='level_*')) 
application.add_handler(CallbackQueryHandler(language_choice_callback, pattern='lang_*')) 
application.add_handler(CallbackQueryHandler(settings_choice_callback, pattern='settings_*')) 
application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, quiz_manager.handle_quiz_request))
application.add_handler(CommandHandler("anki", anki_add_command))
application.add_handler(PollAnswerHandler(poll_answer_handler))
application.add_error_handler(error_handler_telegram)

# Schedule jobs (these will be registered; note: JobQueue in WSGI may not run persistently on some shared hosts.
# For reliable periodic tasks consider using cron that calls a separate script.)
application.job_queue.run_daily(send_daily_reviews, time=dt_time(hour=15, minute=0, second=0))
application.job_queue.run_daily(daily_quiz_job, time=dt_time(hour=7, minute=30, second=0), name="daily_quiz_puzzle")

@app.route("/")
def home():
    return f"✅ 🎈Flask is running!\n{datetime.now().time()}"

@app.route("/telegram_webhook", methods=["POST"])
def telegram_webhook():
    """دریافت آپدیت‌ها از تلگرام"""
    try:
        data = request.get_json(force=True)
        update = Update.de_json(data, application.bot)

        # چون Flask در محیط sync است، با asyncio.run صدا می‌زنیم
        asyncio.run(process_update_async(update))
        return "OK"
    except Exception as e:
        logger.exception(f"Error in /telegram_webhook: {e}")
        return "ERROR", 500


# ======================================================
# ✅ ۲. توابع کمکی async
# ======================================================

async def process_update_async(update: Update):
    """پردازش امن آپدیت‌ها"""
    # در هر بار بوت سرور فقط یک بار initialize انجام میشه
    if not application.running:
        await application.initialize()
        await application.start()
        logger.info("✅ Application initialized and started for webhook mode")

    await application.process_update(update)


async def set_webhook():
    """تنظیم وب‌هوک روی سرور"""
    webhook_info = await application.bot.get_webhook_info()
    if webhook_info.url != WEBHOOK_URL:
        await application.bot.set_webhook(url=WEBHOOK_URL)
        logger.info(f"Webhook set to {WEBHOOK_URL}")
    else:
        logger.info("Webhook already set ✅")


def main():
    logger.info("Starting bot with webhook...")
    asyncio.run(set_webhook())
    logger.info("Bot is ready and waiting for Telegram updates.")
    loop.create_task(idle_forever())


async def idle_forever():
    """یک تسک بی‌نهایت برای باز ماندن حلقه‌ی asyncio"""
    while True:
        await asyncio.sleep(3600)


if __name__ == '__main__':
    main()