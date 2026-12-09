from contextlib import closing
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

import protection as p
import demo_orders
from tradebot import init_db


class ProtectionTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db=init_db(Path(tmp.name)/"journal.sqlite")
        self.addCleanup(self.db.close)
        self.info=dict(symbol="ETHUSDT",isSpotTradingAllowed=True,status="TRADING",otoAllowed=True,
            ocoAllowed=True,orderTypes=["LIMIT","LIMIT_MAKER","STOP_LOSS"],baseAssetPrecision=8,
            filters=[dict(filterType="PRICE_FILTER",tickSize="0.01",minPrice="0.01",maxPrice="100000"),
                     dict(filterType="LOT_SIZE",stepSize="0.0001",minQty="0.0001",maxQty="100"),
                     dict(filterType="MARKET_LOT_SIZE",stepSize="0",minQty="0",maxQty="25"),
                     dict(filterType="NOTIONAL",minNotional="5",maxNotional="100000")])
        self.creds=("dummy","dummy")
        self.ref="case-1"
        self.list_id,self.b,self.t,self.s=p.ids(self.ref)
        self.params=p.prices_and_qty("ETHUSDT","15",self.ref,"1.5","3",self.info,"3000","2999","0.001")

    def account(self, free="2000", locked="0", **overrides):
        return {"accountType":"SPOT","canTrade":True,
                "balances":[{"asset":"USDT","free":free,"locked":locked}],**overrides}

    def test_build_limits_enforces_bracket_and_rounds_to_exchange(self):
        self.assertEqual(self.params["workingTimeInForce"],"FOK")
        self.assertEqual(self.params["pendingAbovePrice"],"3090.00")
        self.assertEqual(self.params["pendingBelowStopPrice"],"2955.00")
        self.assertLess(p.decimal(self.params["pendingQuantity"]),p.decimal(self.params["workingQuantity"]))
        for info,last,budget in (({**self.info,"otoAllowed":False},"2999","15"),(self.info,"2940","15"),(self.info,"2999","5")):
            with self.assertRaises(p.ProtectionError):
                p.prices_and_qty("ETHUSDT",budget,self.ref,"1.5","3",info,"3000",last,"0.001")

    def test_unprotected_buy_is_blocked_before_any_request(self):
        params=demo_orders.market_order("ETHUSDT","BUY","15","not-allowed")
        send=Mock()
        with self.assertRaisesRegex(ValueError,"take-profit"):
            demo_orders.submit(self.db,params,"not-allowed",self.creds,send)
        send.assert_not_called()
        self.assertEqual(self.db.execute("SELECT count(*) FROM orders").fetchone(),(0,))

    def test_preview_uses_only_binance_test_endpoint_for_fees(self):
        public=Mock(side_effect=[{"symbols":[self.info]},{"askPrice":"3000"},{"price":"2999"},{"askPrice":"3000"},{"price":"2999"}])
        commission={k:{"taker":".001" if k.startswith("standard") else "0"} for k in
                    ("standardCommissionForOrder","specialCommissionForOrder","taxCommissionForOrder")}
        send=Mock(side_effect=[self.account("500","30000"),commission])
        result=p.prepare("ETHUSDT","15",self.ref,"1.5","3",self.creds,public,send)
        self.assertEqual(send.call_args.args[:2],("POST","/api/v3/order/test"))
        self.assertEqual(send.call_args_list[0].args[:2],("GET","/api/v3/account"))
        self.assertEqual(result["pendingBelowType"],"STOP_LOSS")
        cost=p.decimal(result["workingQuantity"])*p.decimal(result["workingPrice"])
        self.assertLessEqual(cost,p.decimal("10"))
        self.assertGreater(cost,p.decimal("9"))
        self.assertEqual(self.db.execute("SELECT count(*) FROM protection_lists").fetchone(),(0,))

    def reply(self):
        return dict(symbol="ETHUSDT",listClientOrderId=self.list_id,orderListId=3,
                    orders=[{"symbol":"ETHUSDT","clientOrderId":cid,"orderId":idx}
                            for idx,cid in enumerate((self.b,self.t,self.s),10)])

    def test_incomplete_write_ack_uses_lookup_without_posting_again(self):
        send=Mock(side_effect=[[], {"accountType":"SPOT","canTrade":True,"balances":[{"asset":"USDT","free":"5000","locked":"0"}]}, {"orders":[]}, self.reply()])
        self.assertEqual(p.submit_list(self.db,self.params,self.ref,"15",self.creds,send),
                         "ACCEPTED_UNVERIFIED")
        routes=[call.args[:2] for call in send.call_args_list]
        self.assertEqual(sum(method=="POST" for method,path in routes),1)
        self.assertEqual(routes[-1],("GET","/api/v3/orderList"))

    def test_timeout_records_in_intent_and_never_posts_twice(self):
        send=Mock(side_effect=[[],self.account(),TimeoutError(),[],self.account()])
        with self.assertRaises(TimeoutError):
            p.submit_list(self.db,self.params,self.ref,"15",self.creds,send)
        with self.assertRaisesRegex(p.ProtectionError,"already used"):
            p.submit_list(self.db,self.params,self.ref,"15",self.creds,send)
        self.assertEqual([c.args[0] for c in send.call_args_list].count("POST"),1)
        self.assertEqual(self.db.execute("SELECT state FROM protection_lists").fetchone(),("UNKNOWN",))

    def test_protection_confirmed_only_when_both_exits_are_open(self):
        calls=[]
        def send(method, route, params, _):
            calls.append((method, route))
            if route.endswith("/openOrders"): return []
            if route.endswith("/account"): return self.account()
            if "/orderList" in route: return self.reply()
            if route.endswith("/myTrades"):
                return [dict(id=99,orderId=10,symbol="ETHUSDT",time=100,qty="0.0050",
                             price="3000",commission="0.000005",commissionAsset="ETH")]
            cid=params["origClientOrderId"]
            pick={self.b:(10,"BUY","FILLED"),self.t:(11,"SELL","NEW"),self.s:(12,"SELL","NEW")}
            oid,side,status=pick[cid]
            return dict(clientOrderId=cid,orderId=oid,symbol="ETHUSDT",side=side,status=status,
                        executedQty="0.0050" if cid==self.b else "0")
        self.assertEqual(p.submit_list(self.db,self.params,self.ref,"15",self.creds,send),"ACCEPTED_UNVERIFIED")
        self.assertEqual(p.sync(self.db,self.ref,self.creds,send),"ACTIVE")
        from dashboard_server import journal
        pos=journal(self.db)["positions"][0]
        self.assertEqual(pos["stop"],"2955.00")
        self.assertEqual(pos["target"],"3090.00")
        self.assertTrue(pos["closable"])
        self.assertTrue(pos["protected_close"])
        with self.db:
            self.db.execute("UPDATE orders SET status='EXPIRED' WHERE client_order_id=?",(self.s,))
        r=self.db.execute("SELECT ref,symbol,entry_id,target_id,stop_id,quantity FROM protection_lists").fetchone()
        self.assertEqual(p.classify(self.db,r),"NEEDS_ATTENTION")


    def test_low_balance_non_viable_bracket_never_reaches_order_test_or_submit(self):
        public=Mock(side_effect=[{"symbols":[self.info]},{"askPrice":"3000"},{"price":"2999"},{"askPrice":"3000"},{"price":"2999"}])
        send=Mock(return_value=self.account("100"))
        with self.assertRaisesRegex(p.ProtectionError,"notional limits"):
            p.prepare("ETHUSDT","15",self.ref,"1.5","3",self.creds,public,send)
        self.assertEqual([call.args[:2] for call in send.call_args_list],[("GET","/api/v3/account")])

    def test_execution_uses_fresh_available_balance_and_does_not_post_if_it_falls(self):
        send=Mock(side_effect=[[],self.account("500","90000")])
        with self.assertRaisesRegex(p.ProtectionError,"2% cap"):
            p.submit_list(self.db,self.params,self.ref,"15",self.creds,send)
        self.assertEqual([call.args[:2] for call in send.call_args_list],
                         [("GET","/api/v3/openOrders"),("GET","/api/v3/account")])
        self.assertEqual(self.db.execute("SELECT count(*) FROM protection_lists").fetchone(),(0,))

    def test_budget_never_exceeds_request_or_absolute_cap_and_rounds_down(self):
        for requested, free, expected in (("15","90000","15.00"),("100","90000","25.00"),
                                           ("15","501.2399","10.02"),("15","0.51","0.01")):
            send=Mock(return_value=self.account(free))
            self.assertEqual(str(p.fresh_entry_budget(requested,self.creds,send)),expected)

    def test_unverifiable_balance_fails_closed(self):
        duplicate=self.account()["balances"]*2
        for account in (None,self.account(canTrade=False),self.account(accountType="MARGIN"),
                        self.account(balances=[]),self.account(balances=duplicate),self.account("nan"),
                        self.account("-1"),self.account("0")):
            with self.subTest(account=account), self.assertRaises(p.ProtectionError):
                p.fresh_entry_budget("15",self.creds,Mock(return_value=account))

    def test_timed_out_protection_check_keeps_levels_and_last_confirmed_time(self):
        from dashboard_server import journal
        p.reserve_list(self.db,self.params,self.ref,"15")
        p.save_link(self.db,self.ref,self.reply())
        with self.db:
            self.db.execute("UPDATE orders SET status='FILLED' WHERE client_order_id=?",(self.b,))
            self.db.execute("UPDATE orders SET status='NEW' WHERE client_order_id IN (?,?)",(self.t,self.s))
            self.db.execute("INSERT INTO fills VALUES ('ETHUSDT','99',?,'3000','0.005','0.000005','ETH',100)",(self.b,))
        row=self.db.execute("SELECT ref,symbol,entry_id,target_id,stop_id,quantity FROM protection_lists").fetchone()
        self.assertEqual(p.classify(self.db,row),"ACTIVE")
        checked=journal(self.db)["positions"][0]["protection_checked"]
        send=Mock(side_effect=TimeoutError)
        with self.assertRaises(TimeoutError):
            p.sync(self.db,self.ref,self.creds,send)
        pos=journal(self.db)["positions"][0]
        self.assertEqual(pos["protection_state"],"CHECK_DELAYED")
        self.assertEqual((pos["stop"],pos["target"]),("2955.00","3090.00"))
        self.assertEqual(pos["protection_checked"],checked)
        self.assertFalse(pos["closable"])
        exits=[dict(clientOrderId=self.t,symbol="ETHUSDT",side="SELL",status="NEW",type="LIMIT_MAKER",
                    orderListId=3,origQty=self.params["pendingQuantity"],price=self.params["pendingAbovePrice"]),
               dict(clientOrderId=self.s,symbol="ETHUSDT",side="SELL",status="NEW",type="STOP_LOSS",
                    orderListId=3,origQty=self.params["pendingQuantity"],stopPrice=self.params["pendingBelowStopPrice"])]
        refreshed=Mock(return_value=exits)
        self.assertEqual(p.sync(self.db,self.ref,self.creds,refreshed),"ACTIVE")
        self.assertEqual(refreshed.call_args_list[0].args[:2],("GET","/api/v3/openOrders"))
        self.assertEqual(refreshed.call_count,1)

    def test_protected_close_confirms_exact_position_and_uses_stop_on_failure(self):
        from protected_close import protected_close
        from dashboard_server import close_quantity, journal
        p.reserve_list(self.db,self.params,self.ref,"15")
        p.save_link(self.db,self.ref,self.reply())
        with self.db:
            self.db.execute("UPDATE orders SET status='FILLED' WHERE client_order_id=?",(self.b,))
            self.db.execute("UPDATE orders SET status='NEW' WHERE client_order_id IN (?,?)",(self.t,self.s))
            self.db.execute("INSERT INTO fills VALUES ('ETHUSDT','99',?,'3000','0.005','0.000005','ETH',100)",(self.b,))
        state=self.db.execute("SELECT ref,symbol,entry_id,target_id,stop_id,quantity FROM protection_lists").fetchone()
        self.assertEqual(p.classify(self.db,state),"ACTIVE")
        pos=journal(self.db)["positions"][0]
        self.assertTrue(pos["closable"] and pos["protected_close"])
        size=self.params["pendingQuantity"]
        exits=[dict(clientOrderId=self.t,orderId=11,symbol="ETHUSDT",side="SELL",status="NEW",
                    type="LIMIT_MAKER",orderListId=3,origQty=size,price=self.params["pendingAbovePrice"],executedQty="0"),
               dict(clientOrderId=self.s,orderId=12,symbol="ETHUSDT",side="SELL",status="NEW",
                    type="STOP_LOSS",orderListId=3,origQty=size,stopPrice=self.params["pendingBelowStopPrice"],executedQty="0")]
        info={**self.info,"cancelReplaceAllowed":True,"orderTypes":[*self.info["orderTypes"],"MARKET"]}
        account={"accountType":"SPOT","canTrade":True,"balances":[{"asset":"ETH","locked":size,"free":"3"}]}
        def send(method,endpoint,params,creds):
            if endpoint.endswith("/account"): return account
            if endpoint.endswith("/openOrders"): return exits
            self.assertEqual((method,endpoint),("POST","/api/v3/order/cancelReplace"))
            self.assertEqual(params["cancelReplaceMode"],"STOP_ON_FAILURE")
            self.assertEqual(params["cancelRestrictions"],"ONLY_NEW")
            self.assertEqual(params["cancelOrigClientOrderId"],self.t)
            self.assertEqual(p.decimal(params["quantity"]),p.decimal(size))
            return dict(cancelResult="SUCCESS",newOrderResult="SUCCESS",
                        cancelResponse={"orderListId":3,"orderReports":[
                            {"orderId":oid,"symbol":"ETHUSDT","status":"CANCELED","executedQty":"0"} for oid in (11,12)]},
                        newOrderResponse={"orderId":19,"status":"FILLED","symbol":"ETHUSDT","side":"SELL",
                                          "clientOrderId":params["newClientOrderId"],"transactTime":110,
                                          "fills":[dict(tradeId=100,price="3001",qty=size,commission="0",commissionAsset="USDT")]})
        public=Mock(side_effect=[{"symbols":[info]},{"bidPrice":"3001"}])
        result=protected_close(self.db,"ETHUSDT",pos,"a"*24,self.creds,close_quantity,send,public)
        self.assertEqual(result["status"],"FILLED")
        self.assertIn(("MANUALLY_CLOSED",),self.db.execute("SELECT state FROM protection_lists").fetchall())
        self.assertEqual(journal(self.db)["closed"][0]["reason"],"Manual close")

    def test_steeper_stop_gets_smaller_size_under_one_usdt(self):
        plan=p.prices_and_qty("ETHUSDT","25","risk-test","10","20",self.info,"3000","2999","0.001")
        self.assertLess(p.decimal(plan["workingQuantity"])*3000,25)
        self.assertLessEqual(p.planned_loss(plan["workingQuantity"],plan["workingPrice"],plan["pendingBelowStopPrice"]),1)

    def test_order_boundary_rejects_excess_planned_loss_before_network(self):
        unsafe={**self.params,"pendingBelowStopPrice":"2750"}
        send=Mock()
        with self.assertRaisesRegex(p.ProtectionError,"exceeds 1 USDT"):
            p.submit_list(self.db,unsafe,self.ref,"15",self.creds,send)
        send.assert_not_called()
