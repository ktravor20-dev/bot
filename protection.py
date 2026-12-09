"""Mandatory exchange-side take profit and stop loss for new Spot Demo entries."""
import argparse
from contextlib import closing
from decimal import Decimal, InvalidOperation, ROUND_DOWN, ROUND_UP
from fractions import Fraction
import hashlib
import json
from math import lcm
import os
import re
from urllib.parse import urlencode

from demo_config import demo_credentials
from demo_orders import DemoError, MAX_USDT, NONTERMINAL, PAIRS, reconcile, request_demo, valid_id
from tradebot import DEFAULT_DB, demo_get, init_db
from trade_activity import add as log_activity, order_change

DEFAULT_STOP = "1.5"
DEFAULT_TARGET = "3.0"
MAX_PLANNED_LOSS_USDT = Decimal("1")
AUTO_MAX_OPEN = 3
ROUND_TRIP_RISK_BUFFER = Decimal("0.004")
MAX_FREE_USDT_FRACTION = Decimal("0.02")
USDT_CENT = Decimal("0.01")
PORTFOLIO_STATES = {"UNKNOWN", "ACCEPTED", "ENTRY_PENDING", "ACTIVE", "NEEDS_ATTENTION", "CHECK_DELAYED", "CLOSE_PENDING"}


class ProtectionError(ValueError):
    """A safe-to-display refusal or an exchange protection state warning."""


def decimal(value):
    try:
        d = Decimal(str(value))
    except InvalidOperation:
        raise ProtectionError("Invalid price, quantity or fee.") from None
    if not d.is_finite() or d < 0:
        raise ProtectionError("Invalid price, quantity or fee.")
    return d


def wire(value):
    return format(value, "f")


def step_round(value, step, mode=ROUND_DOWN):
    if step <= 0:
        raise ProtectionError("No valid exchange tick or lot size.")
    return (value / step).to_integral_value(rounding=mode) * step


def floor_for_lots(raw, lots):
    steps = [Fraction(decimal(f["stepSize"])) for f in lots if decimal(f["stepSize"]) > 0]
    if not steps:
        raise ProtectionError("No valid Binance quantity increment.")
    denom = lcm(*(x.denominator for x in steps))
    combined = Decimal(lcm(*(int(x*denom) for x in steps))) / Decimal(denom)
    qty = step_round(raw, combined)
    for f in lots:
        minimum, maximum = decimal(f["minQty"]), decimal(f["maxQty"])
        if qty <= 0 or qty < minimum or (maximum and qty > maximum):
            raise ProtectionError("Entry or protection quantity is outside Binance limits.")
    return qty


def planned_loss(qty, entry, stop):
    """Estimate stop loss from the full entry quantity plus a cost buffer."""
    return decimal(qty)*(decimal(entry)-decimal(stop)+decimal(entry)*ROUND_TRIP_RISK_BUFFER)


def validate_inputs(symbol, usdt, ref, stop, target):
    if symbol not in PAIRS or not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", ref):
        raise ProtectionError("Invalid Spot pair or order reference.")
    if not re.fullmatch(r"[0-9]{1,3}(?:\.[0-9]{1,2})?", usdt) or not 0 < decimal(usdt) <= MAX_USDT:
        raise ProtectionError("Use a positive entry budget up to 25 USDT with at most two decimals.")
    if (not re.fullmatch(r"[0-9]{1,2}(?:\.[0-9]{1,2})?", stop)
        or not re.fullmatch(r"[0-9]{1,2}(?:\.[0-9]{1,2})?", target)
        or not Decimal(".25") <= decimal(stop) <= Decimal("10")
        or not Decimal(".25") <= decimal(target) <= Decimal("20")):
        raise ProtectionError("Stop must be 0.25–10%; target must be 0.25–20%.")


def ids(ref):
    digest = hashlib.sha256(ref.encode()).hexdigest()[:29]
    return tuple("TB" + prefix + "_" + digest for prefix in ("L", "B", "T", "S"))


