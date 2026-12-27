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


def validate_public_url(url: str, *, allow_http: bool = True) -> str:
    """Reject SSRF-prone URLs: non-http schemes, credentials, and private/internal hosts."""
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
    # Literal IP check first (including metadata endpoints).
    try:
        literal = ipaddress.ip_address(host)
        if not _is_public_ip(literal):
            raise ValueError("URL points to a private or internal address.")
        return cleaned
    except ValueError as exc:
        if "private or internal" in str(exc):
            raise
    port = parsed.port or (443 if parsed.scheme.lower() == "https" else 80)
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise ValueError("The hostname could not be resolved.") from exc
    if not infos:
        raise ValueError("The hostname could not be resolved.")
    for info in infos:
        sockaddr = info[4]
        try:
            address = ipaddress.ip_address(sockaddr[0])
        except ValueError:
            raise ValueError("The hostname resolved to an invalid address.")
        if not _is_public_ip(address):
            raise ValueError("URL resolves to a private or internal address.")
    return cleaned


def pin_public_url(url: str, *, allow_http: bool = True) -> tuple[str, dict[str, str], dict[str, Any]]:
    """Validate a URL and return (pinned_url, headers, httpx_extensions) so the connection
    goes to the exact public IP that was validated, preventing DNS-rebinding SSRF."""
    cleaned = validate_public_url(url, allow_http=allow_http)
    parsed = urlparse(cleaned)
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    try:
        ipaddress.ip_address(host)
        return cleaned, {}, {}
    except ValueError:
        pass
    https = parsed.scheme.lower() == "https"
    port = parsed.port or (443 if https else 80)
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise ValueError("The hostname could not be resolved.") from exc
    addresses = []
    for info in infos:
        try:
            addr = ipaddress.ip_address(info[4][0])
        except ValueError:
            continue
        if not _is_public_ip(addr):
            raise ValueError("URL resolves to a private or internal address.")
        addresses.append(addr)
    if not addresses:
        raise ValueError("The hostname could not be resolved.")
    # Prefer IPv4 when both families are offered.
    chosen = next((a for a in addresses if a.version == 4), addresses[0])
    host_header = parsed.netloc
    pinned_netloc = f"[{chosen}]" if chosen.version == 6 else str(chosen)
    pinned_netloc = f"{pinned_netloc}:{port}"
    pinned_url = urlunparse(parsed._replace(netloc=pinned_netloc))
    headers = {"Host": host_header}
    extensions: dict[str, Any] = {"sni_hostname": host} if https else {}
    return pinned_url, headers, extensions
