from telegram import Update
from telegram.ext import ContextTypes
from telegram.constants import ChatAction

from config import logger
from utilities import get_quiz_from_ai, send_poll_to_user_and_channel, DatabaseManager

class QuizManager:
    def __init__(self, db: DatabaseManager = None):
        # Allow injecting a DatabaseManager (so you can reuse one instance)
        self.db = db or DatabaseManager()

    # ---------------- Independent Functions ----------------
    def generate_quiz(self, input_phrases: str, user_level: str) -> dict:
        """
        Generate quiz data (independent of Telegram).
        Returns dict with keys: {"quiz": [...], "notes": {...}}
        """
        quiz_response = get_quiz_from_ai(input_phrases, user_level)
        if not quiz_response:
            return {"quiz": [], "notes": {"message": "AI service unavailable 😥"}}
        return quiz_response

    def format_notes(self, notes: dict) -> str:
        """Convert notes dict into human-readable Markdown text."""
        if not notes:
            return ""
        note_text_parts = []
        if "message" in notes and notes["message"]:
            note_text_parts.append(notes["message"])
        if "skipped_phrases" in notes and notes["skipped_phrases"]:
            note_text_parts.append(f"⚠️ Skipped unclear: {', '.join(notes['skipped_phrases'])}")
        if "corrections" in notes and notes["corrections"]:
            note_text_parts.append(f"✅ Corrections: {', '.join(notes['corrections'])}")
        if note_text_parts:
            return "📝 **A quick note:**\n" + "\n".join(note_text_parts)
        return ""

    # ---------------- Telegram Handler ----------------
    async def handle_quiz_request(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """
        Telegram message handler: take user's text, generate quiz, send results.
        """
        await context.bot.send_chat_action(chat_id=update.effective_chat.id, action=ChatAction.TYPING)

        user = update.effective_user
        chat_id = update.effective_chat.id
        input_phrases = update.message.text.replace("/quiz", "").strip()

        if not input_phrases:
            await update.message.reply_text("⚠️ Please provide words, e.g.:\n/quiz apple, orange,..")
            return

        logger.info(f"Quiz request from user {user.id} ({user.username or 'N/A'}): '{input_phrases[:50]}...'")

        # Update user's timestamp
        self.db.add_or_update_user(user_id=chat_id)
        user_data = self.db.get_user(chat_id)

        if not user_data or not user_data.get("level"):
            await update.message.reply_text(
                "🤔 Hmm, I don't have your English level yet. Please use /start to set it up first!"
            )
            return

        # 1. Generate quiz
        quiz_response = self.generate_quiz(input_phrases, user_data["level"])
        if not quiz_response.get("quiz"):
            await update.message.reply_text(
                quiz_response.get("notes", {}).get("message", "😕 Sorry, I couldn't create a quiz from that.")
            )
            return

        await update.message.reply_text("🔄 Generating your personalized quiz... Hang tight! 🎉")

        # 2. Send quiz questions
        for item in quiz_response["quiz"]:
            try:
                await send_poll_to_user_and_channel(
                    context,
                    chat_id,
                    item["question"],
                    item["options"],
                    item["answer_index"],
                    explanation=item.get("explanation", "Great job! Keep practicing! 🌟"),
                    long_explanation=item["long_explanation"]
                )
            except Exception as e:
                logger.error(f"Error sending poll item for user {user.id}: {e}", exc_info=True)
                await update.message.reply_text("😓 Oops, an issue happened while sending a quiz question.")
                break

        # 3. Send notes
        notes_text = self.format_notes(quiz_response.get("notes", {}))
        if notes_text:
            await update.message.reply_text(notes_text, parse_mode="Markdown")
