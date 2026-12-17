"""Momentum backtest on S&P 500: monthly top-N by 12-1 momentum, with SMA200 exit variants.

Signals use the close of day t; trades fill at the close of day t+1 (no look-ahead).
Costs: COST per side on traded value. Taxes ignored.
"""
import json, sys
import numpy as np
import pandas as pd

data_dir = sys.argv[1]
raw = json.load(open(f"{data_dir}/prices.json"))
px = pd.DataFrame({s: pd.Series({int(k): v for k, v in d.items()}) for s, d in raw.items()})
px.index = pd.to_datetime(px.index, unit="s").normalize()
px = px[~px.index.duplicated()].sort_index().astype(float)
px = px.ffill(limit=5)
spy = px.pop("SPY")
import csv, os
if os.environ.get("OLD_ONLY"):
    added = {r["Symbol"].replace(".", "-"): r["Date added"] for r in csv.DictReader(open(f"{data_dir}/sp500.csv"))}
    keep = [c for c in px.columns if added.get(c, "9999") < os.environ["OLD_ONLY"]]
    px = px[keep]

START = pd.Timestamp(sys.argv[2] if len(sys.argv) > 2 else "2016-01-01")
N = 20
COST = 0.001

sma = px.rolling(200, min_periods=200).mean()
spy_sma = spy.rolling(200).mean()
mom = px.shift(21) / px.shift(252) - 1
below = px < sma
below_streak = below.apply(lambda c: c.astype(int).groupby((~c).cumsum()).cumsum())  # consecutive days below
rets = px.pct_change().fillna(0.0)
spy_ret = spy.pct_change().fillna(0.0)

days = px.index[px.index >= START]
month_end = set(d for d, nxt in zip(days[:-1], days[1:]) if nxt.month != d.month)
fridays = set(d for d, nxt in zip(days[:-1], days[1:]) if nxt.weekday() < d.weekday() or (nxt - d).days > 2)


def run(exit_rule="none", n_days=1, buffer=0.0, weekly=False, market="off", replace=False, park=None):
    """exit_rule: none | streak (n_days below SMA200) | buffer (close < SMA*(1-buffer)).
    market: off | nobuy (no new buys while SPY<SMA200) | cash (sell all while SPY<SMA200)."""
    hold = {}  # sym -> dollar value
    cash = 1.0
    equity = []
    trades = 0
    pending = None  # orders decided at close t, executed at close t+1: list of ('sell', s) / ('buy', s, w)
    for i, d in enumerate(days):
        # 1. mark to market
        for s in hold:
            hold[s] *= 1 + rets.at[d, s]
        if park is not None:
            cash *= 1 + bond_rets.at[d, park]
        # 2. execute yesterday's orders at today's close
        if pending:
            total = cash + sum(hold.values())
            for o in pending:
                if o[0] == "sell" and o[1] in hold:
                    v = hold.pop(o[1]); cash += v * (1 - COST); trades += 1
            buys = [o for o in pending if o[0] == "buy"]
            if buys:
                if pending_rebalance:  # full rebalance to equal weights of target
                    target = [o[1] for o in buys]
                    total = cash + sum(hold.values())
                    w = total / N
                    for s in list(hold):
                        if s not in target:
                            cash += hold.pop(s) * (1 - COST); trades += 1
                    for s in target:  # trim overweights first
                        if hold.get(s, 0.0) > w:
                            cash += (hold[s] - w) * (1 - COST); hold[s] = w
                    for s in target:
                        cur = hold.get(s, 0.0)
                        diff = min(w - cur, cash)
                        if diff > 0:
                            hold[s] = cur + diff * (1 - COST); cash -= diff
                            if cur == 0: trades += 1
                else:  # replacement buys with available cash
                    for o in buys:
                        amt = min(cash, o[2])
                        if amt > 0 and o[1] not in hold:
                            hold[o[1]] = amt * (1 - COST); cash -= amt; trades += 1
            pending = None
        total = cash + sum(hold.values())
        equity.append(total)

        # 3. decide orders at today's close
        pending_rebalance = False
        orders = []
        spy_down = spy.at[d] < spy_sma.at[d]
        if market == "cash_m" and d in month_end and spy_down:
            orders = [("sell", s) for s in hold]
        elif market == "cash" and spy_down:
            if hold:
                orders = [("sell", s) for s in hold]
        elif d in month_end:
            m = mom.loc[d]
            elig = m[(px.loc[d] > sma.loc[d]) & m.notna()].sort_values(ascending=False)
            target = list(elig.index[:N])
            if market == "nobuy" and spy_down:
                target = [s for s in target if s in hold]  # keep what we have, buy nothing new
                orders = [("sell", s) for s in hold if s not in target]
            else:
                orders = [("buy", s, 0) for s in target]
                pending_rebalance = True
        elif exit_rule != "none" and (not weekly or d in fridays):
            for s in hold:
                if exit_rule == "streak" and below_streak.at[d, s] >= n_days:
                    orders.append(("sell", s))
                elif exit_rule == "buffer" and px.at[d, s] < sma.at[d, s] * (1 - buffer):
                    orders.append(("sell", s))
            if replace and orders and not (market == "nobuy" and spy_down):
                sold = {o[1] for o in orders}
                m = mom.loc[d]
                elig = m[(px.loc[d] > sma.loc[d]) & m.notna()].sort_values(ascending=False)
                cands = [s for s in elig.index if s not in hold][: len(sold)]
                per = total / N
                orders += [("buy", s, per) for s in cands]
        pending = orders or None
    eq = pd.Series(equity, index=days)
    return eq, trades


