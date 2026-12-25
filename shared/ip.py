"""Utilities for extracting and validating client IP addresses."""

from __future__ import annotations

import ipaddress

from django.http import HttpRequest


def normalize_client_ip(value: str | None) -> str | None:
    """Return a normalized IP string, or None when invalid/missing."""
    if not value:
        return None
    candidate = value.strip()
    if not candidate:
        return None
    try:
        return str(ipaddress.ip_address(candidate))
    except ValueError:
        return None


def extract_client_ip(meta: dict) -> str | None:
    """The caller's address, from Cloudflare's header or the connection.

    ``CF-Connecting-IP`` is safe to trust in production: Cloudflare sets it on
    every request, and the VM firewall accepts port 443 from Cloudflare only.

    ``X-Forwarded-For`` is never read.  Cloudflare appends to the value the
    caller sent, so the caller chooses the first address in it, and a new
    address used to buy a new search allowance.

    Without the Cloudflare header (development, tests) the peer address
    answers.  Returns None when no valid IP is present.
    """
    for key in ("HTTP_CF_CONNECTING_IP", "REMOTE_ADDR"):
        value = meta.get(key)
        if isinstance(value, str):
            normalized = normalize_client_ip(value)
            if normalized:
                return normalized
    return None


def visitor_range(ip: str) -> tuple[str, str]:
    """The first and last address that one visitor can use.

    An IPv6 connection usually gets a whole /64 network, and its owner can take
    a new address in it for every request.  So a limit counts the network.  An
    IPv4 address is its own range.
    """
    address = ipaddress.ip_address(ip)
    if address.version == 4:
        return ip, ip
    network = ipaddress.ip_network(f"{ip}/64", strict=False)
    return str(network[0]), str(network[-1])


def client_ip(request: HttpRequest | None) -> str | None:
    """The caller's IP, best effort, and this never raises.

    The callers are audit and notice paths that run *beside* the work rather
    than as part of it: a sign-in, a signup notice.  A malformed ``META`` must
    not fail the sign-in it is only there to record, so every failure reads as
    "no IP".  ``None`` covers both "no request" and "could not tell"; a caller
    that needs a word for the second writes ``client_ip(request) or
    "unknown"``.
    """
    if request is None:
        return None
    try:
        return extract_client_ip(request.META)
    except Exception:  # noqa: BLE001 — reading an IP is never fatal to the caller
        return None
