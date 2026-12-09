"""Local-only dashboard for the Binance Spot Demo workspace."""
from collections import defaultdict, deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from decimal import Decimal, ROUND_DOWN, ROUND_UP
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import secrets
import sqlite3
import threading
import time
from urllib.parse import parse_qs, urlencode, urlsplit

from demo_config import CredentialError, demo_credentials
from demo_orders import DemoError, MAX_USDT, NONTERMINAL, PAIRS, request_demo, submit
from tradebot import DEFAULT_DB, demo_get, init_db
from trade_activity import add as log_activity, friendly_exchange, timeline
import live_preview
from demo_auto import DemoAuto
from trade_monitor import TradeMonitor
from tail_access import accepted_origin, configure as configure_tail
from protection import MAX_FREE_USDT_FRACTION, USDT_CENT
from protected_close import ProtectedCloseError, protected_close
from remainder import PREFIX as REMAINDER_PREFIX, RemainderError, prepare as preview_remainder, sell as sell_remainder

FILES = {"/": ("index.html", "text/html"), "/app.js": ("app.js", "application/javascript"),
         "/style.css": ("style.css", "text/css"),
         "/market-panorama.jpg": ("market-panorama.jpg", "image/jpeg"),
         "/trading-robot.jpg": ("trading-robot.jpg", "image/jpeg")}
STATIC = Path(__file__).with_name("dashboard")
INTERVALS = {"1m", "5m", "15m", "1h", "4h", "1d"}
ZERO = Decimal(0)
CLOSE_LOCK = threading.Lock()
SELL_LIMIT_LOCK = threading.Lock()
SELL_LIMIT_CACHE = {"at":0, "value":{}}
PAGES = {"/market", "/positions", "/orders", "/closed", "/account", "/settings", "/events"}
PUBLIC_ERRORS = (DemoError, OSError, ValueError, TypeError, KeyError, AttributeError, sqlite3.Error)


def text(value):
    return format(value, "f") if value is not None else None


def tone(reason):
    if isinstance(reason, (CredentialError, UserError, ProtectedCloseError, RemainderError)):
        return str(reason)
    if isinstance(reason, DemoError):
        return friendly_exchange(reason.code)
    return "Tradebot could not finish the request. If you tried to place an order, check Events before trying again."


class UserError(ValueError):
    pass


