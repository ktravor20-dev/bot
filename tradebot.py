"""Binance Spot Demo startup checks and persistent journal (Python 3.9+)."""
import argparse
from contextlib import closing
import hashlib
import hmac
import json
import os
from pathlib import Path
import sqlite3
import ssl
import sys
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import build_opener, HTTPRedirectHandler, ProxyHandler, Request

from demo_config import CredentialError, demo_credentials
from demo_tls import demo_https_handler

DEMO_ORIGIN = "https://demo-api.binance.com"
DEFAULT_DB = Path(__file__).resolve().parent / "data" / "tradebot.sqlite3"
SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY,
    occurred_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    action TEXT NOT NULL,
    outcome TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS signals (
    id INTEGER PRIMARY KEY,
    strategy TEXT NOT NULL,
    symbol TEXT NOT NULL,
    candle_close_ms INTEGER NOT NULL,
    decision TEXT NOT NULL,
    UNIQUE(strategy, symbol, candle_close_ms)
);
CREATE TABLE IF NOT EXISTS orders (
    client_order_id TEXT PRIMARY KEY,
    signal_id INTEGER NOT NULL REFERENCES signals(id),
    symbol TEXT NOT NULL,
    side TEXT NOT NULL CHECK(side IN ('BUY', 'SELL')),
    status TEXT NOT NULL,
    exchange_order_id TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(symbol, exchange_order_id)
);
CREATE TABLE IF NOT EXISTS fills (
    symbol TEXT NOT NULL,
    exchange_trade_id TEXT NOT NULL,
    client_order_id TEXT NOT NULL REFERENCES orders(client_order_id),
    price TEXT NOT NULL,
    quantity TEXT NOT NULL,
    fee TEXT NOT NULL,
    fee_asset TEXT NOT NULL,
    executed_at_ms INTEGER NOT NULL,
    PRIMARY KEY (symbol, exchange_trade_id)
);
CREATE TABLE IF NOT EXISTS protection_lists (
    ref TEXT PRIMARY KEY,
    list_client_id TEXT UNIQUE NOT NULL,
    symbol TEXT NOT NULL,
    entry_id TEXT NOT NULL REFERENCES orders(client_order_id),
    target_id TEXT NOT NULL REFERENCES orders(client_order_id),
    stop_id TEXT NOT NULL REFERENCES orders(client_order_id),
    entry_price TEXT NOT NULL,
    target_price TEXT NOT NULL,
    stop_price TEXT NOT NULL,
    quantity TEXT NOT NULL,
    state TEXT NOT NULL,
    exchange_id TEXT UNIQUE,
    checked_at TEXT
);

"""


def init_db(path):
    """Create or reopen the journal without resetting existing records."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    os.close(fd)
    db = sqlite3.connect(path, timeout=10)
    try:
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("BEGIN IMMEDIATE")
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if version not in (0, 1, 2, 3):
            raise RuntimeError("Unsupported Tradebot schema version")
        for statement in SCHEMA.split(";"):
            if statement.strip():
                db.execute(statement)
        if version < 2:
            db.execute("ALTER TABLE orders ADD COLUMN requested_quote TEXT")
        if version < 3:
            db.execute("PRAGMA user_version=3")
        db.commit()
        return db
    except Exception:
        db.close()
        raise


class NoRedirect(HTTPRedirectHandler):
    """Keep credentials on the hard-coded Demo host."""
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def demo_get(path, query="", key=None):
    """Read exactly one allowlisted Binance Spot Demo endpoint."""
    if path not in ("/api/v3/ping", "/api/v3/time", "/api/v3/account",
                    "/api/v3/klines", "/api/v3/ticker/price", "/api/v3/exchangeInfo",
                    "/api/v3/ticker/bookTicker", "/api/v3/avgPrice"):
        raise ValueError("Endpoint is not allowed")
    url = DEMO_ORIGIN + path + ("?" + query if query else "")
    headers = {"X-MBX-APIKEY": key} if key else {}
    opener = build_opener(ProxyHandler({}), NoRedirect(), demo_https_handler())
    with opener.open(Request(url, headers=headers, method="GET"), timeout=8) as response:
        return json.load(response)


def verify_account(key, secret):
    """Use Binance server time and verify access without displaying account data."""
    timestamp = demo_get("/api/v3/time")["serverTime"]
    if type(timestamp) is not int or timestamp <= 0:
        raise ValueError("Invalid Demo time")
    query = urlencode({"timestamp": timestamp, "recvWindow": 5000})
    signature = hmac.new(secret.encode(), query.encode(), hashlib.sha256).hexdigest()
    account = demo_get("/api/v3/account", query + "&signature=" + signature, key)
    if account.get("accountType") != "SPOT" or not isinstance(account.get("balances"), list):
        raise ValueError("Unexpected Demo account response")


def main(argv=None):
    """Initialize the database, inspect counts, or check the Demo connection."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("action", choices=("init", "status", "probe", "check-account"))
    args = parser.parse_args(argv)
    with closing(init_db(args.db)) as db:
        if args.action in ("init", "status"):
            result = {table: db.execute("SELECT COUNT(*) FROM " + table).fetchone()[0]
                      for table in ("events", "signals", "orders", "fills")}
            print(json.dumps({"mode": "SPOT_DEMO", "automatic_orders": False, **result}))
            return 0
        try:
            if args.action == "probe":
                if demo_get("/api/v3/ping") != {}:
                    raise ValueError("Unexpected Demo ping response")
            else:
                verify_account(*demo_credentials())
            outcome = "ok"
        except HTTPError as exc:
            outcome = f"http_{exc.code}"
        except URLError as exc:
            outcome = ("tls_certificate_verification_failed"
                       if isinstance(exc.reason, ssl.SSLCertVerificationError)
                       else "connection_or_response_failed")
        except CredentialError as exc:
            outcome = ("missing_demo_credentials" if str(exc) == "Demo credentials are not configured"
                       else "invalid_demo_credentials_config")
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            outcome = "connection_or_response_failed"
        with db:
            db.execute("INSERT INTO events(action, outcome) VALUES (?, ?)", (args.action, outcome))
        print(json.dumps({"mode": "SPOT_DEMO", "action": args.action, "outcome": outcome}))
        return 0 if outcome == "ok" else 1


if __name__ == "__main__":
    sys.exit(main())
