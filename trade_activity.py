"""Plain-language operational history; prices and credentials never enter the feed."""
from datetime import datetime, timezone
import json
import time

LEVELS = {"success", "warning", "error", "info"}
WORDS = {
    "SUBMISSION_UNKNOWN": ("warning", "Order status not confirmed",
                           "Check the order on Binance Demo before trying again."),
    "NEW": ("info", "Order accepted", "Binance accepted the order. It has not filled yet."),
    "PENDING_NEW": ("info", "Order waiting", "The order is not active yet."),
    "PENDING_CANCEL": ("warning", "Cancellation pending", "Binance has not confirmed the cancellation."),
    "PARTIALLY_FILLED": ("warning", "Order partly filled", "Only part of the requested amount was filled."),
    "FILLED": ("info", "Binance reports a fill", "Waiting for the fill details to reach the journal."),
    "CANCELED": ("info", "Order canceled", "The unfilled remainder will not execute."),
    "REJECTED": ("error", "Binance refused the order", "The order was not placed."),
    "EXPIRED": ("warning", "Order expired", "Binance will not fill the remaining amount."),
    "EXPIRED_IN_MATCH": ("warning", "Order expired", "Binance will not fill the remaining amount."),
}
ERROR_REASONS = {
    -1013: "The order did not meet Binance’s price or quantity rules.",
    -1021: "Binance could not verify the request time.",
    -1022: "Binance could not verify the request signature.",
    -1111: "The order used too many decimal places.",
    -1121: "Binance did not recognize that pair.",
    -2014: "Binance did not recognize the configured API key.",
    -2015: "Binance refused this key, its permissions, or its IP address.",
    -2010: "Binance declined the request. Check the available balance and the order settings.",
    -1007: "Binance did not confirm whether the request completed.",
}


def friendly_exchange(code):
    """Return known explanations without using exchange-provided free text."""
    return ERROR_REASONS.get(code, "Binance Demo did not confirm the request.")


def add(db, level, title, detail="", *, symbol=None, order_id=None, state=None):
    """Append a safe event within the caller's transaction, never log credentials."""
    data = dict(at=int(time.time()*1000), level=level, title=title, detail=detail,
                symbol=symbol, order_id=order_id, state=state)
    db.execute("INSERT INTO events(action,outcome) VALUES ('trade_activity',?)",
               (json.dumps(data,ensure_ascii=False),))


def order_change(db, cid, symbol, side, status, code=None):
    if status not in WORDS:
        return
    leg = db.execute("SELECT 1 FROM protection_lists WHERE target_id=? OR stop_id=?", (cid,cid)).fetchone()
    if leg and status in {"NEW","PENDING_NEW","CANCELED","FILLED"}:
        return
    level,title,detail = WORDS[status]
    if status=="REJECTED" and code is not None:
        detail = friendly_exchange(code)
    add(db,level,title,side.title()+": "+detail,symbol=symbol,order_id=cid,state=status)


def stamp(utc_text):
    try:
        return int(datetime.fromisoformat(utc_text).replace(tzinfo=timezone.utc).timestamp()*1000)
    except (TypeError,ValueError):
        return 0


def timeline(db, orders, fills, exits):
    """Combine dated exchange fills with operational transitions and legacy orders."""
    feed=[]
    for utc,action,outcome in db.execute("""SELECT occurred_at,action,outcome FROM events
              WHERE action IN ('trade_activity','demo_auto') ORDER BY id DESC LIMIT 150"""):
        if action=="trade_activity":
            try:
                record=json.loads(outcome)
                if isinstance(record,dict) and record.get("level") in LEVELS and isinstance(record.get("at"),int):
                    feed.append(record)
            except (ValueError,TypeError):
                continue
        elif outcome in {"enabled","disabled","paused_after_error"}:
            state = {"enabled":("success","Automatic trading turned on","New Demo entries can now be sent."),
                     "disabled":("info","Automatic trading turned off","Open exit orders remain in place."),
                     "paused_after_error":("warning","Automatic trading paused","Review Events before turning it back on.")}[outcome]
            feed.append(dict(at=stamp(utc),level=state[0],title=state[1],detail=state[2]))
    covered={(e.get("order_id"),e.get("state")) for e in feed}
    executed={}
    for symbol,side,price,qty,fee,asset,ts,ref,strategy in fills:
        previous=executed.get(ref)
        if previous is None or ts>=previous[2]:
            executed[ref]=(symbol,side,ts,strategy)
    by_order={o["ref"]:o for o in orders}
    by_exit={e["ref"]:e for e in exits}
    for ref,(symbol,side,ts,strategy) in executed.items():
        status=by_order.get(ref,{}).get("status")
        partial=status in {"PARTIALLY_FILLED","EXPIRED","EXPIRED_IN_MATCH","CANCELED"}
        if side=="BUY":
            title="Buy partly filled" if partial else "Buy filled"
            label="Automatic Demo entry." if strategy.startswith("bracket:demo-auto-") else "Binance Demo confirmed the buy."
        else:
            exit_=by_exit.get(ref,{})
            reason=exit_.get("reason","Recorded sell")
            if partial:
                title="Sell partly filled"
            elif exit_.get("position_closed"):
                title="Position closed"
            else:
                title="Sell filled · position remains"
            label=reason+". Binance Demo confirmed the sell."
        feed.append(dict(at=int(ts),level="warning" if partial else "success",
                         title=title,detail=label,symbol=symbol,order_id=ref,
                         remainder=by_exit.get(ref,{}).get("remainder_after_sell")))
    feed=[e for e in feed if not (e.get("state")=="FILLED" and e.get("order_id") in executed)
          and not (e.get("state")=="PARTIALLY_FILLED" and e.get("order_id") in executed)]
    for event in feed:
        if event.get("state") in {"EXPIRED","EXPIRED_IN_MATCH","CANCELED"} and event.get("order_id") not in executed:
            event["detail"] += " No fill is recorded."
    linked_exits={cid for row in db.execute("SELECT target_id,stop_id FROM protection_lists") for cid in row}
    for o in orders:
        ref,state=o["ref"],o["status"]
        if (ref,state) in covered or state not in WORDS:
            continue
        if (ref in executed and state in {"FILLED","PARTIALLY_FILLED"}) or (
            ref in linked_exits and state in {"NEW","PENDING_NEW","CANCELED","FILLED","REJECTED"}):
            continue
        level,title,detail=WORDS[state]
        if state in {"EXPIRED","EXPIRED_IN_MATCH","CANCELED"} and ref not in executed:
            detail="No fill is recorded for this order."
        feed.append(dict(at=stamp(o["created"]),level=level,title=title,symbol=o["symbol"],
                         detail=o["side"].title()+": "+detail, order_id=ref, recorded=True,state=state))
    return sorted(feed,key=lambda x:x["at"],reverse=True)[:100]
