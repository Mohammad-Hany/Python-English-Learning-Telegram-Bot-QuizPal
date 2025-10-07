import sqlite3
import datetime
import random
from typing import List, Dict, Any, Optional
from requests import get

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import ContextTypes

from config import logger, DATABASE_NAME
from utilities import AIChatBot

ai_chatbot = AIChatBot()

class AnkiManager:
    def __init__(self, db_name: str = DATABASE_NAME):
        self.db_name = db_name
        try:
            self.conn = sqlite3.connect(self.db_name, check_same_thread=False)
            logger.info(f"Connected to database: {self.db_name}")
            self._create_table()
        except sqlite3.Error as e:
            logger.critical(f"Error connecting to DB {self.db_name}: {e}")
            raise

    def _create_table(self):
        """Create table if it doesn't exist."""
        try:
            cursor = self.conn.cursor()
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS anki_words (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    word TEXT NOT NULL,
                    next_review DATETIME NOT NULL,
                    interval_days INTEGER DEFAULT 1,
                    repetition INTEGER DEFAULT 0,
                    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                    FOREIGN KEY (user_id) REFERENCES users(user_id)
                )
            """)
            self.conn.commit()
            logger.info("Table 'anki_words' checked/created successfully.")
        except sqlite3.Error as e:
            logger.error(f"Error creating table 'anki_words': {e}")

    # ------------------ Add Words ------------------
    def add_words(self, user_id: int, words: str) -> bool:
        """Insert or replace words with fresh schedule."""
        now = datetime.datetime.now()
        try:
            cursor = self.conn.cursor()
            for w in words.split(","):
                word = w.strip()
                if not word:
                    continue
                first_review = now + datetime.timedelta(days=1)

                # Check if exists
                cursor.execute("""
                    SELECT id FROM anki_words WHERE user_id=? AND word=?
                """, (user_id, word))
                exists = cursor.fetchone()

                if exists:
                    cursor.execute("""
                        UPDATE anki_words
                        SET next_review=?, interval_days=1, repetition=0
                        WHERE user_id=? AND word=?
                    """, (first_review, user_id, word))
                    logger.info(f"Word '{word}' reset for user {user_id}, review {first_review}")
                else:
                    cursor.execute("""
                        INSERT INTO anki_words (user_id, word, next_review)
                        VALUES (?, ?, ?)
                    """, (user_id, word, first_review))
                    logger.info(f"Word '{word}' added for user {user_id}, review {first_review}")

            self.conn.commit()
            return True
        except sqlite3.Error as e:
            logger.error(f"Error adding words for user {user_id}: {e}")
            return False


    # ------------------ Fetch Due Reviews ------------------
    def get_due_reviews(self, user_id: int) -> List[Dict[str, Any]]:
        """Return words that need review for a given user."""
        now = datetime.datetime.now()
        cursor = self.conn.cursor()
        try:
            cursor.execute("""
                SELECT word, interval_days, repetition
                FROM anki_words
                WHERE user_id=? AND next_review <= ?
                ORDER BY next_review ASC
            """, (user_id, now + datetime.timedelta(days=1)))
            rows = cursor.fetchall()
            return [
                {"id": user_id, "word": r[0], "interval_days": r[1], "repetition": r[2]}
                for r in rows
            ]
        except sqlite3.Error as e:
            logger.error(f"Error fetching due reviews for user {user_id}: {e}")
            return []

    # ------------------ Update Review ------------------
    def update_review(self, word_id: int, success: bool) -> bool:
        """Update schedule after review."""
        cursor = self.conn.cursor()
        try:
            cursor.execute("""
                SELECT interval_days, repetition FROM anki_words WHERE id=?
            """, (word_id,))
            row = cursor.fetchone()
            if not row:
                return False

            interval, rep = row
            if success:
                rep += 1
                steps = [1, 3, 7, 14, 30, 90, 180, 365]
                interval = steps[min(rep, len(steps) - 1)]
            else:
                rep = 0
                interval = 1

            next_review = datetime.datetime.now() + datetime.timedelta(days=interval)
            cursor.execute("""
                UPDATE anki_words
                SET interval_days=?, repetition=?, next_review=?
                WHERE id=?
            """, (interval, rep, next_review, word_id))
            self.conn.commit()
            logger.info(f"Word {word_id} updated: success={success}, next={next_review}")
            return True
        except sqlite3.Error as e:
            logger.error(f"Error updating review for word {word_id}: {e}")
            return False

    def close(self):
        """Close connection cleanly."""
        if self.conn:
            try:
                self.conn.close()
                logger.info("Database connection closed (anki).")
            except sqlite3.Error as e:
                logger.error(f"Error closing DB: {e}")



# ------------------ Telegram Handlers ------------------
anki_db = AnkiManager()

async def anki_add_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Command: /anki word1, word2, ... → add words and show meaning + sentence."""
    user_id = update.effective_user.id
    words = update.message.text.replace("/anki", "").strip()
    if not words:
        await update.message.reply_text("⚠️ Please provide words, e.g.:\n/anki apple, orange")
        return

    if anki_db.add_words(user_id, words):
        reply_lines = ["✅ Words added! Here’s what I found:\n"]
        response = ai_chatbot.get_ai_response(words)
        import json
        data = json.loads(response)
        for item in data["results"]:
            word = item["word"]
            meanings = " ,".join(item["meaning"])
            sentence = [f"🔠{ex["en"]}\n🌐{ex["fa"]}" for ex in item["examples"]]
            print('FOR', word, meanings, sentence)

            reply_lines.append(f"🔹 *{word}*\n📖 {meanings}\n💬 {"\n".join(sentence)}\n")
            print('For2', f"🔹 *{word}*\n📖 {meanings}\n💬 {sentence}\n")
        await update.message.reply_text(
            "\n".join(reply_lines),
            parse_mode="Markdown"
        )
        await update.message.reply_text("🕗 Reviews will appear automatically every day at 8 AM.")
    else:
        await update.message.reply_text("❌ Failed to add words, please try again.")

