"""Read-only ETH Spot breakout comparison; no credentials, exchange orders or training."""
import argparse
from dataclasses import dataclass
from datetime import date, datetime, timezone
import json
import math
from pathlib import Path

DAY = 86_400_000
STOP = 0.015
TARGET = 0.03
START = 1000.0
MAX_TRADE = 15.0
MAX_LOSS = 1.0
COST_BUFFER = 0.004
MIN_NOTIONAL = 5.0


@dataclass(frozen=True)
class Candle:
    at: int
    open: float
    high: float
    low: float
    close: float


def read_candles(path):
    """Require consecutive finite OHLC bars from one UTC daily market."""
    source = json.loads(path.read_text())
    candles = []
    for row in source:
        t = int(row[0])
        o, h, l, c = map(float, row[1:5])
        if (t % DAY or int(row[6]) != t+DAY-1 or not all(math.isfinite(v) and v>0 for v in (o,h,l,c))
            or not l <= min(o,c) <= max(o,c) <= h or candles and t != candles[-1].at+DAY):
            raise ValueError("Incomplete or malformed UTC daily candles")
        candles.append(Candle(t,o,h,l,c))
    if len(candles)<51:
        raise ValueError("At least 51 candles are needed")
    return candles


def breakout(closes, filtered=False):
    """Use data available at the close, never the next day's candle."""
    if len(closes)<21 or closes[-1] <= max(closes[-21:-1]):
        return False
    if not filtered:
        return True
    if len(closes)<51:
        return False
    sma=sum(closes[-50:])/50
    previous_sma=sum(closes[-51:-1])/50
    return closes[-1]>sma>previous_sma


def exit_price(bar, stop, target):
    """A gap may exceed planned loss; ties within a daily candle use stop first."""
    if bar.open<=stop:
        return bar.open,"gap_stop"
    if bar.open>=target:
        return target,"target"
    if bar.low<=stop:
        return stop,"stop"
    if bar.high>=target:
        return target,"target"
    return None,None


def backtest(candles, start, end, *, filtered=False, fee=.001, slip=.0005):
    cash=peak=START
    position=None
    drawdown=0.0
    realized=[]
    entered=0
    signals=0
    gap_stops=0
    mark=START
    closes=[]
    for bar in candles:
        if bar.at>=end:
            break
        if bar.at>=start:
            valid=breakout(closes,filtered)
            signals+=valid
            if position is None and valid:
                # Approximate the fill at next open plus friction, not at the signal close.
                # This is not a FOK order-book replay, and quantity is not exchange rounded.
                entry=bar.open*(1+slip)
                budget=min(cash*.02,MAX_TRADE,MAX_LOSS/(STOP+max(COST_BUFFER,2*fee+slip)))
                if budget>=MIN_NOTIONAL/(1-STOP):
                    quantity=budget/entry
                    cost=budget*(1+fee)
                    position=(quantity,cost,entry*(1-STOP),entry*(1+TARGET),bar.at)
                    cash-=cost
                    entered+=1
            if position:
                qty,cost,stop,target,_=position
                px,reason=exit_price(bar,stop,target)
                if px is not None:
                    # Require some penetration beyond a target: touching a maker price
                    # isn't proof a passive order could fill. A stop crosses the spread.
                    if reason!="target" or bar.high>target*(1+slip):
                        fee_paid=fee
                        realized_value=px*(1-slip)*qty*(1-fee_paid)
                        pnl=realized_value-cost
                        cash+=realized_value
                        position=None
                        realized.append(pnl)
                        gap_stops+=reason=="gap_stop"
            mark=cash+(position[0]*bar.close*(1-slip)*(1-fee) if position else 0)
            peak=max(peak,mark)
            drawdown=max(drawdown,peak-mark)
        closes.append(bar.close)
    return dict(signals=signals,filled_entries=entered,closed_trades=len(realized),wins=sum(x>0 for x in realized),
                realized_usdt=round(sum(realized),4),net_with_open_usdt=round(mark-START,4),
                drawdown_usdt=round(drawdown,4),gap_stops=gap_stops,open_position=position is not None)


def time_ms(day):
    return int(datetime.combine(day,datetime.min.time(),tzinfo=timezone.utc).timestamp()*1000)


def compare(candles):
    """Freeze one rule and use identical costs and size caps on non-overlapping periods."""
    if not candles:
        raise ValueError("No candles")
    last=candles[-1].at+DAY
    windows=(("2023",date(2023,1,1),date(2024,1,1)),
             ("2024",date(2024,1,1),date(2025,1,1)),
             ("2025",date(2025,1,1),date(2026,1,1)),
             ("2026_to_latest",date(2026,1,1),datetime.fromtimestamp(last/1000,timezone.utc).date()))
    out={}
    for label,first,end in windows:
        lo,hi=time_ms(first),min(time_ms(end),last)
        if hi<=lo:
            continue
        if candles[0].at>lo-51*DAY:
            raise ValueError("Insufficient warm-up before "+label)
        out[label]={}
        for name,fee,slip in (("base",.001,.0005),("stress",.002,.0015)):
            out[label][name]={"unfiltered":backtest(candles,lo,hi,fee=fee,slip=slip),
                              "trend_filtered":backtest(candles,lo,hi,filtered=True,fee=fee,slip=slip),
                              "cash_net_usdt":0.0}
    return {"market":"ETHUSDT","starting_usdt":START,"bar_count":len(candles),
            "first_candle":datetime.fromtimestamp(candles[0].at/1000,timezone.utc).date().isoformat(),
            "last_candle":datetime.fromtimestamp(candles[-1].at/1000,timezone.utc).date().isoformat(),
            "note":"Historical comparison; some dates overlap earlier research. Not proof of execution or prospective performance.",
            "windows":out}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("candles",type=Path)
    parser.add_argument("--out",type=Path)
    args=parser.parse_args()
    report=json.dumps(compare(read_candles(args.candles)),indent=2,allow_nan=False)
    if args.out:
        args.out.write_text(report+"\n")
    print(report)


if __name__=="__main__":
    main()
