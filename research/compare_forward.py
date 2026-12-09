"""Pairwise public-book simulation. It has no keys, orders, or live trading mode."""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import closing
from decimal import Decimal
from hashlib import sha256
import json
from math import isfinite
from pathlib import Path
import sqlite3
import time

from cycle_research import DAY, END, HURDLE, PAIRS, at_decision, candidates, load_cycles
from net_return import before, date, fit
from forward import (BOOK_RETENTION_MS, CAP_SPREAD_BPS, DEPTH, ENTRY_WINDOW_MS,
                     MAX_AGE_MS, SIZE, URL, buy, get, iso, normalize, now_ms, sell)

ARMS=('breakout','ridge')
MIN_VALIDATION_DAYS=30
MIN_VALIDATION_FILLS=30


def connect(path):
    """Use a dedicated journal; never change the earlier bot or simulation DB."""
    if not path.name.startswith('comparison_') or path.suffix!='.sqlite':
        raise ValueError('use a dedicated comparison_*.sqlite database')
    c=sqlite3.connect(path,timeout=10)
    with c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY,value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS depths(pair TEXT, at_ms INTEGER, spread TEXT, data TEXT, PRIMARY KEY(pair,at_ms));
        CREATE INDEX IF NOT EXISTS depth_age ON depths(at_ms);
        CREATE TABLE IF NOT EXISTS decisions(pair TEXT, day INTEGER, arm TEXT, at_ms INTEGER, outcome TEXT,
          score REAL, PRIMARY KEY(pair,day,arm));
        CREATE TABLE IF NOT EXISTS fills(pair TEXT, day INTEGER, arm TEXT, entry_at INTEGER, qty TEXT,
          entry_fee TEXT, closed_at INTEGER, exit_fee TEXT, pnl TEXT, PRIMARY KEY(pair,day,arm));
        CREATE TABLE IF NOT EXISTS errors(at_ms INTEGER, pair TEXT, reason TEXT);
        """)
    return c


def candles(raw, day):
    """Validate the same closed UTC candle grid for every pair and BTC."""
    count=101
    subset=[r for r in raw if int(r[0])<day][-count:]
    if [int(r[0]) for r in subset]!=list(range(day-count*DAY,day,DAY)):
        raise ValueError('missing daily candles')
    if any(int(r[6])!=int(r[0])+DAY-1 for r in subset):
        raise ValueError('day close mismatch')
    data=[(int(r[0]),*map(float,r[1:6])) for r in subset]
    if any(not all(isfinite(v) for v in (o,h,l,c,v)) or not 0<l<=min(o,c)<=max(o,c)<=h or v<0
           for _,o,h,l,c,v in data):
        raise ValueError('invalid OHLCV')
    return data


def arms(pair_data, btc_data, model):
    """Use the same feature calculation as the historical experiment."""
    row=at_decision(pair_data,btc_data,len(pair_data))
    predicted=model(row)
    if not isfinite(predicted):
        raise ValueError('invalid model score')
    return {'breakout':(row['breakout'],None),'ridge':(predicted>=HURDLE,predicted)}


def apply_pair(c,pair,stamp,book,current,day=None,choices=None,probe=False):
    """Write both arms for a pair in one transaction with an identical book snapshot."""
    if not 0<=current-stamp<=MAX_AGE_MS:
        raise ValueError('stale local book receipt')
    bids,asks,spread=normalize(book)
    c.execute('BEGIN IMMEDIATE')
    with c:
        c.execute('INSERT OR IGNORE INTO depths VALUES (?,?,?,?)',(pair,stamp,str(spread),json.dumps(book)))
        if probe:
            return
        for arm,opened,qty in c.execute(
            'SELECT arm,day,qty FROM fills WHERE pair=? AND closed_at IS NULL AND day+?<=?',
            (pair,DAY,stamp)).fetchall():
            try:
                proceeds,fee=sell(bids,Decimal(qty))
            except ValueError as e:
                c.execute('INSERT INTO errors VALUES (?,?,?)',(stamp,pair,f'{arm} exit: {e}'))
                continue
            c.execute('UPDATE fills SET closed_at=?,exit_fee=?,pnl=? WHERE pair=? AND day=? AND arm=?',
                      (stamp,str(fee),str(proceeds-SIZE),pair,opened,arm))
        if choices is None or not 0<=stamp-day<=ENTRY_WINDOW_MS:
            return
        if set(choices)!=set(ARMS):
            raise ValueError('must evaluate both arms')
        if c.execute('SELECT 1 FROM decisions WHERE pair=? AND day=?',(pair,day)).fetchone():
            return
        for arm,(take,score) in choices.items():
            if not take:
                outcome='SKIP_RULE'
            elif spread>CAP_SPREAD_BPS:
                outcome='SKIP_SPREAD'
            elif c.execute('SELECT 1 FROM fills WHERE pair=? AND arm=? AND closed_at IS NULL',(pair,arm)).fetchone():
                outcome='SKIP_OPEN'
            else:
                try:
                    qty,fee=buy(asks,SIZE)
                    c.execute('INSERT INTO fills VALUES (?,?,?,?,?,?,NULL,NULL,NULL)',
                              (pair,day,arm,stamp,str(qty),str(fee)))
                    outcome='OPEN_SIMULATED'
                except ValueError:
                    outcome='SKIP_DEPTH'
            c.execute('INSERT INTO decisions VALUES (?,?,?,?,?,?)',(pair,day,arm,stamp,outcome,score))


def model_at_start(folder):
    """Train the expanding model through November 2025 and freeze it for forward comparison."""
    last=date('2025-12-01')
    old=load_cycles(folder/'cycle_data')
    newer=load_cycles(folder/'cycle_data_later',END,last)
    corpus=list(candidates({p:old[p]+newer[p] for p in PAIRS}))
    model=fit(before(corpus,last),.1)
    sig=sha256(b'paired-breakout-vs-expanding-ridge-fixed-2025-12-v1')
    for name in ('compare_forward.py','cycle_research.py','forward.py','net_return.py'):
        sig.update(Path(__file__).with_name(name).read_bytes())
    for name in ('cycle_data','cycle_data_later'):
        for p in PAIRS:
            sig.update((folder/name/(p+'.jsonl')).read_bytes())
    return sig.hexdigest(),model


def tick(c,model):
    """Log a pass of snapshots even when market data is unavailable."""
    start=now_ms()
    day=start-start%DAY
    decision_time=model is not None and start-day<=ENTRY_WINDOW_MS
    with ThreadPoolExecutor(max_workers=5) as pool:
        daily={}
        if decision_time:
            futures={pool.submit(get,URL,dict(symbol=p,interval='1d',limit=103)):p for p in PAIRS}
            for f in as_completed(futures):
                p=futures[f]
                try:
                    daily[p]=candles(f.result()[1],day)
                except (OSError,ValueError,KeyError,TypeError,IndexError) as e:
                    with c:
                        c.execute('INSERT INTO errors VALUES (?,?,?)',(now_ms(),p,str(e)))
        count=0
        futures={pool.submit(get,DEPTH,dict(symbol=p,limit=20)):p for p in PAIRS}
        for f in as_completed(futures):
            p=futures[f]
            try:
                at,book=f.result()
                choice=arms(daily[p],daily['BTCUSDT'],model) if p in daily and 'BTCUSDT' in daily else None
                apply_pair(c,p,at,book,now_ms(),day,choice,probe=model is None)
                count+=1
            except (ArithmeticError,OSError,ValueError,KeyError,TypeError,IndexError) as e:
                with c:
                    c.execute('INSERT INTO errors VALUES (?,?,?)',(now_ms(),p,str(e)))
    with c:
        stamp=now_ms()
        c.execute("INSERT OR REPLACE INTO settings VALUES ('heartbeat',?)",(str(stamp),))
        c.execute('DELETE FROM depths WHERE at_ms<?',(stamp-BOOK_RETENTION_MS,))
    return count


def report(c):
    """Expose a read-only summary with explicit sample size and heartbeat."""
    info=dict(c.execute('SELECT key,value FROM settings'))
    result={}
    cutoff=now_ms()-DAY
    first=info.get('activated_at')
    days=max(0,(now_ms()-int(first))//DAY) if first else 0
    for arm in ARMS:
        ledger=[(Decimal(p),Decimal(i)+Decimal(x),when) for p,i,x,when in c.execute(
            'SELECT pnl,entry_fee,exit_fee,closed_at FROM fills WHERE arm=? AND closed_at IS NOT NULL ORDER BY closed_at,pair',(arm,))]
        equity=peak=Decimal(1000)
        dd=Decimal(0)
        for pnl,_,_ in ledger:
            equity+=pnl
            peak=max(peak,equity)
            dd=max(dd,(peak-equity)/peak*100)
        result[arm]=dict(closed=len(ledger),closed_24h=sum(w>=cutoff for _,_,w in ledger),
                         simulated_net_usdt=str(sum((p for p,_,_ in ledger),Decimal(0))),
                         simulated_net_24h_usdt=str(sum((p for p,_,w in ledger if w>=cutoff),Decimal(0))),
                         fees_usdt=str(sum((f for _,f,_ in ledger),Decimal(0))),
                         closed_drawdown_pct=str(round(dd,4)),
                         open=c.execute('SELECT count(*) FROM fills WHERE arm=? AND closed_at IS NULL',(arm,)).fetchone()[0])
    return dict(mode='SIMULATION_ONLY',activated_at=iso(int(first)) if first else None,
                heartbeat=iso(int(info['heartbeat'])) if 'heartbeat' in info else None,
                latest_book_by_pair={p:iso(t) for p,t in c.execute('SELECT pair,max(at_ms) FROM depths GROUP BY pair')},
                errors_24h=c.execute('SELECT count(*) FROM errors WHERE at_ms>=?',(cutoff,)).fetchone()[0],
                elapsed_days=days, arms=result,
                sample_floor_met=days>=MIN_VALIDATION_DAYS and all(v['closed']>=MIN_VALIDATION_FILLS for v in result.values()))


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('action',choices=('probe','run','report'))
    p.add_argument('--db',type=Path,default=Path('comparison_shadow.sqlite'))
    p.add_argument('--data',type=Path,default=Path('.'))
    p.add_argument('--interval',type=int,default=60)
    a=p.parse_args()
    if a.interval<30:
        p.error('interval must be at least 30 seconds')
    if a.action=='report':
        with closing(sqlite3.connect(a.db.resolve().as_uri()+'?mode=ro',uri=True)) as c:
            print(json.dumps(report(c),indent=2))
        return 0
    with closing(connect(a.db)) as c:
        if a.action=='probe':
            count=tick(c,None)
            print(json.dumps(report(c),indent=2))
            return int(count!=len(PAIRS))
        sig,model=model_at_start(a.data)
        with c:
            c.execute("INSERT OR IGNORE INTO settings VALUES ('fingerprint',?)",(sig,))
            if c.execute("SELECT value FROM settings WHERE key='fingerprint'").fetchone()[0]!=sig:
                raise SystemExit('use a new comparison journal for changed strategy code or training inputs')
            c.execute("INSERT OR IGNORE INTO settings VALUES ('activated_at',?)",(str(now_ms()),))
        while True:
            tick(c,model)
            print(json.dumps(report(c)),flush=True)
            time.sleep(a.interval)


if __name__=='__main__':
    raise SystemExit(main())
