"""Six-pair, public Binance Spot Demo stream and completed-hour research."""
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal, InvalidOperation
import json
import ssl
import threading
import time
from urllib.parse import urlencode

import certifi

from demo_orders import PAIRS
from tradebot import demo_get

SYMBOLS = tuple(sorted(PAIRS))
HOUR_MS = 3_600_000
HISTORY = 51
FRESH_SECONDS = 10
ENTRY_WINDOW_MS = 180_000
STREAM = "wss://demo-stream.binance.com/stream?streams=" + "/".join(s.lower()+"@bookTicker" for s in SYMBOLS)


def number(value):
    v=Decimal(str(value))
    if not v.is_finite() or v<=0:
        raise ValueError("Invalid market value")
    return v


def closed_signal(rows, boundary):
    """Evaluate a 20-bar closing-price breakout above a rising 50-bar average."""
    if len(rows)!=HISTORY or boundary%HOUR_MS:
        raise ValueError("Incomplete hourly history")
    closes=[]
    for i,r in enumerate(rows):
        t=boundary-(HISTORY-i)*HOUR_MS
        if int(r[0])!=t or int(r[6])!=t+HOUR_MS-1:
            raise ValueError("Hourly history is stale or discontinuous")
        closes.append(number(r[4]))
    last=closes[-1]
    rising=last>closes[0]  # Exact equivalent of current 50-bar SMA > previous SMA.
    above=last*50>sum(closes[-50:])
    return last>max(closes[-21:-1]) and rising and above


class MarketWatch:
    """Trade-free stream state and candle analysis; independent of execution settings."""
    def __init__(self):
        self.lock=threading.Lock()
        self.stop=threading.Event()
        self.quotes={}
        self.analysis={}
        self.attempt={}
        self.connected=False

    def accept(self,payload, now=None):
        raw=json.loads(payload)
        b=raw.get("data",{})
        symbol=b.get("s")
        if symbol not in SYMBOLS or raw.get("stream")!=symbol.lower()+"@bookTicker":
            return
        bid,ask=number(b["b"]),number(b["a"])
        sequence=b["u"]
        if ask<bid or type(sequence) is not int:
            raise ValueError("Invalid Demo quote")
        with self.lock:
            if symbol in self.quotes and sequence<=self.quotes[symbol][3]:
                return
            self.quotes[symbol]=(bid,ask,time.monotonic() if now is None else now,sequence)

    def stream(self):
        from websockets.sync.client import connect
        tls=ssl.create_default_context(cafile=certifi.where())
        tls.minimum_version=ssl.TLSVersion.TLSv1_2
        backoff=2
        while not self.stop.is_set():
            try:
                with connect(STREAM,ssl=tls,proxy=None,open_timeout=10,close_timeout=2,
                             max_size=65536,max_queue=64) as socket:
                    with self.lock:
                        self.connected=True
                    backoff=2
                    while not self.stop.is_set():
                        packet=socket.recv(timeout=20)
                        try:
                            self.accept(packet)
                        except (ValueError,TypeError,KeyError,AttributeError,InvalidOperation):
                            continue
            except Exception:
                with self.lock:
                    self.connected=False
                    self.quotes.clear()
                if not self.stop.is_set():
                    self.stop.wait(backoff)
                    backoff=min(30,2*backoff)
            finally:
                with self.lock:
                    self.connected=False
                    self.quotes.clear()

    def fresh(self,symbol,now=None):
        now=time.monotonic() if now is None else now
        with self.lock:
            q=self.quotes.get(symbol)
            if not self.connected or not q or not 0<=now-q[2]<=FRESH_SECONDS:
                return False
            return (q[1]-q[0])/q[1]<=Decimal(".003")

    def scan(self, clock, public=demo_get):
        boundary=clock//HOUR_MS*HOUR_MS
        now=time.monotonic()
        with self.lock:
            due=[s for s in SYMBOLS if self.analysis.get(s,(None,))[0]!=boundary and
                 (self.attempt.get(s,(None,0))[0]!=boundary or now>=self.attempt[s][1])]
            for s in due:
                self.attempt[s]=(boundary,now+20)
        def analyze(symbol):
            try:
                q=urlencode(dict(symbol=symbol,interval="1h",startTime=boundary-HISTORY*HOUR_MS,
                                 endTime=boundary-1,limit=HISTORY))
                go=closed_signal(public("/api/v3/klines",q),boundary)
                with self.lock:
                    self.analysis[symbol]=(boundary,go)
            except (OSError,ValueError,KeyError,TypeError,InvalidOperation,IndexError):
                pass
        if due:
            with ThreadPoolExecutor(max_workers=3) as pool:
                list(pool.map(analyze,due))

    def candidates(self,clock):
        boundary=clock//HOUR_MS*HOUR_MS
        if not 0<=clock-boundary<=ENTRY_WINDOW_MS:
            return []
        with self.lock:
            return [(s, boundary-1) for s in SYMBOLS if self.analysis.get(s)==(boundary,True)]

    def snapshot(self):
        now=time.monotonic()
        clock=int(time.time()*1000)
        boundary=(clock//HOUR_MS)*HOUR_MS
        with self.lock:
            result=[]
            for s in SYMBOLS:
                quote=self.quotes.get(s)
                fresh=bool(self.connected and quote and 0<=now-quote[2]<=FRESH_SECONDS)
                decision=self.analysis.get(s)
                result.append(dict(symbol=s,bid=format(quote[0],"f") if fresh else None,
                                   ask=format(quote[1],"f") if fresh else None,
                                   fresh=fresh,signal=((("Breakout detected" if clock-boundary<=ENTRY_WINDOW_MS else
                                                          "Breakout at last close; entry window passed")
                                                         if decision[1] else "No entry signal")
                                                        if decision and decision[0]==boundary
                                                        else "Waiting for hourly candles"),
                                   candle_close_ms=decision[0]-1 if decision else None))
            return {"connected":self.connected,"pairs":result}
