"""Only trust the configured identity supplied by the local Tailscale Serve proxy."""
import re
from urllib.parse import urlsplit

SIGNALS = ("Forwarded", "X-Forwarded-Host", "X-Forwarded-Proto", "X-Forwarded-For",
           "Tailscale-User-Login", "Tailscale-User-Name", "Tailscale-User-Profile-Pic",
           "Tailscale-Funnel-Request")
HOST = re.compile(r"[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?\.ts\.net(?::[0-9]{1,5})?")
LOGIN = re.compile(r"[A-Za-z0-9._+%=-]+@[A-Za-z0-9.-]+")


def configure(origin, login):
    if not origin and not login:
        return None
    if not origin or not login or not LOGIN.fullmatch(login):
        raise ValueError("Set both the exact Tailscale HTTPS origin and your Tailscale login.")
    parts=urlsplit(origin)
    if (parts.scheme!="https" or not HOST.fullmatch(parts.netloc) or
        parts.path or parts.query or parts.fragment or not 1 <= (parts.port or 443) <= 65535):
        raise ValueError("Use an exact https://…ts.net[:port] origin with no path.")
    return origin, parts.netloc, login.casefold()


def one_header(headers, name):
    """Never accept duplicate headers or comma-joined identities/hosts."""
    values=headers.get_all(name,[])
    if len(values)!=1 or not values[0] or "," in values[0]:
        return None
    return values[0]


def accepted_origin(headers, peer, local_host, config=None):
    """Determine the allowed browser origin, or refuse the request entirely."""
    if peer!="127.0.0.1":
        return None
    host=one_header(headers,"Host")
    forwarded=any(headers.get_all(name,[]) for name in SIGNALS)
    if not forwarded:
        return "http://"+local_host if host==local_host else None
    if config is None or headers.get_all("Tailscale-Funnel-Request",[]):
        return None
    origin, remote_host, allowed_user=config
    if host not in {local_host,remote_host}:
        return None
    if one_header(headers,"X-Forwarded-Host")!=remote_host or one_header(headers,"X-Forwarded-Proto")!="https":
        return None
    identity=one_header(headers,"Tailscale-User-Login")
    if not identity or not LOGIN.fullmatch(identity) or identity.casefold()!=allowed_user:
        return None
    return origin