async def send_daily_reviews(context: ContextTypes.DEFAULT_TYPE):
    """Job: send due reviews every morning."""
    from utilities import DatabaseManager  # reuse main user DB
    db = DatabaseManager()
    from quiz_manager import QuizManager
    quiz_manager = QuizManager()

    due_reviews = []
    for user_id in db.get_all_user_ids():
        due_reviews.extend(anki_db.get_due_reviews(user_id))


    for user in due_reviews:
        quiz_response = quiz_manager.generate_quiz(user['word'], "B2")
        from utilities import send_poll_to_user_and_channel
        for item in quiz_response['quiz']:
            
            await send_poll_to_user_and_channel(
                context,
                user['id'],
                item['question'],
                item['options'],
                item['answer_index'],
                explanation=item['explanation'] if item.get('explanation') else "Great job! Keep practicing to master this topic! 🌟" # Default explanation
            )

async def anki_answer_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Callback: process answer from InlineKeyboard."""
    query = update.callback_query
    await query.answer()
    parts = query.data.split("_")  # anki_<id>_<1|0>
    if len(parts) != 3:
        return

    wid, success = int(parts[1]), parts[2] == "1"
    anki_db.update_review(wid, success)

    # --- Fetch the word for meaning & sentence ---
    cursor = anki_db.conn.cursor()
    cursor.execute("SELECT word FROM anki_words WHERE id=?", (wid,))
    row = cursor.fetchone()
    if row:
        word = row[0]
        meaning, sentence = get_meaning_sentence(word)
        extra_info = f"\n\n🔹 *{word}*\n📖 {meaning}\n💬 {sentence}"
    else:
        extra_info = ""

    await query.edit_message_text(
        f"📌 Review saved: {'✅ Correct' if success else '❌ Forgot'}{extra_info}",
        parse_mode="Markdown"
    )
