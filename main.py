import json
import asyncio
import threading
import time
from datetime import datetime, time as dt_time
from concurrent.futures import Future
from flask import Flask, request
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.constants import ChatAction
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
from config import logger, TELEGRAM_TOKEN, TELEGRAM_WEBHOOK_URL
from quiz_manager import QuizManager
from polls_manager import PollsManager
from anki_manager import anki_add_command, AnkiManager

from utilities import (
    send_poll_to_user_and_channel,
    read_puzzles_from_file,
    DatabaseManager,
    AIDictionary
)

# -------------------- Flask App --------------------
app = Flask(__name__)

# -------------------- Global Instances --------------------
ai_chatbot = AIDictionary()
quiz_manager = QuizManager()
_polls_db = PollsManager()
anki_manager = AnkiManager()

# Initialize DatabaseManager
try:
    db_manager = DatabaseManager()
except Exception as e:
    logger.critical(f"Failed to initialize DatabaseManager: {e}. Bot cannot start properly.", exc_info=True)
    raise SystemExit(1)

# -------------------- Thread-safe Application Manager --------------------
class ApplicationManager:
    """Thread-safe manager for PTB Application in WSGI environment"""
    def __init__(self):
        self._loop = None
        self._thread = None
        self._initialized = False
        self._initializing = False
        self._lock = threading.Lock()
        
    def start_background_loop(self):
        """Start event loop in background thread"""
        asyncio.set_event_loop(asyncio.new_event_loop())
        self._loop = asyncio.get_event_loop()
        self._loop.run_forever()
    
    def initialize_application(self):
        """Initialize application once in thread-safe manner"""
        with self._lock:
            if self._initialized or self._initializing:
                return
                
            self._initializing = True
            
            # Start background loop if not running
            if not self._loop or not self._loop.is_running():
                self._thread = threading.Thread(target=self.start_background_loop, daemon=True)
                self._thread.start()
                # Wait for loop to be ready
                time.sleep(2)
            
            # Initialize application in thread-safe manner
            async def init_app():
                try:
                    if not application.running:
                        await application.initialize()
                        await application.start()
                        # Set webhook directly without using updater
                        await application.bot.set_webhook(TELEGRAM_WEBHOOK_URL)
                        logger.info("✅ Application initialized and webhook set")
                    self._initialized = True
                except Exception as e:
                    logger.error(f"❌ Application initialization failed: {e}")
                    self._initialized = False
                finally:
                    self._initializing = False
            
            try:
                future = asyncio.run_coroutine_threadsafe(init_app(), self._loop)
                future.result(timeout=30)  # Wait for initialization
            except Exception as e:
                logger.error(f"Initialization future failed: {e}")
                self._initializing = False
                self._initialized = False
    
    def process_update(self, update):
        """Process update in thread-safe manner"""
        if not self._initialized:
            self.initialize_application()
            if not self._initialized:
                raise RuntimeError("Application not initialized")
        
        async def process():
            try:
                await application.process_update(update)
            except Exception as e:
                logger.error(f"Error processing update: {e}")
                raise
        
        future = asyncio.run_coroutine_threadsafe(process(), self._loop)
        return future.result(timeout=30)

# Global application manager
app_manager = ApplicationManager()

# -------------------- Telegram Application Setup --------------------
application = Application.builder().token(TELEGRAM_TOKEN).build()

# -------------------- Handler Functions --------------------
async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Show a short, clear, human-like help text for users."""
    await context.bot.send_chat_action(chat_id=update.effective_chat.id, action=ChatAction.TYPING)

    help_text = (
        "🧭 *How to use this bot:*\n\n"
        "💬 Just send me any *English word or sentence* — I'll turn it into a fun quiz instantly!\n"
        "📚 Send *words: word1, word2...* to save words and get daily reviews.\n"
        "📚 Use */quiz word1, word2...* to create quiz from you're word.\n"
        "⚙️ Use */settings* to change your level, mother language or daily quiz settings.\n"
        "🧩 Every morning at *8 AM*, I'll send you a short review quiz, and a daily quiz(If you didn't turn it off)\n\n"
        "🚀 Stay consistent and I'll make English learning feel like a game!"
    )
    await update.message.reply_text(help_text, parse_mode="Markdown")

async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Send a welcome message and ask for language level."""
    await context.bot.send_chat_action(chat_id=update.effective_chat.id, action=ChatAction.TYPING)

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
            "You're all set! 🎯 Just send me an English word or sentence, and I'll quiz you on it 🧠",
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
    await context.bot.send_chat_action(chat_id=update.effective_chat.id, action=ChatAction.TYPING)

    try:
        poll_answer = update.poll_answer
        poll_id = poll_answer.poll_id
        user = poll_answer.user
        selected_options = poll_answer.option_ids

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

        
        reply_markup = InlineKeyboardMarkup([[InlineKeyboardButton("✍🏻 Give an example", callback_data='premium')]])

        if record.get("message_id"):
            await context.bot.send_message(
                chat_id=user.id,
                text=feedback_text,
                parse_mode="Markdown",
                reply_markup=reply_markup,
                reply_to_message_id=record["message_id"]
            )
        else:
            await context.bot.send_message(chat_id=user.id, text=feedback_text, parse_mode="Markdown", reply_markup=reply_markup)

    except Exception as e:
        logger.error(f"poll_answer_handler error: {e}", exc_info=True)