def journal(db):
    """FIFO accounting using only Tradebot fills, not other Binance activity."""
    order_rows = db.execute("""SELECT client_order_id,symbol,side,status,requested_quote,
                        exchange_order_id,created_at FROM orders ORDER BY rowid DESC""").fetchall()
    labels = ("ref", "symbol", "side", "status", "requested", "exchange_id", "created")
    orders = [dict(zip(labels, row)) for row in order_rows]
    rows = db.execute("""SELECT f.symbol,o.side,f.price,f.quantity,f.fee,f.fee_asset,
                         f.executed_at_ms,o.client_order_id,s.strategy FROM fills f
                         JOIN orders o USING(client_order_id) JOIN signals s ON s.id=o.signal_id
                         ORDER BY f.executed_at_ms,f.rowid""").fetchall()
    close_reasons = {}
    for target_id, stop_id in db.execute("SELECT target_id,stop_id FROM protection_lists"):
        close_reasons[target_id] = "Take-profit"
        close_reasons[stop_id] = "Stop-loss"
    # A filled order without a local fill is not usable cost-basis evidence.
    filled_ids = {r[-2] for r in rows}
    incomplete = {o["symbol"] for o in orders
                  if o["status"] in {"FILLED", "PARTIALLY_FILLED"} and o["ref"] not in filled_ids}
    for o in orders:
        o["has_fills"] = o["ref"] in filled_ids
    lots = defaultdict(deque)
    closed = {}
    for symbol, side, p, q, f, asset, ts, ref, strategy in rows:
        price, qty, fee = map(Decimal, (p, q, f))
        base = symbol[:-4]
        known_fee = asset in (base, "USDT") or fee == 0
        if side == "BUY":
            held = qty - (fee if asset == base else ZERO)
            if held <= 0:
                incomplete.add(symbol)
                continue
            cost = price * qty + (fee if asset == "USDT" else ZERO)
            lots[symbol].append([held, cost, known_fee, price * held])
            continue
        consumed = qty + (fee if asset == base else ZERO)
        proceeds = price * qty - (fee if asset == "USDT" else ZERO)
        remaining, cost, raw_cost = consumed, ZERO, ZERO
        while remaining and lots[symbol]:
            lot = lots[symbol][0]
            take = min(remaining, lot[0])
            allocation = lot[1] * take / lot[0]
            cost += allocation
            raw_allocation = lot[3] * take / lot[0]
            raw_cost += raw_allocation
            lot[0] -= take
            lot[1] -= allocation
            lot[3] -= raw_allocation
            remaining -= take
            known_fee = known_fee and lot[2]
            if lot[0] == 0:
                lots[symbol].popleft()
        combined=strategy.startswith(REMAINDER_PREFIX)
        tracked_amount=consumed-remaining
        if remaining and not combined:
            incomplete.add(symbol)
        tracked_share=tracked_amount/consumed if combined and consumed else Decimal(1)
        close_reason = "Combined Demo sale" if combined else close_reasons.get(ref)
        if not close_reason:
            close_reason = "Manual close" if strategy.startswith(("manual-demo:","manual-demo-protected:")) else "Recorded sell"
        old = closed.setdefault(ref, dict(symbol=symbol, ref=ref, quantity=ZERO,
                                          proceeds=ZERO, pnl=ZERO, time=ts, reason=close_reason,
                                          gross_exit=ZERO, gross_entry=ZERO, basis_qty=ZERO,
                                          missing_basis=False, external_quantity=ZERO,position_closed=False))
        old["external_quantity"] += qty*(1-tracked_share)
        old["quantity"] += qty
        old["proceeds"] += proceeds
        old["gross_exit"] += price * qty
        old["gross_entry"] += raw_cost
        old["basis_qty"] += tracked_amount if combined else consumed
        old["missing_basis"] |= bool(remaining and not combined)
        old["position_closed"] |= bool(tracked_amount and not lots[symbol])
        old["remainder_after_sell"] = text(sum((lot[0] for lot in lots[symbol]), ZERO)) if tracked_amount else None
        old["time"] = max(ts, old["time"])
        old["pnl"] = (old["pnl"] + proceeds*tracked_share - cost
                      if old["pnl"] is not None and known_fee and (not remaining or combined) else None)
    pending = {o["symbol"] for o in orders if o["status"] in NONTERMINAL}
    protection = {}
    for symbol, target, stop, qty, state, when, ref in db.execute(
            "SELECT symbol,target_price,stop_price,quantity,state,checked_at,ref FROM protection_lists ORDER BY rowid"):
        protection[symbol] = (target, stop, qty, state, when, ref)
    positions = []
    for symbol, queue in sorted(lots.items()):
        qty = sum((lot[0] for lot in queue), ZERO)
        if qty <= 0:
            continue
        cost = sum((lot[1] for lot in queue), ZERO)
        entry_notional = sum((lot[3] for lot in queue), ZERO)
        known = symbol not in incomplete and all(lot[2] for lot in queue)
        bracket = protection.get(symbol)
        active = bracket is not None and bracket[3] == "ACTIVE"
        last_known = active or (bracket is not None and bracket[3] == "CHECK_DELAYED" and bracket[4]
                                and db.execute("SELECT 1 FROM events WHERE action='protection_verified' AND outcome=?",
                                               (bracket[5],)).fetchone() is not None)
        linked_open = active and db.execute("""SELECT COUNT(*) FROM orders WHERE status='NEW' AND
                     client_order_id IN (SELECT target_id FROM protection_lists WHERE ref=?
                     UNION SELECT stop_id FROM protection_lists WHERE ref=?)""",(bracket[5],bracket[5])).fetchone()[0]==2
        other_pending = any(o["symbol"]==symbol and o["status"] in NONTERMINAL and o["ref"] not in close_reasons
                            for o in orders)
        positions.append(dict(symbol=symbol, quantity=text(qty), entry=text(entry_notional / qty),
                              entry_notional=text(entry_notional), cost=text(cost) if known else None,
                              closing=any(o["symbol"] == symbol and o["side"] == "SELL"
                                          and o["ref"] not in close_reasons and o["status"] in NONTERMINAL
                                          for o in orders),
                              stop=bracket[1] if last_known else None, target=bracket[0] if last_known else None,
                              protection_state=bracket[3] if bracket else None,
                              protected_quantity=bracket[2] if last_known else None,
                              protection_checked=bracket[4] if bracket else None,
                              protection_ref=bracket[5] if bracket else None,
                              protected_close=bool(linked_open),
                              closable=(symbol in PAIRS and symbol not in incomplete and
                                        (bool(linked_open and not other_pending) or
                                         (symbol not in pending and (not bracket or bracket[3] in
                                          {"REJECTED","NO_ENTRY","EXIT_FILLED","MANUALLY_CLOSED"}))))))
    closed_list = sorted(closed.values(), key=lambda x: x["time"], reverse=True)
    realized = (None if incomplete or any(x["pnl"] is None for x in closed_list)
                else sum((x["pnl"] for x in closed_list), ZERO))
    for x in closed_list:
        gross_entry, basis_qty, missing_basis = (x.pop(k) for k in ("gross_entry","basis_qty","missing_basis"))
        gross_exit = x.pop("gross_exit")
        x["entry"] = text(gross_entry / basis_qty) if basis_qty and not missing_basis else None
        x["exit"] = text(gross_exit / x["quantity"]) if x["quantity"] else None
        for name in ("pnl", "quantity", "proceeds", "external_quantity"):
            x[name] = text(x[name])
    events = timeline(db,orders,rows,closed_list)
    return dict(positions=positions, closed=closed_list[:100], realized=text(realized),
                orders=orders[:100], events=events,
                protections=[dict(symbol=s, state=v[3], ref=v[5]) for s,v in protection.items()])


