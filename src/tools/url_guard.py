"""Keep fetches on the public internet.

A fetched page can carry a prompt injection that asks the model to fetch an
internal URL (localhost, the LAN, Tailscale peers, a cloud metadata endpoint).
Every request and every redirect target is resolved here and checked, and curl
is then pinned to the checked IP so it never does its own DNS lookup. That
closes the DNS-rebinding gap between the check and the connect.

Set WEBFETCH_ALLOW_PRIVATE=1 to turn the check off for trusted local use.
"""

import asyncio
import ipaddress
import os
import socket
from urllib.parse import urlsplit

# NAT64 maps an IPv4 address into IPv6. Check the IPv4 address inside it.
NAT64 = ipaddress.ip_network("64:ff9b::/96")


class UnsafeURLError(Exception):
    """The URL is not an http(s) URL on a public address."""


def allow_private() -> bool:
    return os.getenv("WEBFETCH_ALLOW_PRIVATE", "").lower() in ("1", "true", "yes")


def is_public(ip: str) -> bool:
    address = ipaddress.ip_address(ip.split("%")[0])
    if isinstance(address, ipaddress.IPv6Address):
        if address.ipv4_mapped:
            address = address.ipv4_mapped
        elif address in NAT64:
            address = ipaddress.IPv4Address(int(address) & 0xFFFFFFFF)
    return address.is_global and not address.is_multicast


async def resolve_public(url: str) -> str:
    """Return a CURLOPT_RESOLVE entry ("host:port:ip") that pins `url` to a checked IP.

    Raises:
        UnsafeURLError: The URL is not http(s), does not resolve, or resolves
            to a non-public address.
    """
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise UnsafeURLError(f"not an http(s) URL: {url}")
    try:
        port = parts.port or (443 if parts.scheme == "https" else 80)
    except ValueError:
        raise UnsafeURLError(f"invalid port in URL: {url}")
    host = parts.hostname
    try:
        found = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError):
        raise UnsafeURLError(f"could not resolve {host}")
    # Prefer IPv4: containers often have no IPv6 route.
    ip = min((info[4][0] for info in found), key=lambda candidate: ":" in candidate)
    if not allow_private() and not is_public(ip):
        raise UnsafeURLError(f"{host} resolves to a non-public address ({ip})")
    return f"{host}:{port}:{f'[{ip}]' if ':' in ip else ip}"