async def settings_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Display user settings with comprehensive error handling"""
    await context.bot.send_chat_action(chat_id=update.effective_chat.id, action=ChatAction.TYPING)

    try:
        user = update.effective_user
        logger.info(f"Settings command from user {user.id}")
        
        # Early validation
        if not user:
            logger.error("No user in update")
            return

        user_data = db_manager.get_user(user.id)
        if not user_data:
            await update.message.reply_text("❌ User profile not found. Please use /start first.")
            return

        # Build settings message
        daily_puzzle = '✅' if user_data.get('daily_puzzle') else '❌'
        user_level = user_data.get('level', 'Not set')
        mother_lang = user_data.get('mother_language', 'Not set')

        settings_text = (
            "⚙️ *Bot Settings* ⚙️\n\n"
            f"🌎 English Level: *{user_level}*\n"
            f"🤶 Mother Language: *{mother_lang}*\n"
            f"🧩 Daily Puzzle: *{daily_puzzle}*"
        )

        keyboard = [
            [InlineKeyboardButton("🌎 English Level", callback_data='settings_english_level')],
            [InlineKeyboardButton("🤶 Mother Language", callback_data='settings_mother_language')],
            [InlineKeyboardButton("🧩 Daily Puzzle", callback_data='settings_daily_puzzle')]
        ]
        
        await update.message.reply_text(
            settings_text, 
            reply_markup=InlineKeyboardMarkup(keyboard),
            parse_mode="Markdown"
        )
        
    except RuntimeError as e:
        if "Event loop is closed" in str(e):
            logger.error(f"Event loop closed for user {user.id}")
            return
        logger.error(f"RuntimeError in settings: {e}")
    except Exception as e:
        logger.error(f"Unexpected error in settings: {e}", exc_info=True)
        try:
            await update.message.reply_text("😥 Settings temporarily unavailable. Please try again.")
        except:
            pass

async def settings_choice_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle settings callback queries."""
    await context.bot.send_chat_action(chat_id=update.effective_chat.id, action=ChatAction.TYPING)

    try:
        if update.callback_query:
            user = update.effective_user
            chat_id = update.effective_chat.id
            logger.info(f"Settings callback from user {user.id} in chat {chat_id}.")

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
                    text="Choose your *mother language* 🌍",
                    parse_mode="Markdown",
                    reply_markup=InlineKeyboardMarkup(keyboard)
                )

            elif data == "settings_daily_puzzle":
                keyboard = [
                    [InlineKeyboardButton("✅ Active", callback_data='settings_daily_active')],
                    [InlineKeyboardButton("❌ Deactive", callback_data='settings_daily_deactive')],
                ]
                await query.edit_message_reply_markup(reply_markup=InlineKeyboardMarkup(keyboard))
                return
            
            elif data in ["settings_daily_active", "settings_daily_deactive"]:
                logger.debug(f"User choice daily settings: {data}")

                if data == "settings_daily_deactive":
                    db_manager.add_or_update_user(chat_id, daily_puzzle=False)
                    daily_puzzle_text = (
                        "Your daily puzzle has been successfully deactivated. ✅\n\n"
                        "But daily quiz puzzle is so helpful and fun, don't you wanna activate it again😢?\n"
                        "Although I still here to turn your notes to fun quiz😉. Just send me!"
                    )
                    message_to_reply = update.message or (update.callback_query and update.callback_query.message)
                    await message_to_reply.reply_text(daily_puzzle_text)

                elif data == "settings_daily_active":
                    db_manager.add_or_update_user(chat_id, daily_puzzle=True)
                    daily_puzzle_text = (
                        "Your daily puzzle has been successfully activated. ✅\n\n"
                        "Daily quiz puzzle is so fun and can improve your English significantly\n"
                        "As a strong start, in addition to the daily quiz, send notes to be turned into quizzes😉"
                    )
                    message_to_reply = update.message or (update.callback_query and update.callback_query.message)
                    await message_to_reply.reply_text(daily_puzzle_text)
                    
    except Exception as e:
        logger.error(f"Error in settings_choice_callback: {e}", exc_info=True)

