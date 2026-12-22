"""Browser-origin checks for the loopback API.

The desktop UI and PyQt client are not browsers, so they do not send ``Origin``.
Browsers do send it on cross-site form posts, which is enough for a malicious
page to reach a loopback server without CORS permission. Mutating requests from
an untrusted browser origin are therefore rejected before they reach a router.
"""

from __future__ import annotations

from collections.abc import Iterable
from urllib.parse import urlsplit

SAFE_HTTP_METHODS: frozenset[str] = frozenset({"GET", "HEAD", "OPTIONS", "TRACE"})
LOCAL_HOSTNAMES: frozenset[str] = frozenset({"localhost", "127.0.0.1", "::1"})
DEFAULT_LOCAL_PORTS: frozenset[int] = frozenset({5173, 15173})


def local_allowed_ports(backend_port: int, frontend_port: int) -> frozenset[int]:
    ports = set(DEFAULT_LOCAL_PORTS)
    for value in (backend_port, frontend_port):
        try:
            if value:
                ports.add(int(value))
        except (TypeError, ValueError):
            continue
    return frozenset(ports)


def local_origin_regex(ports: Iterable[int]) -> str:
    port_group = "|".join(str(p) for p in sorted(set(ports)))
    return rf"^https?://(127\.0\.0\.1|localhost|\[::1\])(:({port_group}))?$"


def _parse_origin(origin: str | None) -> tuple[str, str, int] | None:
    if not origin:
        return None
    try:
        parsed = urlsplit(origin.strip())
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            return None
        if parsed.username is not None or parsed.password is not None:
            return None
        if parsed.path not in {"", "/"} or parsed.query or parsed.fragment:
            return None
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
    except ValueError:
        return None
    return parsed.scheme, parsed.hostname.lower(), port


def _parse_host(host_header: str | None, scheme: str) -> tuple[str, int] | None:
    if not host_header:
        return None
    try:
        parsed = urlsplit(f"//{host_header.strip()}")
        if not parsed.hostname or parsed.username is not None or parsed.password is not None:
            return None
        port = parsed.port or (443 if scheme == "https" else 80)
    except ValueError:
        return None
    return parsed.hostname.lower(), port


def is_origin_allowed(
    origin: str | None,
    host_header: str | None,
    *,
    allowed_origins: Iterable[str],
    local_ports: Iterable[int],
) -> bool:
    """Return True only for an explicitly allowed origin or the server's own host."""
    parts = _parse_origin(origin)
    if parts is None:
        return False
    scheme, hostname, port = parts
    for candidate in allowed_origins:
        if _parse_origin(candidate) == parts:
            return True
    host_parts = _parse_host(host_header, scheme)
    if host_parts is not None and host_parts == (hostname, port):
        return True
    if hostname in LOCAL_HOSTNAMES and port in set(local_ports):
        return True
    return False


def is_browser_write_allowed(
    method: str,
    origin: str | None,
    sec_fetch_site: str | None,
    host_header: str | None,
    *,
    allowed_origins: Iterable[str],
    local_ports: Iterable[int],
) -> bool:
    """Allow non-browser clients and trusted browser origins; reject cross-site writes."""
    if method.upper() in SAFE_HTTP_METHODS:
        return True
    if origin:
        return is_origin_allowed(
            origin,
            host_header,
            allowed_origins=allowed_origins,
            local_ports=local_ports,
        )
    return (sec_fetch_site or "").strip().lower() != "cross-site"
