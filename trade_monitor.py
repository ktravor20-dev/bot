"""Keep local trade activity current using Binance Demo order lookups only."""
from contextlib import closing
import threading

from demo_config import demo_credentials
from demo_orders import DemoError, reconcile, request_demo
from protection import sync
from tradebot import DEFAULT_DB, init_db


def pending_checks(db):
    lists=db.execute("""SELECT ref FROM protection_lists
                        WHERE state IN ('UNKNOWN','ACCEPTED','ENTRY_PENDING','ACTIVE','NEEDS_ATTENTION','CHECK_DELAYED')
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
    """One status refresh at a time; unresolved orders remain in the journal."""
    def __init__(self, db_path=DEFAULT_DB, skip=None):
        self.db_path=db_path
        self.skip=skip or (lambda item: False)
        self.stop=threading.Event()
        self.cursor=0

    def once(self, db):
        items=[item for item in pending_checks(db) if not self.skip(item)]
        if items:
            item=items[self.cursor % len(items)]
            self.cursor+=1
            check(db,item,demo_credentials())

    def loop(self):
        while not self.stop.is_set():
            try:
                with closing(init_db(self.db_path)) as db:
                    self.once(db)
            except (DemoError,ValueError,OSError,KeyError,TypeError,AttributeError):
                # The timeline retains the last known status. Do not retry a submission or
                # generate repeated notices when the exchange is temporarily unreachable.
                pass
            self.stop.wait(30)
