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
        self.assertEqual(Decimal(j["closed"][0]["remainder_after_sell"]),Decimal("0.001"))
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

    def test_timeline_only_trading_events_and_exchange_fill_times(self):
        self.fill("open","BUY","0.002","10000",tick=1700000000000)
        self.fill("close","SELL","0.002","11000",tick=1700000001000,strategy="manual-demo:dash-close-test")
        with self.db:
            self.db.executemany("INSERT INTO events(action,outcome) VALUES (?,?)",[
                ("probe","ok"),("check-account","ok"),("price","up"),("demo_auto","enabled")])
        when={event["title"]:event for event in d.journal(self.db)["events"]}
        self.assertEqual(set(when),{"Buy filled","Position closed","Automatic trading turned on"})
        self.assertEqual(when["Buy filled"]["at"],1700000000000)
        self.assertEqual(when["Position closed"]["at"],1700000001000)
        self.assertIn("Manual close",when["Position closed"]["detail"])

    def test_timeline_does_not_say_expired_order_filled_or_duplicate_updates(self):
        from demo_orders import reserve, save_order, market_order
        params=market_order("BTCUSDT","SELL","15","no-fill")
        cid=params["newClientOrderId"]
        reserve(self.db,params,"no-fill")
        reply={"symbol":"BTCUSDT","clientOrderId":cid,"orderId":222,"side":"SELL","status":"NEW"}
        save_order(self.db,cid,reply)
        save_order(self.db,cid,reply)
        reply["status"]="EXPIRED"
        save_order(self.db,cid,reply)
        feed=d.journal(self.db)["events"]
        self.assertEqual({e["title"] for e in feed},{"Order accepted","Order expired"})
        self.assertEqual(len(feed),2)
        self.assertIn("No fill is recorded",next(e for e in feed if e["title"]=="Order expired")["detail"])

    def test_db_keeps_binance_rejection_and_shows_plain_reason(self):
        from demo_orders import submit, market_order, DemoError
        params=market_order("BTCUSDT","SELL","15","refused")
        with self.assertRaises(DemoError):
            submit(self.db,params,"refused",("dummy","dummy"),
                   send=lambda *args: (_ for _ in ()).throw(DemoError(400,-1013)))
        event=d.journal(self.db)["events"][0]
        self.assertEqual(event["level"],"error")
        self.assertEqual(event["title"],"Binance refused the order")
        self.assertIn("price or quantity",event["detail"])

    def test_background_monitor_recovers_a_known_fill_without_writing_to_binance(self):
        from demo_orders import reserve,market_order
        from trade_monitor import check,pending_checks
        params=market_order("BTCUSDT","SELL","15","monitor")
        cid=params["newClientOrderId"]
        reserve(self.db,params,"monitor")
        self.assertEqual(pending_checks(self.db),[("order","BTCUSDT",cid)])
        def fake(method,route,query,creds):
            self.assertEqual(method,"GET")
            if route.endswith("/myTrades"):
                return [dict(symbol="BTCUSDT",orderId=33,id=90,time=1700000000001,
                             price="10000",qty="0.001",commission="0",commissionAsset="USDT")]
            self.assertTrue(route.endswith("/order"))
            return dict(symbol="BTCUSDT",clientOrderId=cid,orderId=33,side="SELL",
                        status="FILLED",executedQty="0.001")
        self.assertEqual(check(self.db,pending_checks(self.db)[0],("dummy","dummy"),send=fake),"FILLED")
        self.assertEqual(pending_checks(self.db),[])
        self.assertTrue(any(e["title"].startswith("Sell filled") for e in d.journal(self.db)["events"]))

    def test_monitor_retries_a_delayed_check_without_ui_or_auto_enabled(self):
        from demo_orders import reserve,market_order
        from trade_monitor import TradeMonitor
        params=market_order("BTCUSDT","SELL","15","monitor-retry")
        reserve(self.db,params,"monitor-retry")
        from unittest.mock import Mock
        read=Mock(side_effect=[TimeoutError,"NEW"])
        credentials=Mock(return_value=("dummy","dummy"))
        monitor=TradeMonitor(self.path)
        monitor.once(self.db,now=1,reader=read,credentials=credentials)
        monitor.once(self.db,now=4,reader=read,credentials=credentials)
        self.assertEqual(read.call_count,1)
        monitor.once(self.db,now=6,reader=read,credentials=credentials)
        self.assertEqual(read.call_count,2)

    def test_btc_leftover_minimum_is_explicit(self):
        info=self.exchange_info()
        info["symbols"][0]["filters"].append({"filterType":"NOTIONAL","minNotional":"5",
                                               "maxNotional":"100000","applyMinToMarket":True})
        _step,minimum,_max,notional=d.market_sell_rules(info["symbols"][0])
        self.assertEqual(minimum,Decimal("0.000010"))
        self.assertEqual(notional,Decimal("5"))
        with self.assertRaisesRegex(d.UserError,r"Binance needs at least 0.00001"):
            d.close_quantity("BTCUSDT","0.00000970","0.002",info)
        self.assertEqual(Decimal(d.close_quantity("BTCUSDT","0.000017","0.002",info)),minimum)

    def test_combined_sale_only_attributes_pnl_to_tracked_btc(self):
        self.fill("buy","BUY","0.0000097","50000",tick=1)
        self.fill("close","SELL","0.0001","51000",fee="0",tick=2,strategy="manual-demo-remainder:ref")
        j=d.journal(self.db)
        self.assertEqual(j["positions"],[])
        close=j["closed"][0]
        self.assertEqual(close["reason"],"Combined Demo sale")
        self.assertEqual(Decimal(close["pnl"]),Decimal("0.0097"))
        self.assertEqual(Decimal(close["external_quantity"]),Decimal("0.0000903"))
        self.assertTrue(close["position_closed"])
