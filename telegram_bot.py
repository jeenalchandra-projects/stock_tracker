"""Telegram bot for sending alerts and receiving user commands."""

import os
import logging
from datetime import date

import httpx

import config
import database

logger = logging.getLogger(__name__)

BASE_URL = f"https://api.telegram.org/bot{config.TELEGRAM_BOT_TOKEN}"

# Store offset file alongside database (persists on Railway volume)
OFFSET_FILE = os.path.join(config.DATA_DIR, "tg_offset.txt")


def send_message(text: str, parse_mode: str = "HTML") -> bool:
    """Send a message to the configured Telegram chat."""
    if not config.TELEGRAM_BOT_TOKEN or not config.TELEGRAM_CHAT_ID:
        logger.error("Telegram credentials not configured")
        return False

    try:
        response = httpx.post(
            f"{BASE_URL}/sendMessage",
            json={
                "chat_id": config.TELEGRAM_CHAT_ID,
                "text": text,
                "parse_mode": parse_mode,
            },
            timeout=10,
        )
        response.raise_for_status()
        return True
    except Exception as e:
        logger.error(f"Failed to send Telegram message: {e}")
        return False


def send_breakout_alert(ticker: dict):
    """Send breakout price alert."""
    msg = (
        f"🚀 <b>BREAKOUT ALERT</b>\n\n"
        f"<b>{ticker['symbol']}</b> ({ticker.get('company_name', '')})\n"
        f"Current Price: <b>${ticker['current_price']:.2f}</b>\n"
        f"Breakout Level: ${ticker['breakout_price']:.2f}\n"
        f"Stop Loss: ${ticker['stop_price']:.2f}\n\n"
        f"Reply <code>/bought {ticker['symbol']}</code> if you buy to enable stop tracking."
    )
    send_message(msg)


def send_stop_alert(ticker: dict):
    """Send stop loss alert."""
    msg = (
        f"🛑 <b>STOP LOSS HIT</b>\n\n"
        f"<b>{ticker['symbol']}</b> ({ticker.get('company_name', '')})\n"
        f"Current Price: <b>${ticker['current_price']:.2f}</b>\n"
        f"Stop Level: ${ticker['stop_price']:.2f}\n\n"
        f"Consider exiting your position."
    )
    send_message(msg)


def send_new_tickers_alert(tickers: list[dict]):
    """Notify about new tickers added from email."""
    if not tickers:
        return

    lines = ["📧 <b>New Tickers Added from Email</b>\n"]
    for t in tickers:
        lines.append(
            f"• <b>{t['symbol']}</b> — Buy above ${t['breakout_price']:.2f}, "
            f"Stop ${t['stop_price']:.2f} (expires {t['expiry_date']})"
        )
    lines.append(f"\nTracking for {config.TRACKING_DAYS} business days.")
    send_message("\n".join(lines))


def send_expiry_alert(tickers: list[dict]):
    """Notify about expired tickers."""
    if not tickers:
        return

    lines = ["⏰ <b>Tickers Expired (10 business days)</b>\n"]
    for t in tickers:
        lines.append(f"• <b>{t['symbol']}</b> — never hit breakout ${t['breakout_price']:.2f}")
    send_message("\n".join(lines))


def send_status_report():
    """Send current tracking status."""
    active = database.get_active_tickers()
    if not active:
        send_message("📋 No tickers currently being tracked.")
        return

    watching = [t for t in active if t["status"] == "watching"]
    bought = [t for t in active if t["status"] == "bought"]

    lines = ["📋 <b>Current Tracking Status</b>\n"]

    if watching:
        lines.append("<b>👀 Watching:</b>")
        for t in watching:
            alerted = " ✅ breakout alerted" if t["breakout_alerted"] else ""
            lines.append(
                f"  • <b>{t['symbol']}</b> — Buy ≥${t['breakout_price']:.2f}, "
                f"Stop ${t['stop_price']:.2f}, expires {t['expiry_date']}{alerted}"
            )

    if bought:
        lines.append("\n<b>💰 Bought (stop tracking):</b>")
        for t in bought:
            alerted = " 🛑 stop alerted" if t["stop_alerted"] else ""
            lines.append(
                f"  • <b>{t['symbol']}</b> — Stop ${t['stop_price']:.2f}{alerted}"
            )

    send_message("\n".join(lines))


def process_telegram_updates():
    """Poll for Telegram messages and process commands."""
    if not config.TELEGRAM_BOT_TOKEN:
        return

    try:
        with open(OFFSET_FILE) as f:
            offset = int(f.read().strip())
    except (FileNotFoundError, ValueError):
        offset = 0

    try:
        response = httpx.get(
            f"{BASE_URL}/getUpdates",
            params={"offset": offset, "timeout": 5},
            timeout=15,
        )
        response.raise_for_status()
        data = response.json()
    except Exception as e:
        logger.error(f"Failed to get Telegram updates: {e}")
        return

    if not data.get("ok") or not data.get("result"):
        return

    for update in data["result"]:
        offset = update["update_id"] + 1
        message = update.get("message", {})
        text = message.get("text", "").strip()
        chat_id = str(message.get("chat", {}).get("id", ""))

        if chat_id != config.TELEGRAM_CHAT_ID:
            continue

        if text.startswith("/bought"):
            parts = text.split()
            if len(parts) >= 2:
                symbol = parts[1].upper()
                if database.mark_as_bought(symbol):
                    send_message(f"✅ <b>{symbol}</b> marked as bought. Stop loss tracking enabled.")
                else:
                    send_message(f"❌ <b>{symbol}</b> not found in watching list.")
            else:
                send_message("Usage: <code>/bought TICKER</code>")

        elif text.startswith("/status"):
            send_status_report()

        elif text.startswith("/remove"):
            parts = text.split()
            if len(parts) >= 2:
                symbol = parts[1].upper()
                if database.remove_ticker(symbol):
                    send_message(f"🗑 <b>{symbol}</b> removed from tracking.")
                else:
                    send_message(f"❌ <b>{symbol}</b> not found in active tracking.")
            else:
                send_message("Usage: <code>/remove TICKER</code>")

        elif text.startswith("/help"):
            send_message(
                "📖 <b>Commands</b>\n\n"
                "<code>/status</code> — Show all tracked tickers\n"
                "<code>/bought TICKER</code> — Mark as bought (enables stop tracking)\n"
                "<code>/remove TICKER</code> — Remove ticker from tracking\n"
                "<code>/help</code> — Show this help"
            )

    try:
        with open(OFFSET_FILE, "w") as f:
            f.write(str(offset))
    except Exception as e:
        logger.error(f"Failed to save Telegram offset: {e}")
