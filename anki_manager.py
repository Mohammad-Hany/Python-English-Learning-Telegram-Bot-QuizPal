import sqlite3
import datetime
import json
from typing import List, Dict, Any
from requests import get

from telegram import Update
from telegram.ext import ContextTypes
from telegram.constants import ChatAction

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


# ------------------ Telegram Handlers ------------------
anki_db = AnkiManager()

async def anki_add_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Command: word1, word2, ... → add words and show meaning + sentence."""
    await context.bot.send_chat_action(chat_id=update.effective_chat.id, action=ChatAction.TYPING)

    user_id = update.effective_user.id
    words = update.message.text.strip()

    if anki_db.add_words(user_id, words):
        user_data = db.get_user(user_id)
        response = ai_dictionary.get_ai_response(
            words=words, user_level=user_data['level'], mother_language=user_data['mother_language']
        )
        data = json.loads(response)

        # Send success message first
        await update.message.reply_text(
            f"🎯 *{len(data['results'])} New Words Added Successfully!*\n\n"
            "📚 Here are your words with meanings and examples:",
            parse_mode="Markdown"
        )

        # Send each word with its audio and details
        for i, item in enumerate(data["results"], 1):
            word = item["word"]
            meanings = " • ".join(item["meaning"])
            
            # Format examples (take max 2)
            examples = item["examples"][:3]
            sentences = "\n".join([f"💬 *Example {j+1}:*\n{ex['en']}\n_{ex['mother_language']}_\n" 
                                 for j, ex in enumerate(examples)])
            
            # Get audio pronunciation
            phonetics = get_word_phonetics(word)
            # Send US pronunciation if available
            if phonetics.get("us"):
                try:
                    await context.bot.send_audio(
                        chat_id=update.effective_chat.id,
                        audio=phonetics["us"],
                        title=f"US Pronunciation: {word}",
                        performer="Dictionary",
                        caption=f"🔊 US pronunciation of '{word}'"
                    )
                except Exception as e:
                    print(f"Failed to send US audio for {word}: {e}")
            
            # Send UK pronunciation if available
            if phonetics.get("uk"):
                try:
                    await context.bot.send_audio(
                        chat_id=update.effective_chat.id,
                        audio=phonetics["uk"],
                        title=f"UK Pronunciation: {word}",
                        performer="Dictionary",
                        caption=f"🔊 UK pronunciation of '{word}'"
                    )
                except Exception as e:
                    print(f"Failed to send UK audio for {word}: {e}")
            
            # If no audio found, notify user
            if not phonetics.get("us") and not phonetics.get("uk"):
                await update.message.reply_text(
                    f"🔇 *No pronunciation audio found for '{word}'*",
                    parse_mode="Markdown"
                )
            
            # Send word details
            word_message = [
                f"🔹 *{word.capitalize()}*",
                f"📖 *Meanings:* {meanings}",
                f"{sentences}"
            ]
            
            await update.message.reply_text(
                '\n'.join(word_message),
                parse_mode="Markdown"
            )

        # Send final summary and tips
        summary = [
            "✨ *All words have been added to your deck!*",
            "",
            "🔄 *What happens next?*",
            "• Automatic reviews based on spaced repetition",
            "• Next quiz: Tomorrow 8:00 AM",
            "• I'll help you master these words naturally",
            "",
            "💡 *Quick Tips:*",
            "• Listen to each pronunciation multiple times",
            "• Try using the words in sentences today",
            "• Practice with /quiz anytime",
            "",
            "📊 Track progress: /stats"
        ]
        
        await update.message.reply_text(
            '\n'.join(summary),
            parse_mode="Markdown"
        )

    else:
        await update.message.reply_text(
            "❌ *Unable to add words*\n\n"
            "Please check the format and try again.\n"
            "💡 Use: word1, word2, word3",
            parse_mode="Markdown"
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
                long_explanation=item['long_explanation'],
                meta={
                    "source": "anki_review",
                    "word": user['word'],
                    "word_id": user['id'] 
                }
            )