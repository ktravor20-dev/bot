import contextlib
import io
from pathlib import Path
import os
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock, patch

import demo_orders as demo
from tradebot import init_db


class DemoOrderTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.path = Path(scratch.name) / "orders.sqlite"
        self.db = init_db(self.path)
        self.addCleanup(self.db.close)
        self.params = demo.market_order("BTCUSDT", "SELL", "15", "my-first-demo")
        self.cid = self.params["newClientOrderId"]
        self.credentials = ("fake", "not-a-secret")
        self.reply = dict(symbol="BTCUSDT", side="SELL", clientOrderId=self.cid,
                          status="FILLED", orderId=24, executedQty="0.002", transactTime=52)
        self.fill = dict(price="7500", qty="0.002", commission="0.00001", commissionAsset="BTC")

    def test_submits_once_and_records_status_and_fees(self):
        send = Mock(return_value={**self.reply, "fills": [{**self.fill, "tradeId": 320}]})
        self.assertEqual(demo.submit(self.db, self.params, "my-first-demo", self.credentials, send), "FILLED")
        send.assert_called_once_with("POST", "/api/v3/order", self.params, self.credentials)
        with self.assertRaisesRegex(ValueError, "already used"):
            demo.submit(self.db, self.params, "my-first-demo", self.credentials, send)
        self.assertEqual(send.call_count, 1)
        with contextlib.closing(init_db(self.path)) as other:
            self.assertEqual(other.execute("SELECT status,requested_quote FROM orders").fetchone(), ("FILLED", "15.00"))
            self.assertEqual(other.execute("SELECT fee,fee_asset FROM fills").fetchone(), ("0.00001", "BTC"))

    def test_timeout_does_not_resubmit_and_can_reconcile(self):
        send = Mock(side_effect=TimeoutError)
        with self.assertRaises(TimeoutError):
            demo.submit(self.db, self.params, "my-first-demo", self.credentials, send)
        self.assertEqual(self.db.execute("SELECT status FROM orders").fetchone(), ("SUBMISSION_UNKNOWN",))
        with self.assertRaisesRegex(ValueError, "previous order"):
            demo.submit(self.db, demo.market_order("BTCUSDT", "SELL", "10", "another"),
                        "another", self.credentials, send)
        send.assert_called_once()
        trade = {**self.fill, "id": 320, "time": 52, "symbol": "BTCUSDT", "orderId": 24}
        for _ in range(2):
            look = Mock(side_effect=[self.reply, [trade]])
            self.assertEqual(demo.reconcile(self.db, "BTCUSDT", self.cid, self.credentials, look), "FILLED")
            self.assertEqual([call.args[:2] for call in look.call_args_list],
                             [("GET", "/api/v3/order"), ("GET", "/api/v3/myTrades")])
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM fills").fetchone(), (1,))

    def test_rejects_live_or_unbounded_orders(self):
        for symbol, amount in [("BTCUSD", "15"), ("BTCUSDT", "25.01"), ("BTCUSDT", "0"), ("BTCUSDT", "NaN")]:
            with self.assertRaises(ValueError):
                demo.market_order(symbol, "SELL", amount, "try")
        with self.assertRaises(ValueError):
            demo.request_demo("POST", "https://api.binance.com/api/v3/order", {}, self.credentials)

    def test_validate_and_explicit_enable(self):
        args = ["--symbol", "BTCUSDT", "--side", "SELL", "--usdt", "15", "--ref", "check"]
        with patch.dict(os.environ, {"BINANCE_DEMO_API_KEY": "x", "BINANCE_DEMO_API_SECRET": "y"}, clear=True):
            with patch.object(demo, "request_demo", return_value={}) as send, contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit):
                    demo.main(["place-order", "--submit-demo", *args])
                send.assert_not_called()
                self.assertEqual(demo.main(["validate-order", *args]), 0)
                self.assertEqual(send.call_args.args[:2], ("POST", "/api/v3/order/test"))

    def test_migration_preserves_records(self):
        p = self.path.with_name("legacy.sqlite")
        with contextlib.closing(sqlite3.connect(p)) as db, db:
            db.executescript("CREATE TABLE events(id INTEGER PRIMARY KEY, occurred_at TEXT, action TEXT, outcome TEXT); "
                             "INSERT INTO events VALUES (1, NULL, 'probe', 'ok'); PRAGMA user_version=1;")
        with contextlib.closing(init_db(p)) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone(), (3,))
            self.assertEqual(db.execute("SELECT action,outcome FROM events").fetchone(), ("probe", "ok"))
            self.assertIn("requested_quote", {row[1] for row in db.execute("PRAGMA table_info(orders)")})
