"""20-year test of 'end of momentum' exit signals.

Base: month-end top-20 by 12-1 momentum among stocks above SMA200, equal weight.
Each signal adds a mid-month exit (sell next close, slot stays in T-bills until month end),
or changes entry. Signals at close t, trades at close t+1. 0.1% per side. Taxes ignored.
usage: signals.py DATA_DIR [OLD_ONLY_DATE] [--now SYMS]
"""
import csv, json, os, sys
import numpy as np
import pandas as pd

d = sys.argv[1]
old_only = sys.argv[2] if len(sys.argv) > 2 and not sys.argv[2].startswith("--") else None
raw = json.load(open(f"{d}/prices20.json"))

def frame(key):
    f = pd.DataFrame({s: pd.Series(v[key], index=v["t"]) for s, v in raw.items()})
    f.index = pd.to_datetime(f.index, unit="s").normalize()
    return f[~f.index.duplicated()].sort_index().astype(float)

px = frame("adj").ffill(limit=5)
vol = frame("vol")
spy = px.pop("SPY"); vol = vol.drop(columns="SPY")
irx = json.load(open(f"{d}/irx.json"))
cash_rate = pd.Series(irx).rename(index=lambda t: pd.Timestamp(int(t), unit="s").normalize())
cash_rate = cash_rate[~cash_rate.index.duplicated()].reindex(px.index).ffill().fillna(0) / 100 / 252

if old_only:
    added = {r["Symbol"].replace(".", "-"): r["Date added"] for r in csv.DictReader(open(f"{d}/sp500.csv"))}
    keep = [c for c in px.columns if added.get(c, "9999") < old_only]
    px, vol = px[keep], vol[keep]

N, COST = 20, 0.001
r = px.pct_change()
sma200 = px.rolling(200, min_periods=200).mean()
sma50 = px.rolling(50).mean()
mom = px.shift(21) / px.shift(252) - 1
vol20 = r.rolling(20).std()
vol126 = r.rolling(126).std()
v50 = vol.rolling(50).mean()
hi252, lo252 = px.rolling(252).max(), px.rolling(252).min()
pos = (r > 0).astype(float).shift(21).rolling(231).mean()
neg = (r < 0).astype(float).shift(21).rolling(231).mean()
info_disc = np.sign(mom) * (neg - pos)  # low = smooth, steady gains ("frog in the pan")

def streak(mask, n):
    return mask.astype(int).rolling(n).sum() >= n

EXITS = {
    "3% below SMA200 (current rule)": px < sma200 * 0.97,
    "3 days below SMA50": streak(px < sma50, 3),
    "Volatility spike (20d vol > 2x 6m)": vol20 > 2 * vol126,
    "Overextended (>50% above SMA200)": px > sma200 * 1.5,
    "Distribution day (vol>3x, -3%)": (vol > 3 * v50) & (r < -0.03),
    "Fibonacci 38.2% retracement": px < hi252 - 0.382 * (hi252 - lo252),
    "Fibonacci 61.8% retracement": px < hi252 - 0.618 * (hi252 - lo252),
}

def run(start, end=None, exit_mask=None, trail=None, entry_mask=None, vol_target=None):
    days = px.index[(px.index >= start) & ((px.index <= end) if end else True)]
    nxt = dict(zip(days[:-1], days[1:]))
    hold, peak, cash, eq, trades, pend = {}, {}, 1.0, [], 0, None
    for i, t in enumerate(days):
        cash *= 1 + cash_rate.at[t]
        for s in hold:
            hold[s] *= 1 + (r.at[t, s] if not np.isnan(r.at[t, s]) else 0)
            peak[s] = max(peak[s], px.at[t, s])
        if pend is not None:
            kind, payload = pend
            if kind == "sell":
                for s in payload:
                    if s in hold:
                        cash += hold.pop(s) * (1 - COST); peak.pop(s); trades += 1
            else:
                target, expo = payload
                total = cash + sum(hold.values())
                w = total * expo / max(len(target), 1)
                for s in list(hold):
                    if s not in target:
                        cash += hold.pop(s) * (1 - COST); peak.pop(s); trades += 1
                for s in target:
                    if hold.get(s, 0) > w:
                        cash += (hold[s] - w) * (1 - COST); hold[s] = w
                for s in target:
                    cur = hold.get(s, 0.0); add = min(w - cur, cash)
                    if add > 0:
                        if cur == 0: trades += 1; peak[s] = px.at[t, s]
                        hold[s] = cur + add * (1 - COST); cash -= add
            pend = None
        eq.append(cash + sum(hold.values()))
        if t not in nxt:
            break
        if nxt[t].month != t.month:  # month end: rebalance
            ok = (px.loc[t] > sma200.loc[t]) & mom.loc[t].notna()
            if entry_mask is not None:
                ok &= entry_mask.loc[t].fillna(False)
            target = list(mom.loc[t][ok].sort_values(ascending=False).index[:N])
            expo = 1.0
            if vol_target and target:
                basket = r[target].loc[:t].tail(63).mean(axis=1).std() * np.sqrt(252)
                expo = min(1.0, vol_target / basket) if basket > 0 else 1.0
            pend = ("rebal", (target, expo))
        else:
            sells = []
            for s in hold:
                if exit_mask is not None and bool(exit_mask.at[t, s]):
                    sells.append(s)
                elif trail and px.at[t, s] < peak[s] * (1 - trail):
                    sells.append(s)
            if sells:
                pend = ("sell", sells)
    return pd.Series(eq, index=days[: len(eq)]), trades

