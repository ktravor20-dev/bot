"""Separate market-cycle test; public candles only, no exchange orders."""
import json
from math import isfinite
from pathlib import Path
from statistics import mean, pstdev

from net_return import date, before, between, fit
from research import replay

PAIRS=('BTCUSDT','ETHUSDT','ADAUSDT','XRPUSDT','BNBUSDT')
DAY=86400000
HURDLE=.001
START,END=date('2018-07-01'),date('2022-01-01')
VAL,TEST=date('2020-01-01'),date('2021-01-01')
COST=(1-.0005)*(1-.001)/((1+.0005)*(1+.001))
STRESS=(1-.0015)*(1-.001)/((1+.0015)*(1+.001))/COST


def load_cycles(folder,start=START,end=END):
    """Require complete, aligned UTC days and sane OHLCV."""
    data={}
    for pair in PAIRS:
        candles=[json.loads(x) for x in (folder/(pair+'.jsonl')).read_text().splitlines()]
        if [r[0] for r in candles]!=list(range(start,end,DAY)):
            raise ValueError(f'{pair}: inconsistent dates')
        for _,o,h,l,c,v in candles:
            if (not all(isfinite(x) for x in (o,h,l,c,v)) or
                    not 0<l<=min(o,c)<=max(o,c)<=h or v<0):
                raise ValueError(f'{pair}: invalid candle')
        data[pair]=candles
    return data


def at_decision(candles,btc,i):
    """Use only bars before the decision boundary, for replay and simulation."""
    closes=[r[4] for r in candles[:i]]
    j=i-1
    c=closes[j]
    changes=[closes[k]/closes[k-1]-1 for k in range(j-13,j+1)]
    directional=sum(abs(r) for r in changes)
    strength=sum(max(0,r) for r in changes)/directional if directional else .5
    high_prior=max(r[2] for r in candles[j-20:j])
    long_ma=mean(closes[i-50:i])
    btc_ma=mean(r[4] for r in btc[i-100:i])
    market=btc[j][4]/btc_ma-1
    prior_vol=mean(r[5] for r in candles[j-30:j])
    range_mean=mean((r[2]-r[3])/r[4] for r in candles[j-20:j])
    one,week,month=(c/closes[j-n]-1 for n in (1,7,30))
    x=[one,week,month,pstdev(changes),strength,c/long_ma-1,
       c/high_prior-1,market,candles[j][5]/max(prior_vol,1e-10)-1,
       ((candles[j][2]-candles[j][3])/c)/max(range_mean,1e-10)-1]
    return dict(x=x,regime=market>0,breakout=market>0 and c>high_prior,
                pullback=market>0 and c>long_ma and one<0 and strength<.45)


def candidates(data):
    """Build features from the close before entry; exit at the following UTC open."""
    btc=data['BTCUSDT']
    for pair,candles in data.items():
        for i in range(101,len(candles)-1):
            yield dict(pair=pair,entry=candles[i][0],exit=candles[i+1][0],
                       net=candles[i+1][1]/candles[i][1]*COST-1,
                       **at_decision(candles,btc,i))

