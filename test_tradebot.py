"""Tests use mock Demo data and cannot send an order."""
from contextlib import closing, redirect_stdout
import hashlib
import hmac
import io
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import tradebot


class TradebotTests(unittest.TestCase):
    def test_database_reopens_with_existing_events(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "data" / "demo.sqlite3"
            with closing(tradebot.init_db(path)) as db, db:
                db.execute("INSERT INTO events(action, outcome) VALUES ('probe', 'ok')")
            with closing(tradebot.init_db(path)) as db:
                self.assertEqual(db.execute("PRAGMA integrity_check").fetchone(), ("ok",))
                self.assertEqual(db.execute("SELECT action FROM events").fetchone(), ("probe",))
                with self.assertRaises(sqlite3.IntegrityError):
                    db.execute("INSERT INTO fills VALUES ('X', '1', 'missing', '1', '1', '0', 'X', 1)")

    def test_signed_check_uses_only_time_and_spot_account(self):
        with patch.object(tradebot, "demo_get", side_effect=[
            {"serverTime": 100}, {"accountType": "SPOT", "balances": []}
        ]) as request:
            tradebot.verify_account("dummy", "secret")
        query = "timestamp=100&recvWindow=5000"
        sign = hmac.new(b"secret", query.encode(), hashlib.sha256).hexdigest()
        self.assertEqual([call.args for call in request.call_args_list],
                         [("/api/v3/time",), ("/api/v3/account", query + "&signature=" + sign, "dummy")])

    def test_cannot_call_order_endpoint(self):
        with self.assertRaises(ValueError):
            tradebot.demo_get("/api/v3/order")

    def test_missing_credentials_does_not_connect(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {}, clear=True), patch("demo_config.ENV_FILE", Path(directory) / "missing.env"):
            with patch.object(tradebot, "demo_get") as request, redirect_stdout(io.StringIO()) as out:
                code = tradebot.main(["--db", str(Path(directory) / "db"), "check-account"])
            self.assertEqual(code, 1)
            request.assert_not_called()
            self.assertIn("missing_demo_credentials", out.getvalue())
