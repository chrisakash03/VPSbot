from __future__ import annotations

import ipaddress
from collections.abc import Iterable, Mapping, Sequence

# Loopback plus Docker's default bridge pool (compose networks land in 172.16/12).
DEFAULT_TRUSTED_PROXIES = "127.0.0.0/8,::1/128,172.16.0.0/12"

_IpNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network
_IpAddress = ipaddress.IPv4Address | ipaddress.IPv6Address


def parse_trusted_proxies(raw: str | None) -> tuple[_IpNetwork, ...]:
    text = (raw or "").strip() or DEFAULT_TRUSTED_PROXIES
    networks: list[_IpNetwork] = []
    for part in text.split(","):
        item = part.strip()
        if not item:
            continue
        try:
            networks.append(ipaddress.ip_network(item, strict=False))
        except ValueError as exc:
            raise RuntimeError(
                "REMINDER_API_TRUSTED_PROXIES must be a comma-separated list of "
                f"IP addresses or CIDR ranges. Invalid entry: {item}"
            ) from exc
    if not networks:
        raise RuntimeError("REMINDER_API_TRUSTED_PROXIES must list at least one address.")
    return tuple(networks)


def normalize_ip(value: str | None) -> str | None:
    if not value:
        return None
    text = value.strip()
    if not text or text.lower() == "unknown":
        return None
    if text.startswith("[") and "]" in text:
        text = text[1 : text.index("]")]
    elif text.count(":") == 1 and "." in text:
        host, _, port = text.partition(":")
        if port.isdigit():
            text = host
    try:
        address = ipaddress.ip_address(text)
    except ValueError:
        return None
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        return str(address.ipv4_mapped)
    return str(address)


def is_trusted_proxy(address: str, trusted: Sequence[_IpNetwork]) -> bool:
    try:
        parsed = ipaddress.ip_address(address)
    except ValueError:
        return False
    return any(parsed in network for network in trusted)


def forwarded_for_addresses(headers: Mapping[str, str]) -> list[str]:
    raw = headers.get("X-Forwarded-For") or headers.get("X-Forwarded-for") or ""
    if not raw:
        # aiohttp headers are case-insensitive; keep a fallback for plain dicts.
        for name, value in headers.items():
            if name.lower() == "x-forwarded-for":
                raw = value
                break
    addresses: list[str] = []
    for part in raw.split(","):
        normalized = normalize_ip(part)
        if normalized:
            addresses.append(normalized)
    return addresses


def resolve_client_ip(
    peer: str | None,
    headers: Mapping[str, str],
    trusted: Sequence[_IpNetwork],
) -> str:
    """Return the caller address, using X-Forwarded-For only behind a trusted proxy."""
    peer_ip = normalize_ip(peer) or "unknown"
    if peer_ip == "unknown" or not is_trusted_proxy(peer_ip, trusted):
        return peer_ip
    hops = forwarded_for_addresses(headers)
    for address in reversed(hops):
        if not is_trusted_proxy(address, trusted):
            return address
    return peer_ip


def trusted_proxy_list(values: Iterable[str] | str | None) -> tuple[_IpNetwork, ...]:
    if values is None:
        return parse_trusted_proxies(None)
    if isinstance(values, str):
        return parse_trusted_proxies(values)
    return parse_trusted_proxies(",".join(values))
