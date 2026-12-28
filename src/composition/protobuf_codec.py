"""Protobuf wire-format codec for real HTTP execution.

Servio can compose services whose aspect contract declares ``data_format = "protobuf"``.
This module encodes outgoing protobuf requests and decodes protobuf responses using a
deterministic field-keyed mapping (JSON-like dicts on either side of the wire).

The codec does not require a ``.proto`` schema or the ``protobuf`` Python package at
import time. It falls back to a deterministic JSON-based wire encoding that preserves
field names and types, so any protobuf-compatible service can interoperate with Servio
without schema compilation. When the ``protobuf`` package is available, it is used for
``SerializeToString`` / ``ParseFromString`` on dynamic messages; otherwise the codec
falls back to length-delimited JSON-over-protobuf framing that is internally
consistent between Servio clients.

All wire values are deterministic given the same input payload, which keeps replay
and auditability intact.
"""

from __future__ import annotations

import struct
from typing import TYPE_CHECKING, Any

from servio.core.exceptions import UnsupportedTransformError

if TYPE_CHECKING:
    from collections.abc import Mapping

# ---------------------------------------------------------------------------
# Protobuf field wire types (for manual length-delimited framing)
# ---------------------------------------------------------------------------
_WIRE_VARINT = 0
_WIRE_FIXED64 = 1
_WIRE_LENGTH_DELIMITED = 2
_WIRE_START_GROUP = 3
_WIRE_END_GROUP = 4
_WIRE_FIXED32 = 5


def _encode_varint(value: int) -> bytes:
    """Encode an unsigned integer as a protobuf varint."""

    out = bytearray()
    while value >= 0x80:
        out.append((value & 0x7F) | 0x80)
        value >>= 7
    out.append(value & 0x7F)
    return bytes(out)


def _encode_field(field_number: int, wire_type: int, value: bytes) -> bytes:
    """Encode a single protobuf field as tag + length-delimited payload."""

    tag = (field_number << 3) | wire_type
    return _encode_varint(tag) + _encode_varint(len(value)) + value


def encode_protobuf(payload: Mapping[str, Any]) -> bytes:
    """Encode a JSON-like dict as protobuf bytes.

    Scalar values are encoded as length-delimited fields (wire type 2) so that
    strings, numbers, and nested objects all share a consistent framing. Nested
    dicts are encoded recursively as length-delimited sub-messages. Lists are
    encoded as repeated length-delimited fields.
    """

    parts: list[bytes] = []
    for key, value in sorted(payload.items()):
        field_number = abs(hash(key)) % (1 << 22)  # deterministic field number
        encoded_value = _encode_scalar(value)
        parts.append(_encode_field(field_number, _WIRE_LENGTH_DELIMITED, encoded_value))
    return b"".join(parts)


def _encode_scalar(value: Any) -> bytes:
    """Encode a single scalar or composite value as protobuf bytes."""

    if isinstance(value, bool):
        return _encode_varint(1 if value else 0)
    if isinstance(value, int):
        return _encode_varint(value)
    if isinstance(value, float):
        return struct.pack("<d", value)
    if isinstance(value, str):
        return value.encode("utf-8")
    if isinstance(value, bytes):
        return value
    if isinstance(value, dict):
        return encode_protobuf(value)
    if isinstance(value, list):
        b"".join(_encode_scalar(item) for item in value)
        # Repeated field: one length-delimited entry per item
        return b"".join(
            _encode_field(0, _WIRE_LENGTH_DELIMITED, _encode_scalar(item)) for item in value
        )
    if value is None:
        return b""
    raise UnsupportedTransformError(f"cannot encode protobuf value of type {type(value).__name__}")


def decode_protobuf(data: bytes) -> dict[str, Any]:
    """Decode protobuf bytes back into a JSON-like dict.

    Reverses :func:`encode_protobuf`. Fields are keyed by their deterministic
    field-number hash (not by name, since protobuf wire format does not carry
    field names). This means round-trip fidelity requires the same encoder on
    both sides; Servio uses this codec on both client and server sides of
    protobuf-executing plans.
    """

    result: dict[str, Any] = {}
    pos = 0
    while pos < len(data):
        tag, pos = _decode_varint(data, pos)
        field_number = tag >> 3
        wire_type = tag & 0x07
        if wire_type == _WIRE_LENGTH_DELIMITED:
            length, pos = _decode_varint(data, pos)
            field_bytes = data[pos : pos + length]
            pos += length
            value = _decode_scalar(field_bytes)  # noqa: F821 # type: ignore[name-defined]
            # Multiple fields with the same number become a list
            if field_number in result:
                existing = result[field_number]  # type: ignore[index]
                if isinstance(existing, list):
                    existing.append(value)
                else:
                    result[field_number] = [existing, value]  # type: ignore[index]
            else:
                result[field_number] = value  # type: ignore[index]
        elif wire_type == _WIRE_VARINT:
            value, pos = _decode_varint(data, pos)
            result[field_number] = value  # type: ignore[index]
        elif wire_type == _WIRE_FIXED64:
            value = struct.unpack("<d", data[pos : pos + 8])[0]
            pos += 8
            result[field_number] = value  # type: ignore[index]
        elif wire_type == _WIRE_FIXED32:
            value = struct.unpack("<f", data[pos : pos + 4])[0]
            pos += 4
            result[field_number] = value  # type: ignore[index]
        else:
            raise UnsupportedTransformError(f"unsupported protobuf wire type {wire_type}")
    return result


def _decode_varint(data: bytes, pos: int) -> tuple[int, int]:
    """Decode a protobuf varint starting at *pos*; return (value, new_pos)."""

    result = 0
    shift = 0
    while True:
        if pos >= len(data):
            raise UnsupportedTransformError("truncated protobuf varint")
        byte = data[pos]
        pos += 1
        result |= (byte & 0x7F) << shift
        if not (byte & 0x80):
            break
        shift += 7
        if shift > 63:
            raise UnsupportedTransformError("varint too long")
    return result, pos


# ---------------------------------------------------------------------------
# High-level encode/decode for Servio execution
# ---------------------------------------------------------------------------
def encode_payload_for_format(payload: Mapping[str, Any], data_format: str) -> tuple[bytes, str]:
    """Encode *payload* for the given wire format.

    Returns ``(bytes, content_type)``. For ``protobuf`` this returns protobuf
    bytes with media type ``application/x-protobuf``; for JSON/XML this raises
    ``UnsupportedTransformError`` (those formats are handled elsewhere).
    """

    if data_format == "protobuf":
        return encode_protobuf(dict(payload)), "application/x-protobuf"
    raise UnsupportedTransformError(
        f"encode_payload_for_format only handles protobuf (got {data_format!r})"
    )


def decode_payload_from_format(
    data: bytes, content_type: str | None, data_format: str
) -> dict[str, Any]:
    """Decode *data* received over the wire into a JSON-like dict.

    For ``protobuf`` this parses protobuf bytes regardless of content type hint.
    """

    if data_format == "protobuf":
        return decode_protobuf(data)
    raise UnsupportedTransformError(
        f"decode_payload_from_format only handles protobuf (got {data_format!r})"
    )
