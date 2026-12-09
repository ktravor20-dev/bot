"""Compare fixed and quarterly-refit models on known and entirely unseen assets."""
import json
from math import isfinite
from pathlib import Path

from cycle_research import DAY, END, HURDLE, PAIRS, START, STRESS, TEST, candidates, load_cycles
from net_return import before, between, date, fit
from research import replay

UNSEEN=('BCHUSDT','LINKUSDT','LTCUSDT')
PERIODS=tuple(f'{y}-{m:02d}-01' for y in range(2022,2026) for m in (1,4,7,10))+('2025-12-01',)
WINDOW=365*DAY


def load_transfer(btc, last):
    """Read held-out assets with BTC as an aligned past market indicator."""
    data={'BTCUSDT':[r for r in btc if r[0]>=TEST]}
    for pair in UNSEEN:
        bars=[json.loads(x) for x in (Path('transfer_data')/(pair+'.jsonl')).read_text().splitlines()]
        if [r[0] for r in bars]!=list(range(TEST,last,DAY)):
            raise ValueError(f'{pair}: invalid time sequence')
        if any(not all(isfinite(x) for x in (o,h,l,c,v)) or not 0<l<=min(o,c)<=max(o,c)<=h
               or v<0 for _,o,h,l,c,v in bars):
            raise ValueError(f'{pair}: invalid candle')
        data[pair]=bars
    return data


def training_slice(rows, start, rolling=False):
    """Purge boundary labels and optionally use a trailing one-year sample."""
    past=before(rows,start)
    return [r for r in past if r['entry']>=start-WINDOW] if rolling else past


def metrics(rows):
    """Evaluate the same trade choices with standard and higher slippage."""
    return dict(standard=replay(rows,lambda r:True),
                stressed=replay([dict(r,net=(1+r['net'])*STRESS-1) for r in rows],lambda r:True))


def collect(rows, predict):
    """Only take candidates clearing the fixed after-cost prediction hurdle."""
    return [r for r in rows if predict(r)>=HURDLE]


def main():
    """Train exclusively on original pairs and keep unseen-asset labels out of fitting."""
    last=date(PERIODS[-1])
    original=load_cycles(Path('cycle_data'))
    later=load_cycles(Path('cycle_data_later'),END,last)
    all_candles={p:original[p]+later[p] for p in PAIRS}
    training=list(candidates(all_candles))
    transfer=load_transfer(all_candles['BTCUSDT'],last)
    unseen=[r for r in candidates(transfer) if r['pair'] in UNSEEN]
    assert not {r['pair'] for r in training}.intersection(UNSEEN)
    frozen=fit(training_slice(training,TEST),.1)
    picks={cohort:{name:[] for name in ('cash','breakout','frozen','expanding','rolling_365')}
           for cohort in ('original','unseen')}
    quarters=[]
    for a,b in zip(PERIODS,PERIODS[1:]):
        start,end=date(a),date(b)
        broad=training_slice(training,start)
        recent=training_slice(training,start,rolling=True)
        long_fit,short_fit=fit(broad,.1),fit(recent,.1)
        slot={'quarter_start':a,'end_exclusive':b,'training_samples_expanding':len(broad),
              'training_samples_rolling':len(recent)}
        for label,rows in [('original',training),('unseen',unseen)]:
            ready=between(rows,start,end)
            choices={'cash':[],'breakout':[r for r in ready if r['breakout']],
                     'frozen':collect(ready,frozen),'expanding':collect(ready,long_fit),
                     'rolling_365':collect(ready,short_fit)}
            slot[label]={name:metrics(trades) for name,trades in choices.items()}
            for name,trades in choices.items():
                picks[label][name].extend(trades)
        quarters.append(slot)
    summaries={}
    for label,methods in picks.items():
        summaries[label]={}
        for name,trades in methods.items():
            summaries[label][name]=dict(**metrics(trades),positive_stress_quarters=sum(
                q[label][name]['stressed']['net_usdt']>0 for q in quarters))
    output={'unseen_pairs':UNSEEN,'unseen_added_candles':sum(len(transfer[p]) for p in UNSEEN),
            'known_pairs':PAIRS,'quarters':quarters,'overall':summaries,
            'selection':'all variants fixed before evaluation; none selected on unseen data'}
    Path('retraining_report.json').write_text(json.dumps(output,indent=2)+'\n')
    print(json.dumps(summaries,indent=2))


if __name__=='__main__':
    main()
