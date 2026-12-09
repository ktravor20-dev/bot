"""Verified TLS for the fixed Binance Spot Demo API."""
import ssl
from urllib.request import HTTPSHandler

import certifi


def demo_https_handler():
    """Use Mozilla's CA bundle and require TLS 1.2 or later."""
    context = ssl.create_default_context(cafile=certifi.where())
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    return HTTPSHandler(context=context)
