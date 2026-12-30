"""Resolve a host name to addresses that are all publicly reachable."""

from __future__ import annotations

import ipaddress
import socket


class AddressNotAllowed(Exception):
    """The host does not resolve, or not only to public addresses."""


def resolve_public_addresses(host: str, port: int) -> list[str]:
    """Return every address of ``host``, or raise if ANY of them is not public.

    Callers connect to the returned addresses instead of the name, so the
    checked and the contacted address are the same.
    """
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        addresses = [ipaddress.ip_address(info[4][0].split("%")[0]) for info in infos]
    # ValueError: unusable address, or a name that cannot be IDNA-encoded.
    except (OSError, ValueError) as exc:
        raise AddressNotAllowed("Host nicht auflösbar") from exc
    if not addresses:
        raise AddressNotAllowed("Host nicht auflösbar")
    for ip in addresses:
        if (
            not ip.is_global
            or ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_reserved
            or ip.is_multicast
            or ip.is_unspecified
            or getattr(ip, "is_site_local", False)
        ):
            raise AddressNotAllowed("Ziel nicht öffentlich")
    return list(dict.fromkeys(str(ip) for ip in addresses))
