"""Opt-in, multi-pair protected order execution for a virtual-funds trial."""
from contextlib import closing
import threading
import time

from demo_config import demo_credentials
from demo_orders import DemoError
from market_watch import MarketWatch
from trade_activity import add as log_activity, friendly_exchange
from tradebot import DEFAULT_DB, init_db
from protection import (AUTO_MAX_OPEN, DEFAULT_STOP, DEFAULT_TARGET, ProtectionError, coverage_symbols,
                        prepare, submit_list, sync)

BUDGET = "15"
STRATEGY = "demo-multi-1h-breakout-v1"
WAIT = "Binance Demo needs to confirm both exits on one protected test buy before enabling."
DISCLAIMER = "Experimental six-pair hourly strategy, up to 3 positions and 15 virtual USDT per entry."


def ready(db):
    """No execution until linked protection was confirmed and ambiguities are resolved."""
    proof=db.execute("""SELECT 1 FROM protection_lists WHERE state='ACTIVE'
                        AND exchange_id IS NOT NULL AND checked_at IS NOT NULL
                        UNION ALL SELECT 1 FROM events WHERE action='protection_verified' LIMIT 1""").fetchone()
    if not proof:
        return False,WAIT
    if db.execute("""SELECT 1 FROM protection_lists
                     WHERE state IN ('UNKNOWN','ACCEPTED','NEEDS_ATTENTION','CHECK_DELAYED','CLOSE_PENDING') LIMIT 1""").fetchone():
        return False,"Waiting for Binance to confirm an order or its exits. No new buys will be sent."
    return True,DISCLAIMER


def claim(db,symbol,close):
    """One attempt per pair per UTC hour, even across processes or restarts."""
    with db:
        return bool(db.execute("""INSERT INTO signals(strategy,symbol,candle_close_ms,decision)
             VALUES(?,?,?,'ATTEMPT') ON CONFLICT(strategy,symbol,candle_close_ms) DO NOTHING""",
             (STRATEGY,symbol,close)).rowcount)


class DemoAuto:
    def __init__(self, available, db_path=DEFAULT_DB, watch=None):
        self.available=available
        self.db_path=db_path
        self.enabled=False
        self.lock=threading.Lock()
        self.wake=threading.Event()
        self.stop=threading.Event()
        self.watch=MarketWatch() if watch is None else watch

    def state(self,db):
        allowed,reason=ready(db)
        if not self.available:
            allowed,reason=False,"This server was started without Demo execution enabled."
        return {"auto":self.enabled,"auto_ready":allowed,"auto_reason":reason}

    def set(self,db,enabled,acknowledged=False):
        allowed,reason=ready(db)
        if enabled and (not self.available or not allowed or not acknowledged):
            return False,(reason if not allowed else "Demo execution is disabled for this run."
                          if not self.available else "Confirm that this trial uses Demo virtual funds.")
        with self.lock:
            self.enabled=enabled
            with db:
                db.execute("INSERT INTO events(action,outcome) VALUES ('demo_auto',?)",
                           ("enabled" if enabled else "disabled",))
        self.wake.set()
        return True,""

    def once(self,db,plan=None,place=None,refresh=None,creds=None,now_ms=None):
        plan=prepare if plan is None else plan
        place=submit_list if place is None else place
        refresh=sync if refresh is None else refresh
        creds=demo_credentials if creds is None else creds
        clock=lambda: int(time.time()*1000) if now_ms is None else now_ms
        self.watch.scan(clock())  # Always analyze, even while orders are Off or positions are open.
        if not self.available or not self.enabled or not ready(db)[0]:
            return
        candidates=self.watch.candidates(clock())
        if not candidates:
            return
        from dashboard_server import sell_limits
        try:
            rules=sell_limits()
        except (ValueError,OSError,KeyError,TypeError):
            rules={}
        for symbol, close in candidates:
            occupied=coverage_symbols(db,rules)
            if len(occupied)>=AUTO_MAX_OPEN:
                break
            if symbol in occupied or not self.watch.fresh(symbol):
                continue
            if not claim(db,symbol,close):
                continue
            ref="demo-auto-1h-"+symbol.lower()+"-"+str((close+1)//3_600_000)
            try:
                credentials=creds()
                order=plan(symbol,BUDGET,ref,DEFAULT_STOP,DEFAULT_TARGET,credentials)
                with self.lock:
                    if not self.enabled or not ready(db)[0]:
                        break
                    if not self.watch.fresh(symbol) or (symbol,close) not in self.watch.candidates(clock()):
                        raise ProtectionError("The quote expired before submission.")
                    occupied=coverage_symbols(db,rules)
                    if len(occupied)>=AUTO_MAX_OPEN or symbol in occupied:
                        continue
                    place(db,order,ref,BUDGET,credentials,dust_rules=rules,
                          pre_submit=lambda: self.enabled and self.watch.fresh(symbol)
                          and (symbol,close) in self.watch.candidates(clock()))
                # The fill and linked exits are checked read-only; the TradeMonitor
                # keeps checking afterward, even if more entries are switched off.
                refresh(db,ref,credentials)
            except Exception as exc:
                existing=db.execute("SELECT 1 FROM protection_lists WHERE ref=?",(ref,)).fetchone()
                if isinstance(exc,DemoError):
                    detail=friendly_exchange(exc.code)
                elif isinstance(exc,ProtectionError):
                    detail=str(exc)
                else:
                    detail="The market or order check did not finish."
                with db:
                    log_activity(db,"warning","Automatic order needs checking" if existing else "Automatic entry not sent",
                                 detail,symbol=symbol)
                if existing:
                    break

    def loop(self):
        threading.Thread(target=self.watch.stream,daemon=True,name="demo-public-stream").start()
        try:
            while not self.stop.is_set():
                try:
                    with closing(init_db(self.db_path)) as db:
                        self.once(db)
                except Exception:
                    # Do not convert unexpected local errors into repeated submissions.
                    self.enabled=False
                    try:
                        with closing(init_db(self.db_path)) as db,db:
                            db.execute("INSERT INTO events(action,outcome) VALUES ('demo_auto','paused_after_error')")
                    except Exception:
                        pass
                self.wake.wait(3)
                self.wake.clear()
        finally:
            self.watch.stop.set()
