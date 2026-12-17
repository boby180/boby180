import os, sys, runpy
os.environ["OLD_ONLY"] = "2016-01-01"
sys.argv = [sys.argv[1], sys.argv[2], "2016-01-01"]
src = open(sys.argv[0]).read().split("if os.environ.get(\"BONDS\")")[0]
g = {"__name__": "x"}; exec(compile(src, "bt", "exec"), g)
import json, pandas as pd
braw = json.load(open(f"{sys.argv[1]}/bonds.json"))
bpx = pd.DataFrame({s: pd.Series({int(k): v for k, v in d.items()}) for s, d in braw.items()})
bpx.index = pd.to_datetime(bpx.index, unit="s").normalize()
bpx = bpx[~bpx.index.duplicated()].sort_index().reindex(g["px"].index).ffill()
g["bond_rets"] = bpx.pct_change().fillna(0.0)
a, _ = g["run"](park="BIL"); b, _ = g["run"](market="cash_m", park="BIL")
y = lambda e: (e.resample("YE").last() / e.resample("YE").last().shift(1).fillna(1) - 1).mul(100).round(0)
print(pd.DataFrame({"monthly only": y(a), "SPY month-end exit": y(b)}).T.to_string())
days, spy, sma, me = g["days"], g["spy"], g["spy_sma"], g["month_end"]
print("Month-ends below:", [d.strftime("%Y-%m") for d in days if d in me and spy.at[d] < sma.at[d]])
