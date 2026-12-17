from datetime import date

import portfolio_bot as bot


def chart(closes):
    times = [1700000000 + 86400 * i for i in range(len(closes))]
    return {"chart": {"result": [{
        "meta": {"chartPreviousClose": 1.0},
        "timestamp": times,
        "indicators": {"quote": [{"close": closes}]},
    }]}}


def q(last, prev, sma=None):
    return {"last": last, "prev": prev, "sma": sma, "date": date(2026, 12, 16)}


def test_parse_chart_skips_missing_closes_and_computes_sma():
    closes = [100.0] * 199 + [300.0, None]
    r = bot.parse_chart(chart(closes))
    assert (r["last"], r["prev"]) == (300.0, 100.0)
    assert r["sma"] == 101.0
    assert bot.parse_chart(chart([1.0, 2.0]))["sma"] is None


def test_table_with_and_without_purchase_prices():
    quotes = {"AAA": q(110.0, 100.0, 100.0), "BBB": q(45.0, 50.0, 50.0)}
    s = bot.compute(100.0, {"AAA": (2, 88.0), "BBB": (4, None)}, quotes, start_value=600)
    assert s["total"] == 2 * 110 + 4 * 45 + 100
    msg = bot.build_message(s, date(2026, 12, 16), spy=q(505.0, 500.0, 525.0))
    assert msg.startswith("<pre>") and "16/12/2026" in msg
    assert "SPY today       +1.00%" in msg
    assert "SPY vs SMA200   -3.8%" in msg
    assert "Since start     -100$ -16.67%" in msg
    assert "AAA    +10.0%  +25.0%  +10.0%" in msg
    assert "BBB    -10.0%  n/a     -10.0%*" in msg

    s = bot.compute(0, {"AAA": (1, None)}, quotes)
    msg = bot.build_message(s, date(2026, 12, 16))
    assert "BOUGHT" not in msg and "SPY" not in msg and "Since start" not in msg


def test_portfolio_file_loads():
    cash, _, positions = bot.load_portfolio("portfolio.json")
    assert cash >= 0 and len(positions) == 20
