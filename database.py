"""SQLite database operations for stock tracking."""

import sqlite3
from datetime import datetime, date
from typing import Optional
import config


def get_connection() -> sqlite3.Connection:
    """Get a database connection with row factory."""
    conn = sqlite3.connect(config.DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def init_db():
    """Create tables if they don't exist."""
    conn = get_connection()
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS tickers (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            symbol TEXT NOT NULL,
            company_name TEXT,
            breakout_price REAL NOT NULL,
            stop_price REAL NOT NULL,
            added_date DATE NOT NULL,
            expiry_date DATE NOT NULL,
            status TEXT NOT NULL DEFAULT 'watching',
            breakout_alerted INTEGER NOT NULL DEFAULT 0,
            stop_alerted INTEGER NOT NULL DEFAULT 0,
            email_uid TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS processed_emails (
            uid TEXT PRIMARY KEY,
            processed_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
    """)
    conn.commit()
    conn.close()


def add_ticker(
    symbol: str,
    company_name: str,
    breakout_price: float,
    stop_price: float,
    added_date: date,
    expiry_date: date,
    email_uid: str = None,
):
    """Add a new ticker to track."""
    conn = get_connection()
    # Check if same symbol with same breakout already exists and is active
    existing = conn.execute(
        "SELECT id FROM tickers WHERE symbol = ? AND breakout_price = ? AND status IN ('watching', 'bought')",
        (symbol, breakout_price),
    ).fetchone()
    if existing:
        conn.close()
        return None

    cursor = conn.execute(
        """INSERT INTO tickers (symbol, company_name, breakout_price, stop_price, added_date, expiry_date, email_uid)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (symbol, company_name, breakout_price, stop_price, added_date, expiry_date, email_uid),
    )
    ticker_id = cursor.lastrowid
    conn.commit()
    conn.close()
    return ticker_id


def get_active_tickers() -> list[dict]:
    """Get all tickers that are actively being monitored."""
    conn = get_connection()
    rows = conn.execute(
        "SELECT * FROM tickers WHERE status IN ('watching', 'bought')"
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def get_watching_tickers() -> list[dict]:
    """Get tickers in 'watching' status (not yet bought)."""
    conn = get_connection()
    rows = conn.execute(
        "SELECT * FROM tickers WHERE status = 'watching'"
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def get_bought_tickers() -> list[dict]:
    """Get tickers that user has bought."""
    conn = get_connection()
    rows = conn.execute(
        "SELECT * FROM tickers WHERE status = 'bought'"
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def mark_as_bought(symbol: str) -> bool:
    """Mark a ticker as bought by user."""
    conn = get_connection()
    cursor = conn.execute(
        "UPDATE tickers SET status = 'bought' WHERE symbol = ? AND status = 'watching'",
        (symbol.upper(),),
    )
    updated = cursor.rowcount > 0
    conn.commit()
    conn.close()
    return updated


def mark_breakout_alerted(ticker_id: int):
    """Mark that breakout alert has been sent."""
    conn = get_connection()
    conn.execute(
        "UPDATE tickers SET breakout_alerted = 1 WHERE id = ?", (ticker_id,)
    )
    conn.commit()
    conn.close()


def mark_stop_alerted(ticker_id: int):
    """Mark that stop alert has been sent."""
    conn = get_connection()
    conn.execute(
        "UPDATE tickers SET stop_alerted = 1 WHERE id = ?", (ticker_id,)
    )
    conn.commit()
    conn.close()


def expire_old_tickers(today: date) -> list[dict]:
    """Move expired tickers to 'expired' status. Returns expired tickers."""
    conn = get_connection()
    rows = conn.execute(
        "SELECT * FROM tickers WHERE status = 'watching' AND expiry_date <= ?",
        (today.isoformat(),),
    ).fetchall()
    expired = [dict(r) for r in rows]

    if expired:
        conn.execute(
            "UPDATE tickers SET status = 'expired' WHERE status = 'watching' AND expiry_date <= ?",
            (today.isoformat(),),
        )
        conn.commit()
    conn.close()
    return expired


def remove_ticker(symbol: str) -> bool:
    """Manually remove a ticker from tracking."""
    conn = get_connection()
    cursor = conn.execute(
        "UPDATE tickers SET status = 'removed' WHERE symbol = ? AND status IN ('watching', 'bought')",
        (symbol.upper(),),
    )
    updated = cursor.rowcount > 0
    conn.commit()
    conn.close()
    return updated


def is_email_processed(uid: str) -> bool:
    """Check if an email has already been processed."""
    conn = get_connection()
    row = conn.execute(
        "SELECT uid FROM processed_emails WHERE uid = ?", (uid,)
    ).fetchone()
    conn.close()
    return row is not None


def mark_email_processed(uid: str):
    """Mark an email as processed."""
    conn = get_connection()
    conn.execute(
        "INSERT OR IGNORE INTO processed_emails (uid) VALUES (?)", (uid,)
    )
    conn.commit()
    conn.close()
