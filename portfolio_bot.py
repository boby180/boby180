#!/usr/bin/env python3
"""Send the daily portfolio value to Telegram.

Reads the holdings from portfolio.json, gets a year of daily closes for each
stock and for SPY from Yahoo Finance, and posts a fixed-width table: value,
today's change, SPY's change and its distance from its 200-day average, and
per stock the change today, since purchase and from its own SMA200.
Uses only the Python standard library.

portfolio.json:
  "cash": dollars in cash
  "start_value": optional, account value at the start (for "Since start")
  "positions": {"SYM": shares} or {"SYM": {"shares": n, "cost": avg price}}

Required environment variables:
  TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID  - same as the good-news bot
Optional:
  PORTFOLIO_FILE  - path to the holdings file (default portfolio.json)
  DRY_RUN=1       - print the message instead of sending it
"""

import html
import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime

from good_news_bot import send_telegram

USER_AGENT = "Mozilla/5.0 (compatible; PortfolioTelegramBot/1.0)"
CHART_URL = "https://query1.finance.yahoo.com/v8/finance/chart/{}?range=1y&interval=1d"
SMA_DAYS = 200


def load_portfolio(path):
    """Return (cash, start_value or None, {symbol: (shares, cost or None)})."""
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    positions = {}
    for sym, v in data["positions"].items():
        if isinstance(v, dict):
            cost = v.get("cost")
            positions[sym] = (float(v["shares"]), float(cost) if cost else None)
        else:
            positions[sym] = (float(v), None)
    start = data.get("start_value")
    return float(data.get("cash", 0)), float(start) if start else None, positions


def parse_chart(data):
    """Return a quote dict from Yahoo chart JSON: last, prev, sma200, date."""
    result = data["chart"]["result"][0]
    closes = result["indicators"]["quote"][0]["close"]
    rows = [(t, c) for t, c in zip(result["timestamp"], closes) if c is not None]
    if not rows:
        raise ValueError("no closing prices")
    values = [c for _, c in rows]
    last = values[-1]
    prev = values[-2] if len(values) > 1 else result["meta"].get("chartPreviousClose", last)
    sma = sum(values[-SMA_DAYS:]) / SMA_DAYS if len(values) >= SMA_DAYS else None
    return {"last": last, "prev": prev, "sma": sma,
            "date": datetime.fromtimestamp(rows[-1][0]).date()}


def fetch_quote(symbol, attempts=4, wait=5):
    """Fetch one symbol, waiting and retrying when Yahoo rate-limits (HTTP 429)."""
    req = urllib.request.Request(CHART_URL.format(symbol), headers={"User-Agent": USER_AGENT})
    for attempt in range(attempts):
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return parse_chart(json.load(resp))
        except urllib.error.HTTPError as exc:
            if exc.code != 429 or attempt == attempts - 1:
                raise
            time.sleep(wait * (attempt + 1))


def pct(a, b):
    return (a / b - 1) * 100 if b else None


def compute(cash, positions, quotes, start_value=None):
    rows = []
    for sym, (shares, cost) in positions.items():
        q = quotes[sym]
        rows.append({
            "symbol": sym,
            "value": q["last"] * shares,
            "change": (q["last"] - q["prev"]) * shares,
            "today": pct(q["last"], q["prev"]),
            "bought": pct(q["last"], cost) if cost else None,
            "sma": pct(q["last"], q["sma"]) if q["sma"] else None,
        })
    rows.sort(key=lambda r: r["today"] or 0, reverse=True)
    change = sum(r["change"] for r in rows)
    total = sum(r["value"] for r in rows) + cash
    return {
        "rows": rows,
        "total": total,
        "change": change,
        "pct": pct(total, total - change) or 0.0,
        "since": (total - start_value, pct(total, start_value)) if start_value else None,
    }


def fmt_pct(x, digits=1):
    if x is None:
        return "n/a"
    return f"{x:+.{digits}f}%"


def fmt_usd(x):
    return f"{x:+,.0f}$"


def build_message(summary, day, spy=None, missing=()):
    lines = [
        f"{'Date':<16}{day:%d/%m/%Y}",
        f"{'Value':<16}${summary['total']:,.0f}",
        f"{'Today':<16}{fmt_usd(summary['change'])} {fmt_pct(summary['pct'], 2)}",
    ]
    if spy:
        lines.append(f"{'SPY today':<16}{fmt_pct(pct(spy['last'], spy['prev']), 2)}")
    if summary["since"]:
        usd, p = summary["since"]
        lines.append(f"{'Since start':<16}{fmt_usd(usd)} {fmt_pct(p, 2)}")
    if spy and spy["sma"]:
        lines.append(f"{'SPY vs SMA200':<16}{fmt_pct(pct(spy['last'], spy['sma']))}")

    show_bought = any(r["bought"] is not None for r in summary["rows"])
    header = f"{'STOCK':<7}{'TODAY':<8}" + (f"{'BOUGHT':<8}" if show_bought else "") + "SMA200"
    lines += ["", header]
    for r in summary["rows"]:
        below = r["sma"] is not None and r["sma"] < 0
        line = f"{r['symbol']:<7}{fmt_pct(r['today']):<8}"
        if show_bought:
            line += f"{fmt_pct(r['bought']):<8}"
        line += fmt_pct(r["sma"]) + ("*" if below else "")
        lines.append(line)

    lines += ["", "TODAY = change today"]
    if show_bought:
        lines.append("BOUGHT = change since purchase")
    lines += ["SMA200 = distance from own SMA200", "* = below its SMA200"]
    if missing:
        lines += ["", "No price: " + ", ".join(missing)]
    return "<pre>" + html.escape("\n".join(lines)) + "</pre>"


def main():
    cash, start_value, positions = load_portfolio(os.environ.get("PORTFOLIO_FILE", "portfolio.json"))
    quotes, missing = {}, []
    for sym in positions:
        time.sleep(1)  # stay under Yahoo's rate limit
        try:
            quotes[sym] = fetch_quote(sym)
        except Exception as exc:  # one bad symbol should not stop the report
            print(f"{sym}: {exc}", file=sys.stderr)
            missing.append(sym)
    if not quotes:
        sys.exit("No prices could be fetched")

    spy = None
    try:
        spy = fetch_quote("SPY")
    except Exception as exc:
        print(f"SPY: {exc}", file=sys.stderr)

    held = {s: v for s, v in positions.items() if s in quotes}
    day = max(q["date"] for q in quotes.values())
    text = build_message(compute(cash, held, quotes, start_value), day, spy, missing)

    if os.environ.get("DRY_RUN") == "1":
        print(text)
        return
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        sys.exit("TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID must be set")
    send_telegram(token, chat_id, text)
    print(f"Sent portfolio report for {day} ({len(quotes)} stocks).")


if __name__ == "__main__":
    main()
