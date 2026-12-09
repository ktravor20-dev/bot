"""Manually close a verified protected Spot Demo position, with no automatic resend."""
from decimal import Decimal
import hashlib
import time
from urllib.parse import urlencode

from demo_orders import DemoError, NONTERMINAL, request_demo, save_order
from trade_activity import add as activity
from tradebot import demo_get


class ProtectedCloseError(ValueError):
    pass


def verified_bracket(db, symbol):
    return db.execute("""SELECT ref,exchange_id,target_id,stop_id,quantity,target_price,stop_price
                          FROM protection_lists WHERE symbol=? AND state='ACTIVE'
                          ORDER BY rowid DESC LIMIT 1""",(symbol,)).fetchone()


def check_open_exits(open_orders, symbol, bracket):
    ref,list_id,tp,sl,covered,target,stop=bracket
    if not list_id or len(open_orders)!=2:
        raise ProtectedCloseError("Tradebot found other or missing orders. No exits were changed.")
    orders={o.get("clientOrderId"):o for o in open_orders}
    for cid,kind,field,trigger in ((tp,"LIMIT_MAKER","price",target),(sl,"STOP_LOSS","stopPrice",stop)):
        o=orders.get(cid,{})
        if (o.get("symbol")!=symbol or str(o.get("orderListId"))!=list_id or o.get("type")!=kind or
            o.get("side")!="SELL" or o.get("status")!="NEW" or
            Decimal(o.get("executedQty","-1"))!=0 or Decimal(o.get(field,"-1"))!=Decimal(trigger) or
            Decimal(o.get("origQty","-1"))!=Decimal(covered)):
            raise ProtectedCloseError("Binance could not confirm both untouched exits. Nothing was changed.")
    return orders[tp]["orderId"]


