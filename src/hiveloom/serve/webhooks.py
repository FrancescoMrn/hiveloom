"""Signed completion callbacks for work the caller did not wait for.

A delivery is one POST of a JSON body with
``X-Hiveloom-Signature: sha256=<hex HMAC-SHA256 of the body>``. The receiver
recomputes the HMAC over the raw bytes with the shared secret and compares in
constant time. Deliveries are at least once: ``event_id`` (also sent as
``X-Hiveloom-Event-Id``) is what a receiver deduplicates on.
"""

from __future__ import annotations

import hashlib
import hmac
import http.client
import ipaddress
import socket
import ssl
from typing import Any
from urllib.parse import urlsplit

from hiveloom import __version__
from hiveloom.serve.errors import ApiError

#: Wait before each retry, in seconds: six attempts over about two and a half hours.
RETRY_DELAYS = (10, 60, 300, 1800, 7200)
TIMEOUT_SECONDS = 10


def sign(secret: str, body: bytes) -> str:
    """The value of ``X-Hiveloom-Signature`` for ``body``."""
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def check_callback_url(url: Any, *, public_only: bool) -> str:
    """Refuse a ``callback_url`` that could never be delivered to.

    ``public_only`` is for a server that runs other people's requests (the
    cloud): it also requires HTTPS, and delivery refuses private addresses.
    """
    if not isinstance(url, str) or len(url) > 2000:
        raise ApiError(400, "invalid_callback_url", '"callback_url" must be a URL string')
    parts = urlsplit(url)
    allowed = ("https",) if public_only else ("http", "https")
    try:
        usable = parts.scheme in allowed and bool(parts.hostname) and parts.port != 0
    except ValueError:  # a port that is not a number
        usable = False
    if not usable or parts.username or parts.password or any(ord(c) <= 32 for c in url):
        raise ApiError(
            400,
            "invalid_callback_url",
            f'"callback_url" must be an absolute {" or ".join(allowed)} URL without credentials',
        )
    return url


def deliver(
    url: str, body: bytes, *, secret: str, event_id: str, public_only: bool
) -> tuple[bool, str]:
    """POST one event. Returns ``(delivered, error)``; never raises.

    The address is resolved once and connected to directly, so a name that
    changes its answer between the check and the connection gains nothing.
    Redirects are not followed: a 3xx is a failed delivery.
    """
    parts = urlsplit(url)
    host, secure = parts.hostname or "", parts.scheme == "https"
    port = parts.port or (443 if secure else 80)
    connection: http.client.HTTPConnection | None = None
    try:
        address = _resolve(host, port, public_only=public_only)
        connection = http.client.HTTPConnection(host, port, timeout=TIMEOUT_SECONDS)
        raw = socket.create_connection((address, port), timeout=TIMEOUT_SECONDS)
        connection.sock = (
            ssl.create_default_context().wrap_socket(raw, server_hostname=host) if secure else raw
        )
        target = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
        connection.request(
            "POST",
            target,
            body=body,
            headers={
                "Host": parts.netloc,
                "Content-Type": "application/json",
                "User-Agent": f"hiveloom/{__version__}",
                "X-Hiveloom-Event-Id": event_id,
                "X-Hiveloom-Signature": sign(secret, body),
            },
        )
        status = connection.getresponse().status
    except (OSError, http.client.HTTPException, ValueError) as exc:
        return False, f"{type(exc).__name__}: {exc}"
    finally:
        if connection is not None:
            connection.close()
    return (True, "") if 200 <= status < 300 else (False, f"the receiver answered HTTP {status}")


def _resolve(host: str, port: int, *, public_only: bool) -> str:
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    addresses = [str(info[4][0]) for info in infos]
    if not addresses:
        raise OSError(f"could not resolve {host}")
    if public_only and not all(ipaddress.ip_address(a).is_global for a in addresses):
        raise OSError(f"{host} resolves to a non-public address")
    return addresses[0]
