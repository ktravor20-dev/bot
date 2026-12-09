"""Read public Spot order books and journal theoretical fills, never exchange orders."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timezone
from decimal import Decimal, localcontext
from hashlib import sha256
import json
import math
from pathlib import Path
import sqlite3
import time
from urllib.parse import urlencode
from urllib.request import urlopen

from net_return import BAR, DAY, HURDLE, UNIVERSE, at_close, before, date, fit, make_samples
from research import URL

DEPTH = URL.rsplit('/',1)[0] + '/depth'
MAX_AGE_MS = 5000
ENTRY_WINDOW_MS = 5 * 60 * 1000
FEE = Decimal('0.001')
SIZE = Decimal('20')
CAP_SPREAD_BPS = Decimal('20')
SHADOW_BUFFER = Decimal('0.0005')
BOOK_RETENTION_MS = 30 * DAY


def now_ms():
    """Return wall-clock time for the local receipt timestamp."""
    return time.time_ns() // 1000000


def number(value):
    """Reject negative, zero and non-finite prices and sizes."""
    result = Decimal(str(value))
    if not result.is_finite() or result <= 0:
        raise ValueError('invalid price or size')
    return result


def get(url, params):
    """Only use the two public market-data URLs; reject slow responses."""
    if url not in (DEPTH,URL):
        raise ValueError('not a public endpoint used by this simulation')
    start = time.monotonic()
    with urlopen(url+'?'+urlencode(params),timeout=8) as r:
        payload=json.load(r)
    if time.monotonic()-start > MAX_AGE_MS/1000:
        raise ValueError('slow market data response')
    at=now_ms()
    return at,payload


def normalize(book):
    """Return ordered usable depth and spread; reject crossed books."""
    bids=[tuple(map(number,x)) for x in book['bids']]
    asks=[tuple(map(number,x)) for x in book['asks']]
    if not bids or not asks or bids[0][0]>=asks[0][0]:
        raise ValueError('empty or crossed book')
    if (any(a[0]<=b[0] for a,b in zip(bids,bids[1:])) or
        any(a[0]>=b[0] for a,b in zip(asks,asks[1:]))):
        raise ValueError('unordered price levels')
    spread=(asks[0][0]-bids[0][0])*20000/(asks[0][0]+bids[0][0])
    return bids,asks,spread


def buy(asks, quote_budget):
    """Walk asks with a fee-inclusive quote budget and no partial simulated entries."""
    cash=quote_budget/(1+FEE)
    remaining=cash/(1+SHADOW_BUFFER)
    quantity=Decimal(0)
    for price,size in asks:
        available=price*size
        if available>=remaining:
            return quantity+remaining/price, quote_budget-cash
        quantity+=size
        remaining-=available
    raise ValueError('not enough ask depth')


def sell(bids, quantity):
    """Walk bids for the exact remaining size; never assume invisible liquidity."""
    gross=Decimal(0)
    remaining=quantity
    for price,size in bids:
        if size>=remaining:
            gross+=remaining*price
            gross*=1-SHADOW_BUFFER
            fee=gross*FEE
            return gross-fee,fee
        gross+=size*price
        remaining-=size
    raise ValueError('not enough bid depth')


def connect(path):
    """Open only a separate explicitly named simulation database."""
    if path.resolve().name.lower() in ('trading.db','trading.sqlite'):
        raise ValueError('use a separate simulation database')
    connection=sqlite3.connect(path,timeout=10)
    with connection:
        connection.executescript("""
          CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY,value TEXT NOT NULL);
          CREATE TABLE IF NOT EXISTS books (
            pair TEXT NOT NULL, at_ms INTEGER NOT NULL, update_id TEXT NOT NULL,
            spread_bps TEXT NOT NULL, book TEXT NOT NULL, PRIMARY KEY(pair,at_ms));
          CREATE INDEX IF NOT EXISTS books_receipt ON books(at_ms);
          CREATE TABLE IF NOT EXISTS decisions (
            pair TEXT NOT NULL, window_ms INTEGER NOT NULL, at_ms INTEGER NOT NULL,
            result TEXT NOT NULL, score REAL, detail TEXT, PRIMARY KEY(pair,window_ms));
          CREATE TABLE IF NOT EXISTS trades (
            pair TEXT NOT NULL, window_ms INTEGER NOT NULL, opened_ms INTEGER NOT NULL,
            due_ms INTEGER NOT NULL, quantity TEXT NOT NULL, entry_cost TEXT NOT NULL,
            entry_fee TEXT NOT NULL, closed_ms INTEGER, proceeds TEXT, exit_fee TEXT,
            net TEXT, PRIMARY KEY(pair,window_ms));
          CREATE TABLE IF NOT EXISTS errors (
            at_ms INTEGER, pair TEXT, stage TEXT, detail TEXT);
        """)
    return connection


def record_book(db,pair,at,book):
    """Store the received public snapshot, not an exchange execution record."""
    _,_,spread=normalize(book)
    db.execute('INSERT OR IGNORE INTO books VALUES (?,?,?,?,?)',
               (pair,at,str(book['lastUpdateId']),str(spread),json.dumps(book)))


def score_history(rows, window, score):
    """Reject incomplete history and score the just-completed UTC day."""
    data=[(r[0],float(r[4]),float(r[5])) for r in rows if int(r[0])<window]
    data=data[-186:]
    if [x[0] for x in data]!=list(range(window-186*BAR,window,BAR)):
        raise ValueError('incomplete closed-candle sequence')
    if any(not math.isfinite(x[1]) or not math.isfinite(x[2]) or x[1]<=0 or x[2]<0 for x in data):
        raise ValueError('invalid candle')
    x,_,_=at_close([r[1] for r in data],[r[2] for r in data],len(data))
    estimate=score({'x':x})
    if not math.isfinite(estimate):
        raise ValueError('invalid model score')
    return estimate


def apply_book(db,pair,at,book,current,window=None,estimate=None):
    """Close due shadow inventory, then optionally record one decision per day."""
    if not 0<=current-at<=MAX_AGE_MS:
        raise ValueError('stale locally received snapshot')
    bids,asks,spread=normalize(book)
    db.execute('BEGIN IMMEDIATE')
    with db, localcontext() as ctx:
        ctx.prec=40
        record_book(db,pair,at,book)
        due=db.execute("""SELECT window_ms,quantity,entry_cost FROM trades
                   WHERE pair=? AND due_ms<=? AND closed_ms IS NULL""",(pair,at)).fetchall()
        for key,qty,cost in due:
            try:
                proceeds,fee=sell(bids,number(qty))
            except ValueError as e:
                db.execute('INSERT INTO errors VALUES (?,?,?,?)',(at,pair,'exit',str(e)))
                continue
            db.execute("""UPDATE trades SET closed_ms=?,proceeds=?,exit_fee=?,net=?
                       WHERE pair=? AND window_ms=?""",
                       (at,str(proceeds),str(fee),str(proceeds-number(cost)),pair,key))
        if estimate is None or not 0<=at-window<=ENTRY_WINDOW_MS:
            return
        if db.execute('SELECT 1 FROM decisions WHERE pair=? AND window_ms=?',(pair,window)).fetchone():
            return
        if estimate < HURDLE:
            decision,why='SKIP','predicted net return below fixed hurdle'
        elif spread>CAP_SPREAD_BPS:
            decision,why='SKIP','spread above cap'
        elif db.execute('SELECT 1 FROM trades WHERE pair=? AND closed_ms IS NULL',(pair,)).fetchone():
            decision,why='SKIP','unclosed simulated position'
        else:
            try:
                qty,fee=buy(asks,SIZE)
                db.execute('INSERT INTO trades VALUES (?,?,?,?,?,?,?,NULL,NULL,NULL,NULL)',
                           (pair,window,at,window+DAY,str(qty),str(SIZE),str(fee)))
                decision,why='OPEN_SIMULATED','book-depth fill plus configured fees and buffer'
            except ValueError as e:
                decision,why='SKIP',str(e)
        db.execute('INSERT INTO decisions VALUES (?,?,?,?,?,?)',(pair,window,at,decision,estimate,why))


def load_model(folder):
    """Reproduce the frozen research configuration, without using holdout labels."""
    rows=[]
    digest=sha256(b'net-return-ridge-0.1-hurdle-0.001-2025-frozen-v1')
    digest.update(Path(__file__).read_bytes())
    digest.update(Path(__file__).with_name('net_return.py').read_bytes())
    for pair in UNIVERSE:
        raw=(folder/(pair+'.jsonl')).read_bytes()
        digest.update(raw)
        candles=[json.loads(line) for line in raw.splitlines()]
        expected=list(range(date('2022-01-01'),date('2025-12-01'),BAR))
        if [r[0] for r in candles]!=expected:
            raise ValueError(f'{pair}: mismatched training data')
        rows.extend(make_samples(pair,candles))
    return digest.hexdigest(),fit(before(rows,date('2025-01-01')),.1)


def iso(ms):
    """Format a receipt timestamp without pretending it is exchange time."""
    return datetime.fromtimestamp(ms/1000,timezone.utc).isoformat() if ms else None


def tick(db,model,pairs):
    """Poll markets in parallel, write the journal sequentially, and record failures."""
    def read(pair):
        clock=now_ms()
        midnight=clock-clock%DAY
        estimate=None
        feature_error=None
        if model is not None and clock-midnight<=ENTRY_WINDOW_MS:
            try:
                _,candles=get(URL,dict(symbol=pair,interval='4h',limit=190))
                estimate=score_history(candles,midnight,model)
            except (OSError,ValueError,KeyError,IndexError,TypeError) as e:
                feature_error=str(e)
        try:
            at,book=get(DEPTH,dict(symbol=pair,limit=20))
            return pair,at,book,midnight,estimate,feature_error
        except (OSError,ValueError,KeyError,IndexError,TypeError) as e:
            return pair,now_ms(),None,midnight,None,str(e)
    count=0
    with ThreadPoolExecutor(max_workers=min(6,len(pairs))) as pool:
        futures=[pool.submit(read,pair) for pair in pairs]
        from concurrent.futures import as_completed
        for future in as_completed(futures):
            pair,at,book,window,estimate,error=future.result()
            if book is not None:
                try:
                    if model is None:
                        if not 0<=now_ms()-at<=MAX_AGE_MS:
                            raise ValueError('stale locally received snapshot')
                        with db:
                            record_book(db,pair,at,book)
                    else:
                        apply_book(db,pair,at,book,now_ms(),window,estimate)
                    count+=1
                except (ArithmeticError,ValueError,KeyError,IndexError,TypeError) as e:
                    error=str(e)
            if error:
                with db:
                    db.execute('INSERT INTO errors VALUES (?,?,?,?)',(at,pair,'data',error))
    with db:
        stamp=now_ms()
        db.execute('INSERT OR REPLACE INTO meta VALUES (?,?)',('heartbeat',str(stamp)))
        db.execute('DELETE FROM books WHERE at_ms<?',(stamp-BOOK_RETENTION_MS,))
    return count


def status(db, hours=24):
    """Summarize local journal health, realized P&L, and still-open simulated exposure."""
    cutoff=now_ms()-hours*3600000
    last=db.execute("SELECT value FROM meta WHERE key='heartbeat'").fetchone()
    marks={pair:iso(stamp) for pair,stamp in db.execute(
        'SELECT pair,max(at_ms) FROM books GROUP BY pair')}
    realized=[(Decimal(net),Decimal(ef)+Decimal(xf)) for net,ef,xf in db.execute(
        'SELECT net,entry_fee,exit_fee FROM trades WHERE closed_ms>=?',(cutoff,))]
    count=lambda table,col:db.execute(f'SELECT count(*) FROM {table} WHERE {col}>=?',(cutoff,)).fetchone()[0]
    opened=[Decimal(cost) for cost, in db.execute('SELECT entry_cost FROM trades WHERE closed_ms IS NULL')]
    peak=equity=Decimal(1000)
    drawdown=Decimal(0)
    for net, in db.execute('SELECT net FROM trades WHERE closed_ms IS NOT NULL ORDER BY closed_ms,pair'):
        equity+=Decimal(net)
        peak=max(peak,equity)
        drawdown=max(drawdown,(peak-equity)/peak*100)
    return dict(mode='SIMULATION_ONLY',closed_equity_drawdown_pct=str(round(drawdown,4)),
                heartbeat=iso(int(last[0])) if last else None,
                latest_book_receipt_by_pair=marks,lookback_hours=hours,books=count('books','at_ms'),
                errors=count('errors','at_ms'),decisions=count('decisions','at_ms'),
                open_simulated=len(opened),closed_simulated=len(realized),
                open_notional_usdt=str(sum(opened,Decimal(0))),
                realized_net_usdt=str(sum((v for v,_ in realized),Decimal(0))),
                simulated_closed_fees_usdt=str(sum((f for _,f in realized),Decimal(0))))


def main():
    """Run a one-shot probe, persistent local loop, or report-only read."""
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('command',choices=('probe','run','report'))
    p.add_argument('--db',type=Path,default=Path('shadow.sqlite'))
    p.add_argument('--training',type=Path,default=Path('broader'))
    p.add_argument('--pairs',nargs='+',choices=UNIVERSE,default=UNIVERSE)
    p.add_argument('--interval',type=int,default=60)
    p.add_argument('--hours',type=int,default=24)
    a=p.parse_args()
    pairs=tuple(dict.fromkeys(a.pairs))
    if a.interval<30 or a.hours<1:
        p.error('use at least a 30-second interval and a 1-hour report window')
    if a.command=='report':
        with closing(sqlite3.connect(a.db.resolve().as_uri()+'?mode=ro',uri=True)) as db:
            print(json.dumps(status(db,a.hours),indent=2))
        return 0
    with closing(connect(a.db)) as db:
        if a.command=='probe':
            count=tick(db,None,pairs)
            print(json.dumps(status(db,a.hours),indent=2))
            return int(count!=len(pairs))
        tag,model=load_model(a.training)
        open_pairs={p for p, in db.execute('SELECT pair FROM trades WHERE closed_ms IS NULL')}
        if not open_pairs.issubset(pairs):
            raise SystemExit('include every pair with an open simulated position')
        with db:
            db.execute("INSERT OR IGNORE INTO meta VALUES ('model_fingerprint',?)",(tag,))
            if db.execute("SELECT value FROM meta WHERE key='model_fingerprint'").fetchone()[0]!=tag:
                raise SystemExit('use a fresh database for any changed frozen research configuration')
        while True:
            tick(db,model,pairs)
            print(json.dumps(status(db,a.hours)),flush=True)
            time.sleep(a.interval)


if __name__=='__main__':
    raise SystemExit(main())
