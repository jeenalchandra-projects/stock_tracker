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

# Tokens that look like tickers but never are — labels, section headers, indices.
_STOPWORDS = {
    "LONG", "SHORT", "ENTRY", "ABOVE", "BELOW", "STOP", "LOSS", "PRO",
    "THE", "AND", "SETUP", "CASE", "ATH", "TI", "AI", "LLC", "INC", "CORP",
    "ETF", "REIT", "USD", "EPS", "CEO", "IPO", "NEW", "BUY", "SELL", "HOLD",
    "TODAY", "WEEK", "MODEL", "MEMBER", "SWING", "PICKS", "ALERT", "ALERTS",
    "ONLY", "OFF", "NOW", "QQQ", "SPY", "DOW", "XLK", "SP", "ATR", "MA",
    "MONDAY", "TUESDAY", "WEDNESDAY", "THURSDAY", "FRIDAY",
}

# Current Trade Ideas layout: "ENTRY ABOVE [▲] $X.XX ... STOP [LOSS] [▼] $Y.YY".
# \s+ and DOTALL make this work whether the body keeps its newlines (text/plain)
# or has been collapsed to single spaces by our HTML->text fallback.
_ENTRY_STOP_RE = re.compile(
    r"ENTRY\s+ABOVE\b[\s:▲]*\$?\s*([\d,]+\.?\d*)"
    r".{0,80}?"
    r"\bSTOP\b(?:\s+LOSS)?[\s:▼]*\$?\s*([\d,]+\.?\d*)",
    re.IGNORECASE | re.DOTALL,
)

# Legacy layout, kept as a fallback: "Company Name (TICKER) ... move above $X ... stop at $Y".
_LEGACY_RE = re.compile(
    r"([A-Za-z\s\.,&]+?)\s*\(([A-Z]{1,5})\)\s*"
    r".*?(?:Entry Alert)[:\s]*(?:Look for a move above)\s*\$?([\d,]+\.?\d*)"
    r".*?(?:Stop Loss)[:\s]*(?:Consider placing a stop at)\s*\$?([\d,]+\.?\d*)",
    re.DOTALL | re.IGNORECASE,
)

_TICKER_TOKEN_RE = re.compile(r"\b[A-Z]{2,5}\b")
_URL_RE = re.compile(r"https?://\S+")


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


def _extract_symbol_and_name(preceding: str):
    """Given the text just before an ENTRY/STOP block, pick the ticker + name.

    In these emails each setup repeats its ticker (bracket marker, bold label,
    "<TICKER> weekly chart") while company-name words appear once, so the ticker
    is the most frequent all-caps 2-5 letter token in the block (ties broken by
    longest, then nearest to the price). This is robust to 2-letter icon codes
    (IO -> IONQ) and to uppercase words inside names (DT in "DT Midstream").
    """
    # Strip URLs, then isolate this setup by cutting at the previous "Stop"
    # (the boundary between the prior setup and this one), so we don't pick up
    # the neighbouring ticker's tokens.
    window = _URL_RE.sub(" ", preceding)
    cut = window.lower().rfind("stop")
    if cut != -1:
        window = window[cut + 4:]

    tokens = [t for t in _TICKER_TOKEN_RE.findall(window) if t not in _STOPWORDS]
    if not tokens:
        return None, ""

    freq = {}
    for i, t in enumerate(tokens):
        # score: (count, length, last position) — later entries overwrite ties.
        freq[t] = (freq.get(t, (0, len(t), 0))[0] + 1, len(t), i)
    symbol = max(freq, key=freq.get)

    # Company name: text after the ticker's first mention, up to the next
    # url/price/marker. Cosmetic (used in Telegram messages).
    idx = window.find(symbol)
    tail = window[idx + len(symbol):]
    tail = re.split(r"Entry\s+above|Stop|[▲▼]|\n\s*\n", tail, flags=re.IGNORECASE)[0]
    tail = tail.replace("[", " ").replace("]", " ")
    tail = re.sub(r"\b" + re.escape(symbol) + r"\b", " ", tail)  # drop repeated ticker
    tail = re.sub(r"\b(?:LONG|SHORT)\b", " ", tail)
    tail = re.sub(r"[·|]", " ", tail)
    tail = re.sub(r"\b\d+\b", " ", tail)  # drop standalone ordinals (1, 2), keep "Five9"
    tail = re.sub(r"\s+", " ", tail).strip(" ,.-")
    return symbol, tail


def _parse_tickers_from_body(body: str) -> list[dict]:
    """Extract ticker data from a Trade Ideas alert email body.

    Handles the current layouts, where each setup reads like:
        SVCO
        Silvaco
        ENTRY ABOVE
        $13.51
        STOP
        $10.45
    i.e. the ticker on its own line (no parentheses) followed by an
    "ENTRY ABOVE $X ... STOP $Y" block. The legacy "Company Name (TICKER) ...
    Entry Alert ... Stop Loss ..." layout is still handled as a fallback.
    """
    tickers = []
    seen = set()

    for m in _ENTRY_STOP_RE.finditer(body):
        breakout_price = float(m.group(1).replace(",", ""))
        stop_price = float(m.group(2).replace(",", ""))
        if breakout_price <= 0 or stop_price <= 0:
            continue
        window = body[max(0, m.start() - 260):m.start()]
        symbol, company_name = _extract_symbol_and_name(window)
        if not symbol or symbol in seen:
            continue
        seen.add(symbol)
        tickers.append({
            "symbol": symbol,
            "company_name": company_name,
            "breakout_price": breakout_price,
            "stop_price": stop_price,
        })

    # Fallback: legacy "(TICKER)" format, for any symbols not already found.
    for m in _LEGACY_RE.finditer(body):
        symbol = m.group(2).strip().upper()
        if symbol in seen:
            continue
        name = re.sub(r"^[\s\W]+", "", m.group(1).strip())
        lines = [l.strip() for l in name.split("\n") if l.strip()]
        if lines:
            name = lines[-1]
        seen.add(symbol)
        tickers.append({
            "symbol": symbol,
            "company_name": name,
            "breakout_price": float(m.group(3).replace(",", "")),
            "stop_price": float(m.group(4).replace(",", "")),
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

            low = body.lower()
            if "entry above" not in low and "entry alert" not in low:
                database.mark_email_processed(uid)
                continue

            tickers = _parse_tickers_from_body(body)
            if not tickers:
                # Gate matched but nothing parsed — likely another format change.
                # Log a snippet so it's visible in Railway instead of failing silently.
                logger.warning(
                    "Email looked like an alert but no tickers parsed (uid=%s). "
                    "Body snippet: %s",
                    uid,
                    " ".join(body.split())[:400],
                )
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
