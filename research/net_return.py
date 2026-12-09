"""Estimate after-cost daily return and compare it with cash on a frozen test."""
from collections import defaultdict
from datetime import datetime, timezone
import json
from math import isfinite
from pathlib import Path
from statistics import mean, pstdev

from research import replay

BAR = 14_400_000
DAY = BAR * 6
FEE, SLIP = .001, .0005
UNIVERSE = ('BTCUSDT','ETHUSDT','SOLUSDT','ADAUSDT','XRPUSDT','BNBUSDT')
LAMBDAS = (.001, .01, .1, 1.)
HURDLE = .001


def date(value):
    """Convert a specified UTC date to milliseconds."""
    return int(datetime.fromisoformat(value).replace(tzinfo=timezone.utc).timestamp()*1000)


def at_close(closes,volumes,i):
    """Features at entry bar i, built from earlier completed bars only."""
    j=i-1
    returns=[closes[j]/closes[j-k]-1 for k in (6,18,42,180)]
    volatility=pstdev(closes[k]/closes[k-6]-1 for k in range(j-36,j+1,6))
    ma=mean(closes[j-179:j+1])
    prev_ma=mean(closes[j-185:j-5]) if j>=185 else ma
    volume=sum(volumes[i-6:i])/max(mean(
        sum(volumes[k-6:k]) for k in range(i-42,i,6)),1e-12)-1
    return returns+[volatility,closes[j]/ma-1,volume],closes[j]>ma>prev_ma,returns[2]>0


def make_samples(pair, candles):
    """Observe through the previous 4h close only and simulate the following UTC day."""
    close=[r[2] for r in candles]
    volume=[r[3] for r in candles]
    for i in range(181,len(candles)-6):
        if candles[i][0]%DAY:
            continue
        entry,finish=candles[i],candles[i+6]
        x,trend,momentum=at_close(close,volume,i)
        net=(finish[1]/entry[1])*(1-SLIP)*(1-FEE)/((1+SLIP)*(1+FEE))-1
        yield dict(pair=pair,entry=entry[0],exit=finish[0],net=net,x=x,
                   trend=trend,momentum=momentum)


def solve(matrix, vector):
    """Solve the small regularized normal equation by pivoted elimination."""
    a = [row[:] + [v] for row,v in zip(matrix,vector)]
    n = len(a)
    for i in range(n):
        p = max(range(i,n),key=lambda j:abs(a[j][i]))
        a[i],a[p] = a[p],a[i]
        d = a[i][i]
        a[i] = [v/d for v in a[i]]
        for j in range(n):
            if j != i:
                f = a[j][i]
                a[j] = [v-f*u for v,u in zip(a[j],a[i])]
    return [row[-1] for row in a]


def fit(rows, penalty):
    """Fit ridge regression to net returns, scaling from the training set only."""
    columns = list(zip(*(r['x'] for r in rows)))
    center = [mean(c) for c in columns]
    scale = [max(pstdev(c),1e-9) for c in columns]
    def features(x):
        return [1.] + [(v-m)/s for v,m,s in zip(x,center,scale)]
    n = len(columns)+1
    xx = [[0.]*n for _ in range(n)]
    xy = [0.]*n
    for row in rows:
        x = features(row['x'])
        for j in range(n):
            xy[j] += x[j]*row['net']
            for k in range(n):
                xx[j][k] += x[j]*x[k]
    for j in range(1,n):
        xx[j][j] += penalty*len(rows)
    weights = solve(xx,xy)
    return lambda r:sum(a*b for a,b in zip(weights,features(r['x'])))


def before(rows, cutoff):
    """Exclude outcomes that could not yet have been known."""
    return [r for r in rows if r['exit']<cutoff]


def between(rows, start,end):
    """Use entries and exits entirely within the evaluation period."""
    return [r for r in rows if start<=r['entry']<end and r['exit']<=end]


def stressed(row):
    """Increase slippage by 10 bps per side without retuning decisions."""
    return dict(row,net=(1+row['net'])*(.9985/.9995)*(1.0005/1.0015)-1)


def main():
    """Select on 2023–24, freeze, then evaluate once on January–November 2025."""
    first,last = date('2022-01-01'),date('2025-12-01')
    source, rows = {}, []
    for pair in UNIVERSE:
        path = Path('broader')/(pair+'.jsonl')
        candles = [json.loads(line) for line in path.read_text().splitlines()]
        if [r[0] for r in candles] != list(range(first,last,BAR)) or any(
            not all(isfinite(v) for v in r[1:]) or min(r[1:3])<=0 or r[3]<0 for r in candles
        ):
            raise ValueError(f'{pair}: invalid data')
        source[pair] = len(candles)
        rows.extend(make_samples(pair,candles))
    bounds = [date(x) for x in ('2023-01-01','2024-01-01','2025-01-01')]
    checks = {}
    for p in LAMBDAS:
        reports=[]
        for a,b in zip(bounds,bounds[1:]):
            score=fit(before(rows,a),p)
            report=replay(between(rows,a,b),lambda r:score(r)>=HURDLE)
            reports.append(report)
        checks[p]=reports
    selected=max(LAMBDAS,key=lambda p:sum(r['net_usdt'] for r in checks[p]))
    validation_positive=all(r['net_usdt']>0 for r in checks[selected])
    frozen=fit(before(rows,bounds[-1]),selected)
    hold=between(rows,bounds[-1],last)
    choices={'cash':lambda r:False,'every_day':lambda r:True,
             'rising_30d_trend':lambda r:r['trend'],'positive_7d_momentum':lambda r:r['momentum'],
             'ridge_net_return':lambda r:frozen(r)>=HURDLE}
    result={}
    for k, choose in choices.items():
        picked=[r for r in hold if choose(r)]
        result[k]={'standard':replay(picked,lambda r:True),
                   'higher_slippage':replay([stressed(r) for r in picked],lambda r:True)}
        if k=='ridge_net_return':
            multiplier=(1+SLIP)*(1+FEE)/((1-SLIP)*(1-FEE))
            result[k]['same_trades_no_cost_diagnostic']=replay(
                [dict(r,net=(1+r['net'])*multiplier-1) for r in picked],lambda r:True)
            result[k]['test_months']={
                f'2025-{m:02d}':replay([r for r in picked if
                    datetime.fromtimestamp(r['entry']/1000,timezone.utc).month==m],lambda r:True)
                for m in range(1,12)
            }
    report=dict(candles_by_pair=source,candles_total=sum(source.values()),test_candidates=len(hold),
                selected_ridge_penalty=selected,validation_positive_in_both_years=validation_positive,
                validation_2023_2024=checks,holdout_jan_to_nov_2025=result,
                costs_bps_per_side={'fee':10,'standard_slippage':5,'stressed_slippage':15})
    Path('net_return_report.json').write_text(json.dumps(report,indent=2)+'\n')
    print(json.dumps({k:v for k,v in report.items() if k not in ('validation_2023_2024',)},indent=2))


if __name__=='__main__':
    main()