def stats(eq, trades=None):
    yrs = (eq.index[-1] - eq.index[0]).days / 365.25
    r = eq.pct_change().dropna()
    cagr = eq.iloc[-1] ** (1 / yrs) - 1
    dd = (eq / eq.cummax() - 1).min()
    sharpe = r.mean() / r.std() * np.sqrt(252)
    out = {"CAGR": cagr * 100, "MaxDD": dd * 100, "Sharpe": sharpe, "Total": (eq.iloc[-1] - 1) * 100}
    if trades is not None:
        out["Trades/yr"] = trades / yrs
    return out


variants = {
    "A  Monthly only (baseline)": dict(),
    "B1 Sell 1 day below SMA200": dict(exit_rule="streak", n_days=1),
    "B3 Sell 3 days below": dict(exit_rule="streak", n_days=3),
    "B5 Sell 5 days below": dict(exit_rule="streak", n_days=5),
    "B10 Sell 10 days below": dict(exit_rule="streak", n_days=10),
    "C3 Sell 3% below SMA200": dict(exit_rule="buffer", buffer=0.03),
    "C5 Sell 5% below SMA200": dict(exit_rule="buffer", buffer=0.05),
    "D  Weekly check (Fri) below": dict(exit_rule="streak", n_days=1, weekly=True),
    "B5R 5 days below + replace": dict(exit_rule="streak", n_days=5, replace=True),
    "C3R 3% below + replace": dict(exit_rule="buffer", buffer=0.03, replace=True),
}
import os
if os.environ.get("DD"):
    for name, kw in [("A off", dict()), ("A cash", dict(market="cash")), ("B5 off", dict(exit_rule="streak", n_days=5))]:
        eq, _ = run(**kw)
        dd = eq / eq.cummax() - 1
        yr = eq.resample("YE").last().pct_change().fillna(eq.resample("YE").last().iloc[0]-1)
        print(name, "maxDD at", dd.idxmin().date(), "peak", eq[:dd.idxmin()].idxmax().date(), {k.year: round(v*100) for k, v in yr.items()})
    sp = spy[days]/spy[days].iloc[0]; print("SPY", {k.year: round(v*100) for k, v in sp.resample("YE").last().pct_change().fillna(sp.resample("YE").last().iloc[0]-1).items()})
    sys.exit()
