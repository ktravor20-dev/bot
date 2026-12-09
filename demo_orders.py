"""Manual Binance Spot Demo market orders; no live or automated mode."""
import argparse
from contextlib import closing
from decimal import Decimal, InvalidOperation
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import time
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import ProxyHandler, Request, build_opener

from demo_config import CredentialError, demo_credentials
from demo_tls import demo_https_handler
from tradebot import DEFAULT_DB, NoRedirect, demo_get, init_db
from trade_activity import order_change

DEMO_BASE = "https://demo-api.binance.com"
PAIRS = {"BTCUSDT", "ETHUSDT", "SOLUSDT", "ADAUSDT", "XRPUSDT", "BNBUSDT"}
MAX_USDT = Decimal("25")
# Demo round trips on the local test host can exceed the 5 s default.
DEMO_RECV_WINDOW_MS = 15000
STATES = {"NEW", "PENDING_NEW", "PENDING_CANCEL", "PARTIALLY_FILLED", "FILLED",
          "CANCELED", "REJECTED", "EXPIRED", "EXPIRED_IN_MATCH"}
NONTERMINAL = {"SUBMISSION_UNKNOWN", "NEW", "PENDING_NEW", "PENDING_CANCEL", "PARTIALLY_FILLED"}


class DemoError(Exception):
    """An exchange HTTP failure without credentials or raw response attached."""
    def __init__(self, status, code, cancel_replace=None):
        self.status, self.code = status, code
        self.cancel_replace = cancel_replace
        super().__init__(f"Demo HTTP {status}" + (f", Binance code {code}" if code else ""))


def request_demo(method, endpoint, params, credentials):
    """Sign over server time, then send only to an explicitly allowed Demo route."""
    if (method, endpoint) not in {
        ("POST", "/api/v3/order"), ("POST", "/api/v3/order/test"),
        ("GET", "/api/v3/order"), ("GET", "/api/v3/myTrades"),
        ("GET", "/api/v3/account"), ("GET", "/api/v3/openOrders"),
        ("POST", "/api/v3/orderList/otoco"), ("GET", "/api/v3/orderList"),
        ("POST", "/api/v3/order/cancelReplace"),
    }:
        raise ValueError("Invalid Demo method or endpoint")
    if (method, endpoint) == ("POST", "/api/v3/order") and params.get("side") != "SELL":
        raise ValueError("New Demo buys must have take-profit and stop-loss attached.")
    if (method, endpoint) == ("POST", "/api/v3/order/cancelReplace") and (
        params.get("side"),params.get("type"),params.get("cancelReplaceMode"),
        params.get("cancelRestrictions"),params.get("orderRateLimitExceededMode")) != (
        "SELL","MARKET","STOP_ON_FAILURE","ONLY_NEW","DO_NOTHING"):
        raise ValueError("Only the guarded manual Demo close may replace an order.")
    key, secret = credentials
    timestamp = demo_get("/api/v3/time")["serverTime"]
    if type(timestamp) is not int or timestamp <= 0:
        raise ValueError("Invalid Demo time")
    query = urlencode({**params, "timestamp": timestamp, "recvWindow": DEMO_RECV_WINDOW_MS})
    sig = hmac.new(secret.encode(), query.encode(), hashlib.sha256).hexdigest()
    signed = query + "&signature=" + sig
    url = DEMO_BASE + endpoint + ("?" + signed if method == "GET" else "")
    headers = {"X-MBX-APIKEY": key, "Content-Type": "application/x-www-form-urlencoded"}
    request = Request(url, data=signed.encode() if method == "POST" else None,
                      headers=headers, method=method)
    try:
        with build_opener(ProxyHandler({}), NoRedirect(), demo_https_handler()).open(request, timeout=12) as response:
            return json.load(response)
    except HTTPError as exc:
        code = None
        outcome = None
        try:
            with exc:
                envelope = json.loads(exc.read(8192))
                value = envelope.get("code")
                if type(value) is int:
                    code = value
                if endpoint=="/api/v3/order/cancelReplace":
                    data=envelope.get("data",{})
                    cancel,new=data.get("cancelResult"),data.get("newOrderResult")
                    if cancel in ("SUCCESS","FAILURE") and new in ("SUCCESS","FAILURE","NOT_ATTEMPTED"):
                        outcome=cancel,new
        except (ValueError, OSError, AttributeError):
            pass
        raise DemoError(exc.code, code, outcome) from None


