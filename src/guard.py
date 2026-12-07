"""Single mandatory packet safety guard before any HID write."""

from __future__ import annotations

from typing import AbstractSet, Optional

REQ_HEADER = 0xAA
HEADER_SIZE = 8
VALID_REPORT_SIZES = frozenset({32, 64, 4104})
FORBIDDEN_COMMANDS = frozenset({0x0F, 0x4F})
ALLOWED_TFT_COMMANDS = frozenset({0x10, 0x50})


def guard(
    packet: bytes | bytearray,
    *,
    expected_length: Optional[int] = None,
    allowed_cmds: Optional[AbstractSet[int]] = None,
) -> bytes:
    """Validate an outgoing HID packet before sending it to the keyboard.

    Verifies:
    - packet is bytes/bytearray and has valid HID report length
    - header byte 0 is 0xAA
    - command byte 1 is not 0x0F, 0x4F, or >= 0x80
    - command byte 1 is in the allow-list (defaults to 0x10, 0x50)
    """
    if not isinstance(packet, (bytes, bytearray)):
        raise TypeError(f"Packet must be bytes or bytearray, got {type(packet).__name__}")
    raw = bytes(packet) if isinstance(packet, bytearray) else packet
    if len(raw) < HEADER_SIZE:
        raise ValueError(f"Packet too short ({len(raw)}B < {HEADER_SIZE}B header)")
    if expected_length is not None:
        if len(raw) != expected_length:
            raise ValueError(f"Packet length {len(raw)}B does not match expected {expected_length}B")
    elif len(raw) not in VALID_REPORT_SIZES:
        raise ValueError(f"Unexpected packet length {len(raw)}B (expected one of {sorted(VALID_REPORT_SIZES)})")

    if raw[0] != REQ_HEADER:
        raise ValueError(f"Invalid packet header 0x{raw[0]:02X}; expected 0x{REQ_HEADER:02X}")

    cmd = raw[1]
    if cmd in FORBIDDEN_COMMANDS or cmd >= 0x80:
        raise PermissionError(f"Command 0x{cmd:02X} is permanently forbidden (factory reset / OTA / flash).")
    allow = ALLOWED_TFT_COMMANDS if allowed_cmds is None else allowed_cmds
    if cmd not in allow:
        raise ValueError(f"Command 0x{cmd:02X} is not in the allow-list; refusing to send.")
    return raw
