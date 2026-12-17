#!/usr/bin/env python3
"""Send the daily portfolio value to Telegram.

Reads the holdings from portfolio.json, gets the last two daily closes of
each stock from Yahoo Finance and posts the value and the day's change.
Uses only the Python standard library.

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
from zoneinfo import ZoneInfo

from good_news_bot import send_telegram

USER_AGENT = "Mozilla/5.0 (compatible; PortfolioTelegramBot/1.0)"
CHART_URL = "https://query1.finance.yahoo.com/v8/finance/chart/{}?range=5d&interval=1d"


def load_portfolio(path):
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    return float(data.get("cash", 0)), {k: float(v) for k, v in data["positions"].items()}


def parse_chart(data):
    """Return (last close, previous close, date of last close) from Yahoo chart JSON."""
    result = data["chart"]["result"][0]
    closes = result["indicators"]["quote"][0]["close"]
    rows = [(t, c) for t, c in zip(result["timestamp"], closes) if c is not None]
    if not rows:
        raise ValueError("no closing prices")
    last_t, last = rows[-1]
    prev = rows[-2][1] if len(rows) > 1 else result["meta"].get("chartPreviousClose", last)
    return last, prev, datetime.fromtimestamp(last_t).date()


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


def compute(cash, positions, quotes):
    rows = []
    for sym, shares in positions.items():
        last, prev, _ = quotes[sym]
        rows.append({
            "symbol": sym,
            "price": last,
            "value": last * shares,
            "change": (last - prev) * shares,
            "pct": (last / prev - 1) * 100 if prev else 0.0,
        })
    rows.sort(key=lambda r: r["change"], reverse=True)
    invested = sum(r["value"] for r in rows)
    change = sum(r["change"] for r in rows)
    total = invested + cash
    prev_total = total - change
    return {
        "rows": rows,
        "total": total,
        "cash": cash,
        "change": change,
        "pct": change / prev_total * 100 if prev_total else 0.0,
    }


def money(x):
    return f"${x:,.0f}"


def signed(x, fmt="{:,.0f}"):
    return ("+" if x >= 0 else "−") + fmt.format(abs(x))


def build_message(summary, day, missing=(), spy=None):
    icon = "🟢" if summary["change"] >= 0 else "🔴"
    lines = [
        f"💼 <b>שווי התיק – {day:%d/%m/%Y}</b>",
        "",
        f"שווי כולל: <b>{money(summary['total'])}</b>",
        f"{icon} שינוי יומי: <b>{signed(summary['change'])}$ "
        f"({signed(summary['pct'], '{:.2f}')}%)</b>",
        f"מזומן: {money(summary['cash'])}",
    ]
    if spy is not None:
        last, prev = spy
        pct = (last / prev - 1) * 100 if prev else 0.0
        spy_icon = "🟢" if pct >= 0 else "🔴"
        lines.append(f"{spy_icon} SPY: {last:,.2f} ({signed(pct, '{:.2f}')}%)")
    lines.append("")
    for r in summary["rows"]:
        dot = "🟢" if r["change"] >= 0 else "🔴"
        lines.append(
            f"{dot} <b>{html.escape(r['symbol'])}</b> {r['price']:,.2f} "
            f"({signed(r['pct'], '{:.1f}')}%) {signed(r['change'])}$ · {money(r['value'])}"
        )
    if missing:
        lines += ["", "⚠️ אין מחיר עבור: " + ", ".join(html.escape(s) for s in missing)]
    return "\n".join(lines)


def main():
    cash, positions = load_portfolio(os.environ.get("PORTFOLIO_FILE", "portfolio.json"))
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
        spy = fetch_quote("SPY")[:2]
    except Exception as exc:
        print(f"SPY: {exc}", file=sys.stderr)

    held = {s: n for s, n in positions.items() if s in quotes}
    day = max(q[2] for q in quotes.values())
    text = build_message(compute(cash, held, quotes), day, missing, spy)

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
