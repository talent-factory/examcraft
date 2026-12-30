"""HTTP access to the Moodle address of an institution (EXAMCRAFT-426).

Every request to a stored Moodle address goes through this module:
``moodle_endpoint`` checks the form of the address, ``moodle_client`` connects
only to public addresses and does not follow redirects.

Self-hosted setups with an internal Moodle list its host name in
``MOODLE_ALLOWED_HOSTS`` (comma separated, whole host names). Listed hosts may
use http and internal addresses on ports 80 and 443; an entry ``host:port``
allows that port instead. The other rules still apply.

Requests connect directly: proxy variables such as ``HTTPS_PROXY`` are not used,
because a proxy would resolve the host name itself.

The exception texts name the reason and the host. They are for the log; answers
to users stay the same for every reason.
"""

from __future__ import annotations

import os
import ssl
import time
from collections.abc import Iterable
from functools import partial
from typing import Any
from urllib.parse import SplitResult, urlsplit

import anyio
import anyio.to_thread
import httpcore
import httpx

from utils.public_address import AddressNotAllowed, resolve_public_addresses

MOODLE_WS_PATH = "/webservice/rest/server.php"
MAX_CONNECT_ADDRESSES = 4

# Limits for requests that an API call waits for.
API_MAX_SECONDS = 30.0
API_MAX_RESPONSE_BYTES = 20 * 1024 * 1024
API_SLOT_WAIT_SECONDS = 5.0

# Own threads for the async callers, so slow Moodle hosts do not use up the
# default thread pool of the API. Saving an address does not wait for requests.
_REQUEST_SLOTS = anyio.CapacityLimiter(40)
_LOOKUP_SLOTS = anyio.CapacityLimiter(10)


class MoodleUrlNotAllowed(Exception):
    """The Moodle address does not meet the address rules."""


def _normalize_host(host: str | None) -> str:
    name = (host or "").strip().rstrip(".").lower()
    if name.isascii():
        return name
    try:
        # Stored addresses use the xn-- form of names with umlauts.
        return httpx.URL(f"https://{name}").raw_host.decode("ascii")
    except (httpx.InvalidURL, ValueError):
        return name


def _is_listed(host: str, port: int) -> bool:
    """Entries are ``host`` (ports 80 and 443) or ``host:port``."""
    for entry in os.getenv("MOODLE_ALLOWED_HOSTS", "").split(","):
        name, separator, number = entry.strip().rpartition(":")
        if separator and number.isascii() and number.isdigit():
            ports = (int(number),)
        else:
            name, ports = entry, (80, 443)
        name = _normalize_host(name)
        if name and name == host and port in ports:
            return True
    return False


def _port(parts: SplitResult) -> int:
    if parts.port is not None:
        return parts.port
    return 80 if parts.scheme == "http" else 443


def moodle_endpoint(base_url: str) -> str:
    """Return the Web Service endpoint, or raise ``MoodleUrlNotAllowed``."""
    try:
        parts = urlsplit(base_url)
        host = _normalize_host(parts.hostname)
        port = _port(parts)  # ValueError for an invalid port
    except ValueError as exc:
        raise MoodleUrlNotAllowed("Adresse nicht auswertbar") from exc
    if not host:
        raise MoodleUrlNotAllowed("Adresse ohne Host")
    if "@" in parts.netloc:
        raise MoodleUrlNotAllowed(f"Adresse mit Zugangsdaten (host={host})")
    # Raw characters: an empty query or fragment parses as "" and would pass.
    if "?" in base_url or "#" in base_url:
        raise MoodleUrlNotAllowed(f"Adresse mit Query oder Fragment (host={host})")
    if parts.scheme != "https" and not (
        parts.scheme == "http" and _is_listed(host, port)
    ):
        raise MoodleUrlNotAllowed(f"Adresse ohne https (host={host})")
    return base_url.rstrip("/") + MOODLE_WS_PATH


def check_moodle_url(base_url: str) -> None:
    """Check an address before it is saved. Resolves the host name (blocking)."""
    moodle_endpoint(base_url)
    parts = urlsplit(base_url)
    host = _normalize_host(parts.hostname)
    if _is_listed(host, _port(parts)):
        return
    try:
        resolve_public_addresses(host, _port(parts))
    except AddressNotAllowed as exc:
        raise MoodleUrlNotAllowed(f"{exc} (host={host})") from exc


class _BoundedStream(httpcore.NetworkStream):
    """Ends a connection that is still in use after ``deadline``."""

    def __init__(self, stream: httpcore.NetworkStream, deadline: float) -> None:
        self._stream = stream
        self._deadline = deadline

    def _remaining(self, timeout: float | None) -> float:
        remaining = self._deadline - time.monotonic()
        return remaining if timeout is None else min(timeout, remaining)

    def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
        remaining = self._remaining(timeout)
        if remaining <= 0:
            raise httpcore.ReadTimeout("Zeit abgelaufen")
        return self._stream.read(max_bytes, remaining)

    def write(self, buffer: bytes, timeout: float | None = None) -> None:
        remaining = self._remaining(timeout)
        if remaining <= 0:
            raise httpcore.WriteTimeout("Zeit abgelaufen")
        self._stream.write(buffer, remaining)

    def close(self) -> None:
        self._stream.close()

    def start_tls(
        self,
        ssl_context: ssl.SSLContext,
        server_hostname: str | None = None,
        timeout: float | None = None,
    ) -> httpcore.NetworkStream:
        remaining = self._remaining(timeout)
        if remaining <= 0:
            raise httpcore.ConnectTimeout("Zeit abgelaufen")
        stream = self._stream.start_tls(ssl_context, server_hostname, remaining)
        return _BoundedStream(stream, self._deadline)

    def get_extra_info(self, info: str) -> Any:
        return self._stream.get_extra_info(info)