def stats(eq, trades):
    yrs = (eq.index[-1] - eq.index[0]).days / 365.25
    dr = eq.pct_change().dropna()
    return {"CAGR%": (eq.iloc[-1] ** (1 / yrs) - 1) * 100, "MaxDD%": (eq / eq.cummax() - 1).min() * 100,
            "Sharpe": dr.mean() / dr.std() * np.sqrt(252), "Trades/yr": trades / yrs}

if "--now" in sys.argv:
    syms = sys.argv[sys.argv.index("--now") + 1].split(",")
    t = px.index[-1]
    rows = {}
    for s in syms:
        if s not in px:
            continue
        peak = px[s].tail(252).max()
        rows[s] = {
            "vs SMA200%": (px.at[t, s] / sma200.at[t, s] - 1) * 100,
            "vs SMA50%": (px.at[t, s] / sma50.at[t, s] - 1) * 100,
            "vol20/vol6m": vol20.at[t, s] / vol126.at[t, s],
            "from 1y high%": (px.at[t, s] / peak - 1) * 100,
            "fib retrace%": (hi252.at[t, s] - px.at[t, s]) / (hi252.at[t, s] - lo252.at[t, s]) * 100,
            "12-1 mom%": mom.at[t, s] * 100,
            "smoothness(ID)": info_disc.at[t, s],
        }
    print(f"As of {t.date()}")
    print(pd.DataFrame(rows).T.round(2).sort_values("vs SMA200%").to_string())
    sys.exit()

periods = [("2006-01-01", None, "2006-2026"), ("2006-01-01", "2015-12-31", "2006-2015"), ("2016-01-01", None, "2016-2026")]
tests = {"Monthly only (no mid-month exit)": {}}
tests.update({k: {"exit_mask": v} for k, v in EXITS.items()})
tests["Trailing stop 15% from high"] = {"trail": 0.15}
tests["Trailing stop 25% from high"] = {"trail": 0.25}
tests["Entry: only smooth momentum (ID below median)"] = {"entry_mask": info_disc.le(info_disc.where(px > sma200).median(axis=1), axis=0)}
tests["Entry: skip stocks >50% above SMA200"] = {"entry_mask": px <= sma200 * 1.5}
tests["Volatility targeting 20% (rest in T-bills)"] = {"vol_target": 0.20}
out = []
for name, kw in tests.items():
    row = {"signal": name}
    for a, b, lbl in periods:
        st = stats(*run(a, b, **kw))
        row[f"{lbl} CAGR"] = st["CAGR%"]; row[f"{lbl} MaxDD"] = st["MaxDD%"]
        if lbl == "2006-2026":
            row["Sharpe"] = st["Sharpe"]; row["Trades/yr"] = st["Trades/yr"]
    out.append(row); print(name, flush=True)
spy_eq = (1 + spy.pct_change().fillna(0))[spy.index >= "2006-01-01"].cumprod()
print("SPY", stats(spy_eq, 0))
df = pd.DataFrame(out).set_index("signal").round(2)
pd.set_option("display.width", 250)
print(f"stocks: {px.shape[1]}")
print(df.to_string())
df.to_csv(f"{d}/signals_{'old' if old_only else 'all'}.csv")
