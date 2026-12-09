"""Opt-in, capped Demo-only automatic execution for one experimental strategy."""
from contextlib import closing
from datetime import datetime, timezone
from decimal import Decimal
import threading
import time
from urllib.parse import urlencode

from demo_config import demo_credentials
from demo_orders import DemoError
from trade_activity import add as log_activity, friendly_exchange
from tradebot import DEFAULT_DB, demo_get, init_db
from protection import DEFAULT_STOP, DEFAULT_TARGET, ProtectionError, prepare, submit_list, sync

PAIR = "ETHUSDT"
BUDGET = "15"
DAY_MS = 86_400_000
STRATEGY = "demo-20d-breakout-v1"
WAIT = "Before you can turn this on, Binance Demo needs to confirm both exits on one protected test buy."
DISCLAIMER = "Experimental ETH strategy, 15 virtual USDT max per entry. Not validated for real money."


def ready(db):
    """Require an exchange-confirmed linked entry and no unresolved protection warnings."""
    proof = db.execute("""SELECT 1 FROM protection_lists WHERE state='ACTIVE'
                          AND exchange_id IS NOT NULL AND checked_at IS NOT NULL
                          UNION ALL SELECT 1 FROM events WHERE action='protection_verified'
                          LIMIT 1""").fetchone()
    if not proof:
        return False, WAIT
    uncertain = db.execute("""SELECT 1 FROM protection_lists
                              WHERE state IN ('UNKNOWN','ACCEPTED','NEEDS_ATTENTION','CHECK_DELAYED') LIMIT 1""").fetchone()
    if uncertain:
        return False, "Resolve the order lists that still need a protection check."
    return True, DISCLAIMER


def signal(candles, clock_ms):
    """Use precisely the latest 21 consecutive completed UTC daily candles."""
    latest_close = clock_ms // DAY_MS * DAY_MS - 1
    if len(candles) != 21:
        raise ValueError("Incomplete daily candle window")
    prices = []
    for i, candle in enumerate(candles):
        expected = latest_close - (20-i)*DAY_MS
        if int(candle[6]) != expected or int(candle[0]) != expected-DAY_MS+1:
            raise ValueError("Stale or discontinuous candle window")
        close = Decimal(candle[4])
        if not close.is_finite() or close <= 0:
            raise ValueError("Invalid daily close")
        prices.append(close)
    return latest_close, prices[-1] > max(prices[:-1])


def record(db, close_ms, decision):
    """Claim a candle once before any order submission, even across restarts."""
    with db:
        return bool(db.execute("""INSERT INTO signals(strategy,symbol,candle_close_ms,decision)
             VALUES(?,?,?,?) ON CONFLICT(strategy,symbol,candle_close_ms) DO NOTHING""",
             (STRATEGY,PAIR,close_ms,decision)).rowcount)


class DemoAuto:
    def __init__(self, available, db_path=DEFAULT_DB):
        self.available=available
        self.db_path=db_path
        self.enabled=False
        self.lock=threading.Lock()
        self.wake=threading.Event()
        self.stop=threading.Event()

    def state(self, db):
        allowed, reason=ready(db)
        if not self.available:
            allowed, reason=False, "This server was started without Demo execution enabled."
        return {"auto":self.enabled,"auto_ready":allowed,"auto_reason":reason}

    def set(self, db, enabled, acknowledged=False):
        allowed, reason=ready(db)
        if enabled and (not self.available or not allowed or not acknowledged):
            return False, (reason if not allowed else
                           "Demo execution is disabled for this run." if not self.available else
                           "Confirm that this experimental strategy uses virtual funds.")
        with self.lock:
            self.enabled=enabled
            with db:
                db.execute("INSERT INTO events(action,outcome) VALUES ('demo_auto',?)",
                           ("enabled" if enabled else "disabled",))
        self.wake.set()
        return True, ""

    def once(self, db, market=None, plan=None, place=None, refresh=None, creds=None, now_ms=None):
        if not self.available or not self.enabled:
            return
        market=demo_get if market is None else market
        plan=prepare if plan is None else plan
        place=submit_list if place is None else place
        refresh=sync if refresh is None else refresh
        creds=demo_credentials if creds is None else creds
        # Read-only reconciliation of our recent automatic brackets before deciding again.
        refs = db.execute("""SELECT ref FROM protection_lists WHERE ref LIKE 'demo-auto-%'
                             AND state IN ('UNKNOWN','ACCEPTED','ENTRY_PENDING','ACTIVE','NEEDS_ATTENTION','CHECK_DELAYED')
                             ORDER BY rowid DESC LIMIT 1""").fetchall()
        for (ref,) in refs:
            refresh(db,ref,creds())
        if not ready(db)[0]:
            return
        # No simultaneous linked positions for the one-pair trial.
        if db.execute("""SELECT 1 FROM protection_lists WHERE symbol=? AND
                         state IN ('UNKNOWN','ACCEPTED','ENTRY_PENDING','ACTIVE','NEEDS_ATTENTION','CHECK_DELAYED') LIMIT 1""",
                      (PAIR,)).fetchone():
            return
        clock=int(time.time()*1000) if now_ms is None else now_ms
        midnight=clock//DAY_MS*DAY_MS
        query=urlencode({"symbol":PAIR,"interval":"1d","startTime":midnight-21*DAY_MS,
                         "endTime":midnight-1,"limit":21})
        close, go=signal(market("/api/v3/klines",query),clock)
        if not record(db,close,"BREAKOUT" if go else "NO_BREAKOUT") or not go:
            return
        day=datetime.fromtimestamp(close/1000, timezone.utc).strftime("%Y%m%d")
        ref="demo-auto-eth-"+day
        credentials=creds()
        order=plan(PAIR,BUDGET,ref,DEFAULT_STOP,DEFAULT_TARGET,credentials)
        with self.lock:
            # Off prevents a new submission; it does not cancel any already sent request or exit.
            if not self.enabled or not ready(db)[0]:
                return
            place(db,order,ref,BUDGET,credentials)
        refresh(db,ref,credentials)

    def loop(self):
        while not self.stop.is_set():
            try:
                if self.enabled:
                    with closing(init_db(self.db_path)) as db:
                        self.once(db)
            except Exception as exc:
                # Do not expose credentials or repeat a failing autonomous request. User can inspect
                # the journal and re-arm; any submitted intent remains durable for reconciliation.
                with self.lock:
                    self.enabled=False
                with closing(init_db(self.db_path)) as db, db:
                    why = (friendly_exchange(exc.code) if isinstance(exc,DemoError) else str(exc)
                           if isinstance(exc,ProtectionError) else "The connection or order check did not finish.")
                    log_activity(db,"warning","Automatic trading paused",why,symbol=PAIR)
            self.wake.wait(90)
            self.wake.clear()
