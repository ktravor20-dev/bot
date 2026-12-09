"""Test the TLS safeguards without connecting to an exchange."""
import ssl
import unittest
from unittest.mock import patch

from demo_tls import demo_https_handler
import tradebot


class DemoTLSTests(unittest.TestCase):
    def test_tls_requires_trusted_certificate_and_matching_hostname(self):
        context = demo_https_handler()._context
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(context.check_hostname)
        self.assertEqual(context.minimum_version, ssl.TLSVersion.TLSv1_2)
        self.assertGreater(context.cert_store_stats()["x509_ca"], 0)

    def test_public_endpoint_uses_verified_transport(self):
        with patch.object(tradebot, "demo_https_handler") as tls, patch.object(tradebot, "build_opener") as opener, patch.object(tradebot.json, "load", return_value={}) as load:
            self.assertEqual(tradebot.demo_get("/api/v3/ping"), {})
            self.assertIn(tls.return_value, opener.call_args.args)
            sent = opener.return_value.open.call_args.args[0]
            self.assertEqual(sent.full_url, "https://demo-api.binance.com/api/v3/ping")
            self.assertIsNone(sent.get_header("X-mbx-apikey"))
