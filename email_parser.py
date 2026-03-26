"""Parse stock alert emails from Gmail via IMAP."""

import imaplib
import email
import re
import logging
from datetime import date, timedelta
from email.header import decode_header

import config
import database

logger = logging.getLogger(__name__)


def _decode_payload(msg) -> str:
    """Extract plain text body from email message."""
    if msg.is_multipart():
        for part in msg.walk():
            content_type = part.get_content_type()
            if content_type == "text/plain":
                charset = part.get_content_charset() or "utf-8"
                return part.get_payload(decode=True).decode(charset, errors="replace")
            elif content_type == "text/html":
                charset = part.get_content_charset() or "utf-8"
                html = part.get_payload(decode=True).decode(charset, errors="replace")
                text = re.sub(r"<[^>]+>", " ", html)
                text = re.sub(r"\s+", " ", text)
                return text
    else:
        charset = msg.get_content_charset() or "utf-8"
        return msg.get_payload(decode=True).decode(charset, errors="replace")
    return ""


def _parse_tickers_from_body(body: str) -> list[dict]:
    """Extract ticker data from email body.

    Looks for patterns like:
    - Company Name (TICKER)
    - Entry Alert: Look for a move above $XXX.XX
    - Stop Loss: Consider placing a stop at $XXX.XX
    """
    tickers = []

    ticker_pattern = re.compile(
        r"([A-Za-z\s\.,&]+?)\s*\(([A-Z]{1,5})\)\s*"
        r".*?(?:Entry Alert|entry alert)[:\s]*(?:Look for a move above|look for a move above)\s*\$?([\d,]+\.?\d*)"
        r".*?(?:Stop Loss|stop loss)[:\s]*(?:Consider placing a stop at|consider placing a stop at)\s*\$?([\d,]+\.?\d*)",
        re.DOTALL | re.IGNORECASE,
    )

    for match in ticker_pattern.finditer(body):
        company_name = match.group(1).strip()
        symbol = match.group(2).strip().upper()
        breakout_price = float(match.group(3).replace(",", ""))
        stop_price = float(match.group(4).replace(",", ""))

        company_name = re.sub(r"^[\s\W]+", "", company_name)
        lines = [l.strip() for l in company_name.split("\n") if l.strip()]
        if lines:
            company_name = lines[-1]

        tickers.append({
            "symbol": symbol,
            "company_name": company_name,
            "breakout_price": breakout_price,
            "stop_price": stop_price,
        })

    return tickers


def _add_business_days(start: date, days: int) -> date:
    """Add N business days to a date (no numpy needed)."""
    current = start
    added = 0
    while added < days:
        current += timedelta(days=1)
        if current.weekday() < 5:  # Mon-Fri
            added += 1
    return current


def check_emails() -> list[dict]:
    """Connect to Gmail, fetch unread stock alert emails, parse and store tickers.

    Returns list of newly added tickers.
    """
    if not config.GMAIL_ADDRESS or not config.GMAIL_APP_PASSWORD:
        logger.error("Gmail credentials not configured")
        return []

    new_tickers = []

    try:
        mail = imaplib.IMAP4_SSL(config.IMAP_SERVER, config.IMAP_PORT)
        mail.login(config.GMAIL_ADDRESS, config.GMAIL_APP_PASSWORD)
        mail.select("INBOX")

        status, messages = mail.search(None, "UNSEEN")
        if status != "OK" or not messages[0]:
            mail.logout()
            return []

        email_ids = messages[0].split()
        logger.info(f"Found {len(email_ids)} unread emails")

        for eid in email_ids:
            uid_status, uid_data = mail.fetch(eid, "(UID)")
            uid_match = re.search(r"UID\s+(\d+)", uid_data[0].decode())
            uid = uid_match.group(1) if uid_match else eid.decode()

            if database.is_email_processed(uid):
                continue

            status, msg_data = mail.fetch(eid, "(RFC822)")
            if status != "OK":
                continue

            msg = email.message_from_bytes(msg_data[0][1])
            body = _decode_payload(msg)

            if not body:
                continue

            if "entry alert" not in body.lower():
                database.mark_email_processed(uid)
                continue

            tickers = _parse_tickers_from_body(body)
            today = date.today()

            for t in tickers:
                expiry = _add_business_days(today, config.TRACKING_DAYS)
                ticker_id = database.add_ticker(
                    symbol=t["symbol"],
                    company_name=t["company_name"],
                    breakout_price=t["breakout_price"],
                    stop_price=t["stop_price"],
                    added_date=today,
                    expiry_date=expiry,
                    email_uid=uid,
                )
                if ticker_id:
                    t["id"] = ticker_id
                    t["expiry_date"] = expiry
                    new_tickers.append(t)
                    logger.info(f"Added {t['symbol']} - breakout: ${t['breakout_price']}, stop: ${t['stop_price']}")

            database.mark_email_processed(uid)

        mail.logout()

    except imaplib.IMAP4.error as e:
        logger.error(f"IMAP error: {e}")
    except Exception as e:
        logger.error(f"Email check error: {e}", exc_info=True)

    return new_tickers
