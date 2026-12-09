"""Exercise the dashboard against mock Demo responses, never live orders."""
from contextlib import closing
from decimal import Decimal
import http.client
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

import dashboard_server as d
from tradebot import init_db


class DashboardTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "dash.db"
        self.db = init_db(self.path)
        self.addCleanup(self.db.close)

    def fill(self, cid, side, qty, price, fee="0", asset="USDT", tick=1, strategy="test"):
        with self.db:
            s = self.db.execute("""INSERT INTO signals(strategy,symbol,candle_close_ms,decision)
                                VALUES (?,'BTCUSDT',?,?)""",(strategy,tick,side)).lastrowid
            self.db.execute("INSERT INTO orders(client_order_id,signal_id,symbol,side,status) VALUES (?,?,'BTCUSDT',?,'FILLED')",(cid,s,side))
            self.db.execute("INSERT INTO fills VALUES ('BTCUSDT',?,?,?,?,?,?,?)",
                            (cid,cid,price,qty,fee,asset,tick))

    def test_fifo_net_realized_and_remaining_position(self):
        self.fill("b","BUY","0.002","10000","0.01")
        self.fill("s","SELL","0.001","13000","0.01",tick=2)
        j=d.journal(self.db)
        self.assertEqual(Decimal(j["closed"][0]["pnl"]),Decimal("2.985"))
        self.assertEqual(Decimal(j["positions"][0]["quantity"]),Decimal(".001"))
        self.assertEqual(Decimal(j["positions"][0]["entry_notional"]),Decimal("10"))
        self.assertEqual(Decimal(j["closed"][0]["entry"]),Decimal("10000"))
        self.assertEqual(Decimal(j["closed"][0]["exit"]),Decimal("13000"))
        self.assertEqual(j["closed"][0]["reason"],"Recorded sell")
        self.assertIsNone(j["positions"][0]["target"])
        self.assertIsNone(j["positions"][0]["stop"])

    def test_base_fee_and_third_asset_fee(self):
        self.fill("b","BUY","0.002","10000","0.00001","BTC")
        self.assertEqual(Decimal(d.journal(self.db)["positions"][0]["quantity"]), Decimal(".00199"))
        self.fill("s","SELL","0.001","13000",".01","BNB",2)
        self.assertIsNone(d.journal(self.db)["realized"])

    def exchange_info(self):
        return {"symbols":[{"symbol":"BTCUSDT","status":"TRADING","isSpotTradingAllowed":True,
                             "orderTypes":["MARKET"],"filters":[
            {"filterType":"LOT_SIZE","minQty":"0.000010","maxQty":"100","stepSize":"0.000010"},
            {"filterType":"MARKET_LOT_SIZE","minQty":"0","maxQty":"50","stepSize":"0"}]}]}

    def test_close_same_intent_never_sells_twice_and_only_sells_known_quantity(self):
        self.fill("b","BUY","0.00153","10000","0.000001","BTC")
        creds=("dummy","dummy")
        account={"accountType":"SPOT","balances":[{"asset":"BTC","free":"7.25"}]}
        def fake_submit(db,params,ref,credentials):
            from demo_orders import reserve
            reserve(db,params,ref)
            return "SUBMISSION_UNKNOWN"
        with patch.object(d,"request_demo",side_effect=[[],account,{}]) as req, \
             patch.object(d,"demo_get",side_effect=[self.exchange_info(),{"price":"12000"}]), \
             patch.object(d,"submit",side_effect=fake_submit) as send:
            first=d.close_position(self.db,"BTCUSDT","b"*24,creds)
            second=d.close_position(self.db,"BTCUSDT","b"*24,creds)
        self.assertEqual(first,second)
        self.assertEqual(send.call_count,1)
        self.assertEqual(Decimal(send.call_args.args[1]["quantity"]),Decimal("0.00152"))
        self.assertEqual(req.call_args.args[:2],("POST","/api/v3/order/test"))

    def test_close_blocks_external_orders(self):
        self.fill("b","BUY","0.001","10000")
        with patch.object(d,"request_demo",return_value=[{"symbol":"BTCUSDT"}]), patch.object(d,"submit") as send:
            with self.assertRaisesRegex(d.UserError,"open order"):
                d.close_position(self.db,"BTCUSDT","c"*24,("dummy","dummy"))
        send.assert_not_called()

    def test_dashboard_cross_origin_close_and_auto_are_blocked(self):
        with d.ThreadingHTTPServer(("127.0.0.1",0),d.Dashboard) as server:
            port=server.server_address[1]
            server.address=f"127.0.0.1:{port}"
            server.csrf="token"
            server.manual_close=False
            thread=threading.Thread(target=server.serve_forever)
            thread.start()
            try:
                with closing(http.client.HTTPConnection("127.0.0.1",port)) as browser:
                    def post(path, origin, data):
                        browser.request("POST",path,json.dumps(data),
                                        {"Origin":origin,"X-Tradebot-Token":"token","Content-Type":"application/json"})
                        r=browser.getresponse()
                        return r.status,json.loads(r.read())
                    origin="http://"+server.address
                    self.assertEqual(post("/api/close","http://example.org",{})[0],403)
                    self.assertEqual(post("/api/close",origin,{})[0],409)
                    self.assertEqual(post("/api/auto",origin,{"enabled":True})[0],409)
                    self.assertEqual(post("/api/auto",origin,{"enabled":False}), (200,{"auto":False}))
            finally:
                server.shutdown()
                thread.join()

    def test_live_view_without_keys_does_not_request_anything(self):
        with patch.object(d.live_preview, "LIVE_FILE", self.path.with_name("missing.env")), patch.object(d.live_preview, "request") as send:
            self.assertEqual(d.live_preview.snapshot(), {"configured": False})
        send.assert_not_called()

    def test_live_transport_cannot_call_write_endpoint(self):
        with self.assertRaisesRegex(ValueError, "read-only"):
            d.live_preview.request("/api/v3/order")

    def test_close_reason_uses_binance_leg_id_and_not_profit_sign(self):
        self.fill("b","BUY","0.002","10000")
        self.fill("target","SELL","0.001","11000",tick=2)
        self.fill("stop","SELL","0.001","9000",tick=3)
        with self.db:
            self.db.execute("""INSERT INTO protection_lists
                (ref,list_client_id,symbol,entry_id,target_id,stop_id,entry_price,target_price,stop_price,quantity,state)
                VALUES ('br','list','BTCUSDT','b','target','stop','10000','11000','9000','.002','EXIT_FILLED')""")
        self.assertEqual([o["reason"] for o in d.journal(self.db)["closed"]],["Stop-loss","Take-profit"])

    def test_demo_dashboard_cap_uses_free_balance_not_locked_balance(self):
        account={"accountType":"SPOT","canTrade":True,"balances":[{"asset":"USDT","free":"123.45","locked":"999"}]}
        with patch.object(d,"request_demo",side_effect=lambda method,route,params,creds:
                          account if route.endswith("/account") else []):
            self.assertEqual(d.private_snapshot(("dummy","dummy"))["entry_cap"],"2.46")
