import http.client
from contextlib import closing
from email.message import Message
import json
import threading
import unittest

from dashboard_server import Dashboard, ThreadingHTTPServer
from tail_access import accepted_origin, configure

ORIGIN="https://bot.example.ts.net"
OWNER="owner@example.test"
LOCAL="127.0.0.1:8766"


def message(values):
    result=Message()
    for k,v in values:
        result[k]=v
    return result


def trusted(host=None):
    return [("Host", host or "bot.example.ts.net"),
            ("X-Forwarded-Host","bot.example.ts.net"),
            ("X-Forwarded-Proto","https"),
            ("Tailscale-User-Login",OWNER)]


class TailscaleTests(unittest.TestCase):
    def setUp(self):
        self.config=configure(ORIGIN,OWNER)

    def test_config_requires_https_exact_ts_net_and_identity(self):
        for origin,login in (("http://bot.example.ts.net",OWNER),("https://bot.example.ts.net/private",OWNER),
                             ("https://localhost",OWNER),(ORIGIN,"")):
            with self.assertRaises(ValueError):
                configure(origin,login)
        self.assertIsNone(configure("",""))

    def test_local_and_exact_authorized_forwarding(self):
        self.assertEqual(accepted_origin(message([("Host",LOCAL)]),"127.0.0.1",LOCAL),f"http://{LOCAL}")
        for host in (None,LOCAL):
            self.assertEqual(accepted_origin(message(trusted(host)),"127.0.0.1",LOCAL,self.config),ORIGIN)

    def test_refuses_missing_or_multiple_identity_foreign_host_and_funnel(self):
        bad=[trusted()[:-1],trusted()+[("Tailscale-User-Login",OWNER)],
             trusted()[:-1]+[("Tailscale-User-Login","another@example.test")],
             trusted()+[("Tailscale-Funnel-Request","?1")],
             trusted("attacker.example.ts.net"),
             [("Host",LOCAL),("X-Forwarded-Proto","https")]]
        for hdr in bad:
            self.assertIsNone(accepted_origin(message(hdr),"127.0.0.1",LOCAL,self.config))
        self.assertIsNone(accepted_origin(message(trusted()),"100.64.1.2",LOCAL,self.config))

    def test_proxy_get_and_write_require_identity_and_exact_origin(self):
        with ThreadingHTTPServer(("127.0.0.1",0),Dashboard) as server:
            port=server.server_address[1]
            server.address=f"127.0.0.1:{port}"
            server.csrf="test-token"
            server.tail_access=self.config
            t=threading.Thread(target=server.serve_forever)
            t.start()
            try:
                with closing(http.client.HTTPConnection("127.0.0.1",port,timeout=5)) as conn:
                    def ask(method,route,headers,body=None):
                        conn.request(method,route,body=dict_to_text(body),headers=dict(headers))
                        response=conn.getresponse()
                        response.read()
                        return response.status
                    self.assertEqual(ask("GET","/settings",trusted()),200)
                    self.assertEqual(ask("GET","/settings",trusted()[:-1]),403)
                    req=[("Content-Type","application/json"),("X-Tradebot-Token","test-token")]
                    self.assertEqual(ask("POST","/api/auto",trusted()+req+[("Origin",ORIGIN)],{"enabled":False}),200)
                    self.assertEqual(ask("POST","/api/auto",trusted()+req+[("Origin","http://"+server.address)],{"enabled":False}),403)
                    self.assertEqual(ask("POST","/api/auto",trusted()[:-1]+req+[("Origin",ORIGIN)],{"enabled":False}),403)
            finally:
                server.shutdown()
                t.join()


def dict_to_text(body):
    return None if body is None else json.dumps(body)
