# polls_manager.py
import sqlite3
import json
import datetime
from typing import Optional, Dict, Any, List

from config import logger, DATABASE_NAME

class PollsManager:
    """
    Manage sent polls and answers.
    Mirrors style of DatabaseManager in utilities.py.
    """
    def __init__(self, db_name: str = DATABASE_NAME):
        self.db_name = db_name
        try:
            self.conn = sqlite3.connect(self.db_name, check_same_thread=False)
            logger.info(f"PollsManager connected to DB {self.db_name}")
            self._create_tables()
        except sqlite3.Error as e:
            logger.critical(f"PollsManager: cannot connect to DB {self.db_name}: {e}")
            raise

    def _create_tables(self):
        try:
            cursor = self.conn.cursor()
            cursor.execute("""
            CREATE TABLE IF NOT EXISTS sent_polls (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                poll_id TEXT UNIQUE,
                message_id INTEGER,
                chat_id INTEGER,
                user_id INTEGER,
                question TEXT,
                options TEXT,         -- json list
                correct_option_id INTEGER,
                explanation TEXT,
                source TEXT,
                meta TEXT,            -- json for arbitrary metadata (e.g. {'word': 'apple'})
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )
            """)
            cursor.execute("""
            CREATE TABLE IF NOT EXISTS poll_answers (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                poll_id TEXT,
                user_id INTEGER,
                selected_options TEXT, -- json list of ints
                is_correct INTEGER,
                answered_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )
            """)
            self.conn.commit()
            logger.info("PollsManager tables checked/created.")
        except sqlite3.Error as e:
            logger.error(f"PollsManager: error creating tables: {e}")

    def save_sent_poll(self,
                       poll_id: str,
                       message_id: int,
                       chat_id: int,
                       user_id: int,
                       question: str,
                       options: List[str],
                       correct_option_id: Optional[int],
                       explanation: Optional[str],
                       source: Optional[str] = None,
                       meta: Optional[Dict[str, Any]] = None) -> bool:
        try:
            cursor = self.conn.cursor()
            cursor.execute("""
                INSERT OR REPLACE INTO sent_polls
                (poll_id, message_id, chat_id, user_id, question, options, correct_option_id, explanation, source, meta, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                poll_id,
                message_id,
                chat_id,
                user_id,
                question,
                json.dumps(options, ensure_ascii=False),
                correct_option_id,
                explanation,
                source,
                json.dumps(meta, ensure_ascii=False) if meta else None,
                datetime.datetime.now()
            ))
            self.conn.commit()
            logger.debug(f"Saved poll {poll_id} for user {user_id}")
            return True
        except sqlite3.Error as e:
            logger.error(f"PollsManager.save_sent_poll error: {e}")
            return False

    def get_poll_by_poll_id(self, poll_id: str) -> Optional[Dict[str, Any]]:
        try:
            cursor = self.conn.cursor()
            cursor.execute("""
                SELECT poll_id, message_id, chat_id, user_id, question, options, correct_option_id, explanation, source, meta, created_at
                FROM sent_polls WHERE poll_id = ?
            """, (poll_id,))
            row = cursor.fetchone()
            if not row:
                return None
            return {
                "poll_id": row[0],
                "message_id": row[1],
                "chat_id": row[2],
                "user_id": row[3],
                "question": row[4],
                "options": json.loads(row[5]) if row[5] else [],
                "correct_option_id": row[6],
                "explanation": row[7],
                "source": row[8],
                "meta": json.loads(row[9]) if row[9] else None,
                "created_at": row[10]
            }
        except sqlite3.Error as e:
            logger.error(f"PollsManager.get_poll_by_poll_id error: {e}")
            return None

    def save_poll_answer(self, poll_id: str, user_id: int, selected_options: List[int], is_correct: bool) -> bool:
        try:
            cursor = self.conn.cursor()
            cursor.execute("""
                INSERT INTO poll_answers (poll_id, user_id, selected_options, is_correct, answered_at)
                VALUES (?, ?, ?, ?, ?)
            """, (
                poll_id,
                user_id,
                json.dumps(selected_options),
                1 if is_correct else 0,
                datetime.datetime.now()
            ))
            self.conn.commit()
            logger.debug(f"Saved answer for poll {poll_id} by user {user_id} (correct={is_correct})")
            return True
        except sqlite3.Error as e:
            logger.error(f"PollsManager.save_poll_answer error: {e}")
            return False

    def close_connection(self):
        if self.conn:
            try:
                self.conn.close()
                logger.info("PollsManager DB connection closed.")
            except sqlite3.Error as e:
                logger.error(f"PollsManager.close_connection error: {e}")
