"""Keep local trade activity current using Binance Demo order lookups only."""
from contextlib import closing
import threading
from time import monotonic

from demo_config import demo_credentials
from demo_orders import DemoError, reconcile, request_demo
from protection import sync
from tradebot import DEFAULT_DB, init_db


def pending_checks(db):
    lists=db.execute("""SELECT ref FROM protection_lists
                        WHERE state IN ('UNKNOWN','ACCEPTED','ENTRY_PENDING','ACTIVE','NEEDS_ATTENTION','CHECK_DELAYED','CLOSE_PENDING')
                        ORDER BY rowid""").fetchall()
    orders=db.execute("""SELECT o.symbol,o.client_order_id FROM orders o
                         WHERE (o.status IN ('SUBMISSION_UNKNOWN','NEW','PENDING_NEW','PENDING_CANCEL','PARTIALLY_FILLED')
                            OR (o.status='FILLED' AND NOT EXISTS
                              (SELECT 1 FROM fills f WHERE f.client_order_id=o.client_order_id)))
                         AND NOT EXISTS(SELECT 1 FROM protection_lists p WHERE o.client_order_id IN
                            (p.entry_id,p.target_id,p.stop_id))
                         ORDER BY o.rowid""").fetchall()
    return [("list",ref) for (ref,) in lists]+[("order",symbol,cid) for symbol,cid in orders]


def check(db, item, creds, send=request_demo):
    """Never allow the background status checker to submit or cancel an order."""
    def read(method, route, params, credentials):
        if method!="GET" or route not in {"/api/v3/order","/api/v3/orderList","/api/v3/myTrades","/api/v3/openOrders"}:
            raise ValueError("The trade monitor can only look up existing orders.")
        return send(method,route,params,credentials)
    if item[0]=="list":
        return sync(db,item[1],creds,send=read)
    return reconcile(db,item[1],item[2],creds,send=read)


class TradeMonitor:
    """Refresh exchange-side exits without a browser or an auto-strategy toggle."""
    def __init__(self, db_path=DEFAULT_DB):
        self.db_path=db_path
        self.stop=threading.Event()
        self.schedule={}

    def once(self, db, *, now=None, reader=None, credentials=None):
        now=monotonic() if now is None else now
        reader=check if reader is None else reader
        credentials=demo_credentials if credentials is None else credentials
        items=pending_checks(db)
        self.schedule={item:self.schedule.get(item,(0,0)) for item in items}
        due=[item for item in items if self.schedule[item][0]<=now]
        if not due:
            return
        item=min(due,key=lambda x:(self.schedule[x][0],x[0]!="list"))
        fails=self.schedule[item][1]
        try:
            reader(db,item,credentials())
        except (DemoError,ValueError,OSError,KeyError,TypeError,AttributeError):
            # Retry quickly once, then back off. The reader is GET-only; it
            # cannot place or cancel an order or assume it was never accepted.
            fails+=1
            self.schedule[item]=(now+min(30,5*(2**min(fails-1,3))),fails)
        else:
            self.schedule[item]=(now+(12 if item[0]=="list" else 30),0)

    def loop(self):
        while not self.stop.is_set():
            try:
                with closing(init_db(self.db_path)) as db:
                    self.once(db)
            except (OSError,ValueError):
                pass
            self.stop.wait(3)
