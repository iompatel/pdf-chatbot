from __future__ import annotations

import ipaddress
import socket
from typing import Any
from urllib.parse import urlparse, urlunparse

_BLOCKED_HOST_SUFFIXES = (".local", ".internal", ".localhost", ".home.arpa")
_BLOCKED_HOSTS = {"localhost", "metadata.google.internal", "metadata", "instance-data"}
_BLOCKED_IPV6_NETWORKS = (
    ipaddress.IPv6Network("64:ff9b::/96"),  # NAT64 well-known prefix
    ipaddress.IPv6Network("64:ff9b:1::/48"),  # NAT64 local-use prefix
    ipaddress.IPv6Network("::/96"),  # deprecated IPv4-compatible prefix
    ipaddress.IPv6Network("::ffff:0:0:0/96"),  # IPv4-translated prefix (RFC 2765)
)


def _is_public_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            return bool(ip.ipv4_mapped.is_global)
        if any(ip in net for net in _BLOCKED_IPV6_NETWORKS):
            return False
        if ip.sixtofour is not None and not ip.sixtofour.is_global:
            return False
        if ip.teredo is not None and (not ip.teredo[0].is_global or not ip.teredo[1].is_global):
            return False
    return bool(ip.is_global)


def _validate_and_resolve_public_url(
    url: str, *, allow_http: bool = True
) -> tuple[str, Any, str, int, ipaddress.IPv4Address | ipaddress.IPv6Address | None]:
    """Validate a URL and resolve DNS once, returning (cleaned, parsed, host, port, chosen_ip).

    ``chosen_ip`` is None when the URL already uses a literal public IP address.
    """
    cleaned = (url or "").strip()
    if not cleaned:
        raise ValueError("A URL is required.")
    parsed = urlparse(cleaned)
    schemes = {"http", "https"} if allow_http else {"https"}
    if parsed.scheme.lower() not in schemes:
        raise ValueError("Only http:// and https:// URLs are allowed.")
    if parsed.username or parsed.password:
        raise ValueError("URLs with embedded credentials are not allowed.")
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host:
        raise ValueError("The URL must include a hostname.")
    if host in _BLOCKED_HOSTS or any(host.endswith(suffix) for suffix in _BLOCKED_HOST_SUFFIXES):
        raise ValueError("URL points to a private or internal host.")
    port = parsed.port or (443 if parsed.scheme.lower() == "https" else 80)
    # Literal IP check first (including metadata endpoints).
    try:
        literal = ipaddress.ip_address(host)
        if not _is_public_ip(literal):
            raise ValueError("URL points to a private or internal address.")
        return cleaned, parsed, host, port, None
    except ValueError as exc:
        if "private or internal" in str(exc):
            raise
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise ValueError("The hostname could not be resolved.") from exc
    if not infos:
        raise ValueError("The hostname could not be resolved.")
    addresses: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = []
    for info in infos:
        sockaddr = info[4]
        try:
            address = ipaddress.ip_address(sockaddr[0])
        except ValueError:
            raise ValueError("The hostname resolved to an invalid address.")
        if not _is_public_ip(address):
            raise ValueError("URL resolves to a private or internal address.")
        addresses.append(address)
    # Prefer IPv4 when both families are offered.
    chosen = next((a for a in addresses if a.version == 4), addresses[0])
    return cleaned, parsed, host, port, chosen


def validate_public_url(url: str, *, allow_http: bool = True) -> str:
    """Reject SSRF-prone URLs: non-http schemes, credentials, and private/internal hosts."""
    cleaned, _parsed, _host, _port, _chosen = _validate_and_resolve_public_url(
        url, allow_http=allow_http
    )
    return cleaned


def pin_public_url(url: str, *, allow_http: bool = True) -> tuple[str, dict[str, str], dict[str, Any]]:
    """Validate a URL and return (pinned_url, headers, httpx_extensions) so the connection
    goes to the exact public IP that was validated, preventing DNS-rebinding SSRF."""
    cleaned, parsed, host, port, chosen = _validate_and_resolve_public_url(
        url, allow_http=allow_http
    )
    if chosen is None:
        return cleaned, {}, {}
    https = parsed.scheme.lower() == "https"
    host_header = parsed.netloc
    pinned_netloc = f"[{chosen}]" if chosen.version == 6 else str(chosen)
    pinned_netloc = f"{pinned_netloc}:{port}"
    pinned_url = urlunparse(parsed._replace(netloc=pinned_netloc))
    headers = {"Host": host_header}
    extensions: dict[str, Any] = {"sni_hostname": host} if https else {}
    return pinned_url, headers, extensions
