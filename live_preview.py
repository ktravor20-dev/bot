"""Read-only Live Spot account view. Never accepts Demo credentials or writes."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import hmac
import json
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import ProxyHandler, Request, build_opener

from demo_config import private_credentials
from demo_tls import demo_https_handler
from tradebot import NoRedirect

LIVE_FILE = Path(__file__).resolve().with_name(".env.live")
LIVE_NAMES = ("BINANCE_LIVE_API_KEY", "BINANCE_LIVE_API_SECRET")


def request(path, key=None, params=None):
    if path not in ("/api/v3/time", "/api/v3/account", "/api/v3/openOrders"):
        raise ValueError("Live account view is read-only")
    url = "https://api.binance.com" + path + (("?" + params) if params else "")
    headers = {"X-MBX-APIKEY": key} if key else {}
    req = Request(url, method="GET", headers=headers)
    with build_opener(ProxyHandler({}), NoRedirect(), demo_https_handler()).open(req, timeout=10) as r:
        return json.load(r)


def snapshot():
    if not LIVE_FILE.is_file() and not LIVE_FILE.is_symlink():
        return {"configured": False}
    # No fallback to environment variables or the separate Demo key file.
    key, secret = private_credentials(LIVE_FILE, LIVE_NAMES)
    ts = request("/api/v3/time")["serverTime"]
    if type(ts) is not int or ts <= 0:
        raise ValueError("Invalid Binance server time")
    qs = urlencode({"timestamp": ts, "recvWindow": 5000, "omitZeroBalances": "true"})
    orders_qs = urlencode({"timestamp": ts, "recvWindow": 5000})
    with ThreadPoolExecutor(max_workers=2) as pool:
        def signed(path, query):
            signature = hmac.new(secret.encode(), query.encode(), hashlib.sha256).hexdigest()
            return request(path, key, query + "&signature=" + signature)
        account = pool.submit(signed, "/api/v3/account", qs)
        orders = pool.submit(signed, "/api/v3/openOrders", orders_qs)
        return {"configured": True, "account": account.result(), "orders": orders.result()}