async def level_choice_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle level selection callback."""
    await context.bot.send_chat_action(chat_id=update.effective_chat.id, action=ChatAction.TYPING)

    try:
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
    except Exception as e:
        logger.error(f"Error in level_choice_callback: {e}", exc_info=True)

async def language_choice_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle language selection callback."""
    await context.bot.send_chat_action(chat_id=update.effective_chat.id, action=ChatAction.TYPING)

    try:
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
    except Exception as e:
        logger.error(f"Error in language_choice_callback: {e}", exc_info=True)

async def premium_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle premium services."""
    await context.bot.send_chat_action(chat_id=update.effective_chat.id, action=ChatAction.TYPING)

    try:
        message_to_reply = update.message or (update.callback_query and update.callback_query.message)
        premium_text = (
            "🎉 *Whoa! You're Thinking Like a Premium User.*\n\n"
            "This isn't a limit—it's a preview. Imagine having this power for *every single query.* 🚀\n\n"
            "*Become a Power User:*\n"
            "✨ Get the *why* behind the answer\n"
            "✨ Cut through the noise with precise, in-depth analysis\n"
            "✨ Turn ideas into reality faster than ever\n\n"
            "*Let's get you upgraded!* 💌\n"
            "Send an email to `hany.f1387@gmail.com` saying \"I want Premium!\"\n\n"
            "🎁 *Your first month? Just $1.*\n"
            "_Stop imagining. Start building._"
        )
        await message_to_reply.reply_text(premium_text, parse_mode="Markdown")

        logger.info(f"User {update.effective_user.id} chose premium service")

    except Exception as e:
        logger.error(f"Error in premium_callback: {e}", exc_info=True)

async def daily_quiz_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    """Scheduled job to send a daily quiz puzzle."""
    try:
        logger.info("Executing daily quiz job...")
        puzzle_data = read_puzzles_from_file()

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
    except Exception as e:
        logger.error(f"Error in daily_quiz_job: {e}", exc_info=True)

async def error_handler_telegram(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Log Errors caused by Updates and send a user-friendly message."""
    await context.bot.send_chat_action(chat_id=update.effective_chat.id, action=ChatAction.TYPING)

    try:
        logger.error(f"Update {update} caused error: {getattr(context, 'error', 'Unknown')}", exc_info=getattr(context, 'error', None))
        if isinstance(update, Update) and update.effective_message:
            await update.effective_message.reply_text(
                "😥 Oh no, something went a bit sideways on my end! "
                "I've noted it down. Please try again in a moment or use /start to reset. Let's keep the fun going! 🎈"
            )
    except Exception as e:
        logger.error(f"Error sending error message to user: {e}")

# -------------------- Register Handlers --------------------
application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, anki_add_command))
application.add_handler(CommandHandler("help", help_command))
application.add_handler(CommandHandler("start", start_command))
application.add_handler(CommandHandler("settings", settings_command))
application.add_handler(CommandHandler("quiz", quiz_manager.handle_quiz_request))
application.add_handler(PollAnswerHandler(poll_answer_handler))
application.add_handler(CallbackQueryHandler(level_choice_callback, pattern='level_*')) 
application.add_handler(CallbackQueryHandler(language_choice_callback, pattern='lang_*')) 
application.add_handler(CallbackQueryHandler(settings_choice_callback, pattern='settings_*')) 
application.add_handler(CallbackQueryHandler(premium_callback, pattern='premium')) 
application.add_error_handler(error_handler_telegram)

# -------------------- Flask Routes --------------------
@app.route("/")
def home():
    return f"✅ Flask is running! {datetime.now().time()}"

@app.route("/telegram_webhook", methods=["POST"])
def telegram_webhook():
    """Handle Telegram webhook updates"""
    try:
        # Initialize application on first request
        app_manager.initialize_application()
        
        # Process update
        data = request.get_json(force=True)
        update = Update.de_json(data, application.bot)
        app_manager.process_update(update)
        
        return "OK"
        
    except Exception as e:
        logger.error(f"Error in webhook: {e}", exc_info=True)
        return "ERROR", 500

# -------------------- Main Function --------------------
def main():
    """Initialize application on startup"""
    logger.info("Starting bot initialization...")
    
    # Pre-initialize application (optional - will also initialize on first request)
    try:
        app_manager.initialize_application()
        logger.info("✅ Bot initialized successfully")
    except Exception as e:
        logger.error(f"❌ Initial initialization failed: {e}")
        # Don't exit - will initialize on first request

if __name__ == '__main__':
    main()