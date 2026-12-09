"""Public Binance Spot research: no API keys, trading or existing bot access."""
import argparse
from collections import defaultdict
from datetime import datetime, timezone
import json
from pathlib import Path
from math import isfinite
from math import exp
import statistics as st
from urllib.parse import urlencode
from urllib.request import urlopen

HOUR = 3600000
URL = "https://data-api.binance.vision/api/v3/klines"
PAIRS = ("BTCUSDT", "ETHUSDT", "SOLUSDT")


def fetch(pair, hours, end):
    """Download closed hourly candles and reject gaps."""
    start = end - hours * HOUR
    result = []
    for offset in range(0, hours, 1000):
        count = min(1000, hours-offset)
        query = urlencode(dict(symbol=pair, interval="1h", startTime=start+offset*HOUR,
                               endTime=start+(offset+count)*HOUR-1, limit=count))
        with urlopen(URL+"?"+query, timeout=20) as response:
            data = json.load(response)
        result.extend((int(c[0]), float(c[1]), float(c[4]), float(c[5])) for c in data)
    if [r[0] for r in result] != list(range(start, end, HOUR)):
        raise ValueError(f"{pair}: missing or invalid hour sequence")
    return result


def samples(pair, candles, fee, slip):
    """Use closed data only; enter at next open and exit four hours later."""
    close = [c[2] for c in candles]
    volume = [c[3] for c in candles]
    for i in range(50, len(candles)-5):
        entry, exit_ = candles[i+1], candles[i+5]
        if entry[0] % (4 * HOUR):
            continue
        net = exit_[1]*(1-slip)*(1-fee)/(entry[1]*(1+slip)*(1+fee))-1
        changes = [close[j]/close[j-1]-1 for j in range(i-23,i+1)]
        features = [close[i]/close[i-1]-1, close[i]/close[i-4]-1,
                    close[i]/close[i-24]-1, st.pstdev(changes),
                    volume[i]/max(st.mean(volume[i-24:i]), 1e-12)-1]
        ma = st.mean(close[i-49:i+1])
        prev_ma = st.mean(close[i-50:i])
        yield dict(pair=pair, entry=entry[0], exit=exit_[0], net=net, x=features,
                   trend=close[i]>ma>prev_ma, momentum=features[2]>0)


def sigmoid(x):
    """Bound the exponential for numerical stability."""
    return 1 / (1 + exp(-max(-35, min(35, x))))


def train(rows):
    """Fit a regularized logistic model and training-only feature scaling."""
    cols = list(zip(*(r["x"] for r in rows)))
    center = [st.mean(c) for c in cols]
    scale = [max(st.pstdev(c), 1e-9) for c in cols]
    def transform(x):
        return [1.0] + [(v-m)/s for v,m,s in zip(x,center,scale)]
    data = [(transform(r["x"]), int(r["net"]>0)) for r in rows]
    w = [0.0]*(len(cols)+1)
    for _ in range(220):
        grad = [0.0]*len(w)
        for x, y in data:
            error = sigmoid(sum(a*b for a,b in zip(w,x))) - y
            for j, v in enumerate(x):
                grad[j] += error*v
        w = [a-.1*(g/len(data)+.02*a*(j!=0)) for j,(a,g) in enumerate(zip(w,grad))]
    model = dict(weights=w, feature_mean=center, feature_scale=scale)
    return model, lambda r: sigmoid(sum(a*b for a,b in zip(w,transform(r["x"]))))


def replay(rows, choose):
    """Size each simulated position at 2% of equity; close windows before reusing cash."""
    windows = defaultdict(list)
    for row in rows:
        if choose(row):
            windows[row["entry"]].append(row["net"])
    balance = peak = 1000.0
    dd = 0.0
    returns = []
    for stamp in sorted(windows):
        values = windows[stamp]
        balance *= 1 + .02*sum(values)
        returns.extend(values)
        peak = max(peak,balance)
        dd = max(dd, (peak-balance)/peak)
    return dict(trades=len(returns), net_usdt=round(balance-1000, 2),
                win_rate_pct=round(100*sum(x>0 for x in returns)/len(returns),2) if returns else None,
                closed_equity_drawdown_pct=round(100*dd,2))


def main():
    """Replay strategies on a period never used for model training."""
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--end", default=datetime.now(timezone.utc).date().isoformat(), help="exclusive end date, UTC")
    p.add_argument("--days", type=int, default=180)
    p.add_argument("--candles-dir", type=Path, help="optional JSONL snapshots named by pair")
    p.add_argument("--output", default="research_report.json")
    a = p.parse_args()
    if not 30 <= a.days <= 365:
        p.error("select 30 to 365 days")
    end = int(datetime.strptime(a.end,"%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp()*1000)
    if end > int(datetime.now(timezone.utc).timestamp()*1000):
        p.error("end date cannot be in the future")
    hours = 24*a.days
    start = end - hours*HOUR
    cut = start + int(hours*.7)*HOUR
    fee, slip = .001, .0005
    def load_pair(pair):
        if a.candles_dir is None:
            return fetch(pair,hours,end)
        path = a.candles_dir / (pair + ".jsonl")
        candles = [json.loads(line) for line in path.read_text().splitlines()]
        if [r[0] for r in candles] != list(range(start,end,HOUR)) or any(
            not all(isfinite(v) for v in row[1:]) or min(row[1:3]) <= 0 or row[3] < 0
            for row in candles
        ):
            raise ValueError(f"{pair}: invalid snapshot")
        return candles
    rows = [row for pair in PAIRS for row in samples(pair, load_pair(pair),fee,slip)]
    # Purge training outcomes whose holding period overlaps test time.
    training = [r for r in rows if r["exit"] < cut]
    test = [r for r in rows if r["entry"] >= cut]
    if not training or not test:
        raise SystemExit("insufficient market history")
    model, score = train(training)
    tests = dict(cash=lambda r:False, every_window=lambda r:True,
                 rising_sma50=lambda r:r["trend"], momentum_24h=lambda r:r["momentum"],
                 logistic_055=lambda r:score(r)>=.55)
    report = dict(pairs=PAIRS, start_utc=datetime.fromtimestamp(start/1000,timezone.utc).isoformat(),
                  test_start_utc=datetime.fromtimestamp(cut/1000,timezone.utc).isoformat(),
                  end_utc=a.end, candles=len(PAIRS)*hours, train_examples=len(training),
                  test_examples=len(test), fee_bps_per_side=10, slippage_bps_per_side=5,
                  model=model, held_out={k:replay(test,v) for k,v in tests.items()})
    output = json.dumps(report,indent=2)
    with open(a.output,"w") as f:
        f.write(output+"\n")
    print(output)


if __name__ == "__main__":
    main()