if os.environ.get("BONDS"):
    braw = json.load(open(f"{data_dir}/bonds.json"))
    bpx = pd.DataFrame({s: pd.Series({int(k): v for k, v in d.items()}) for s, d in braw.items()})
    bpx.index = pd.to_datetime(bpx.index, unit="s").normalize()
    bpx = bpx[~bpx.index.duplicated()].sort_index().reindex(px.index).ffill()
    bond_rets = bpx.pct_change().fillna(0.0)
    tests = [
        ("No SPY filter, cash idle", dict()),
        ("No SPY filter, cash in BIL", dict(park="BIL")),
        ("Sell all at month-end if SPY<SMA200 -> cash 0%", dict(market="cash_m")),
        ("Sell all at month-end if SPY<SMA200 -> BIL", dict(market="cash_m", park="BIL")),
        ("Sell all at month-end if SPY<SMA200 -> SHV", dict(market="cash_m", park="SHV")),
        ("Sell all at month-end if SPY<SMA200 -> USFR", dict(market="cash_m", park="USFR")),
        ("Sell all at month-end if SPY<SMA200 -> FLOT", dict(market="cash_m", park="FLOT")),
        ("Sell all at month-end if SPY<SMA200 -> SHY", dict(market="cash_m", park="SHY")),
        ("Sell all at month-end if SPY<SMA200 -> VCSH", dict(market="cash_m", park="VCSH")),
        ("Sell all at month-end if SPY<SMA200 -> SHYG", dict(market="cash_m", park="SHYG")),
        ("Sell all daily if SPY<SMA200 -> BIL", dict(market="cash", park="BIL")),
        ("No new buys if SPY<SMA200, cash in BIL", dict(market="nobuy", park="BIL")),
        ("C3 (3% below own SMA200), cash in BIL", dict(exit_rule="buffer", buffer=0.03, park="BIL")),
        ("C3 + month-end SPY exit -> BIL", dict(exit_rule="buffer", buffer=0.03, market="cash_m", park="BIL")),
    ]
    rows = {}
    for name, kw in tests:
        eq, tr = run(**kw)
        r = stats(eq, tr)
        spy_m = spy[days] < spy_sma[days]
        rows[name] = r
    spy_eq = (1 + spy_ret[days]).cumprod(); spy_eq.iloc[0] = 1.0
    rows["SPY buy & hold"] = stats(spy_eq)
    df = pd.DataFrame(rows).T.round(2)
    pd.set_option("display.width", 200)
    print(f"Period {days[0].date()} .. {days[-1].date()}, stocks: {px.shape[1]}")
    print(df.to_string())
    me = [d for d in days if d in month_end]
    out = sum(spy.at[d] < spy_sma.at[d] for d in me)
    print(f"Month-ends with SPY<SMA200: {out} of {len(me)}")
    last = bpx.index[-1]
    print("Trailing 12m total return:", {c: round((bpx[c].iloc[-1] / bpx[c].asof(last - pd.Timedelta(days=365)) - 1) * 100, 2) for c in bpx})
    sys.exit()
rows = {}
for name, kw in variants.items():
    for mk in ["off", "nobuy", "cash"]:
        eq, tr = run(market=mk, **kw)
        rows[(name, mk)] = stats(eq, tr)
spy_eq = (1 + spy_ret[days]).cumprod()
spy_eq.iloc[0] = 1.0
rows[("SPY buy & hold", "-")] = stats(spy_eq)
df = pd.DataFrame(rows).T.round(2)
df.index.names = ["variant", "SPY filter"]
pd.set_option("display.width", 200)
print(f"Period {days[0].date()} .. {days[-1].date()}, stocks with data: {px.shape[1]}")
print(df.to_string())
df.to_csv(f"{data_dir}/results_{START.year}.csv")
