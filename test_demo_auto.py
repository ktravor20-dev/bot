"""Multi-pair scanner and capped Demo order wiring; all private writes are mocked."""
from pathlib import Path
import json
import tempfile
import unittest
from unittest.mock import Mock, patch

import demo_auto as a
from market_watch import HOUR_MS, MarketWatch, closed_signal
from tradebot import init_db


class AutoTests(unittest.TestCase):
    def setUp(self):
        scratch=tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.path=Path(scratch.name)/"auto.sqlite"
        self.db=init_db(self.path)
        self.addCleanup(self.db.close)
        self.watch=Mock()
        self.now=60*HOUR_MS+123
        self.watch.candidates.return_value=[("ETHUSDT",60*HOUR_MS-1),("BTCUSDT",60*HOUR_MS-1),
                                           ("SOLUSDT",60*HOUR_MS-1)]
        self.watch.fresh.return_value=True
        self.auto=a.DemoAuto(True,self.path,watch=self.watch)
        rules=patch("dashboard_server.sell_limits",return_value={})
        rules.start()
        self.addCleanup(rules.stop)

    def proof(self):
        with self.db:
            self.db.execute("INSERT INTO events(action,outcome) VALUES ('protection_verified','test')")

    def test_scan_continues_when_auto_off_but_never_writes_orders(self):
        place=Mock()
        self.auto.once(self.db,place=place,now_ms=self.now)
        self.watch.scan.assert_called_once_with(self.now)
        place.assert_not_called()

    def test_unverified_orders_cannot_enable_automatic_execution(self):
        self.assertFalse(self.auto.set(self.db,True,True)[0])
        self.assertFalse(self.auto.state(self.db)["auto"])
        self.proof()
        self.assertFalse(self.auto.set(self.db,True)[0])
        self.assertTrue(self.auto.set(self.db,True,True)[0])

    def test_existing_eth_does_not_stop_other_signals_and_claim_is_durable(self):
        self.proof()
        self.auto.set(self.db,True,True)
        plan=Mock(return_value={"stub":True})
        place,refresh,creds=Mock(),Mock(),Mock(return_value=("demo","dummy"))
        with patch.object(a,"coverage_symbols",return_value={"ETHUSDT"}):
            self.auto.once(self.db,plan,place,refresh,creds,self.now)
            self.auto.once(self.db,plan,place,refresh,creds,self.now)
        self.assertEqual([x.args[0] for x in plan.call_args_list],["BTCUSDT","SOLUSDT"])
        self.assertEqual(place.call_count,2)
        self.assertEqual(refresh.call_count,2)

    def test_stale_quote_and_full_portfolio_prevent_submission(self):
        self.proof()
        self.auto.set(self.db,True,True)
        plan=Mock()
        self.watch.fresh.return_value=False
        self.auto.once(self.db,plan=plan,now_ms=self.now)
        self.watch.fresh.return_value=True
        with patch.object(a,"coverage_symbols",return_value={"ETHUSDT","XRPUSDT","ADAUSDT"}):
            self.auto.once(self.db,plan=plan,now_ms=self.now)
        plan.assert_not_called()

    def test_hourly_signal_only_uses_complete_contiguous_candles(self):
        rows=[[i*HOUR_MS,"0","0","0",str(100+i),"0",(i+1)*HOUR_MS-1] for i in range(9,60)]
        self.assertTrue(closed_signal(rows,60*HOUR_MS))
        with self.assertRaises(ValueError):
            closed_signal(rows,61*HOUR_MS)
        rows[-1][4]="100"
        self.assertFalse(closed_signal(rows,60*HOUR_MS))

    def test_quote_guard_rejects_old_spread_and_disconnected_stream(self):
        watch=MarketWatch()
        watch.connected=True
        watch.accept(json.dumps({"stream":"ethusdt@bookTicker","data":{"s":"ETHUSDT","u":1,"b":"100","a":"100.1"}}),now=1)
        self.assertTrue(watch.fresh("ETHUSDT",now=2))
        self.assertFalse(watch.fresh("ETHUSDT",now=12))
        watch.accept(json.dumps({"stream":"ethusdt@bookTicker","data":{"s":"ETHUSDT","u":2,"b":"100","a":"105"}}),now=12)
        self.assertFalse(watch.fresh("ETHUSDT",now=12))
