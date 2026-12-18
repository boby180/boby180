import csv, json, sys, time, urllib.request, urllib.error, os
out = sys.argv[1]
syms = [r["Symbol"].replace(".", "-") for r in csv.DictReader(open(os.path.join(out, "sp500.csv")))] + ["SPY"]
URL = "https://query1.finance.yahoo.com/v8/finance/chart/{}?period1=1104537600&period2=1797000000&interval=1d&events=div,splits"
data = {}
for i, s in enumerate(syms):
    for a in range(5):
        try:
            req = urllib.request.Request(URL.format(s), headers={"User-Agent": "Mozilla/5.0"})
            r = json.load(urllib.request.urlopen(req, timeout=30))["chart"]["result"][0]
            q = r["indicators"]["quote"][0]
            data[s] = {"t": r["timestamp"], "adj": r["indicators"]["adjclose"][0]["adjclose"],
                       "close": q["close"], "vol": q["volume"]}
            break
        except urllib.error.HTTPError as e:
            if e.code == 429: time.sleep(10 * (a + 1)); continue
            print(s, e, flush=True); break
        except Exception as e:
            print(s, e, flush=True); break
    time.sleep(0.6)
    if i % 100 == 0: print(i, len(data), flush=True)
json.dump(data, open(os.path.join(out, "prices20.json"), "w"))
print("done", len(data))