def market(symbol, interval):
    """Fetch the selected pair's real spot candles and current Demo ticker."""
    if symbol not in PAIRS or interval not in INTERVALS:
        raise UserError("Unsupported market or interval")
    with ThreadPoolExecutor(max_workers=2) as pool:
        history = pool.submit(demo_get, "/api/v3/klines", urlencode(
            {"symbol": symbol, "interval": interval, "limit": 75}))
        ticker = pool.submit(demo_get, "/api/v3/ticker/price", urlencode({"symbol": symbol}))
        candles, quote = history.result(), ticker.result()
    return {"symbol": symbol, "interval": interval,
            "candles": [[int(c[0]), *[text(Decimal(v)) for v in c[1:5]]] for c in candles],
            "price": text(Decimal(quote["price"])), "at": int(time.time()*1000)}


def private_snapshot(creds):
    """Return only dashboard fields; do not send the raw account response to the browser."""
    with ThreadPoolExecutor(max_workers=2) as pool:
        balances = pool.submit(request_demo, "GET", "/api/v3/account", {"omitZeroBalances": "true"}, creds)
        orders = pool.submit(request_demo, "GET", "/api/v3/openOrders", {}, creds)
        account, open_orders = balances.result(), orders.result()
    fields = account_fields(account, open_orders)
    cap = min(MAX_USDT, Decimal(fields["available"]) * MAX_FREE_USDT_FRACTION)
    return {**fields, "entry_cap":text(cap.quantize(USDT_CENT, rounding=ROUND_DOWN))
            if account.get("canTrade") is True else None}