def market_order(symbol, side, usdt, reference):
    """Build an allowlisted market order with a per-order quote amount limit."""
    if symbol not in PAIRS or side not in {"BUY", "SELL"}:
        raise ValueError("Use an allowed Spot USDT pair and BUY or SELL")
    if not re.fullmatch(r"[0-9]{1,3}(?:\.[0-9]{1,2})?", usdt):
        raise ValueError("Provide a USDT amount with up to two decimal places")
    amount = Decimal(usdt)
    if not 0 < amount <= MAX_USDT:
        raise ValueError("USDT amount must be positive and at most 25")
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", reference):
        raise ValueError("Reference must use 1–40 letters, digits, hyphens or underscores")
    client_id = "TB_" + hashlib.sha256(reference.encode()).hexdigest()[:30]
    return {"symbol": symbol, "side": side, "type": "MARKET",
            "quoteOrderQty": format(amount.quantize(Decimal(".01")), "f"),
            "newClientOrderId": client_id, "newOrderRespType": "FULL"}


def reserve(db, params, reference, strategy=None):
    """Write the whole order intent before any POST; never reuse that request ID."""
    with db:
        db.execute("BEGIN IMMEDIATE")
        cid = params["newClientOrderId"]
        if db.execute("SELECT 1 FROM orders WHERE client_order_id=?", (cid,)).fetchone():
            raise ValueError("Reference already used; run order-status with the same reference")
        for (status,) in db.execute("SELECT status FROM orders WHERE symbol=?", (params["symbol"],)):
            if status in NONTERMINAL:
                raise ValueError("Resolve the previous order for this pair before submitting another")
        signal = db.execute(
            "INSERT INTO signals(strategy,symbol,candle_close_ms,decision) VALUES (?,?,?,?)",
            (strategy or "manual-demo:" + reference, params["symbol"], time.time_ns() // 1000000, params["side"]))
        db.execute(
            """INSERT INTO orders(client_order_id,signal_id,symbol,side,status,requested_quote)
               VALUES (?,?,?,?,?,?)""",
            (cid, signal.lastrowid, params["symbol"], params["side"],
             "SUBMISSION_UNKNOWN", params.get("quoteOrderQty")))


def valid_id(value):
    """Return a clean numeric exchange ID."""
    if type(value) is not int or value < 0:
        raise ValueError("Invalid Demo ID")
    return str(value)


def exact_number(value, zero_ok=False):
    """Preserve numeric strings precisely and reject malformed values."""
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,30}(?:\.[0-9]{1,30})?", value):
        raise ValueError("Unexpected Demo amount")
    if Decimal(value) == 0 and not zero_ok:
        raise ValueError("Invalid zero Demo amount")
    return value


def save_order(db, cid, reply, trades=None):
    """Persist verified Binance status and deduplicated fills in one transaction."""
    row = db.execute("SELECT symbol,side,exchange_order_id FROM orders WHERE client_order_id=?",
                     (cid,)).fetchone()
    if not row:
        raise ValueError("Order is not in this journal")
    symbol, side, previous_id = row
    status, oid = reply["status"], valid_id(reply["orderId"])
    if (reply.get("symbol"), reply.get("clientOrderId"), reply.get("side")) != (symbol, cid, side):
        raise ValueError("Demo order identity mismatch")
    if status not in STATES or previous_id not in (None, oid):
        raise ValueError("Invalid Demo order state")
    raw_fills = reply.get("fills", []) if trades is None else trades
    if not isinstance(raw_fills, list):
        raise ValueError("Unexpected Demo fills")
    with db:
        # Never regress a terminal status if a concurrent lookup saw a stale state.
        updated=db.execute("""UPDATE orders SET exchange_order_id=?,status=? WHERE client_order_id=?
                      AND status IN ('SUBMISSION_UNKNOWN','NEW','PENDING_NEW','PENDING_CANCEL','PARTIALLY_FILLED')
                      AND (status<>? OR exchange_order_id IS NULL)""", (oid, status, cid, status))
        if updated.rowcount:
            order_change(db,cid,symbol,side,status)
        for fill in raw_fills:
            if trades is not None and (fill["symbol"] != symbol or valid_id(fill["orderId"]) != oid):
                raise ValueError("Demo fill identity mismatch")
            trade_id = valid_id(fill["tradeId"] if trades is None else fill["id"])
            timestamp = int(valid_id(reply["transactTime"] if trades is None else fill["time"]))
            fee_asset = fill["commissionAsset"]
            if not isinstance(fee_asset, str) or not re.fullmatch(r"[A-Z0-9]{1,20}", fee_asset):
                raise ValueError("Invalid Demo fee asset")
            db.execute("""INSERT INTO fills(symbol,exchange_trade_id,client_order_id,price,
                                            quantity,fee,fee_asset,executed_at_ms)
                          VALUES (?,?,?,?,?,?,?,?)
                          ON CONFLICT(symbol,exchange_trade_id) DO NOTHING""",
                       (symbol, trade_id, cid, exact_number(fill["price"]),
                        exact_number(fill["qty"]), exact_number(fill["commission"], zero_ok=True),
                        fee_asset, timestamp))
    return db.execute("SELECT status FROM orders WHERE client_order_id=?", (cid,)).fetchone()[0]


def submit(db, params, reference, credentials, send=None, strategy=None):
    """Submit once; leave unknown outcomes pending for lookup, never retry a POST."""
    if params.get("side") != "SELL":
        raise ValueError("New Demo buys must have take-profit and stop-loss attached.")
    send = request_demo if send is None else send
    cid = params["newClientOrderId"]
    reserve(db, params, reference, strategy)
    try:
        reply = send("POST", "/api/v3/order", params, credentials)
        return save_order(db, cid, reply)
    except DemoError as exc:
        # Only known non-executing validation/auth errors are definitive.
        if exc.code in {-1013, -1021, -1022, -1100, -1102, -1111, -1121, -2014, -2015}:
            with db:
                db.execute("""UPDATE orders SET status='REJECTED'
                              WHERE client_order_id=? AND status='SUBMISSION_UNKNOWN'""", (cid,))
                order_change(db,cid,params["symbol"],params["side"],"REJECTED",exc.code)
        else:
            with db:
                order_change(db,cid,params["symbol"],params["side"],"SUBMISSION_UNKNOWN",exc.code)
        raise
    except (OSError, ValueError, KeyError, TypeError):
        with db:
            order_change(db,cid,params["symbol"],params["side"],"SUBMISSION_UNKNOWN")
        raise


def reconcile(db, symbol, cid, credentials, send=None):
    """Find an existing order by client ID and recover its recorded fees/fills."""
    send = request_demo if send is None else send
    local = db.execute("SELECT symbol FROM orders WHERE client_order_id=?", (cid,)).fetchone()
    if not local or local[0] != symbol:
        raise ValueError("No matching order in the local journal")
    reply = send("GET", "/api/v3/order", {"symbol": symbol, "origClientOrderId": cid}, credentials)
    status = save_order(db, cid, reply)
    if Decimal(exact_number(reply["executedQty"], zero_ok=True)) > 0:
        trades = send("GET", "/api/v3/myTrades",
                      {"symbol": symbol, "orderId": valid_id(reply["orderId"]), "limit": 1000},
                      credentials)
        save_order(db, cid, reply, trades=trades)
        # Fail loudly rather than present partial fill coverage as complete.
        recorded = db.execute("SELECT quantity FROM fills WHERE client_order_id=?", (cid,)).fetchall()
        if sum((Decimal(q) for q, in recorded), Decimal(0)) < Decimal(reply["executedQty"]):
            raise ValueError("Demo fill history incomplete; run order-status again")
    return status


def main(argv=None):
    """Validate, explicitly submit, or reconcile one manual Binance Demo order."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    sub = parser.add_subparsers(dest="action", required=True)
    for action in ("validate-order", "place-order", "order-status"):
        p = sub.add_parser(action)
        p.add_argument("--symbol", required=True, choices=sorted(PAIRS))
        p.add_argument("--ref", required=True)
        if action != "order-status":
            p.add_argument("--side", required=True, choices=("BUY", "SELL"))
            p.add_argument("--usdt", required=True)
        if action == "place-order":
            p.add_argument("--submit-demo", action="store_true")
    args = parser.parse_args(argv)
    placing = args.action == "place-order"
    if placing and (not args.submit_demo or os.environ.get("TRADEBOT_DEMO_ORDERS") != "1"):
        parser.error("Demo submission requires --submit-demo and TRADEBOT_DEMO_ORDERS=1")
    if args.action in ("place-order", "validate-order") and args.side == "BUY":
        from protection import main as bracket_main
        if args.db != DEFAULT_DB:
            parser.error("Protected buys use the primary Tradebot journal.")
        return bracket_main(
            ["place" if placing else "preview", "--symbol", args.symbol, "--usdt", args.usdt,
             "--ref", args.ref] + (["--submit-demo"] if placing else []))
    try:
        credentials = demo_credentials()
    except CredentialError as exc:
        parser.error(str(exc))
    params = market_order(args.symbol, getattr(args, "side", "BUY"),
                          getattr(args, "usdt", "1"), args.ref)
    cid = params["newClientOrderId"]
    try:
        if args.action == "validate-order":
            if request_demo("POST", "/api/v3/order/test", params, credentials) != {}:
                raise ValueError("Unexpected Demo validation response")
            outcome = "VALIDATED_NOT_SUBMITTED"
        else:
            with closing(init_db(args.db)) as db:
                outcome = (submit(db, params, args.ref, credentials) if placing else
                           reconcile(db, args.symbol, cid, credentials))
        print(json.dumps({"mode": "SPOT_DEMO", "status": outcome, "client_order_id": cid}))
        return 0
    except (DemoError, OSError, KeyError, TypeError, AttributeError, ValueError,
            sqlite3.Error, InvalidOperation) as exc:
        detail = str(exc) if isinstance(exc, DemoError) else "Demo request or journal operation did not complete"
        print(detail, file=sys.stderr)
        if placing:
            print(f"Do not resubmit with another reference. Check order-status --symbol {args.symbol} --ref {args.ref}.",
                  file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
