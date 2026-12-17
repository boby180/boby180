from datetime import date

import portfolio_bot as bot


def chart(closes, times=(1765800000, 1765886400, 1765972800)):
    return {"chart": {"result": [{
        "meta": {"chartPreviousClose": 1.0},
        "timestamp": list(times[: len(closes)]),
        "indicators": {"quote": [{"close": closes}]},
    }]}}


def test_parse_chart_skips_missing_closes():
    last, prev, _ = bot.parse_chart(chart([100.0, 110.0, None]))
    assert (last, prev) == (110.0, 100.0)


def test_compute_and_message():
    quotes = {"AAA": (110.0, 100.0, date(2026, 12, 15)), "BBB": (45.0, 50.0, date(2026, 12, 15))}
    s = bot.compute(100.0, {"AAA": 2, "BBB": 4}, quotes)
    assert s["total"] == 2 * 110 + 4 * 45 + 100
    assert s["change"] == 20 - 20
    assert [r["symbol"] for r in s["rows"]] == ["AAA", "BBB"]
    msg = bot.build_message(s, date(2026, 12, 15), missing=["X<Y"])
    assert "15/12/2026" in msg and "$500" in msg and "X&lt;Y" in msg


def test_portfolio_file_loads():
    cash, positions = bot.load_portfolio("portfolio.json")
    assert cash >= 0 and len(positions) == 20


def test_message_shows_spy_change():
    quotes = {"AAA": (110.0, 100.0, date(2026, 12, 15))}
    s = bot.compute(0, {"AAA": 1}, quotes)
    assert "SPY: 505.00 (+1.00%)" in bot.build_message(s, date(2026, 12, 15), spy=(505.0, 500.0))
    assert "SPY" not in bot.build_message(s, date(2026, 12, 15))