def account_fields(account, open_orders):
    if account.get("accountType") != "SPOT":
        raise UserError("The configured account is not Spot.")
    assets = [{"asset": b["asset"], "free": b["free"], "locked": b["locked"]}
              for b in account["balances"] if Decimal(b["free"]) or Decimal(b["locked"])]
    usdt = next((a for a in assets if a["asset"] == "USDT"), {"free": "0", "locked": "0"})
    cols = ("symbol", "side", "type", "status", "price", "origQty", "executedQty")
    return {"available": usdt["free"], "locked": usdt["locked"], "assets": assets,
            "open_orders": [{k: o.get(k) for k in cols} for o in open_orders], "at": int(time.time()*1000)}


def market_sell_rules(info):
    """Compute the first valid market quantity across Binance's lot filters."""
    from fractions import Fraction
    from math import lcm
    filters=[f for f in info["filters"] if f["filterType"] in {"LOT_SIZE","MARKET_LOT_SIZE"}]
    if not filters:
        raise UserError("Binance did not return quantity filters.")
    steps=[Fraction(Decimal(f["stepSize"])) for f in filters if Decimal(f["stepSize"])>0]
    if not steps:
        raise UserError("Binance did not return a valid quantity step.")
    denominator=lcm(*(step.denominator for step in steps))
    units=lcm(*(int(step*denominator) for step in steps))
    increment=Decimal(units)/Decimal(denominator)
    minimum=max(Decimal(f["minQty"]) for f in filters)
    minimum=max(increment,(minimum/increment).to_integral_value(rounding=ROUND_UP)*increment)
    maxima=[Decimal(f["maxQty"]) for f in filters if Decimal(f["maxQty"])>0]
    notional=max((Decimal(f["minNotional"]) for f in info["filters"] if
        (f["filterType"]=="MIN_NOTIONAL" and f.get("applyToMarket") is True)
        or (f["filterType"]=="NOTIONAL" and f.get("applyMinToMarket") is True)),default=ZERO)
    return increment, minimum, min(maxima) if maxima else None, notional


def sell_limits():
    """Only public rules; cache across tabs for five minutes."""
    with SELL_LIMIT_LOCK:
        if SELL_LIMIT_CACHE["value"] and time.monotonic()-SELL_LIMIT_CACHE["at"]<300:
            return SELL_LIMIT_CACHE["value"]
        query=urlencode({"symbols":json.dumps(sorted(PAIRS),separators=(",",":"))})
        result=demo_get("/api/v3/exchangeInfo",query)
        limits={}
        for info in result["symbols"]:
            if info.get("symbol") in PAIRS:
                _,minimum,_,notional=market_sell_rules(info)
                limits[info["symbol"]]={"min_qty":text(minimum),"min_notional":text(notional)}
        SELL_LIMIT_CACHE.update(at=time.monotonic(),value=limits)
        return limits


def close_quantity(symbol, position_qty, available, exchange):
    """Round an owned position down to both exchange lot filters."""
    info=next((x for x in exchange["symbols"] if x["symbol"]==symbol),{})
    if (info.get("status")!="TRADING" or "MARKET" not in info.get("orderTypes", ())
            or not info.get("isSpotTradingAllowed",False)):
        raise UserError("This market does not currently allow Spot market orders.")
    step,minimum,maximum,_=market_sell_rules(info)
    held=Decimal(position_qty)
    if Decimal(available)<held:
        raise UserError("Available coins are below this Tradebot position. No sell was sent.")
    if maximum is not None and held>maximum:
        raise UserError("This position exceeds Binance's maximum market order size.")
    qty=(held/step).to_integral_value(rounding=ROUND_DOWN)*step
    if qty<minimum:
        raise UserError(f"This leftover is {text(held)}. Binance needs at least {text(minimum)} {symbol[:-4]} for a sell.")
    return text(qty)


