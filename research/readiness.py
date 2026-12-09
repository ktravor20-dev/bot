"""Read-only quality gates for research simulation; never enables any order API."""
import argparse
from contextlib import closing
from decimal import Decimal
import json
from pathlib import Path
from random import Random
import sqlite3

from compare_forward import ARMS, DAY, PAIRS
from forward import SHADOW_BUFFER, SIZE, iso, now_ms

MIN_DAYS = 60
MIN_CLOSES = 30
MIN_COVERAGE = Decimal('.95')
MAX_HEARTBEAT_MS = 180_000
MAX_EXIT_DELAY_MS = 15 * 60_000
EXTRA_SLIP = Decimal('.001')
STRESS_BUFFER = SHADOW_BUFFER + EXTRA_SLIP


def stale(stamp, now, tolerance=MAX_HEARTBEAT_MS):
    """Treat missing, future and old timestamps as unhealthy."""
    return stamp is None or not 0 <= now-int(stamp) <= tolerance


def stressed_trade(net):
    """Reprice the same simulated decision with 10 extra bps per side."""
    ratio=(1-STRESS_BUFFER)/(1-SHADOW_BUFFER)*(1+SHADOW_BUFFER)/(1+STRESS_BUFFER)
    return (SIZE+Decimal(net))*ratio-SIZE


def block_lower(series):
    """A conservative descriptive check, resampling seven-day blocks."""
    if len(series)<14:
        return None
    gen=Random(7201)
    n=len(series)
    sums=[]
    for _ in range(800):
        sampled=[]
        while len(sampled)<n:
            i=gen.randrange(n-6)
            sampled.extend(series[i:i+7])
        sums.append(sum(sampled[:n],Decimal(0)))
    sums.sort()
    return sums[int(.05*(len(sums)-1))]


def money(value):
    """Round only for the report; gate on unrounded values."""
    return None if value is None else str(value.quantize(Decimal('.01')))


def review(db, now):
    """Read a consistent journal snapshot and summarize each arm separately."""
    info=dict(db.execute('SELECT key,value FROM settings'))
    activated=int(info['activated_at']) if 'activated_at' in info else None
    today=now-now%DAY
    first=(activated+DAY-1)//DAY*DAY if activated is not None else today
    last=today if now-today>=MAX_EXIT_DELAY_MS else today-DAY
    days=list(range(first,max(first,last),DAY))
    day_set=set(days)
    expected=len(days)*len(PAIRS)
    indexed={}
    for pair,day,arm in db.execute('SELECT pair,day,arm FROM decisions'):
        if day in day_set and pair in PAIRS and arm in ARMS:
            indexed.setdefault((pair,day),set()).add(arm)
    paired=sum(arms==set(ARMS) for arms in indexed.values())
    coverage=Decimal(paired)/expected if expected else Decimal(0)
    books={p:stamp for p,stamp in db.execute('SELECT pair,max(at_ms) FROM depths GROUP BY pair')}
    flags=[]
    if activated is None:
        flags.append('forward trial not started')
    if stale(info.get('heartbeat'),now):
        flags.append('runner heartbeat missing or stale')
    missing=[p for p in PAIRS if stale(books.get(p),now)]
    if missing:
        flags.append('recent public book missing: '+', '.join(missing))
    if len(days)<MIN_DAYS:
        flags.append('fewer than 60 complete UTC test days')
    if coverage<MIN_COVERAGE:
        flags.append('fewer than 95% of pair-days evaluated by both strategies')

    rows=db.execute('SELECT day,arm,closed_at,pnl FROM fills').fetchall()
    arms={}
    for arm in ARMS:
        blockers=list(flags)
        if any(a==arm and closed is None and now-day>DAY+MAX_EXIT_DELAY_MS for day,a,closed,_ in rows):
            blockers.append('overdue simulated exit')
        daily={d:Decimal(0) for d in days}
        net=Decimal(0)
        closed_count=0
        for day,a,closed,pnl in rows:
            if a==arm and day in day_set and closed is not None:
                if not day+DAY<=closed<=min(now,day+DAY+MAX_EXIT_DELAY_MS):
                    if 'delayed or invalid simulated exit in test window' not in blockers:
                        blockers.append('delayed or invalid simulated exit in test window')
                closed_count+=1
                net+=Decimal(pnl)
                daily[day]+=stressed_trade(pnl)
        path=list(daily.values())
        split=len(path)//2
        stress=sum(path,Decimal(0))
        lower=block_lower(path)
        if closed_count<MIN_CLOSES:
            blockers.append('fewer than 30 closed simulated trades')
        if stress<=0:
            blockers.append('net P&L not positive under worse fills')
        if not split or min(sum(path[:split]),sum(path[split:]))<=0:
            blockers.append('worse-fill P&L not positive in both halves')
        if lower is None or lower<=0:
            blockers.append('weekly-block resampling does not clear zero')
        arms[arm]=dict(verdict='REVIEW_FOR_DEMO_ONLY' if not blockers else 'HOLD',
                       closed_trades=closed_count,net_usdt=money(net),stressed_usdt=money(stress),
                       stressed_weekly_block_lower_usdt=money(lower),reasons=blockers)
    return dict(mode='SIMULATION_ONLY',orders_allowed=False,
                activated_at=iso(activated),heartbeat=iso(int(info['heartbeat'])) if 'heartbeat' in info else None,
                complete_utc_days=len(days),paired_pair_days=paired,expected_pair_days=expected,
                paired_coverage_pct=money(coverage*100),arms=arms)


def main():
    """Print JSON from an existing journal without writing to it."""
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--db',type=Path,default=Path('comparison_shadow.sqlite'))
    a=p.parse_args()
    if not a.db.exists():
        print(json.dumps(dict(mode='SIMULATION_ONLY',orders_allowed=False,
                               verdict='HOLD',reason='forward journal does not exist'),indent=2))
        return 2
    with closing(sqlite3.connect(a.db.resolve().as_uri()+'?mode=ro',uri=True)) as db:
        db.execute('BEGIN')
        print(json.dumps(review(db,now_ms()),indent=2))
    return 0


if __name__=='__main__':
    raise SystemExit(main())
