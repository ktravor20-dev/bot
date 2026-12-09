"""Load only the two Demo credentials; never execute .env as shell code."""
import os
from pathlib import Path
import re
import stat

NAMES = ("BINANCE_DEMO_API_KEY", "BINANCE_DEMO_API_SECRET")
ENV_FILE = Path(__file__).resolve().with_name(".env")


class CredentialError(ValueError):
    """A safe-to-display configuration problem without credential values."""


def _clean(value):
    if not re.fullmatch(r"[A-Za-z0-9_+=./-]{1,512}", value):
        raise CredentialError("Invalid Demo credential format")
    return value


def demo_credentials(path=None):
    """Read a complete pair from shell variables, or from the private project file."""
    supplied = tuple(os.environ.get(name, "") for name in NAMES)
    if any(supplied):
        if not all(supplied):
            raise CredentialError("Set both Demo environment variables or unset both to use .env")
        return tuple(_clean(value) for value in supplied)
    return private_credentials(ENV_FILE if path is None else path, NAMES)


def private_credentials(path, names):
    """Read only the named variables from a private credentials file."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as f:
            metadata = os.fstat(f.fileno())
            if (not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != os.getuid()
                    or metadata.st_mode & 0o077):
                raise CredentialError("Use a private .env file owned by you (chmod 600 .env)")
            payload = f.read(8193)
    except FileNotFoundError:
        raise CredentialError("Demo credentials are not configured") from None
    except OSError:
        raise CredentialError("Unable to open the private .env file") from None
    try:
        if len(payload) > 8192:
            raise ValueError
        lines = payload.decode("utf-8").splitlines()
    except ValueError:
        raise CredentialError("Invalid .env file format") from None
    values = {}
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        name, equal, value = line.partition("=")
        name = name.strip()
        if not equal or name not in names or name in values:
            raise CredentialError("Use only one KEY=VALUE line per Demo variable in .env")
        value = value.strip()
        values[name] = _clean(value) if value else ""
    if any(not values.get(name) for name in names):
        raise CredentialError("Demo credentials are not configured")
    return tuple(values[name] for name in names)
