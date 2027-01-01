"""Parse one user-selected V3 Midea AC LAN backup without accessing the network."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from ipaddress import IPv4Address, IPv4Network
from typing import Any

MAX_BYTES = 16 * 1024
_LAN = tuple(IPv4Network(n)
             for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))


@dataclass(frozen=True, slots=True)
class Backup:
    """Only the values needed for one AC connection."""

    device_id: int
    host: str
    port: int
    token: str = field(repr=False)
    key: str = field(repr=False)


def local_host(value: object) -> str:
    """Only permit an explicit private IPv4 address for this import path."""
    if isinstance(value, str):
        try:
            address = IPv4Address(value.strip())
        except ValueError:
            raise ValueError("Invalid IPv4 address") from None
        if any(address in network for network in _LAN):
            return str(address)
    raise ValueError("Expected a private IPv4 address")


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("Duplicate field")
    return obj


def _number(value: object) -> int:
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,20}", value):
        return int(value)
    if type(value) is int:
        return value
    raise ValueError("Expected integer")


def _hex(value: object, length: int) -> str:
    if not isinstance(value, str) or len(value) != length or not re.fullmatch(r"[a-fA-F0-9]+", value):
        raise ValueError("Invalid device credential")
    return value


def parse_backup(data: bytes) -> Backup:
    """Read a single JSON object. Never expose input in error messages."""
    try:
        if len(data) > MAX_BYTES:
            raise ValueError
        doc = json.loads(data.decode("utf-8-sig"), object_pairs_hook=_unique)
        if not isinstance(doc, dict) or {"account", "password", "username", "private_key"} & doc.keys():
            raise ValueError
        if doc.get("tls") or _number(doc["type"]) != 0xAC or _number(doc["protocol"]) != 3:
            raise ValueError
        identifier, port = _number(doc["device_id"]), _number(doc["port"])
        # msmart reads the device ID from six bytes of the discovery response.
        if not 0 < identifier < 2**48 or not 1 <= port <= 65535:
            raise ValueError
        return Backup(identifier, local_host(doc["ip_address"]), port,
                      _hex(doc["token"], 128), _hex(doc["key"], 64))
    except (ValueError, KeyError, TypeError, RecursionError):
        raise ValueError("Invalid V3 AC device backup") from None