class _CheckedBackend(httpcore.SyncBackend):
    """Resolves and checks the host itself, then connects to those addresses.

    URL, Host header and certificate check keep using the host name. ``timeout``
    covers all connection attempts together; each attempt gets an equal share of
    what is left, so an address that does not answer leaves time for the next.
    ``max_seconds`` limits the whole use of the client, counted from now.
    """

    def __init__(self, max_seconds: float | None = None) -> None:
        self._deadline = None if max_seconds is None else time.monotonic() + max_seconds

    def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[Any] | None = None,
    ) -> httpcore.NetworkStream:
        if _is_listed(_normalize_host(host), port):
            addresses = [host]
        else:
            try:
                addresses = resolve_public_addresses(host, port)
            except AddressNotAllowed as exc:
                raise httpcore.ConnectError(f"{exc} (host={host})") from exc
        addresses = addresses[:MAX_CONNECT_ADDRESSES]
        connect_deadline = None if timeout is None else time.monotonic() + timeout
        if self._deadline is not None:
            connect_deadline = min(connect_deadline or self._deadline, self._deadline)
        error: Exception = httpcore.ConnectTimeout("Zeit abgelaufen")
        for index, address in enumerate(addresses):
            share = None
            if connect_deadline is not None:
                remaining = connect_deadline - time.monotonic()
                if remaining <= 0:
                    break
                share = remaining / (len(addresses) - index)
            try:
                stream = super().connect_tcp(
                    address,
                    port,
                    timeout=share,
                    local_address=local_address,
                    socket_options=socket_options,
                )
            except (httpcore.ConnectError, httpcore.ConnectTimeout) as exc:
                error = exc
                continue
            if self._deadline is None:
                return stream
            return _BoundedStream(stream, self._deadline)
        raise error


class _CheckedTransport(httpx.HTTPTransport):
    """httpx has no public option for the network backend, hence ``_pool``.

    ``tests/test_moodle_url_check.py`` runs without HTTP mocks and fails if a
    library update makes this ineffective.
    """

    def __init__(self, max_seconds: float | None = None) -> None:
        context: ssl.SSLContext = httpx.create_ssl_context()
        super().__init__(verify=context)
        self._pool.close()
        self._pool = httpcore.ConnectionPool(
            ssl_context=context,
            # Same limits as httpx: without an expiry, the import would reuse
            # connections that Moodle has already closed.
            max_connections=100,
            max_keepalive_connections=20,
            keepalive_expiry=5.0,
            network_backend=_CheckedBackend(max_seconds),
        )


def moodle_client(timeout: float, max_seconds: float | None = None) -> httpx.Client:
    """Client for requests to a ``moodle_endpoint``."""
    return httpx.Client(
        timeout=timeout,
        transport=_CheckedTransport(max_seconds),
        follow_redirects=False,
    )


def post_moodle(
    endpoint: str, data: dict[str, Any], *, timeout: float
) -> httpx.Response:
    """One blocking POST for the background jobs, which have their own limits."""
    with moodle_client(timeout) as client:
        return client.post(endpoint, data=data)


def _post_bounded(
    endpoint: str, data: dict[str, Any], timeout: float
) -> httpx.Response:
    """One blocking POST with a limit on total time and response size."""
    with (
        moodle_client(timeout, API_MAX_SECONDS) as client,
        client.stream(
            "POST", endpoint, data=data, headers={"Accept-Encoding": "identity"}
        ) as response,
    ):
        # Some servers compress anyway; stacked encodings could expand without
        # a useful limit.
        encoding = response.headers.get("content-encoding", "").strip().lower()
        if encoding not in ("", "identity", "gzip", "deflate"):
            raise httpx.DecodingError(f"Kodierung nicht unterstützt: {encoding}")
        body = bytearray()
        for chunk in response.iter_bytes():
            body.extend(chunk)
            if len(body) > API_MAX_RESPONSE_BYTES:
                raise httpx.ReadError("Antwort zu gross")
        return httpx.Response(response.status_code, content=bytes(body))


async def post_moodle_async(
    endpoint: str, data: dict[str, Any], *, timeout: float
) -> httpx.Response:
    """One POST for the API. Raises ``httpx.PoolTimeout`` if no slot gets free."""
    slot = object()
    try:
        with anyio.fail_after(API_SLOT_WAIT_SECONDS):
            await _REQUEST_SLOTS.acquire_on_behalf_of(slot)
    except TimeoutError as exc:
        raise httpx.PoolTimeout("Zu viele gleichzeitige Moodle-Anfragen") from exc
    try:
        return await anyio.to_thread.run_sync(
            partial(_post_bounded, endpoint, data, timeout),
            # The slot is already taken; this keeps the default limiter free.
            limiter=anyio.CapacityLimiter(1),
        )
    finally:
        _REQUEST_SLOTS.release_on_behalf_of(slot)


async def check_moodle_url_async(base_url: str) -> None:
    """``check_moodle_url`` for async callers."""
    await anyio.to_thread.run_sync(check_moodle_url, base_url, limiter=_LOOKUP_SLOTS)