def prices_and_qty(symbol, usdt, ref, stop, target, market_data, ask, last, fee):
    validate_inputs(symbol, usdt, ref, stop, target)
    if (market_data.get("symbol") != symbol or not market_data.get("isSpotTradingAllowed")
        or market_data.get("status") != "TRADING" or market_data.get("otoAllowed") is not True
        or market_data.get("ocoAllowed") is not True
        or not {"LIMIT", "LIMIT_MAKER", "STOP_LOSS"} <= set(market_data.get("orderTypes", ()))):
        raise ProtectionError("This Demo pair does not advertise the required linked order types.")
    filters = {f["filterType"]: f for f in market_data["filters"]}
    rules = filters["PRICE_FILTER"]
    tick = decimal(rules["tickSize"])
    entry = step_round(decimal(ask), tick, ROUND_UP)
    if entry <= 0:
        raise ProtectionError("Demo ask unavailable.")
    below = step_round(entry * (1 - decimal(stop)/100), tick, ROUND_UP)
    above = step_round(entry * (1 + decimal(target)/100), tick, ROUND_UP)
    last = decimal(last)
    low, high = decimal(rules["minPrice"]), decimal(rules["maxPrice"])
    if not (0 < below < min(last, entry) <= max(last, entry) < above):
        raise ProtectionError("The current market is outside valid bracket levels.")
    if any(p < low or (high and p > high) for p in (entry, below, above)):
        raise ProtectionError("A linked order price is outside Binance limits.")
    lot = filters["LOT_SIZE"]
    loss_per_coin=planned_loss("1",entry,below)
    amount = floor_for_lots(min(decimal(usdt)/entry,MAX_PLANNED_LOSS_USDT/loss_per_coin), [lot])
    if planned_loss(amount,entry,below)>MAX_PLANNED_LOSS_USDT:
        raise ProtectionError("Estimated planned loss exceeds 1 USDT.")
    fee = decimal(fee)
    if fee >= Decimal(".05"):
        raise ProtectionError("Could not establish a reasonable base-asset commission.")
    protect_lots = [lot]
    if "MARKET_LOT_SIZE" in filters:
        protect_lots.append(filters["MARKET_LOT_SIZE"])
    # Assume no BNB discount and leave one base precision unit for fee rounding.
    fee_unit = Decimal(1).scaleb(-int(market_data["baseAssetPrecision"]))
    protected = floor_for_lots(amount * (1-fee) - fee_unit if fee else amount, protect_lots)
    for name in ("MIN_NOTIONAL", "NOTIONAL"):
        f = filters.get(name)
        if not f:
            continue
        lo, hi = decimal(f["minNotional"]), decimal(f.get("maxNotional", "0"))
        for notional in (amount*entry, protected*above, protected*below):
            if notional < lo or (hi and notional > hi):
                raise ProtectionError("Entry and both exits must meet Binance’s notional limits.")
    listing, buy, tp, sl = ids(ref)
    return dict(symbol=symbol, listClientOrderId=listing, workingType="LIMIT", workingSide="BUY",
                workingClientOrderId=buy, workingPrice=wire(entry), workingQuantity=wire(amount),
                workingTimeInForce="FOK", pendingSide="SELL", pendingQuantity=wire(protected),
                pendingAboveType="LIMIT_MAKER", pendingAboveClientOrderId=tp,
                pendingAbovePrice=wire(above), pendingBelowType="STOP_LOSS",
                pendingBelowClientOrderId=sl, pendingBelowStopPrice=wire(below),
                newOrderRespType="RESULT")


