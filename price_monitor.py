"""Monitor stock prices and trigger alerts."""

import logging
from datetime import date

import yfinance as yf

import database

logger = logging.getLogger(__name__)


def get_current_prices(symbols: list[str]) -> dict[str, float | None]:
    """Fetch current prices for multiple symbols using yfinance.

    Returns dict of symbol -> current price (or None if fetch failed).
    """
    prices = {}
    if not symbols:
        return prices

    try:
        # Batch download for efficiency
        tickers = yf.Tickers(" ".join(symbols))
        for symbol in symbols:
            try:
                ticker = tickers.tickers[symbol]
                info = ticker.fast_info
                prices[symbol] = info.last_price
            except Exception as e:
                logger.warning(f"Failed to get price for {symbol}: {e}")
                prices[symbol] = None
    except Exception as e:
        logger.error(f"Batch price fetch failed: {e}")
        # Fallback: fetch individually
        for symbol in symbols:
            try:
                ticker = yf.Ticker(symbol)
                prices[symbol] = ticker.fast_info.last_price
            except Exception as e2:
                logger.warning(f"Individual fetch failed for {symbol}: {e2}")
                prices[symbol] = None

    return prices


def check_breakouts() -> list[dict]:
    """Check watching tickers for breakout price hits.

    Returns list of tickers that hit breakout, each with 'current_price' added.
    """
    watching = database.get_watching_tickers()
    if not watching:
        return []

    # Only check tickers we haven't already alerted about
    to_check = [t for t in watching if not t["breakout_alerted"]]
    if not to_check:
        return []

    symbols = [t["symbol"] for t in to_check]
    prices = get_current_prices(symbols)

    breakouts = []
    for ticker in to_check:
        price = prices.get(ticker["symbol"])
        if price is None:
            continue

        if price >= ticker["breakout_price"]:
            ticker["current_price"] = price
            breakouts.append(ticker)
            database.mark_breakout_alerted(ticker["id"])
            logger.info(
                f"BREAKOUT: {ticker['symbol']} at ${price:.2f} "
                f"(breakout level: ${ticker['breakout_price']:.2f})"
            )

    return breakouts


def check_stops() -> list[dict]:
    """Check bought tickers for stop price hits.

    Returns list of tickers that hit stop, each with 'current_price' added.
    """
    bought = database.get_bought_tickers()
    if not bought:
        return []

    # Only check tickers we haven't already sent stop alerts for
    to_check = [t for t in bought if not t["stop_alerted"]]
    if not to_check:
        return []

    symbols = [t["symbol"] for t in to_check]
    prices = get_current_prices(symbols)

    stops = []
    for ticker in to_check:
        price = prices.get(ticker["symbol"])
        if price is None:
            continue

        if price <= ticker["stop_price"]:
            ticker["current_price"] = price
            stops.append(ticker)
            database.mark_stop_alerted(ticker["id"])
            logger.info(
                f"STOP HIT: {ticker['symbol']} at ${price:.2f} "
                f"(stop level: ${ticker['stop_price']:.2f})"
            )

    return stops


def run_price_check() -> tuple[list[dict], list[dict]]:
    """Run full price check cycle. Returns (breakouts, stops)."""
    logger.info("Running price check...")
    breakouts = check_breakouts()
    stops = check_stops()

    # Also expire old tickers
    today = date.today()
    expired = database.expire_old_tickers(today)
    if expired:
        logger.info(f"Expired {len(expired)} tickers: {[t['symbol'] for t in expired]}")

    return breakouts, stops
