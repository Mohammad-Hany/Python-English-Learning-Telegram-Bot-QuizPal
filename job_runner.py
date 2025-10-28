import asyncio
import sys
import os
from telegram.ext import Application, ContextTypes

from anki_manager import send_daily_reviews
from main import daily_quiz_job
from config import TELEGRAM_TOKEN


import logging
logging.basicConfig(
    filename=os.path.expanduser("~/QuizPal/cron.log"),
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s"
)

TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN")
if not TELEGRAM_TOKEN:
    raise ValueError("TELEGRAM_TOKEN not found in environment variables or .env file")

async def run_job(job_name: str):
    """Run a single Telegram job manually."""
    application = Application.builder().token(TELEGRAM_TOKEN).build()
    async with application:
        context = ContextTypes.DEFAULT_TYPE(application=application)
        if job_name == "reviews":
            logging.info("Running send_daily_reviews manually via cron")
            await send_daily_reviews(context)
        elif job_name == "quiz":
            logging.info("Running daily_quiz_job manually via cron")
            await daily_quiz_job(context)
        else:
            logging.warning(f"Unknown job name: {job_name}")

if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Usage: python job_runner.py [reviews|quiz]")
        sys.exit(1)

    job_name = sys.argv[1]
    asyncio.run(run_job(job_name))