def fresh_entry_budget(requested, credentials, send):
    """Cap an entry at 2% of free (not locked) Spot Demo USDT, rounded down."""
    account = send("GET", "/api/v3/account", {"omitZeroBalances": "false"}, credentials)
    if (not isinstance(account, dict) or account.get("accountType") != "SPOT"
            or account.get("canTrade") is not True or not isinstance(account.get("balances"), list)):
        raise ProtectionError("Could not verify a trading-enabled Spot Demo balance.")
    balances = account["balances"]
    if any(not isinstance(row, dict) for row in balances):
        raise ProtectionError("Spot Demo returned an invalid balance list.")
    rows = [row for row in balances if row.get("asset") == "USDT"]
    if len(rows) != 1:
        raise ProtectionError("Could not verify a unique available USDT balance.")
    free = rows[0].get("free")
    if not isinstance(free, str) or not re.fullmatch(r"[0-9]{1,24}(?:\.[0-9]{1,18})?", free):
        raise ProtectionError("Spot Demo returned an invalid available USDT balance.")
    amount = min(decimal(requested), MAX_USDT, decimal(free) * MAX_FREE_USDT_FRACTION)
    budget = amount.quantize(USDT_CENT, rounding=ROUND_DOWN)
    if budget <= 0:
        raise ProtectionError("The 2% available-USDT allocation is too small for an entry.")
    return budget


def prepare(symbol, usdt, ref, stop, target, credentials, public=None, send=None):
    public = demo_get if public is None else public
    send = request_demo if send is None else send
    validate_inputs(symbol, usdt, ref, stop, target)
    query = urlencode({"symbol": symbol})
    response = public("/api/v3/exchangeInfo", query)
    info = next((s for s in response["symbols"] if s.get("symbol") == symbol), {})
    ask = public("/api/v3/ticker/bookTicker", query)["askPrice"]
    last = public("/api/v3/ticker/price", query)["price"]
    capped = wire(fresh_entry_budget(usdt, credentials, send))
    draft = prices_and_qty(symbol, capped, ref, stop, target, info, ask, last, "0")
    test = send("POST", "/api/v3/order/test",
        {"symbol":symbol,"side":"BUY","type":"LIMIT","timeInForce":"FOK",
         "quantity":draft["workingQuantity"],"price":draft["workingPrice"],
         "computeCommissionRates":"true"}, credentials)
    fees = sum((decimal(test[k]["taker"]) for k in
                ("standardCommissionForOrder","specialCommissionForOrder","taxCommissionForOrder")), Decimal(0))
    # Requote after signing the preflight. The FOK buy is a limit, never a market
    # order; permit at most a small buffer over the latest ask without changing its budget.
    fresh_ask = decimal(public("/api/v3/ticker/bookTicker", query)["askPrice"])
    fresh_last = public("/api/v3/ticker/price", query)["price"]
    return prices_and_qty(symbol,capped,ref,stop,target,info,fresh_ask*Decimal("1.0025"),fresh_last,fees)


def tracked_positions(db, dust_rules=None):
    """Only ignore leftovers from an exchange-confirmed protected exit."""
    from dashboard_server import journal
    out=[]
    for p in journal(db)["positions"]:
        limit=(dust_rules or {}).get(p["symbol"],{}).get("min_qty")
        settled=p["protection_state"] in {"EXIT_FILLED","MANUALLY_CLOSED"}
        if not (settled and limit is not None and decimal(p["quantity"])<decimal(limit)):
            out.append(p)
    return out


def coverage_symbols(db, dust_rules=None):
    """Count tracked inventory and unresolved or active linked orders conservatively."""
    active={p["symbol"] for p in tracked_positions(db,dust_rules)}
    active.update(sym for sym,state in db.execute("SELECT symbol,state FROM protection_lists")
                  if state in PORTFOLIO_STATES)
    active.update(sym for sym,state in db.execute("SELECT symbol,status FROM orders")
                  if state in NONTERMINAL)
    return active