def reserve_close(db, symbol, bracket, cid, reference):
    ref,list_id,tp,sl,*_=bracket
    with db:
        db.execute("BEGIN IMMEDIATE")
        if verified_bracket(db,symbol)!=bracket:
            raise ProtectedCloseError("Protection changed. Refresh Positions before trying again.")
        open_rows=db.execute("SELECT client_order_id,status FROM orders WHERE symbol=?",(symbol,)).fetchall()
        if any(status in NONTERMINAL and oid not in {tp,sl} for oid,status in open_rows):
            raise ProtectedCloseError("There is already an unresolved order for this position.")
        if {cid for cid,state in open_rows if cid in {tp,sl} and state=="NEW"}!={tp,sl}:
            raise ProtectedCloseError("The linked exits changed. No sell was sent.")
        signal=db.execute("""INSERT INTO signals(strategy,symbol,candle_close_ms,decision) VALUES (?,?,?,?)""",
                          ("manual-demo-protected:"+ref+":"+reference,symbol,time.time_ns()//1000000,"SELL"))
        db.execute("""INSERT INTO orders(client_order_id,signal_id,symbol,side,status)
                      VALUES (?,?,?,'SELL','SUBMISSION_UNKNOWN')""",(cid,signal.lastrowid,symbol))
        db.execute("UPDATE protection_lists SET state='CLOSE_PENDING' WHERE ref=?",(ref,))


def protected_close(db, symbol, pos, rid, creds, size, send=None, public=None):
    """Verify both exits and use one stop-on-failure cancel-and-sell request."""
    send=request_demo if send is None else send
    public=demo_get if public is None else public
    bracket=verified_bracket(db,symbol)
    if not bracket or not pos.get("closable"):
        raise ProtectedCloseError("The exits are not confirmed or another close is pending.")
    ref="dash-close-"+rid
    cid="TB_"+hashlib.sha256(ref.encode()).hexdigest()[:30]
    account=send("GET","/api/v3/account",{"omitZeroBalances":"true"},creds)
    if account.get("accountType")!="SPOT" or account.get("canTrade") is not True:
        raise ProtectedCloseError("Binance Demo did not confirm that this account can trade.")
    asset=next((a for a in account["balances"] if a["asset"]==symbol[:-4]),None)
    if not asset or Decimal(asset["locked"])<Decimal(bracket[4]):
        raise ProtectedCloseError("Binance did not confirm the coins reserved for these exits.")
    amount=Decimal(asset["free"])+Decimal(bracket[4])
    info=public("/api/v3/exchangeInfo",urlencode({"symbol":symbol}))
    details=next((v for v in info["symbols"] if v["symbol"]==symbol),{})
    if details.get("cancelReplaceAllowed") is not True:
        raise ProtectedCloseError("Binance Demo does not support cancel-and-close for this pair.")
    qty=size(symbol,str(min(Decimal(pos["quantity"]),Decimal(bracket[4]))),amount,info)
    # Validate minimum value before asking Binance to cancel anything. Exchange
    # filters and account balance are still checked again by the exchange.
    bid=Decimal(public("/api/v3/ticker/bookTicker",urlencode({"symbol":symbol}))["bidPrice"])
    if not bid.is_finite() or bid<=0:
        raise ProtectedCloseError("Could not read a valid ETH bid. No sell was sent.")
    minimum=max((Decimal(f.get("minNotional","0")) for f in details["filters"]
                 if f["filterType"] in {"MIN_NOTIONAL","NOTIONAL"}),default=Decimal(0))
    if Decimal(qty)*bid<minimum:
        raise ProtectedCloseError("This position is below Binance’s minimum sell size.")
    target_order_id=check_open_exits(send("GET","/api/v3/openOrders",{"symbol":symbol},creds),
                                   symbol,bracket)
    params=dict(symbol=symbol,side="SELL",type="MARKET",quantity=qty,
                cancelReplaceMode="STOP_ON_FAILURE",cancelRestrictions="ONLY_NEW",
                cancelOrderId=target_order_id,cancelOrigClientOrderId=bracket[2],
                newClientOrderId=cid,newOrderRespType="FULL",orderRateLimitExceededMode="DO_NOTHING")
    reserve_close(db,symbol,bracket,cid,ref)
    try:
        reply=send("POST","/api/v3/order/cancelReplace",params,creds)
    except DemoError as exc:
        cancel,new=exc.cancel_replace or ("","")
        if cancel=="FAILURE" and new=="NOT_ATTEMPTED":
            with db:
                db.execute("UPDATE orders SET status='REJECTED' WHERE client_order_id=? AND status='SUBMISSION_UNKNOWN'",(cid,))
                db.execute("UPDATE protection_lists SET state='CHECK_DELAYED' WHERE ref=? AND state='CLOSE_PENDING'",(bracket[0],))
                activity(db,"error","Protected close not sent","Binance could not cancel the linked exits. Tradebot will recheck them.",symbol=symbol)
            return dict(status="REJECTED",reference=ref)
        if cancel=="SUCCESS" and new in {"FAILURE","NOT_ATTEMPTED"}:
            with db:
                db.execute("UPDATE orders SET status='REJECTED' WHERE client_order_id=? AND status='SUBMISSION_UNKNOWN'",(cid,))
                db.execute("UPDATE protection_lists SET state='NEEDS_ATTENTION' WHERE ref=?",(bracket[0],))
                activity(db,"error","Sell failed after exits were canceled",
                         "The position may be open without protection. Check it in Binance Demo now.",symbol=symbol)
            return dict(status="EXITS_CANCELED_SELL_FAILED",reference=ref)
        raise
    if reply.get("cancelResult")!="SUCCESS" or reply.get("newOrderResult")!="SUCCESS":
        raise ProtectedCloseError("Binance did not confirm the close. Check the orders before retrying.")
    status=save_order(db,cid,reply["newOrderResponse"])
    cancelled=reply.get("cancelResponse",{})
    by_id={str(item.get("orderId")):item for item in cancelled.get("orderReports",[])}
    leg_rows=db.execute("SELECT client_order_id,exchange_order_id FROM orders WHERE client_order_id IN (?,?)",bracket[2:4]).fetchall()
    if (str(cancelled.get("orderListId"))==bracket[1] and len(leg_rows)==2
        and all(by_id.get(exchange,{}).get("symbol")==symbol
                and by_id[exchange].get("status")=="CANCELED"
                and Decimal(by_id[exchange].get("executedQty","-1"))==0 for _,exchange in leg_rows)):
        with db:
            db.executemany("UPDATE orders SET status='CANCELED' WHERE client_order_id=? AND status='NEW'",
                           [(leg,) for leg,_ in leg_rows])
        from protection import classify
        row=db.execute("""SELECT ref,symbol,entry_id,target_id,stop_id,quantity
                          FROM protection_lists WHERE ref=?""",(bracket[0],)).fetchone()
        classify(db,row)
    return dict(status=status,reference=ref)