def close_position(db, symbol, request_id, creds):
    """Close only a tracked Demo long; never liquidate other account balances."""
    if symbol not in PAIRS or not isinstance(request_id, str) or len(request_id) != 24:
        raise UserError("Invalid close request.")
    if any(c not in "0123456789abcdef" for c in request_id):
        raise UserError("Invalid close reference.")
    ref = "dash-close-" + request_id
    cid = "TB_" + hashlib.sha256(ref.encode()).hexdigest()[:30]
    with CLOSE_LOCK:
        previous = db.execute("SELECT symbol,status FROM orders WHERE client_order_id=?", (cid,)).fetchone()
        if previous:
            if previous[0] != symbol:
                raise UserError("Close reference already used.")
            return {"status": previous[1], "reference": ref}
        pos = next((p for p in journal(db)["positions"] if p["symbol"] == symbol), None)
        if not pos or not pos["closable"]:
            raise UserError("There is no eligible Tradebot position to close for this pair.")
        if pos["protected_close"]:
            return protected_close(db,symbol,pos,request_id,creds,close_quantity,
                                   send=request_demo,public=demo_get)
        open_orders = request_demo("GET", "/api/v3/openOrders", {"symbol": symbol}, creds)
        if open_orders:
            raise UserError("Binance has an open order for this pair. Review it before closing.")
        account = request_demo("GET", "/api/v3/account", {"omitZeroBalances": "true"}, creds)
        if account.get("accountType") != "SPOT":
            raise UserError("The configured account is not Spot Demo.")
        free = next((a["free"] for a in account["balances"] if a["asset"] == symbol[:-4]), "0")
        quantity = close_quantity(symbol, pos["quantity"], free,
                                  demo_get("/api/v3/exchangeInfo", urlencode({"symbol": symbol})))
        price = Decimal(demo_get("/api/v3/ticker/price", urlencode({"symbol": symbol}))["price"])
        from demo_orders import MAX_USDT
        if Decimal(quantity) * price > MAX_USDT:
            raise UserError("The estimated close value exceeds the 25 USDT Demo test cap.")
        params = {"symbol": symbol, "side": "SELL", "type": "MARKET", "quantity": quantity,
                  "newClientOrderId": cid, "newOrderRespType": "FULL"}
        # Binance validates filters and account permissions without executing this test request.
        request_demo("POST", "/api/v3/order/test", params, creds)
        return {"status": submit(db, params, ref, creds), "reference": ref}