def reserve_list(db, params, ref, budget, dust_rules=None):
    listing, buy, tp, sl = ids(ref)
    symbol = params["symbol"]
    import time
    with db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT 1 FROM protection_lists WHERE ref=?", (ref,)).fetchone():
            raise ProtectionError("Reference already used. Sync that list instead of resubmitting.")
        if ref.startswith("demo-auto-"):
            portfolio=coverage_symbols(db,dust_rules)
            if symbol in portfolio or len(portfolio)>=AUTO_MAX_OPEN or decimal(budget)>15:
                raise ProtectionError("The automatic Demo portfolio or order cap is already reached.")
        if any(status in PORTFOLIO_STATES for (status,) in db.execute(
                "SELECT state FROM protection_lists WHERE symbol=?", (symbol,))):
            raise ProtectionError("Resolve the earlier protection list for this pair first.")
        order_states = db.execute("SELECT status FROM orders WHERE symbol=?", (symbol,))
        if any(status in NONTERMINAL for (status,) in order_states):
            raise ProtectionError("This pair has an unresolved journal order.")
        # Do not blend an old unprotected long with a new protected entry.
        if any(p["symbol"] == symbol for p in tracked_positions(
                db,dust_rules if ref.startswith("demo-auto-") else None)):
            raise ProtectionError("There is already a Tradebot position for this pair.")
        sig = db.execute("INSERT INTO signals(strategy,symbol,candle_close_ms,decision) VALUES (?,?,?,?)",
                         ("bracket:" + ref, symbol, time.time_ns()//1000000,"BUY")).lastrowid
        db.executemany("""INSERT INTO orders(client_order_id,signal_id,symbol,side,status,requested_quote)
                        VALUES (?,?,?,?,?,?)""",
                       [(cid,sig,symbol,side,status,quote) for cid,side,status,quote in (
                           (buy,"BUY","SUBMISSION_UNKNOWN",budget),
                           (tp,"SELL","SUBMISSION_UNKNOWN",None),
                           (sl,"SELL","SUBMISSION_UNKNOWN",None))])
        db.execute("""INSERT INTO protection_lists(ref,list_client_id,symbol,entry_id,target_id,stop_id,
                   entry_price,target_price,stop_price,quantity,state) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                   (ref,listing,symbol,buy,tp,sl,params["workingPrice"],params["pendingAbovePrice"],
                    params["pendingBelowStopPrice"],params["pendingQuantity"],"UNKNOWN"))


def save_link(db, ref, response):
    listing, buy, tp, sl = ids(ref)
    row = db.execute("SELECT symbol,exchange_id FROM protection_lists WHERE ref=?", (ref,)).fetchone()
    symbol, previous = row
    oid = valid_id(response["orderListId"])
    legs = response["orders"]
    if (response.get("symbol") != symbol or response.get("listClientOrderId") != listing
        or previous not in (None,oid) or len(legs)!=3
        or {o.get("clientOrderId") for o in legs} != {buy,tp,sl}
        or any(o.get("symbol")!=symbol for o in legs)):
        raise ProtectionError("Binance returned an unexpected linked order identity.")
    with db:
        for leg in legs:
            cid, id_ = leg["clientOrderId"],valid_id(leg["orderId"])
            old = db.execute("SELECT exchange_order_id FROM orders WHERE client_order_id=?", (cid,)).fetchone()
            if not old or old[0] not in (None,id_):
                raise ProtectionError("Linked order ID does not match the journal.")
            db.execute("UPDATE orders SET exchange_order_id=? WHERE client_order_id=?", (id_,cid))
        db.execute("UPDATE protection_lists SET exchange_id=? WHERE ref=?",(oid,ref))
        accepted=db.execute("UPDATE protection_lists SET state='ACCEPTED' WHERE ref=? AND state='UNKNOWN'",(ref,))
        if accepted.rowcount:
            log_activity(db,"info","Linked buy accepted","Waiting for Binance to confirm the buy and both exits.",
                         symbol=symbol,order_id=buy,state="SUBMISSION_UNKNOWN")


def submit_list(db, params, ref, budget, credentials, send=None, dust_rules=None, pre_submit=None):
    send = request_demo if send is None else send
    if (params.get("workingSide"),params.get("workingType"),params.get("workingTimeInForce"),
        params.get("pendingSide"),params.get("pendingAboveType"),params.get("pendingBelowType")) != (
        "BUY","LIMIT","FOK","SELL","LIMIT_MAKER","STOP_LOSS"):
        raise ProtectionError("Only protected fill-or-kill Demo entries may be sent.")
    if (params["listClientOrderId"],params["workingClientOrderId"],params["pendingAboveClientOrderId"],
        params["pendingBelowClientOrderId"]) != ids(ref):
        raise ProtectionError("Invalid linked order identifiers.")
    max_entry_value = decimal(params["workingPrice"]) * decimal(params["workingQuantity"])
    if not 0 < max_entry_value <= decimal(budget) <= MAX_USDT:
        raise ProtectionError("Entry exceeds the requested Demo order budget.")
    if not (0 < decimal(params["pendingBelowStopPrice"]) < decimal(params["workingPrice"])
             < decimal(params["pendingAbovePrice"]) and
             0 < decimal(params["pendingQuantity"]) <= decimal(params["workingQuantity"])):
        raise ProtectionError("Both protective legs must be valid.")
    if planned_loss(params["workingQuantity"],params["workingPrice"],
                    params["pendingBelowStopPrice"])>MAX_PLANNED_LOSS_USDT:
        raise ProtectionError("Estimated planned loss exceeds 1 USDT. No order was sent.")
    if send("GET","/api/v3/openOrders",{"symbol":params["symbol"]},credentials):
        raise ProtectionError("Binance already has an order for this pair.")
    # Recheck against the current exchange balance, not the earlier preview or dashboard snapshot.
    if max_entry_value > fresh_entry_budget(budget, credentials, send):
        raise ProtectionError("Available USDT changed; entry exceeds the 2% cap. Preview it again.")
    if pre_submit is not None and not pre_submit():
        raise ProtectionError("The signal or Demo quote expired before submission.")
    reserve_list(db,params,ref,budget,dust_rules)
    if pre_submit is not None and not pre_submit():
        with db:
            db.execute("UPDATE protection_lists SET state='REJECTED' WHERE ref=? AND exchange_id IS NULL",(ref,))
            db.executemany("UPDATE orders SET status='REJECTED' WHERE client_order_id=?",
                           [(id_,) for id_ in ids(ref)[1:]])
        raise ProtectionError("The signal or quote expired. Binance was not sent an order.")
    try:
        response = send("POST","/api/v3/orderList/otoco",params,credentials)
    except DemoError as err:
        # Validation/refusal codes below are non-executing; any ambiguous result remains UNKNOWN.
        if err.code in {-1013,-1021,-1022,-1100,-1101,-1102,-1103,-1111,-1116,-1121,-2014,-2015}:
            with db:
                db.execute("UPDATE protection_lists SET state='REJECTED' WHERE ref=? AND exchange_id IS NULL",(ref,))
                db.executemany("UPDATE orders SET status='REJECTED' WHERE client_order_id=?",
                               [(id_,) for id_ in ids(ref)[1:]])
                order_change(db,ids(ref)[1],params["symbol"],"BUY","REJECTED",err.code)
        else:
            with db:
                order_change(db,ids(ref)[1],params["symbol"],"BUY","SUBMISSION_UNKNOWN",err.code)
        raise
    except (OSError, ValueError, KeyError, TypeError):
        with db:
            order_change(db,ids(ref)[1],params["symbol"],"BUY","SUBMISSION_UNKNOWN")
        raise
    try:
        save_link(db,ref,response)
    except (ProtectionError, ValueError, KeyError, TypeError, AttributeError):
        # Some terminal acknowledgments omit complete leg identities. Look up the
        # canonical list once by its fixed client ID; never send a second POST.
        found=send("GET","/api/v3/orderList",{"origClientOrderId":ids(ref)[0]},credentials)
        save_link(db,ref,found)
    return "ACCEPTED_UNVERIFIED"


def classify(db,row):
    ref,symbol,buy,tp,sl,size = row
    recs = {cid:status for cid,status in db.execute(
        "SELECT client_order_id,status FROM orders WHERE client_order_id IN (?,?,?)",(buy,tp,sl))}
    state = "NEEDS_ATTENTION"
    entry, target, stop = (recs.get(cid) for cid in (buy,tp,sl))
    buy_fills = db.execute("SELECT quantity,fee,fee_asset FROM fills WHERE client_order_id=?",(buy,)).fetchall()
    bought = sum((decimal(q)-(decimal(f) if a==symbol[:-4] else 0) for q,f,a in buy_fills), Decimal(0))
    sold = sum((decimal(q)+(decimal(f) if a==symbol[:-4] else 0) for q,f,a in db.execute(
        "SELECT quantity,fee,fee_asset FROM fills WHERE client_order_id IN (?,?)",(tp,sl))),Decimal(0))
    prefix="manual-demo-protected:"+ref+":"
    manual = db.execute("""SELECT o.status,o.client_order_id FROM orders o JOIN signals s ON s.id=o.signal_id
                           WHERE substr(s.strategy,1,?)=?""",(len(prefix),prefix)).fetchall()
    manual_fills=sum((decimal(q) for status,cid in manual for (q,) in db.execute(
        "SELECT quantity FROM fills WHERE client_order_id=?",(cid,))),Decimal(0))
    if manual_fills>=decimal(size) and target in {"CANCELED","EXPIRED"} and stop in {"CANCELED","EXPIRED"}:
        state="MANUALLY_CLOSED"
    elif any(status in NONTERMINAL for status,cid in manual):
        state="CLOSE_PENDING"
    elif not bought and entry in {"CANCELED","REJECTED","EXPIRED","EXPIRED_IN_MATCH"}:
        state = "NO_ENTRY"
    elif not bought and entry in {"NEW","PENDING_NEW"}:
        state = "ENTRY_PENDING"
    elif entry=="FILLED" and bought>=decimal(size):
        if sold>=decimal(size):
            state = "EXIT_FILLED"
        elif target=="NEW" and stop=="NEW":
            state = "ACTIVE"
    with db:
        changed=db.execute("UPDATE protection_lists SET state=? WHERE ref=? AND state<>?",(state,ref,state))
        db.execute("UPDATE protection_lists SET checked_at=CURRENT_TIMESTAMP WHERE ref=?",(ref,))
        if changed.rowcount and state=="ACTIVE":
            log_activity(db,"success","Both exits are active","Binance confirmed the take-profit and stop-loss.",
                         symbol=symbol)
        elif changed.rowcount and state=="NEEDS_ATTENTION":
            log_activity(db,"warning","Protective exits need checking","Tradebot could not confirm both exits are working.",
                         symbol=symbol)
        if state=="ACTIVE" and not db.execute(
                "SELECT 1 FROM events WHERE action='protection_verified' AND outcome=?", (ref,)).fetchone():
            db.execute("INSERT INTO events(action,outcome) VALUES ('protection_verified',?)",(ref,))
    return state


def sync(db,ref,credentials,send=None):
    send=request_demo if send is None else send
    row=db.execute("""SELECT ref,symbol,entry_id,target_id,stop_id,quantity
                      FROM protection_lists WHERE ref=?""",(ref,)).fetchone()
    if not row:
        raise ProtectionError("Protection reference not found.")
    state,exchange_id,tp,sl=db.execute(
        "SELECT state,exchange_id,target_price,stop_price FROM protection_lists WHERE ref=?",(ref,)).fetchone()
    if state == "REJECTED":
        return state
    try:
        proven=state in {"ACTIVE","CHECK_DELAYED"} and exchange_id is not None and db.execute(
            "SELECT 1 FROM events WHERE action='protection_verified' AND outcome=?",(ref,)).fetchone()
        if proven:
            # Check both identified exits in one exchange read. If one is absent or
            # different, reconcile every leg individually before drawing conclusions.
            opens=send("GET","/api/v3/openOrders",{"symbol":row[1]},credentials)
            known={o.get("clientOrderId"):o for o in opens if o.get("symbol")==row[1]}
            def matches(cid,kind,field,expected):
                o=known.get(cid,{})
                return (o.get("side")=="SELL" and o.get("status")=="NEW" and o.get("type")==kind
                        and str(o.get("orderListId"))==exchange_id
                        and decimal(o.get(field))==decimal(expected)
                        and decimal(o.get("origQty"))==decimal(row[5]))
            if matches(row[3],"LIMIT_MAKER","price",tp) and matches(row[4],"STOP_LOSS","stopPrice",sl):
                return classify(db,row)
        response=send("GET","/api/v3/orderList",{"origClientOrderId":ids(ref)[0]},credentials)
        save_link(db,ref,response)
        for cid in row[2:5]:
            reconcile(db,row[1],cid,credentials,send=send)
    except (DemoError,ValueError,OSError,KeyError,TypeError,AttributeError):
        with db:
            # A failed read is not proof that an exit was removed. Preserve the
            # last successful verification time, but hold automatic entries.
            changed=db.execute("""UPDATE protection_lists SET state='CHECK_DELAYED'
                               WHERE ref=? AND state IN ('ACTIVE','ACCEPTED','ENTRY_PENDING')""",(ref,))
            if changed.rowcount:
                log_activity(db,"warning","Protection check delayed",
                             "Binance did not return a complete update. Last confirmed exits are kept.",
                             symbol=row[1])
        raise
    return classify(db,row)


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    subs=parser.add_subparsers(dest="action",required=True)
    for name in ("preview","place","sync"):
        p=subs.add_parser(name)
        p.add_argument("--ref",required=True)
        if name!="sync":
            p.add_argument("--symbol",choices=sorted(PAIRS),required=True)
            p.add_argument("--usdt",required=True)
            p.add_argument("--stop-pct",default=DEFAULT_STOP)
            p.add_argument("--target-pct",default=DEFAULT_TARGET)
        if name=="place":
            p.add_argument("--submit-demo",action="store_true")
    args=parser.parse_args(argv)
    if args.action=="place" and (not args.submit_demo or os.getenv("TRADEBOT_DEMO_ORDERS")!="1"):
        parser.error("Placement needs --submit-demo and TRADEBOT_DEMO_ORDERS=1.")
    try:
        credentials=demo_credentials()
        if args.action=="sync":
            with closing(init_db(DEFAULT_DB)) as db:
                print(json.dumps({"state":sync(db,args.ref,credentials),"ref":args.ref}))
            return 0
        plan=prepare(args.symbol,args.usdt,args.ref,args.stop_pct,args.target_pct,credentials)
        if args.action=="preview":
            notional = decimal(plan["workingPrice"]) * decimal(plan["workingQuantity"])
            risk=planned_loss(plan["workingQuantity"],plan["workingPrice"],plan["pendingBelowStopPrice"])
            print(json.dumps({"state":"PREVIEW_ONLY","requestedUSDT":args.usdt,
                              "maximumEntryNotionalUSDT":wire(notional),
                              "estimatedPlannedLossUSDT":wire(risk),**plan}))
            return 0
        with closing(init_db(DEFAULT_DB)) as db:
            state=submit_list(db,plan,args.ref,args.usdt,credentials)
            print(json.dumps({"state":state,"ref":args.ref}))
            # Immediate confirmation of legs is read-only; later transitions can be synced again.
            print(json.dumps({"state":sync(db,args.ref,credentials),"ref":args.ref}))
        return 0
    except (DemoError, ValueError, OSError, KeyError, TypeError) as exc:
        safe = str(exc) if isinstance(exc,(DemoError,ProtectionError)) else "Demo check failed."
        print(safe)
        if args.action=="place":
            print("Do not retry an uncertain submission. Run sync with the same reference.")
        return 1


if __name__=="__main__":
    raise SystemExit(main())
