"""A manual Spot Demo sale that combines a journal dust remainder with owned coins."""
from decimal import Decimal, ROUND_UP
import hashlib
import re
from urllib.parse import urlencode

from demo_orders import MAX_USDT, request_demo, submit
from tradebot import demo_get

PREFIX = "manual-demo-remainder:"


class RemainderError(ValueError):
    pass


def prepare(symbol, tracked, credentials, market_rules, sends=None, public=None):
    """Quote one small sell; this function never submits a trade or moves funds."""
    sends=request_demo if sends is None else sends
    public=demo_get if public is None else public
    if symbol!="BTCUSDT":
        raise RemainderError("Combining small balances is currently available for BTC Spot Demo only.")
    q=Decimal(tracked)
    query=urlencode({"symbol":symbol})
    info=next((x for x in public("/api/v3/exchangeInfo",query)["symbols"] if x["symbol"]==symbol),{})
    if (info.get("status")!="TRADING" or info.get("isSpotTradingAllowed") is not True
            or "MARKET" not in info.get("orderTypes",())):
        raise RemainderError("Binance Spot Demo is not accepting this BTC market sell.")
    step,min_qty,max_qty,min_notional=market_rules(info)
    if not 0<q<min_qty:
        raise RemainderError("This option is only for a tracked BTC leftover below the sell quantity minimum.")
    bid=Decimal(public("/api/v3/ticker/bookTicker",query)["bidPrice"])
    if not bid.is_finite() or bid<=0:
        raise RemainderError("Binance has not provided a current BTC bid.")
    reference=bid
    if min_notional:
        limits=[f for f in info["filters"] if
                (f["filterType"]=="MIN_NOTIONAL" and f.get("applyToMarket") is True)
                or (f["filterType"]=="NOTIONAL" and f.get("applyMinToMarket") is True)]
        windows={int(f.get("avgPriceMins",0)) for f in limits}
        if windows != {0}:
            avg=public("/api/v3/avgPrice",query)
            if windows!={int(avg["mins"])}:
                raise RemainderError("Could not verify the market-sell reference price.")
            reference=Decimal(avg["price"])
        if not reference.is_finite() or reference<=0:
            raise RemainderError("Could not verify the market-sell reference price.")
    target=max(min_qty,min_notional/reference)
    total=(target/step).to_integral_value(rounding=ROUND_UP)*step
    if (max_qty is not None and total>max_qty) or total*bid>MAX_USDT:
        raise RemainderError("The estimated minimum sell exceeds the Demo test cap.")
    account=sends("GET","/api/v3/account",{"omitZeroBalances":"true"},credentials)
    if account.get("accountType")!="SPOT" or account.get("canTrade") is not True:
        raise RemainderError("Binance did not confirm a trading-enabled Spot Demo account.")
    available=Decimal(next((b["free"] for b in account["balances"] if b["asset"]=="BTC"),"0"))
    return {"symbol":symbol,"tracked":format(q,"f"),"extra":format(total-q,"f"),
            "quantity":format(total,"f"),"free":format(available,"f"),
            "eligible":available>=total,"estimate_usdt":format(total*bid,"f"),
            "min_usdt":format(min_notional,"f")}


def sell(db, symbol, tracked, approved_qty, request_id, creds, market_rules, sends=None, public=None):
    """Require an explicit quantity limit; no buys, transfers, or automatic resends."""
    sends=request_demo if sends is None else sends
    if not isinstance(request_id,str) or not re.fullmatch(r"[a-f0-9]{24}",request_id):
        raise RemainderError("Invalid sale reference.")
    if not isinstance(approved_qty,str) or not re.fullmatch(r"[0-9]{1,6}(?:\.[0-9]{1,12})?",approved_qty):
        raise RemainderError("Preview the exact sell amount before confirming.")
    ref="dash-remainder-"+request_id
    cid="TB_"+hashlib.sha256(ref.encode()).hexdigest()[:30]
    row=db.execute("SELECT symbol,status FROM orders WHERE client_order_id=?",(cid,)).fetchone()
    if row:
        if row[0]!=symbol:
            raise RemainderError("This request reference is already in use.")
        return {"status":row[1],"reference":ref}
    plan=prepare(symbol,tracked,creds,market_rules,sends,public)
    if not plan["eligible"]:
        raise RemainderError("There is not enough free BTC in the Demo account. No sell was sent.")
    if Decimal(plan["quantity"])>Decimal(approved_qty):
        raise RemainderError("The sell minimum changed. Review a fresh preview before confirming.")
    if sends("GET","/api/v3/openOrders",{"symbol":symbol},creds):
        raise RemainderError("Binance shows another BTC order. No sell was sent.")
    order={"symbol":symbol,"side":"SELL","type":"MARKET","quantity":plan["quantity"],
           "newClientOrderId":cid,"newOrderRespType":"FULL"}
    sends("POST","/api/v3/order/test",order,creds)
    return {"status":submit(db,order,ref,creds,send=sends,strategy=PREFIX+ref),"reference":ref}