class Dashboard(BaseHTTPRequestHandler):
    """Serve the single-user application on loopback only."""
    def log_message(self, *_):
        pass

    def request_origin(self):
        return accepted_origin(self.headers,self.client_address[0],self.server.address,
                               getattr(self.server,"tail_access",None))

    def out(self, value, status=200, kind="application/json"):
        if not isinstance(value, bytes):
            value = json.dumps(value, allow_nan=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", kind if kind.startswith("image/") else kind + "; charset=utf-8")
        self.send_header("Content-Length", str(len(value)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy",
                         "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; connect-src 'self'; base-uri 'none'; frame-ancestors 'none'")
        try:
            self.end_headers()
            self.wfile.write(value)
        except (BrokenPipeError, ConnectionResetError):
            # Navigating to a different page can discard an in-flight poll.
            pass

    def do_GET(self):
        if not self.request_origin():
            return self.out({"error":"Use the local dashboard or connect with your allowed Tailscale account."},403)
        route = urlsplit(self.path)
        try:
            if route.path in FILES or route.path in PAGES:
                file, mime = FILES.get(route.path, FILES["/"])
                return self.out((STATIC / file).read_bytes(), kind=mime)
            if route.path == "/api/journal":
                with closing(init_db(DEFAULT_DB)) as db:
                    engine = getattr(self.server,"auto_engine",DemoAuto(False))
                    return self.out({**journal(db), **engine.state(db),
                                     "csrf": self.server.csrf, "close_enabled": self.server.manual_close})
            if route.path == "/api/watch":
                engine=getattr(self.server,"auto_engine",None)
                return self.out(engine.watch.snapshot() if engine else {"connected":False,"pairs":[]})
            if route.path == "/api/live-account":
                live = live_preview.snapshot()
                if not live["configured"]:
                    return self.out(live)
                return self.out({"configured": True, **account_fields(live["account"], live["orders"])})
            if route.path == "/api/account":
                return self.out(private_snapshot(demo_credentials()))
            if route.path == "/api/sell-limits":
                return self.out(sell_limits())
            if route.path == "/api/quotes":
                prices = demo_get("/api/v3/ticker/price", urlencode(
                    {"symbols": json.dumps(sorted(PAIRS), separators=(",", ":"))}))
                return self.out({q["symbol"]: text(Decimal(q["price"]))
                                 for q in prices if q["symbol"] in PAIRS})
            if route.path == "/api/market":
                query = parse_qs(route.query)
                return self.out(market(query.get("symbol", ["BTCUSDT"])[0], query.get("interval", ["1m"])[0]))
            return self.out({"error": "Not found."}, 404)
        except PUBLIC_ERRORS as exc:
            return self.out({"error": tone(exc)}, 400 if isinstance(exc, UserError) else 503)

    def do_POST(self):
        origin=self.request_origin()
        if (not origin or self.headers.get_all("Origin",[]) != [origin]
                or not secrets.compare_digest(self.headers.get("X-Tradebot-Token", ""), self.server.csrf)
                or self.headers.get("Content-Type") != "application/json"):
            return self.out({"error": "Request did not come from this dashboard."}, 403)
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 1 <= size <= 1024:
                return self.out({"error": "Invalid request size."}, 400)
            data = json.loads(self.rfile.read(size))
            if not isinstance(data, dict):
                raise UserError("Invalid dashboard request.")
            if self.path == "/api/auto":
                enabled = data.get("enabled")
                if type(enabled) is not bool:
                    raise UserError("Invalid automatic trading setting.")
                engine = getattr(self.server,"auto_engine",None)
                if not engine:
                    return self.out({"error":"This run has no Demo engine."},409) if enabled else self.out({"auto":False})
                with closing(init_db(DEFAULT_DB)) as db:
                    ok, reason = engine.set(db,enabled,data.get("acknowledged") is True)
                    if not ok:
                        return self.out({"error":reason},409)
                    return self.out(engine.state(db))
            if self.path == "/api/protection-sync":
                from protection import ProtectionError, sync
                ref = data.get("ref")
                if not isinstance(ref,str) or not 1 <= len(ref) <= 40:
                    raise UserError("Invalid protection reference.")
                try:
                    with closing(init_db(DEFAULT_DB)) as db:
                        return self.out({"state":sync(db,ref,demo_credentials())})
                except ProtectionError as exc:
                    raise UserError(str(exc)) from None
            if self.path in {"/api/remainder-preview","/api/remainder-sell"}:
                if data.get("symbol")!="BTCUSDT":
                    raise UserError("This option is only for a BTC Spot Demo leftover.")
                selling=self.path=="/api/remainder-sell"
                if selling and (not self.server.manual_close or data.get("confirmed") is not True):
                    raise UserError("Confirm the combined Demo sale before sending it.")
                with CLOSE_LOCK, closing(init_db(DEFAULT_DB)) as db:
                    if selling:
                        rid=data.get("request_id")
                        if not isinstance(rid,str) or len(rid)!=24 or any(c not in "0123456789abcdef" for c in rid):
                            raise UserError("Invalid sale reference.")
                        cref="dash-remainder-"+rid
                        cid="TB_"+hashlib.sha256(cref.encode()).hexdigest()[:30]
                        previous=db.execute("SELECT status FROM orders WHERE client_order_id=? AND symbol='BTCUSDT'",(cid,)).fetchone()
                        if previous:
                            return self.out({"status":previous[0],"reference":cref})
                    pos=next((p for p in journal(db)["positions"] if p["symbol"]=="BTCUSDT"),None)
                    if not pos or not pos["closable"] or pos.get("protected_close"):
                        raise UserError("There is no unprotected BTC leftover ready for this sale.")
                    try:
                        creds=demo_credentials()
                        if not selling:
                            return self.out(preview_remainder("BTCUSDT",pos["quantity"],creds,market_sell_rules))
                        return self.out(sell_remainder(db,"BTCUSDT",pos["quantity"],data.get("approved_qty"),
                                                     rid,creds,market_sell_rules))
                    except RemainderError as exc:
                        return self.out({"error":str(exc)},409)
                    except PUBLIC_ERRORS as exc:
                        row=db.execute("SELECT status FROM orders WHERE client_order_id=?",(cid,)).fetchone() if selling else None
                        if row and row[0]!="REJECTED":
                            return self.out({"error":"Binance did not confirm the combined sell. Do not repeat it.",
                                             "uncertain":True},503)
                        return self.out({"error":"No combined sell was sent. "+tone(exc)},409)
            if self.path != "/api/close":
                return self.out({"error": "Not found."}, 404)
            if not self.server.manual_close:
                return self.out({"error": "Manual closing is disabled for this dashboard run."}, 409)
            if not isinstance(data.get("symbol"), str):
                raise UserError("Invalid pair.")
            with closing(init_db(DEFAULT_DB)) as db:
                symbol, ref = data["symbol"], data.get("request_id")
                try:
                    return self.out(close_position(db,symbol,ref,demo_credentials()))
                except PUBLIC_ERRORS as exc:
                    # If a sell intent exists, its exchange status is the source of truth.
                    linked = "TB_"+hashlib.sha256(("dash-close-"+ref).encode()).hexdigest()[:30] if isinstance(ref,str) else None
                    order = db.execute("SELECT status FROM orders WHERE client_order_id=?",(linked,)).fetchone()
                    if not order and symbol in PAIRS:
                        detail = tone(exc) if isinstance(exc,(UserError,CredentialError,ProtectedCloseError,DemoError)) else "The validation or connection check did not finish."
                        with db:
                            log_activity(db,"error","Manual close not sent",detail,symbol=symbol)
                        return self.out({"error":"No sell was sent. "+detail},409)
                    if order:
                        if order[0]=="REJECTED":
                            return self.out({"error":"Binance refused the sell. "+tone(exc)},409)
                        return self.out({"error":"Binance did not confirm the sell or whether the exits are still active. Check Binance Demo before trying again.",
                                         "uncertain":True},503)
                    raise
        except PUBLIC_ERRORS as exc:
            return self.out({"error": tone(exc)}, 409 if isinstance(exc, UserError) else 503)


def main():
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--allow-demo-close", action="store_true")
    parser.add_argument("--allow-demo-auto", action="store_true")
    parser.add_argument("--remember-demo-auto", action="store_true",
                        help="Restore explicitly enabled Demo mode from this device's journal.")
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("Port must be 1–65535.")
    try:
        proxy_access=configure_tail(os.getenv("TRADEBOT_TAILSCALE_ORIGIN",""),
                                    os.getenv("TRADEBOT_TAILSCALE_LOGIN",""))
    except ValueError as exc:
        parser.error(str(exc))
    with ThreadingHTTPServer(("127.0.0.1", args.port), Dashboard) as server:
        server.address = "127.0.0.1:" + str(args.port)
        server.tail_access = proxy_access
        server.csrf = secrets.token_urlsafe()
        demo_execution = os.environ.get("TRADEBOT_DEMO_ORDERS") == "1"
        server.manual_close = args.allow_demo_close and demo_execution
        server.auto_engine = DemoAuto(args.allow_demo_auto and demo_execution)
        if args.remember_demo_auto and server.auto_engine.available:
            with closing(init_db(DEFAULT_DB)) as db:
                last=db.execute("""SELECT outcome FROM events WHERE action='demo_auto'
                                    ORDER BY id DESC LIMIT 1""").fetchone()
                server.auto_engine.enabled=(last==("enabled",))
        threading.Thread(target=server.auto_engine.loop,daemon=True).start()
        monitor=TradeMonitor()
        threading.Thread(target=monitor.loop,daemon=True).start()
        print("Tradebot Dashboard: http://" + server.address, flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            monitor.stop.set()
            server.auto_engine.stop.set()
            server.auto_engine.wake.set()


if __name__ == "__main__":
    main()
