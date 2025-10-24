import sqlite3
import datetime
import json
from typing import List, Dict, Any
from requests import get

from telegram import Update
from telegram.ext import ContextTypes

from config import logger, DATABASE_NAME
from utilities import AIDictionary, DatabaseManager  
from quiz_manager import QuizManager


db = DatabaseManager()
ai_dictionary = AIDictionary()
quiz_manager = QuizManager()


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
                SELECT id, word, interval_days, repetition
                FROM anki_words
                WHERE user_id=? AND date(next_review) = date(?)
                ORDER BY next_review ASC
            """, (user_id, now + datetime.timedelta(days=1)))
            rows = cursor.fetchall()
            return [
                {"user_id": user_id, "id": r[0], "word": r[1], "interval_days": r[2], "repetition": r[3]}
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




def get_word_phonetics(word):
    """Return stable US/UK pronunciation audio links for a given English word."""
    url = f"https://api.dictionaryapi.dev/api/v2/entries/en/{word}"
    response = get(url)

    try:
        data = response.json()[0].get("phonetics", [])
    except (KeyError, IndexError, json.JSONDecodeError):
        return {}

    result = {}

    # Loop through phonetics and extract audio URLs
    for item in data:
        audio = item.get("audio", "")
        if not audio:
            continue
        if "-us.mp3" in audio:
            result["us"] = audio
        elif "-uk.mp3" in audio:
            result["uk"] = audio

    return result or {}


async def send_word_phonetics(update: Update, context: ContextTypes.DEFAULT_TYPE, phonetics: dict, word: str):
    """
    Send a message that contains a word and a related video to the user.
    """
  

    try:
        user_id = update.effective_user.id
        logger.info(f"Sending phonetic voice message to user {user_id}'")

        if not phonetics:
            await update.message.reply_text(f"❌ No audio found for '{word}'. Try another word.")
            return

        # Compose message text
        text_message = f"🎯 *Word:* {word}\n🔉 Here's phonetic to help you remember it better 👇"
        
        # Send text and video
        await context.bot.send_message(chat_id=user_id, text=text_message, parse_mode="Markdown")
        for key, url in phonetics.items():
            await context.bot.send_voice(chat_id=user_id, voice=url, caption=f"🔉 {key.upper()} phonetic for *{word}*",parse_mode="Markdown")

    except Exception as e:
        logger.error(f"Error sending audio for '{word}': {e}", exc_info=True)
        await update.message.reply_text("❌ Failed to send the audio. Please try again later.")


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
        user_data = db.get_user(user_id)
        response = ai_dictionary.get_ai_response(
            words=words, user_level=user_data['level'], mother_language=user_data['mother_language']
        )
        data = json.loads(response)

        reply_lines = [
        "✅ *Your new study words are ready!*\n",
        "Here’s what I’ve found for you — simple, visual, and easy to remember 👇"
        ]


        for item in data["results"]:
            word = item["word"]
            meanings = " ,".join(item["meaning"])
            sentences = [f"🔠{ex["en"]}\n🌐{ex["mother_language"]}" for ex in item["examples"]]

            reply_lines.append(
                f"\n🔹 *{word.capitalize()}*\n"
                f"📖 Meaning: {meanings}\n\n"
                f"{chr(10).join(sentences)}"
            )
            # from test import send_word_with_video
            # await send_word_with_video(update, context, word)
            phonetics = get_word_phonetics(word)
            await send_word_phonetics(update, context, phonetics, word)

        reply_lines.append(
            "\n⏰ *Tip:* I’ll quiz you on these words automatically every morning at 8 AM. Keep showing up — consistency wins 🚀"
        )

        await update.message.reply_text(
            "\n".join(reply_lines),
            parse_mode="Markdown"
        )
    else:
        await update.message.reply_text(
            "⚠️ Something went wrong while adding your words. Try again in a few seconds 🙏"
        )

async def send_daily_reviews(context: ContextTypes.DEFAULT_TYPE):
    """Job: send due reviews every morning."""
    due_reviews = []
    for user_id in db.get_all_user_ids():
        due_reviews.extend(anki_db.get_due_reviews(user_id))


    for user in due_reviews:
        quiz_response = quiz_manager.generate_quiz(user['word'], "B2")
        from utilities import send_poll_to_user_and_channel
        for item in quiz_response['quiz']:
            
            await send_poll_to_user_and_channel(
                context,
                user['user_id'],
                item['question'],
                item['options'],
                item['answer_index'],
                explanation=item['explanation'] if item.get('explanation') else "Great job! Keep practicing to master this topic! 🌟",
                meta={
                    "source": "anki_review",
                    "word": user['word'],
                    "word_id": user['id'] 
                }
            )