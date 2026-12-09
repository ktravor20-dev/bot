"""Run six chronological holdouts, then stress the same decisions with higher costs."""
import argparse
from datetime import datetime, timezone
import json
from math import isfinite
from pathlib import Path

from research import HOUR, PAIRS, samples, train, replay

DAY = 24 * HOUR
BASE_FEE, BASE_SLIP, STRESS_SLIP = .001, .0005, .0015


def iso(t):
    """Format a window boundary in UTC."""
    return datetime.fromtimestamp(t/1000,timezone.utc).date().isoformat()


def split_window(rows, start, end):
    """Do not use any training labels whose exits occur at or after the test start."""
    training = [r for r in rows if r["exit"] < start]
    test = [r for r in rows if start <= r["entry"] < end and r["exit"] <= end]
    return training, test


def with_stress_cost(row):
    """Charge 10 extra bps per side without changing a strategy's decisions."""
    ratio = (1-STRESS_SLIP)/(1-BASE_SLIP)*(1+BASE_SLIP)/(1+STRESS_SLIP)
    return dict(row, net=(1+row["net"])*ratio-1)


def evaluate(rows, origin):
    """Roll the model forward using only history available at each boundary."""
    book = {key: [] for key in ("cash","every_window","rising_sma50","momentum_24h","logistic_055")}
    windows = []
    for i in range(6):
        start = origin + (60+20*i)*DAY
        end = start + 20*DAY
        training, test = split_window(rows,start,end)
        if not training or not test:
            raise ValueError("missing training or test samples")
        _, predict = train(training)
        test.sort(key=lambda r:(r["entry"],r["pair"]))
        rules = {"cash":lambda r:False, "every_window":lambda r:True,
                 "rising_sma50":lambda r:r["trend"], "momentum_24h":lambda r:r["momentum"],
                 "logistic_055":lambda r:predict(r)>=.55}
        result = {}
        for key, rule in rules.items():
            picked = [r for r in test if rule(r)]
            book[key].extend(picked)
            result[key] = replay(picked,lambda r:True)
        windows.append(dict(start_utc=iso(start),end_exclusive_utc=iso(end),
                            training_examples=len(training), test_examples=len(test),result=result))
    overall = {key:{"baseline":replay(picked,lambda r:True),
                    "higher_slippage":replay([with_stress_cost(r) for r in picked],lambda r:True),
                    "positive_windows":sum(w["result"][key]["net_usdt"]>0 for w in windows)}
               for key,picked in book.items()}
    return windows,overall


def main():
    """Validate the archived data before running the benchmark."""
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--data",type=Path,default=Path("older"))
    p.add_argument("--output",type=Path,default=Path("walk_forward_report.json"))
    a=p.parse_args()
    end=int(datetime(2026,6,12,tzinfo=timezone.utc).timestamp()*1000)
    start=end-180*DAY
    rows=[]
    for pair in PAIRS:
        candles=[json.loads(line) for line in (a.data/(pair+".jsonl")).read_text().splitlines()]
        if [r[0] for r in candles]!=list(range(start,end,HOUR)) or any(
            not all(isfinite(v) for v in r[1:]) or min(r[1:3])<=0 or r[3]<0 for r in candles
        ):
            raise ValueError(f"{pair}: invalid snapshot")
        rows.extend(samples(pair,candles,BASE_FEE,BASE_SLIP))
    windows,overall=evaluate(rows,start)
    report=dict(data_start_utc=iso(start),data_end_exclusive_utc=iso(end),candles=12960,
                starting_usdt=1000,allocation_pct_per_pair=2,fee_bps_per_side=10,
                slippage_bps_per_side=5,stressed_slippage_bps_per_side=15,
                windows=windows,overall=overall)
    a.output.write_text(json.dumps(report,indent=2)+"\n")
    print(json.dumps(overall,indent=2))


if __name__=="__main__":
    main()
