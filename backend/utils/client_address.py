"""The network address of the person behind a request (EXAMCRAFT-407).

Single place that decides which address goes into the audit log and which one
the IP rate limit counts. A header is only used if the hop that set it is known;
``X-Forwarded-For`` and ``X-Real-IP`` are never read here, because a client can
send them itself.

In production a browser request passes Fly Proxy twice::

    browser -> Fly Proxy -> nginx (web) -> Fly Proxy -> API

``Fly-Client-IP`` at the API is therefore the address of the nginx machine. nginx
forwards the ``Fly-Client-IP`` it received itself and proves its identity with a
shared secret, see ``core/frontend/nginx.conf``.

The result is not written back to ``request.client``: tracing reads that value,
and the addresses must not end up in spans.
"""

import logging
import os
import time
from ipaddress import ip_address
from secrets import compare_digest
from typing import Optional

from starlette.requests import HTTPConnection

logger = logging.getLogger(__name__)

PROXY_SECRET_ENV = "CLIENT_IP_PROXY_SECRET"
PROXY_SECRET_HEADER = "X-Examcraft-Proxy-Secret"
PROXY_CLIENT_IP_HEADER = "X-Examcraft-Client-Ip"
FLY_CLIENT_IP_HEADER = "Fly-Client-IP"

# Anybody can cause some of these messages, so each appears at most once per
# interval. Not once per process: a stranger could use that up long before a real
# fault.
_REPORT_INTERVAL_SECONDS = 600
_last_reported: dict[str, float] = {}


def _report(level: int, message: str) -> None:
    now = time.monotonic()
    last = _last_reported.get(message)
    if last is None or now - last >= _REPORT_INTERVAL_SECONDS:
        _last_reported[message] = now
        logger.log(level, message)


def _proxy_secret() -> str:
    return os.getenv(PROXY_SECRET_ENV, "").strip()


def _runs_on_fly() -> bool:
    return bool(os.getenv("FLY_APP_NAME"))


def proxy_secret_missing() -> bool:
    """On Fly without the secret, browser requests cannot be told apart: all of
    them carry the address of the nginx machine."""
    return _runs_on_fly() and not _proxy_secret()


def _address_header(request: HTTPConnection, name: str) -> Optional[str]:
    """The header as a normalised address; ``None`` if it is missing, repeated or
    not an address."""
    values = request.headers.getlist(name)
    # A zone id ("fe80::1%...") may hold any text of any length.
    if len(values) != 1 or "%" in values[0]:
        return None
    try:
        return str(ip_address(values[0].strip()))
    except ValueError:
        return None


def _sent_by_our_nginx(request: HTTPConnection) -> bool:
    expected = _proxy_secret()
    received = request.headers.get(PROXY_SECRET_HEADER)
    if not expected:
        return False
    if not received:
        if PROXY_CLIENT_IP_HEADER in request.headers:
            _report(
                logging.WARNING,
                f"{PROXY_CLIENT_IP_HEADER} received without a secret. If this "
                f"persists, {PROXY_SECRET_ENV} is missing on the web app and all "
                "browser requests share one address in rate limit and audit log.",
            )
        return False
    # .encode(): compare_digest rejects non-ASCII str with a TypeError.
    if compare_digest(received.encode(), expected.encode()):
        return True
    _report(
        logging.WARNING,
        f"Wrong value in {PROXY_SECRET_HEADER}. If this persists, web and API hold "
        f"different values of {PROXY_SECRET_ENV} and all browser requests share "
        "one address in rate limit and audit log.",
    )
    return False


def get_client_address(request: HTTPConnection) -> Optional[str]:
    """Address of the person, or of the direct peer if no proxy is proven."""
    if _sent_by_our_nginx(request):
        forwarded = _address_header(request, PROXY_CLIENT_IP_HEADER)
        if forwarded:
            return forwarded
        # Only our own nginx knows the secret, so this is a fault on our side.
        _report(
            logging.ERROR,
            f"nginx sent no usable {PROXY_CLIENT_IP_HEADER}: requests are counted "
            "and logged with the address of the web proxy.",
        )

    # Fly Proxy overwrites a Fly-Client-IP sent by the client, and it is the only
    # way in: it connects over IPv4, other machines of the organisation only over
    # IPv6. That holds as long as uvicorn binds 0.0.0.0 and not "::".
    # https://community.fly.io/t/28891
    if _runs_on_fly():
        fly_client = _address_header(request, FLY_CLIENT_IP_HEADER)
        if fly_client:
            return fly_client

    return request.client.host if request.client else None
