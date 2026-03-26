"""Main entry point — starts scheduler and Telegram polling."""

import logging
import signal
import sys
from datetime import datetime

import pytz
from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

import config
import database
import email_parser
import price_monitor
import telegram_bot

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=[logging.StreamHandler()],
)
logger = logging.getLogger(__name__)

eastern = pytz.timezone(config.MARKET_TIMEZONE)


def job_check_emails():
    """Scheduled job: check for new stock alert emails."""
    try:
        logger.info("Checking emails...")
        new_tickers = email_parser.check_emails()
        if new_tickers:
            logger.info(f"Found {len(new_tickers)} new tickers")
            telegram_bot.send_new_tickers_alert(new_tickers)
        else:
            logger.info("No new tickers found")
    except Exception as e:
        logger.error(f"Email check job failed: {e}", exc_info=True)


def job_check_prices():
    """Scheduled job: check stock prices during market hours."""
    try:
        now = datetime.now(eastern)

        if now.weekday() >= 5:
            return
        market_open = now.replace(
            hour=config.MARKET_OPEN_HOUR, minute=config.MARKET_OPEN_MINUTE, second=0
        )
        market_close = now.replace(
            hour=config.MARKET_CLOSE_HOUR, minute=config.MARKET_CLOSE_MINUTE, second=0
        )
        if not (market_open <= now <= market_close):
            logger.info("Outside market hours, skipping price check")
            return

        breakouts, stops = price_monitor.run_price_check()

        for t in breakouts:
            telegram_bot.send_breakout_alert(t)

        for t in stops:
            telegram_bot.send_stop_alert(t)

        if not breakouts and not stops:
            logger.info("No alerts triggered this check")

    except Exception as e:
        logger.error(f"Price check job failed: {e}", exc_info=True)


def job_process_telegram():
    """Scheduled job: process incoming Telegram commands."""
    try:
        telegram_bot.process_telegram_updates()
    except Exception as e:
        logger.error(f"Telegram update job failed: {e}", exc_info=True)


def job_daily_expiry():
    """Scheduled job: expire old tickers and notify."""
    try:
        from datetime import date
        expired = database.expire_old_tickers(date.today())
        if expired:
            telegram_bot.send_expiry_alert(expired)
            logger.info(f"Expired {len(expired)} tickers")
    except Exception as e:
        logger.error(f"Expiry job failed: {e}", exc_info=True)


def main():
    """Initialize database and start the scheduler."""
    logger.info("=" * 50)
    logger.info("Stock Tracker starting up...")
    logger.info("=" * 50)

    database.init_db()
    logger.info("Database initialized")

    telegram_bot.send_message("🟢 <b>Stock Tracker started</b>\nSend /help for commands.")

    scheduler = BlockingScheduler(timezone=eastern)

    # Check emails every 15 minutes
    scheduler.add_job(
        job_check_emails,
        IntervalTrigger(minutes=config.EMAIL_CHECK_INTERVAL_MINUTES),
        id="check_emails",
        name="Check Emails",
        max_instances=1,
        misfire_grace_time=300,
    )

    # Check prices every 30 minutes during market hours (Mon-Fri, 9:30-16:00 ET)
    scheduler.add_job(
        job_check_prices,
        CronTrigger(
            day_of_week="mon-fri",
            hour=f"{config.MARKET_OPEN_HOUR}-{config.MARKET_CLOSE_HOUR}",
            minute=f"*/{config.PRICE_CHECK_INTERVAL_MINUTES}",
            timezone=eastern,
        ),
        id="check_prices",
        name="Check Prices",
        max_instances=1,
        misfire_grace_time=300,
    )

    # Process Telegram commands every 10 seconds
    scheduler.add_job(
        job_process_telegram,
        IntervalTrigger(seconds=10),
        id="telegram_updates",
        name="Telegram Updates",
        max_instances=1,
        misfire_grace_time=10,
    )

    # Daily expiry check at 9:30 AM ET on weekdays
    scheduler.add_job(
        job_daily_expiry,
        CronTrigger(
            day_of_week="mon-fri",
            hour=config.MARKET_OPEN_HOUR,
            minute=config.MARKET_OPEN_MINUTE,
            timezone=eastern,
        ),
        id="daily_expiry",
        name="Daily Expiry Check",
        max_instances=1,
        misfire_grace_time=600,
    )

    # Run email check once at startup
    job_check_emails()

    def shutdown(signum, frame):
        logger.info("Shutting down...")
        telegram_bot.send_message("🔴 <b>Stock Tracker shutting down</b>")
        scheduler.shutdown(wait=False)
        sys.exit(0)

    signal.signal(signal.SIGINT, shutdown)
    signal.signal(signal.SIGTERM, shutdown)

    logger.info("Scheduler started. Press Ctrl+C to exit.")
    try:
        scheduler.start()
    except (KeyboardInterrupt, SystemExit):
        logger.info("Scheduler stopped.")


if __name__ == "__main__":
    main()