def stumps(rows):
    """Fit a small boosted regression model on fixed training quantiles."""
    y=[row['net'] for row in rows]
    center=mean(y)
    pred=[center]*len(rows)
    splits=[]
    for j,col in enumerate(zip(*(r['x'] for r in rows))):
        vals=sorted(col)
        for q in (1,2,3,4):
            split=vals[len(vals)*q//5]
            left=[i for i,r in enumerate(rows) if r['x'][j]<=split]
            if len(left)<30 or len(rows)-len(left)<30:
                continue
            splits.append((j,split,left))
    model=[]
    for _ in range(24):
        res=[v-p for v,p in zip(y,pred)]
        total=sum(res)
        best=None
        for j,s,left in splits:
            a=sum(res[i] for i in left)
            l,r=len(left),len(rows)-len(left)
            b=total-a
            gain=a*a/l+b*b/r
            if best is None or gain>best[0]:
                best=(gain,j,s,a/l,b/r)
        if best is None:
            break
        _,j,s,l,r=best
        l,r=.075*l,.075*r
        model.append((j,s,l,r))
        pred=[p+(l if row['x'][j]<=s else r) for p,row in zip(pred,rows)]
    return lambda row:center+sum(l if row['x'][j]<=s else r for j,s,l,r in model)


def rules(training):
    """Freeze a simple rule set and two independently trained predictors."""
    linear=fit(training,.1)
    nonlinear=stumps(training)
    return {'cash':lambda r:False,'daily_buy':lambda r:True,
            'bull_regime':lambda r:r['regime'],'breakout_20d':lambda r:r['breakout'],
            'pullback':lambda r:r['pullback'],
            'ridge_net_return':lambda r:linear(r)>=HURDLE,
            'boosted_net_return':lambda r:nonlinear(r)>=HURDLE}


def evaluate(rows, methods):
    """Replay identical chosen trades at standard and stressed costs."""
    result={}
    for name,choose in methods.items():
        picked=[r for r in rows if choose(r)]
        result[name]={'standard':replay(picked,lambda r:True),
                      'stress':replay([dict(r,net=(1+r['net'])*STRESS-1) for r in picked],lambda r:True)}
    return result


def basket(data, start, end):
    """Benchmark fixed 2% per pair bought once, keeping 90% in cash."""
    balances=[]
    for t in range(start,end,DAY):
        equity=900.
        for candles in data.values():
            init=candles[(start-START)//DAY][1]
            marked=candles[(t-START)//DAY][4]
            equity+=20.*marked/init*COST
        balances.append(equity)
    peak,dd=1000.,0.
    for v in balances:
        peak=max(peak,v)
        dd=max(dd,(peak-v)/peak)
    return dict(net_usdt=round(balances[-1]-1000,2),marked_drawdown_pct=round(dd*100,2))


def main():
    """Choose only on 2020 and evaluate on all of 2021 after the freeze."""
    data=load_cycles(Path('cycle_data'))
    rows=list(candidates(data))
    val=between(rows,VAL,TEST)
    validation=evaluate(val,rules(before(rows,VAL)))
    rank=lambda k:validation[k]['stress']['net_usdt']
    winner=max(validation,key=rank)
    holdout=between(rows,TEST,END)
    ms=rules(before(rows,TEST))
    test=evaluate(holdout,ms)
    chosen=[r for r in holdout if ms[winner](r)]
    quarters={q:replay([r for r in chosen if a<=r['entry']<b],lambda r:True)
              for q,a,b in zip(('Q1','Q2','Q3','Q4'),
                              map(date,('2021-01-01','2021-04-01','2021-07-01','2021-10-01')),
                              map(date,('2021-04-01','2021-07-01','2021-10-01','2022-01-01')))}
    report=dict(candles={p:len(v) for p,v in data.items()},
                candidate_rows_2021=len(holdout),validation_2020=validation,
                selected_on_2020=winner,holdout_2021=test,
                basket_hold_2021=basket(data,TEST,END),selected_quarters_2021=quarters)
    later_path=Path('cycle_data_later')
    if later_path.exists():
        until=date('2025-12-01')
        additional=load_cycles(later_path,END,until)
        combined={p:data[p]+additional[p] for p in PAIRS}
        extended=list(candidates(combined))
        report['later_candles']={p:len(v) for p,v in additional.items()}
        report['later_same_frozen_policy']={}
        for a,b in zip(('2022-01-01','2023-01-01','2024-01-01','2025-01-01'),
                       ('2023-01-01','2024-01-01','2025-01-01','2025-12-01')):
            comparison=evaluate(between(extended,date(a),date(b)),{winner:ms[winner]})
            comparison['basket_hold']=basket(combined,date(a),date(b))
            report['later_same_frozen_policy'][a]=comparison
    Path('cycle_report.json').write_text(json.dumps(report,indent=2)+'\n')
    print(json.dumps(report,indent=2))


if __name__=='__main__':
    main()
