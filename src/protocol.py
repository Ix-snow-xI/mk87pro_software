"""USB HID protocol layer for Ajazz / Nacodex MK87 Pro (USB 0c45:8047 & 2.4G 0c45:fefe).

Packet layout and offsets verified from `layout-classic-7emdNSzZ.js` and live
WebHID traffic on `0c45:8047` (see PROTOCOL.md).

Forbidden commands (factory reset, OTA, flash download, serial writes) are
intentionally excluded from this module.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import IntEnum
from pathlib import Path
from typing import AbstractSet, Callable, Optional, Protocol, Sequence
import time

from src.devices import (
    DONGLE_PIDS,
    DeviceProfile,
    UntestedDeviceError,
    find_device_profile,
    get_default_profile,
    load_device_profiles,
)
from src.guard import ALLOWED_TFT_COMMANDS, HEADER_SIZE, REQ_HEADER, VALID_REPORT_SIZES, guard

_DEFAULT_PROFILE = get_default_profile()
VENDOR_ID = _DEFAULT_PROFILE.vid
USB_PRODUCT_ID = _DEFAULT_PROFILE.pid
DONGLE_PRODUCT_ID = 0xFEFE
PRODUCT_ID = DONGLE_PRODUCT_ID  # backwards-compatible alias
KNOWN_PRODUCT_IDS = tuple((p.pid for p in load_device_profiles() if not p.is_dongle)) or (USB_PRODUCT_ID,)

DRIVER_USAGE_PAGES = _DEFAULT_PROFILE.driver_usage_pages
TFT_BULK_USAGE_PAGE = _DEFAULT_PROFILE.tft_bulk_usage_page
TFT_BULK_REPORT_SIZE = _DEFAULT_PROFILE.tft_bulk_report_size
TFT_BULK_CHUNK_SIZE = _DEFAULT_PROFILE.chunk_size
MK87_PRO_TFT_BASE_WIDTH = _DEFAULT_PROFILE.screen_width
MK87_PRO_TFT_BASE_HEIGHT = _DEFAULT_PROFILE.screen_height
MK87_PRO_TFT_FRAME_BYTES = MK87_PRO_TFT_BASE_WIDTH * MK87_PRO_TFT_BASE_HEIGHT * 2

TFT_FUNC_NAMES: dict[int, str] = {
    39: "Screen Off/On",
    63: "GIF / Clock Mode",
    84: "Screen Language: Chinese",
    85: "Screen Language: English",
    138: "Under-Screen LED",
    192: "Switch User Animation",
}

RESP_HEADER = 0x55


class Cmd(IntEnum):
    """Verified safe read/write commands from `lX` in layout-classic-7emdNSzZ.js.

    Forbidden commands (factory reset 0x0F, flash download 0x4F, OTA 0x80..0x8F,
    serial writes) are deliberately omitted and blocked at runtime.
    """

    # Read commands
    GET_DEVICE_INFO = 0x10
    GET_GAME_MODE = 0x11
    GET_KEY = 0x12
    GET_LED_EFFECT = 0x13
    GET_CUSTOM_LED_DATA = 0x14
    GET_MACRO = 0x15
    GET_FN_KEY = 0x16
    GET_MAGNETIC_AXIS_RT = 0x17
    GET_MAGNETIC_AXIS_DKS_DATA = 0x18
    GET_LIGHT_BOX = 0x1B
    GET_DEFAULT_FN_KEY_MATRIX = 0x1C
    GET_SIDE_LIGHT = 0x1D
    GET_TRIGGER_KEY = 0x1E
    GET_DEFAULT_KEY_MATRIX = 0x1F

    # Safe write commands (only after backup exists)
    SET_GAME_MODE = 0x21
    SET_KEY = 0x22
    SET_LED_EFFECT = 0x23
    SET_CUSTOM_LED_DATA = 0x24
    SET_MACRO = 0x25
    SET_FN_KEY = 0x26
    SET_TEMPORARY_COMMAND_DATA = 0x34  # Clock sync (`hZ`)
    SET_LED_USER_ANIMATION = 0x41      # Expected ACK cmd byte (0x55 0x41) for TFT 0x50
    SET_TFT_USER_ANIMATION = 0x50      # 4104B bulk TFT upload (`fZ`)


WRITE_CMDS = frozenset(
    {
        Cmd.SET_GAME_MODE,
        Cmd.SET_KEY,
        Cmd.SET_LED_EFFECT,
        Cmd.SET_CUSTOM_LED_DATA,
        Cmd.SET_MACRO,
        Cmd.SET_FN_KEY,
        Cmd.SET_TEMPORARY_COMMAND_DATA,
        Cmd.SET_TFT_USER_ANIMATION,
    }
)

FORBIDDEN_CMDS = frozenset({0x0F, 0x4F, *range(0x80, 0x100)})
ALLOWED_TX_CMDS = frozenset(c.value for c in Cmd if c != Cmd.SET_LED_USER_ANIMATION)
MAX_RETRIES = 3


def assert_cmd_allowed(cmd: int) -> None:
    if cmd in FORBIDDEN_CMDS:
        raise PermissionError(f"Command 0x{cmd:02X} is permanently forbidden (factory reset / OTA / flash).")
    if cmd not in ALLOWED_TX_CMDS:
        raise ValueError(f"Unknown or unverified command 0x{cmd:02X}; refusing to send guessed command.")


def verify_hid_identity(
    vid: int,
    pid: int,
    usage_page: int,
    *,
    allowed_pids: Sequence[int] = KNOWN_PRODUCT_IDS,
    allowed_usage_pages: Sequence[int] = (*DRIVER_USAGE_PAGES, TFT_BULK_USAGE_PAGE),
) -> None:
    """Verify VID/PID and HID usage page before opening or sending to an interface."""
    if vid != VENDOR_ID:
        raise PermissionError(f"Refusing HID device with unexpected VID 0x{vid:04X} (expected 0x{VENDOR_ID:04X})")
    if pid not in allowed_pids:
        raise PermissionError(
            f"Refusing HID device with unexpected PID 0x{pid:04X} (expected {[hex(p) for p in allowed_pids]})"
        )
    if usage_page not in allowed_usage_pages:
        raise PermissionError(
            f"Refusing HID interface with unexpected usage_page 0x{usage_page:04X} "
            f"(expected {[hex(u) for u in allowed_usage_pages]})"
        )


def classify_async_packet(packet: bytes) -> Optional[str]:
    """Identify 2.4G async status notifications from `_X`, `vX`, `yX`, `bX`."""
    if len(packet) < 3:
        return None
    if packet[0] == 0x55 and packet[1] == 0xFC:
        return {4: "24g_disconnect", 5: "device_reset", 6: "24g_sleep"}.get(packet[2])
    if packet[0] == 0xA6 and packet[1] == 0xFF and packet[2] == 0x01:
        return "24g_wake"
    return None


CMD_NAMES = {c.value: c.name for c in Cmd}


def cmd_name(cmd: int) -> str:
    return CMD_NAMES.get(cmd, f"CMD_0x{cmd:02X}")


def format_bcd_version(raw: int, minor_digits: int = 2) -> str:
    """Port of `iX(e, t=2)` from layout-classic-7emdNSzZ.js."""
    nibbles = [(raw >> 12) & 0xF, (raw >> 8) & 0xF, (raw >> 4) & 0xF, raw & 0xF]
    major = "".join(str(d) for d in nibbles[: 4 - minor_digits]).lstrip("0") or "0"
    minor = "".join(str(d) for d in nibbles[4 - minor_digits :])
    return f"{major}.{minor}"


@dataclass(frozen=True)
class PacketLogEntry:
    timestamp: str
    direction: str  # "TX" or "RX"
    cmd: int
    cmd_label: str
    data: bytes
    note: str = ""

    def format_line(self) -> str:
        suffix = f"  # {self.note}" if self.note else ""
        hex_str = (
            f"{self.data[:16].hex(' ')} ..."
            if len(self.data) > 64
            else self.data.hex(" ")
        )
        return (
            f"{self.timestamp} {self.direction} {self.cmd_label:<26} "
            f"({len(self.data):2d}B) {hex_str}{suffix}"
        )


class PacketLogger:
    """Records every sent and received HID report to memory and an optional file."""

    def __init__(self, log_path: Optional[Path] = None) -> None:
        self.entries: list[PacketLogEntry] = []
        self.log_path = log_path
        if log_path is not None:
            log_path.parent.mkdir(parents=True, exist_ok=True)

    def record(self, direction: str, data: bytes, cmd: Optional[int] = None, note: str = "") -> PacketLogEntry:
        ts = datetime.now(timezone.utc).astimezone().isoformat(timespec="milliseconds")
        if cmd is None and len(data) >= 2 and data[0] in (REQ_HEADER, RESP_HEADER):
            cmd = data[1]
        label = cmd_name(cmd) if cmd is not None else "RAW"
        entry = PacketLogEntry(ts, direction, cmd if cmd is not None else -1, label, bytes(data), note)
        self.entries.append(entry)
        if self.log_path is not None:
            with self.log_path.open("a", encoding="utf-8") as fh:
                fh.write(entry.format_line() + "\n")
        return entry


def parse_report_sizes(descriptor: bytes) -> tuple[Optional[int], Optional[int]]:
    """Extract (input_report_bytes, output_report_bytes) from a simple HID report descriptor."""
    report_size = 0
    report_count = 0
    input_bytes: Optional[int] = None
    output_bytes: Optional[int] = None

    i = 0
    n = len(descriptor)
    while i < n:
        b = descriptor[i]
        if b == 0xFE:  # Long item
            if i + 2 >= n:
                break
            data_len = descriptor[i + 1]
            i += 3 + data_len
            continue
        size_code = b & 0x03
        data_len = 4 if size_code == 3 else size_code
        tag = b & 0xFC
        if i + 1 + data_len > n:
            break
        val = int.from_bytes(descriptor[i + 1 : i + 1 + data_len], "little")
        if tag == 0x74:  # Report Size (bits)
            report_size = val
        elif tag == 0x94:  # Report Count
            report_count = val
        elif tag == 0x80:  # Input
            bits = report_size * report_count
            if bits > 0:
                input_bytes = (input_bytes or 0) + (bits + 7) // 8
        elif tag == 0x90:  # Output
            bits = report_size * report_count
            if bits > 0:
                output_bytes = (output_bytes or 0) + (bits + 7) // 8
        i += 1 + data_len

    return input_bytes, output_bytes


def build_request(
    cmd: int,
    length: int,
    addr: int = 0,
    payload: bytes = b"",
    packet_size: int = 32,
    other_header: Optional[Sequence[Optional[int]]] = None,
    is_last_packet: bool = True,
) -> bytes:
    """Port of `eX()` from layout-classic-7emdNSzZ.js."""
    if packet_size < HEADER_SIZE:
        raise ValueError(f"packet_size must be >= {HEADER_SIZE}, got {packet_size}")
    if len(payload) > packet_size - HEADER_SIZE:
        raise ValueError(f"payload {len(payload)}B exceeds chunk size {packet_size - HEADER_SIZE}B")

    buf = bytearray(packet_size)
    buf[0] = REQ_HEADER
    buf[1] = cmd & 0xFF
    buf[2] = length & 0xFF
    buf[3] = addr & 0xFF
    buf[4] = (addr >> 8) & 0xFF

    if other_header is not None:
        for idx, val in enumerate(other_header[:3]):
            if val is not None:
                buf[5 + idx] = val & 0xFF

    if other_header is None or len(other_header) < 2 or other_header[1] is None:
        buf[6] = 1 if is_last_packet else 0

    if payload:
        buf[HEADER_SIZE : HEADER_SIZE + len(payload)] = payload
    return bytes(buf)


@dataclass(frozen=True)
class ParsedReply:
    header: int
    cmd: int
    len_or_type: int
    addr: int
    data: bytes
    raw: bytes


def parse_reply(packet: bytes) -> Optional[ParsedReply]:
    """Port of `tX()` from layout-classic-7emdNSzZ.js."""
    if len(packet) < HEADER_SIZE or packet[0] != RESP_HEADER:
        return None
    return ParsedReply(
        header=packet[0],
        cmd=packet[1],
        len_or_type=packet[2],
        addr=packet[3] | (packet[4] << 8),
        data=packet[HEADER_SIZE:],
        raw=packet,
    )


@dataclass(frozen=True)
class DeviceInfo:
    """Decoded 48-byte `GET_DEVICE_INFO` payload (`fX()`)."""

    rom_size: int
    macro_space_flag: int
    macro_space_raw: int
    macro_space_size: int
    vid: int
    pid: int
    version_raw: int
    version: str
    sensor: int
    manufacturer: int
    product: int
    work_mode: int
    battery_level: int
    charge_status: int
    current_profile: int
    axis_info: int
    tft_max_frames: int
    gif_max_frames: int
    led_max_frames: int
    tft_direction: int
    rt_precision: int
    frame_version: int
    lighting_version: int
    firmware_status: int
    max_profile: int
    tft_color_byte_order: int
    external_version: str
    raw_payload: bytes = field(repr=False)

    @property
    def config_key_suffix(self) -> str:
        return f"{self.manufacturer}-{self.product}"

    @property
    def is_magnetic(self) -> bool:
        return self.sensor != 0xFFFF and self.axis_info != 0

    @property
    def has_tft(self) -> bool:
        return self.tft_direction != 0xFF


@dataclass(frozen=True)
class TftBulkEndpointInfo:
    """Read-only HID descriptor summary for USB `usage_page=0xFF67` (`rX()`)."""

    vendor_id: int
    product_id: int
    interface_number: int
    usage_page: int
    usage: int
    input_report_bytes: Optional[int]
    output_report_bytes: Optional[int]
    chunk_payload_bytes: Optional[int]
    product_string: str
    descriptor_hex: str
    path: bytes = b""


@dataclass(frozen=True)
class TftFnBinding:
    """Fn-layer `FUNC` (`0x0D`) binding that controls the TFT screen."""

    slot: int
    func_id: int
    description: str
    raw_bytes: bytes


@dataclass(frozen=True)
class TftScreenStatus:
    """Read-only TFT screen capabilities and settings queried from the keyboard."""

    present: bool
    width: int
    height: int
    tft_direction: int
    color_byte_order: int
    pixel_format: str
    bytes_per_frame: int
    max_frames: int
    max_stream_bytes: int
    display_time: int
    external_version: str
    fn_screen_bindings: tuple[TftFnBinding, ...]
    bulk_endpoint: Optional[TftBulkEndpointInfo] = None
    can_read_pixels: bool = False


@dataclass(frozen=True)
class GameModeInfo:
    """Decoded 56-byte `GET_GAME_MODE` payload (`pX()`)."""

    disable_win_key: bool
    disable_alt_tab: bool
    disable_alt_f4: bool
    fn_switch: int
    sleep_time: int
    key_delay: int
    report_rate: int
    system_mode: int
    tft_display_time: int
    top_dead_zone: float
    bottom_dead_zone: float
    stability_mode: int
    auto_calibration: int
    single_key_wakeup: int
    push_button_mode: int
    nkro_switch: int
    wireless_report_rate: int
    power_mode: int
    gamepad_switch: int
    gamepad_type: int
    office_mode: int
    light_position_control: int
    raw_payload: bytes = field(repr=False)


@dataclass(frozen=True)
class KeySlot:
    """One 4-byte entry in the 128-slot keymap or Fn keymap."""

    page_type: int
    param1: int
    param2: int
    param3: int

    def as_tuple(self) -> tuple[int, int, int, int]:
        return (self.page_type, self.param1, self.param2, self.param3)

    def to_bytes(self) -> bytes:
        return bytes((self.page_type, self.param1, self.param2, self.param3))


@dataclass(frozen=True)
class LedEffect:
    """Decoded 16-byte `GET_LED_EFFECT` payload (`RX()`)."""

    mode: int
    red: int
    green: int
    blue: int
    driver_setting: int
    secondary_red: int
    secondary_green: int
    secondary_blue: int
    color_mode: int
    brightness: int
    speed: int
    direction: int
    effect_mode_type: int
    check_code_l: int
    check_code_h: int
    raw_payload: bytes = field(repr=False)


@dataclass(frozen=True)
class CustomLedEntry:
    led_id: int
    red: int
    green: int
    blue: int


@dataclass(frozen=True)
class MacroAction:
    is_press: bool
    action_type: int
    key_code: int
    delay_ms: int


@dataclass(frozen=True)
class MacroEntry:
    macro_id: int
    offset: int
    actions: list[MacroAction]


@dataclass(frozen=True)
class FullConfigDump:
    """Complete read-only snapshot of the keyboard's configuration blocks."""

    device_info: DeviceInfo
    game_mode: GameModeInfo
    key_matrix: list[KeySlot]
    fn_key_matrix: list[KeySlot]
    default_fn_key_matrix: Optional[list[KeySlot]]
    led_effect: LedEffect
    custom_led: list[CustomLedEntry]
    macros: list[MacroEntry]
    raw_key_matrix: bytes = field(repr=False)
    raw_fn_key_matrix: bytes = field(repr=False)
    raw_default_fn_key_matrix: Optional[bytes] = field(repr=False)
    raw_custom_led: bytes = field(repr=False)
    raw_macro_index: bytes = field(repr=False)


def decode_device_info(payload: bytes) -> DeviceInfo:
    if len(payload) < 38:
        raise ValueError(f"GET_DEVICE_INFO payload too short: {len(payload)}B (need >= 38B)")
    b = payload[:48] if len(payload) >= 48 else payload.ljust(48, b"\x00")
    macro_raw = b[2] | (b[3] << 8)
    macro_size = macro_raw if b[1] == 1 else 512
    ver_raw = b[8] | (b[9] << 8)
    ext_raw = b[36] | (b[37] << 8)
    return DeviceInfo(
        rom_size=b[0],
        macro_space_flag=b[1],
        macro_space_raw=macro_raw,
        macro_space_size=macro_size,
        vid=b[4] | (b[5] << 8),
        pid=b[6] | (b[7] << 8),
        version_raw=ver_raw,
        version=format_bcd_version(ver_raw),
        sensor=b[10] | (b[11] << 8),
        manufacturer=b[12] | (b[13] << 8),
        product=b[14] | (b[15] << 8),
        work_mode=b[16],
        battery_level=b[17],
        charge_status=b[18],
        current_profile=b[19],
        axis_info=b[20] | (b[21] << 8),
        tft_max_frames=b[22] | (b[23] << 8),
        gif_max_frames=b[24] | (b[25] << 8),
        led_max_frames=b[26] | (b[27] << 8),
        tft_direction=b[28],
        rt_precision=b[29],
        frame_version=b[30],
        lighting_version=b[31],
        firmware_status=b[32],
        max_profile=b[33],
        tft_color_byte_order=b[35],
        external_version="" if ext_raw == 0xFFFF else format_bcd_version(ext_raw),
        raw_payload=bytes(b),
    )


def decode_game_mode(payload: bytes) -> GameModeInfo:
    if len(payload) < 25:
        raise ValueError(f"GET_GAME_MODE payload too short: {len(payload)}B")
    r = payload[:56] if len(payload) >= 56 else payload.ljust(56, b"\x00")
    return GameModeInfo(
        disable_win_key=bool(r[1] & 1),
        disable_alt_tab=bool((r[1] >> 1) & 1),
        disable_alt_f4=bool((r[1] >> 2) & 1),
        fn_switch=r[2],
        sleep_time=r[3],
        key_delay=r[4],
        report_rate=r[5],
        system_mode=r[6],
        tft_display_time=r[7],
        top_dead_zone=r[8] / 100.0,
        bottom_dead_zone=r[9] / 100.0,
        stability_mode=r[11],
        auto_calibration=r[14],
        single_key_wakeup=r[15],
        push_button_mode=r[16],
        nkro_switch=r[17],
        wireless_report_rate=r[18] | (r[19] << 8),
        power_mode=r[20],
        gamepad_switch=r[21],
        gamepad_type=r[22],
        office_mode=r[23],
        light_position_control=r[24],
        raw_payload=bytes(r),
    )


def decode_key_matrix(payload: bytes) -> list[KeySlot]:
    if len(payload) < 512:
        raise ValueError(f"Key matrix payload too short: {len(payload)}B (need 512B)")
    return [
        KeySlot(payload[i * 4], payload[i * 4 + 1], payload[i * 4 + 2], payload[i * 4 + 3])
        for i in range(128)
    ]


def decode_led_effect(payload: bytes) -> LedEffect:
    if len(payload) < 16:
        raise ValueError(f"GET_LED_EFFECT payload too short: {len(payload)}B (need 16B)")
    r = payload[:16]
    return LedEffect(
        mode=r[0],
        red=r[1],
        green=r[2],
        blue=r[3],
        driver_setting=r[4],
        secondary_red=r[5],
        secondary_green=r[6],
        secondary_blue=r[7],
        color_mode=r[8],
        brightness=r[9],
        speed=r[10],
        direction=r[11],
        effect_mode_type=r[12],
        check_code_l=r[14],
        check_code_h=r[15],
        raw_payload=bytes(r),
    )


def decode_custom_led(payload: bytes) -> list[CustomLedEntry]:
    if len(payload) < 512:
        raise ValueError(f"GET_CUSTOM_LED_DATA payload too short: {len(payload)}B (need 512B)")
    return [
        CustomLedEntry(payload[i * 4], payload[i * 4 + 1], payload[i * 4 + 2], payload[i * 4 + 3])
        for i in range(128)
    ]


def encode_key_matrix(slots: Sequence[KeySlot]) -> bytes:
    if len(slots) != 128:
        raise ValueError(f"Key matrix must have 128 slots, got {len(slots)}")
    return b"".join(s.to_bytes() for s in slots)


def encode_led_effect(effect: LedEffect) -> bytes:
    """Port of `zX()` in layout-classic-7emdNSzZ.js (16B payload with 0xFF/0xAA/0x55 markers)."""
    buf = bytearray(16)
    buf[0] = effect.mode & 0xFF
    buf[1] = effect.red & 0xFF
    buf[2] = effect.green & 0xFF
    buf[3] = effect.blue & 0xFF
    buf[4] = 0xFF  # driverSetting
    buf[5] = effect.secondary_red & 0xFF
    buf[6] = effect.secondary_green & 0xFF
    buf[7] = effect.secondary_blue & 0xFF
    buf[8] = effect.color_mode & 0xFF
    buf[9] = max(0, min(6, effect.brightness)) & 0xFF
    buf[10] = max(1, min(6, effect.speed)) & 0xFF
    buf[11] = effect.direction & 0xFF
    buf[12] = effect.effect_mode_type & 0xFF
    buf[14] = 0xAA
    buf[15] = 0x55
    return bytes(buf)


def encode_custom_led(entries: Sequence[CustomLedEntry]) -> bytes:
    """Port of `VX()` in layout-classic-7emdNSzZ.js (512B payload)."""
    buf = bytearray(512)
    for i in range(min(128, len(entries))):
        e = entries[i]
        buf[i * 4] = i
        buf[i * 4 + 1] = e.red & 0xFF
        buf[i * 4 + 2] = e.green & 0xFF
        buf[i * 4 + 3] = e.blue & 0xFF
    return bytes(buf)


def encode_macros(macros: Sequence[MacroEntry]) -> tuple[bytes, bytes]:
    """Port of `tZ()` in layout-classic-7emdNSzZ.js. Returns `(index_400b, body_bytes)`."""
    index_buf = bytearray(400)
    body_parts: list[bytes] = []
    offset = 400
    for m in macros:
        if not (0 <= m.macro_id < 100):
            raise ValueError(f"macro_id must be 0..99, got {m.macro_id}")
        if not m.actions:
            continue
        word_count = len(m.actions) * 2
        rec = bytearray(4 + len(m.actions) * 4)
        rec[0] = word_count & 0xFF
        rec[1] = (word_count >> 8) & 0xFF
        for idx, act in enumerate(m.actions):
            pos = 4 + idx * 4
            rec[pos] = act.delay_ms & 0xFF
            rec[pos + 1] = (act.delay_ms >> 8) & 0xFF
            rec[pos + 2] = act.key_code & 0xFF
            if act.action_type in (1, 2):
                flags = 0x90 if act.is_press else 0x10
            else:
                flags = 0xB0 if act.is_press else 0x30
            rec[pos + 3] = flags
        index_buf[m.macro_id * 4 : m.macro_id * 4 + 4] = offset.to_bytes(4, "little")
        body_parts.append(bytes(rec))
        offset += len(rec)
    return bytes(index_buf), b"".join(body_parts)


def encode_game_mode(gm: GameModeInfo) -> bytes:
    """Port of `mX()` in layout-classic-7emdNSzZ.js (56B payload, preserving unknown bytes)."""
    buf = bytearray(gm.raw_payload[:56].ljust(56, b"\x00"))
    buf[1] = (
        (1 if gm.disable_win_key else 0)
        | (2 if gm.disable_alt_tab else 0)
        | (4 if gm.disable_alt_f4 else 0)
    )
    buf[2] = gm.fn_switch & 0xFF
    buf[3] = gm.sleep_time & 0xFF
    buf[4] = gm.key_delay & 0xFF
    buf[5] = gm.report_rate & 0xFF
    buf[6] = gm.system_mode & 0xFF
    buf[7] = gm.tft_display_time & 0xFF
    buf[8] = int(round(gm.top_dead_zone * 100)) & 0xFF
    buf[9] = int(round(gm.bottom_dead_zone * 100)) & 0xFF
    buf[11] = gm.stability_mode & 0xFF
    buf[14] = gm.auto_calibration & 0xFF
    buf[15] = gm.single_key_wakeup & 0xFF
    buf[16] = gm.push_button_mode & 0xFF
    buf[17] = gm.nkro_switch & 0xFF
    buf[18] = gm.wireless_report_rate & 0xFF
    buf[19] = (gm.wireless_report_rate >> 8) & 0xFF
    buf[20] = gm.power_mode & 0xFF
    buf[21] = gm.gamepad_switch & 0xFF
    buf[22] = gm.gamepad_type & 0xFF
    buf[23] = gm.office_mode & 0xFF
    buf[24] = gm.light_position_control & 0xFF
    return bytes(buf)


class HidTransport(Protocol):
    """Abstract HID report transport so protocol logic works offline with FakeHidTransport."""

    packet_size: int

    def write_report(self, report: bytes) -> int: ...
    def read_report(self, timeout_ms: int) -> Optional[bytes]: ...
    def drain(self) -> list[bytes]: ...
    def close(self) -> None: ...


def _hid_int(dev: dict, key: str, default: int = 0) -> int:
    val = dev.get(key)
    return int(val) if val is not None else default


def _iface_sort_key(dev: dict) -> int:
    iface = _hid_int(dev, "interface_number", -1)
    return iface if iface >= 0 else 0xFFFF


class RealHidTransport:
    """`hidapi` transport using Report ID 0 (prepends 0x00 on writes)."""

    def __init__(
        self,
        path: bytes,
        packet_size: Optional[int] = None,
        allowed_pids: Sequence[int] = KNOWN_PRODUCT_IDS,
        allowed_usage_pages: Sequence[int] = (*DRIVER_USAGE_PAGES, TFT_BULK_USAGE_PAGE),
    ) -> None:
        import hid

        matched = [d for d in hid.enumerate() if d.get("path") == path]
        if not matched:
            raise PermissionError("Refusing to open unknown HID path not present in hid.enumerate().")
        info = matched[0]
        self.vid: int = _hid_int(info, "vendor_id")
        self.pid: int = _hid_int(info, "product_id")
        self.usage_page: int = _hid_int(info, "usage_page")
        self.interface_number: int = _hid_int(info, "interface_number", -1)
        self._allowed_pids = tuple(allowed_pids)
        self._allowed_usage_pages = tuple(allowed_usage_pages)
        verify_hid_identity(
            self.vid,
            self.pid,
            self.usage_page,
            allowed_pids=self._allowed_pids,
            allowed_usage_pages=self._allowed_usage_pages,
        )

        self._dev = hid.device()
        self._dev.open_path(path)
        self._dev.set_nonblocking(False)
        try:
            self.descriptor = (
                bytes(self._dev.get_report_descriptor()) if hasattr(self._dev, "get_report_descriptor") else b""
            )
        except (OSError, ValueError):
            self.descriptor = b""
        in_sz, out_sz = parse_report_sizes(self.descriptor)
        self.packet_size = packet_size or out_sz or in_sz or 32

    def write_report(self, report: bytes) -> int:
        verify_hid_identity(
            self.vid,
            self.pid,
            self.usage_page,
            allowed_pids=self._allowed_pids,
            allowed_usage_pages=self._allowed_usage_pages,
        )
        safe_report = guard(report, expected_length=self.packet_size, allowed_cmds=ALLOWED_TX_CMDS)
        return self._dev.write(b"\x00" + safe_report)

    def read_report(self, timeout_ms: int) -> Optional[bytes]:
        raw = self._dev.read(self.packet_size, timeout_ms=timeout_ms)
        return bytes(raw) if raw else None

    def drain(self) -> list[bytes]:
        drained: list[bytes] = []
        while True:
            raw = self._dev.read(self.packet_size, timeout_ms=10)
            if not raw:
                break
            drained.append(bytes(raw))
        return drained

    def close(self) -> None:
        self._dev.close()


class FakeHidTransport:
    """In-memory replay transport for testing protocol code without hardware."""

    def __init__(
        self,
        packet_size: int = 32,
        responder: Optional[Callable[[bytes], Optional[bytes | list[bytes]]]] = None,
        scripted_replies: Optional[Sequence[Optional[bytes]]] = None,
    ) -> None:
        self.packet_size = packet_size
        self._responder = responder
        self._scripted = list(scripted_replies or [])
        self._rx_queue: list[Optional[bytes]] = []
        self.sent: list[bytes] = []
        self.closed = False

    def write_report(self, report: bytes) -> int:
        safe_report = guard(report, expected_length=self.packet_size, allowed_cmds=ALLOWED_TX_CMDS)
        self.sent.append(safe_report)
        if self._responder is not None:
            resp = self._responder(safe_report)
            if isinstance(resp, list):
                self._rx_queue.extend(resp)
            elif resp is not None:
                self._rx_queue.append(resp)
        elif self._scripted:
            self._rx_queue.append(self._scripted.pop(0))
        return len(safe_report) + 1

    def read_report(self, timeout_ms: int) -> Optional[bytes]:
        if not self._rx_queue:
            return None
        return self._rx_queue.pop(0)

    def drain(self) -> list[bytes]:
        return []

    def close(self) -> None:
        self.closed = True


class ProtocolTimeoutError(TimeoutError):
    """Raised when a command receives no matching reply after all retries."""

    def __init__(self, message: str, unexpected_packets: Optional[list[bytes]] = None) -> None:
        super().__init__(message)
        self.unexpected_packets = unexpected_packets or []


class ProtocolClient:
    """Chunked request/reply HID client mirroring `$Y()` in layout-classic-7emdNSzZ.js."""

    def __init__(
        self,
        transport: HidTransport,
        logger: Optional[PacketLogger] = None,
        dry_run: bool = False,
    ) -> None:
        self.transport = transport
        self.logger = logger or PacketLogger()
        self.dry_run = dry_run
        self.last_dry_run_packets: list[bytes] = []

    def send_command(
        self,
        cmd: int,
        content_size: int = 24,
        addr_start: int = 0,
        data: bytes = b"",
        timeout_ms: int = 500,
        max_retries: int = 3,
        other_header: Optional[Sequence[Optional[int]]] = None,
        is_need_last_packet_flag: bool = True,
        check_addr: bool = False,
        response_cmd: Optional[int] = None,
        dry_run: Optional[bool] = None,
    ) -> list[ParsedReply]:
        assert_cmd_allowed(cmd)
        if timeout_ms <= 0:
            raise ValueError(f"timeout_ms must be > 0, got {timeout_ms}")
        if not (0 <= max_retries <= MAX_RETRIES):
            raise ValueError(f"max_retries must be between 0 and {MAX_RETRIES}, got {max_retries}")
        effective_dry_run = (self.dry_run if dry_run is None else dry_run) and (cmd in WRITE_CMDS)

        pkt_size = self.transport.packet_size
        chunk_size = pkt_size - HEADER_SIZE
        total_packets = max(1, (content_size + chunk_size - 1) // chunk_size)
        expected_cmd = cmd if response_cmd is None else response_cmd

        if effective_dry_run:
            planned: list[bytes] = []
            for idx in range(total_packets):
                addr = addr_start + idx * chunk_size
                remaining = content_size - idx * chunk_size
                length = remaining if idx == total_packets - 1 else chunk_size
                last_flag = (idx == total_packets - 1) if is_need_last_packet_flag else False
                chunk_payload = data[idx * chunk_size : (idx + 1) * chunk_size] if data else b""
                req = guard(
                    build_request(
                        cmd=cmd,
                        length=length,
                        addr=addr,
                        payload=chunk_payload,
                        packet_size=pkt_size,
                        other_header=other_header,
                        is_last_packet=last_flag,
                    ),
                    expected_length=pkt_size,
                    allowed_cmds=ALLOWED_TX_CMDS,
                )
                planned.append(req)
                self.logger.record("DRY_TX", req, cmd=cmd, note=f"dry-run chunk {idx + 1}/{total_packets}")
            self.last_dry_run_packets = planned
            return []

        for stale in self.transport.drain():
            self.logger.record("RX", stale, note="drained stale")

        replies: list[ParsedReply] = []
        unexpected: list[bytes] = []

        for idx in range(total_packets):
            addr = addr_start + idx * chunk_size
            remaining = content_size - idx * chunk_size
            length = remaining if idx == total_packets - 1 else chunk_size
            last_flag = (idx == total_packets - 1) if is_need_last_packet_flag else False
            chunk_payload = data[idx * chunk_size : (idx + 1) * chunk_size] if data else b""

            req = guard(
                build_request(
                    cmd=cmd,
                    length=length,
                    addr=addr,
                    payload=chunk_payload,
                    packet_size=pkt_size,
                    other_header=other_header,
                    is_last_packet=last_flag,
                ),
                expected_length=pkt_size,
                allowed_cmds=ALLOWED_TX_CMDS,
            )

            matched: Optional[ParsedReply] = None
            for attempt in range(max_retries + 1):
                note = f"chunk {idx + 1}/{total_packets}" + (f" retry {attempt}" if attempt else "")
                self.logger.record("TX", req, cmd=cmd, note=note)
                self.transport.write_report(req)

                deadline = time.monotonic() + (timeout_ms / 1000.0)
                while True:
                    rem_ms = int((deadline - time.monotonic()) * 1000)
                    if rem_ms <= 0:
                        break
                    raw = self.transport.read_report(min(rem_ms, 200))
                    if raw is None:
                        if isinstance(self.transport, FakeHidTransport):
                            break
                        continue
                    parsed = parse_reply(raw)
                    if parsed and parsed.cmd == expected_cmd and (not check_addr or parsed.addr == addr):
                        self.logger.record("RX", raw, cmd=parsed.cmd, note=f"chunk {idx + 1}/{total_packets}")
                        matched = parsed
                        break
                    self.logger.record("RX", raw, note="unexpected packet")
                    unexpected.append(raw)

                if matched is not None:
                    break

            if matched is None:
                raise ProtocolTimeoutError(
                    f"No matching 0x55 0x{expected_cmd:02X} reply for {cmd_name(cmd)} "
                    f"(chunk {idx + 1}/{total_packets}) after {max_retries + 1} attempts",
                    unexpected_packets=unexpected,
                )
            replies.append(matched)

        return replies

    def _read_bytes(
        self,
        cmd: int,
        content_size: int,
        addr_start: int = 0,
        timeout_ms: int = 500,
        max_retries: int = 3,
    ) -> bytes:
        replies = self.send_command(
            cmd=cmd,
            content_size=content_size,
            addr_start=addr_start,
            timeout_ms=timeout_ms,
            max_retries=max_retries,
        )
        return b"".join(r.data for r in replies)[:content_size]

    def get_device_info(self, timeout_ms: int = 1000, max_retries: int = 3) -> DeviceInfo:
        return decode_device_info(self._read_bytes(Cmd.GET_DEVICE_INFO, 48, timeout_ms=timeout_ms, max_retries=max_retries))

    def get_game_mode(self, timeout_ms: int = 1000, max_retries: int = 3) -> GameModeInfo:
        return decode_game_mode(self._read_bytes(Cmd.GET_GAME_MODE, 56, timeout_ms=timeout_ms, max_retries=max_retries))

    def get_key_matrix(self, timeout_ms: int = 1000, max_retries: int = 3) -> tuple[list[KeySlot], bytes]:
        raw = self._read_bytes(Cmd.GET_KEY, 512, timeout_ms=timeout_ms, max_retries=max_retries)
        return decode_key_matrix(raw), raw

    def get_fn_key_matrix(self, timeout_ms: int = 1000, max_retries: int = 3) -> tuple[list[KeySlot], bytes]:
        raw = self._read_bytes(Cmd.GET_FN_KEY, 512, timeout_ms=timeout_ms, max_retries=max_retries)
        return decode_key_matrix(raw), raw

    def get_default_fn_key_matrix(
        self, timeout_ms: int = 1000, max_retries: int = 1
    ) -> tuple[Optional[list[KeySlot]], Optional[bytes]]:
        try:
            raw = self._read_bytes(
                Cmd.GET_DEFAULT_FN_KEY_MATRIX, 512, timeout_ms=timeout_ms, max_retries=max_retries
            )
            return decode_key_matrix(raw), raw
        except ProtocolTimeoutError:
            return None, None

    def get_led_effect(self, timeout_ms: int = 1000, max_retries: int = 3) -> LedEffect:
        return decode_led_effect(self._read_bytes(Cmd.GET_LED_EFFECT, 16, timeout_ms=timeout_ms, max_retries=max_retries))

    def get_tft_status(
        self,
        base_width: int = MK87_PRO_TFT_BASE_WIDTH,
        base_height: int = MK87_PRO_TFT_BASE_HEIGHT,
        bulk_endpoint: Optional[TftBulkEndpointInfo] = None,
        timeout_ms: int = 1000,
    ) -> TftScreenStatus:
        """Read-only query of all TFT-related fields (`0x10`, `0x11`, `0x16`). Sends zero writes."""
        info = self.get_device_info(timeout_ms=timeout_ms)
        t_ms = max(timeout_ms, 2000) if info.frame_version == 1 else timeout_ms
        gm = self.get_game_mode(timeout_ms=t_ms)
        fn_slots, _ = self.get_fn_key_matrix(timeout_ms=t_ms)
        return resolve_tft_status(
            device_info=info,
            game_mode=gm,
            fn_key_matrix=fn_slots,
            base_width=base_width,
            base_height=base_height,
            bulk_endpoint=bulk_endpoint,
        )

    def get_custom_led_data(self, timeout_ms: int = 1000, max_retries: int = 3) -> tuple[list[CustomLedEntry], bytes]:
        raw = self._read_bytes(Cmd.GET_CUSTOM_LED_DATA, 512, timeout_ms=timeout_ms, max_retries=max_retries)
        return decode_custom_led(raw), raw

    def get_macros(self, timeout_ms: int = 1000, max_retries: int = 3) -> tuple[list[MacroEntry], bytes]:
        index_raw = self._read_bytes(Cmd.GET_MACRO, 400, addr_start=0, timeout_ms=timeout_ms, max_retries=max_retries)
        macros: list[MacroEntry] = []
        for macro_id in range(100):
            offset = int.from_bytes(index_raw[macro_id * 4 : macro_id * 4 + 4], "little")
            if offset == 0:
                continue
            hdr = self._read_bytes(Cmd.GET_MACRO, 4, addr_start=offset, timeout_ms=timeout_ms, max_retries=max_retries)
            word_count = hdr[0] | (hdr[1] << 8)
            action_count = word_count // 2
            actions: list[MacroAction] = []
            if action_count > 0:
                body = self._read_bytes(
                    Cmd.GET_MACRO,
                    action_count * 4,
                    addr_start=offset + 4,
                    timeout_ms=timeout_ms,
                    max_retries=max_retries,
                )
                for i in range(action_count):
                    chunk = body[i * 4 : i * 4 + 4]
                    delay_ms = chunk[0] | (chunk[1] << 8)
                    key_code = chunk[2]
                    flags = chunk[3]
                    actions.append(
                        MacroAction(
                            is_press=bool(flags & 0x80),
                            action_type=(flags >> 4) & 0x07,
                            key_code=key_code,
                            delay_ms=delay_ms,
                        )
                    )
            macros.append(MacroEntry(macro_id=macro_id, offset=offset, actions=actions))
        return macros, index_raw

    def read_full_config(self, timeout_ms: int = 1000) -> FullConfigDump:
        info = self.get_device_info(timeout_ms=timeout_ms)
        t_ms = max(timeout_ms, 2000) if info.frame_version == 1 else timeout_ms
        game_mode = self.get_game_mode(timeout_ms=t_ms)
        keys, raw_keys = self.get_key_matrix(timeout_ms=t_ms)
        fn_keys, raw_fn = self.get_fn_key_matrix(timeout_ms=t_ms)
        def_fn, raw_def_fn = self.get_default_fn_key_matrix(timeout_ms=t_ms)
        led_effect = self.get_led_effect(timeout_ms=t_ms)
        custom_led, raw_custom_led = self.get_custom_led_data(timeout_ms=t_ms)
        macros, raw_macro_idx = self.get_macros(timeout_ms=t_ms)
        return FullConfigDump(
            device_info=info,
            game_mode=game_mode,
            key_matrix=keys,
            fn_key_matrix=fn_keys,
            default_fn_key_matrix=def_fn,
            led_effect=led_effect,
            custom_led=custom_led,
            macros=macros,
            raw_key_matrix=raw_keys,
            raw_fn_key_matrix=raw_fn,
            raw_default_fn_key_matrix=raw_def_fn,
            raw_custom_led=raw_custom_led,
            raw_macro_index=raw_macro_idx,
        )

    # --- Safe write methods (all respect dry_run) ---

    def set_key_matrix(
        self,
        slots: Sequence[KeySlot],
        timeout_ms: int = 1000,
        max_retries: int = 3,
        dry_run: Optional[bool] = None,
    ) -> list[bytes]:
        raw = encode_key_matrix(slots)
        self.send_command(
            cmd=Cmd.SET_KEY,
            content_size=512,
            data=raw,
            timeout_ms=timeout_ms,
            max_retries=max_retries,
            dry_run=dry_run,
        )
        return list(self.last_dry_run_packets) if (self.dry_run if dry_run is None else dry_run) else []

    def set_single_key(
        self,
        slot_index: int,
        new_slot: KeySlot,
        verify: bool = True,
        timeout_ms: int = 1000,
        dry_run: Optional[bool] = None,
    ) -> list[bytes]:
        """Read-modify-write a single base keymap slot, preserving all 127 other slots."""
        if not (0 <= slot_index < 128):
            raise ValueError(f"slot_index must be 0..127, got {slot_index}")
        slots, _ = self.get_key_matrix(timeout_ms=timeout_ms)
        updated = list(slots)
        updated[slot_index] = new_slot
        effective_dry = self.dry_run if dry_run is None else dry_run
        planned = self.set_key_matrix(updated, timeout_ms=timeout_ms, dry_run=effective_dry)
        if not effective_dry and verify:
            readback, _ = self.get_key_matrix(timeout_ms=timeout_ms)
            if readback[slot_index] != new_slot:
                raise RuntimeError(
                    f"SET_KEY verify failed on slot {slot_index}: expected {new_slot}, got {readback[slot_index]}"
                )
        return planned

    def set_fn_key_matrix(
        self,
        slots: Sequence[KeySlot],
        timeout_ms: int = 1000,
        max_retries: int = 3,
        dry_run: Optional[bool] = None,
    ) -> list[bytes]:
        raw = encode_key_matrix(slots)
        self.send_command(
            cmd=Cmd.SET_FN_KEY,
            content_size=512,
            data=raw,
            timeout_ms=timeout_ms,
            max_retries=max_retries,
            dry_run=dry_run,
        )
        return list(self.last_dry_run_packets) if (self.dry_run if dry_run is None else dry_run) else []

    def set_single_fn_key(
        self,
        slot_index: int,
        new_slot: KeySlot,
        verify: bool = True,
        timeout_ms: int = 1000,
        dry_run: Optional[bool] = None,
    ) -> list[bytes]:
        """Read-modify-write a single Fn layer slot, preserving all 127 other slots."""
        if not (0 <= slot_index < 128):
            raise ValueError(f"slot_index must be 0..127, got {slot_index}")
        slots, _ = self.get_fn_key_matrix(timeout_ms=timeout_ms)
        updated = list(slots)
        updated[slot_index] = new_slot
        effective_dry = self.dry_run if dry_run is None else dry_run
        planned = self.set_fn_key_matrix(updated, timeout_ms=timeout_ms, dry_run=effective_dry)
        if not effective_dry and verify:
            readback, _ = self.get_fn_key_matrix(timeout_ms=timeout_ms)
            if readback[slot_index] != new_slot:
                raise RuntimeError(
                    f"SET_FN_KEY verify failed on slot {slot_index}: expected {new_slot}, got {readback[slot_index]}"
                )
        return planned

    def set_led_effect(
        self,
        effect: LedEffect,
        verify: bool = True,
        timeout_ms: int = 1000,
        max_retries: int = 3,
        dry_run: Optional[bool] = None,
    ) -> list[bytes]:
        raw = encode_led_effect(effect)
        effective_dry = self.dry_run if dry_run is None else dry_run
        self.send_command(
            cmd=Cmd.SET_LED_EFFECT,
            content_size=16,
            data=raw,
            timeout_ms=timeout_ms,
            max_retries=max_retries,
            dry_run=effective_dry,
        )
        planned = list(self.last_dry_run_packets) if effective_dry else []
        if not effective_dry and verify:
            rb = self.get_led_effect(timeout_ms=timeout_ms)
            # Some firmware modes normalize RGB/colorMode (e.g. rainbow modes force colorMode=1),
            # so verify mode, brightness, and speed strictly.
            if (rb.mode, rb.brightness, rb.speed) != (raw[0], raw[9], raw[10]):
                raise RuntimeError(f"SET_LED_EFFECT verify mismatch: sent {effect}, read {rb}")
        return planned

    def set_custom_led_data(
        self,
        entries: Sequence[CustomLedEntry],
        timeout_ms: int = 2000,
        max_retries: int = 3,
        dry_run: Optional[bool] = None,
    ) -> list[bytes]:
        raw = encode_custom_led(entries)
        effective_dry = self.dry_run if dry_run is None else dry_run
        self.send_command(
            cmd=Cmd.SET_CUSTOM_LED_DATA,
            content_size=512,
            data=raw,
            timeout_ms=timeout_ms,
            max_retries=max_retries,
            dry_run=effective_dry,
        )
        return list(self.last_dry_run_packets) if effective_dry else []

    def set_macros(
        self,
        macros: Sequence[MacroEntry],
        timeout_ms: int = 1000,
        max_retries: int = 3,
        dry_run: Optional[bool] = None,
    ) -> list[bytes]:
        index_raw, body_raw = encode_macros(macros)
        effective_dry = self.dry_run if dry_run is None else dry_run
        planned: list[bytes] = []
        self.send_command(
            cmd=Cmd.SET_MACRO,
            content_size=400,
            addr_start=0,
            data=index_raw,
            is_need_last_packet_flag=False,
            timeout_ms=timeout_ms,
            max_retries=max_retries,
            dry_run=effective_dry,
        )
        if effective_dry:
            planned.extend(self.last_dry_run_packets)
        if body_raw:
            self.send_command(
                cmd=Cmd.SET_MACRO,
                content_size=len(body_raw),
                addr_start=400,
                data=body_raw,
                is_need_last_packet_flag=True,
                timeout_ms=timeout_ms,
                max_retries=max_retries,
                dry_run=effective_dry,
            )
            if effective_dry:
                planned.extend(self.last_dry_run_packets)
        return planned

    def set_game_mode(
        self,
        gm: GameModeInfo,
        timeout_ms: int = 1000,
        max_retries: int = 3,
        dry_run: Optional[bool] = None,
    ) -> list[bytes]:
        raw = encode_game_mode(gm)
        effective_dry = self.dry_run if dry_run is None else dry_run
        self.send_command(
            cmd=Cmd.SET_GAME_MODE,
            content_size=56,
            data=raw,
            timeout_ms=timeout_ms,
            max_retries=max_retries,
            dry_run=effective_dry,
        )
        return list(self.last_dry_run_packets) if effective_dry else []

    def set_tft_date_time(
        self,
        dt: Optional[datetime] = None,
        timeout_ms: int = 500,
        max_retries: int = 3,
        dry_run: Optional[bool] = None,
    ) -> list[bytes]:
        """Send TFT clock sync (`SET_TEMPORARY_COMMAND_DATA` 0x34, `hZ()` in bundle)."""
        raw = encode_tft_datetime(dt)
        effective_dry = self.dry_run if dry_run is None else dry_run
        self.send_command(
            cmd=Cmd.SET_TEMPORARY_COMMAND_DATA,
            content_size=24,
            data=raw,
            timeout_ms=timeout_ms,
            max_retries=max_retries,
            dry_run=effective_dry,
        )
        return list(self.last_dry_run_packets) if effective_dry else []

    def restore_config(
        self,
        dump: FullConfigDump,
        timeout_ms: int = 1000,
        dry_run: Optional[bool] = None,
    ) -> list[bytes]:
        """Restore keymap, Fn layer, lighting, custom LEDs, macros, and game mode from a backup."""
        planned: list[bytes] = []
        planned.extend(self.set_key_matrix(dump.key_matrix, timeout_ms=timeout_ms, dry_run=dry_run))
        planned.extend(self.set_fn_key_matrix(dump.fn_key_matrix, timeout_ms=timeout_ms, dry_run=dry_run))
        planned.extend(self.set_led_effect(dump.led_effect, verify=False, timeout_ms=timeout_ms, dry_run=dry_run))
        planned.extend(self.set_custom_led_data(dump.custom_led, timeout_ms=max(timeout_ms, 2000), dry_run=dry_run))
        planned.extend(self.set_macros(dump.macros, timeout_ms=timeout_ms, dry_run=dry_run))
        planned.extend(self.set_game_mode(dump.game_mode, timeout_ms=timeout_ms, dry_run=dry_run))
        return planned


def resolve_tft_status(
    device_info: DeviceInfo,
    game_mode: GameModeInfo,
    fn_key_matrix: Sequence[KeySlot],
    base_width: int = MK87_PRO_TFT_BASE_WIDTH,
    base_height: int = MK87_PRO_TFT_BASE_HEIGHT,
    bulk_endpoint: Optional[TftBulkEndpointInfo] = None,
) -> TftScreenStatus:
    """Derive read-only TFT capabilities from `GET_DEVICE_INFO`, `GET_GAME_MODE`, and `GET_FN_KEY`."""
    present = device_info.has_tft
    if not present:
        width, height = 0, 0
    elif device_info.tft_direction == 1:
        # `Z9()` in layout-classic-7emdNSzZ.js swaps width and height when tftDirection === 1
        width, height = base_height, base_width
    else:
        width, height = base_width, base_height

    pixel_format = "rgb565_be" if device_info.tft_color_byte_order == 1 else "rgb565_le"
    bytes_per_frame = width * height * 2
    max_stream_bytes = (256 + device_info.tft_max_frames * bytes_per_frame) if present else 0

    bindings: list[TftFnBinding] = []
    for idx, slot in enumerate(fn_key_matrix):
        if slot.page_type == 0x0D:
            func_id = (slot.param1 << 16) | (slot.param2 << 8) | slot.param3
            if func_id in TFT_FUNC_NAMES:
                bindings.append(
                    TftFnBinding(
                        slot=idx,
                        func_id=func_id,
                        description=TFT_FUNC_NAMES[func_id],
                        raw_bytes=slot.to_bytes(),
                    )
                )

    return TftScreenStatus(
        present=present,
        width=width,
        height=height,
        tft_direction=device_info.tft_direction,
        color_byte_order=device_info.tft_color_byte_order,
        pixel_format=pixel_format,
        bytes_per_frame=bytes_per_frame,
        max_frames=device_info.tft_max_frames,
        max_stream_bytes=max_stream_bytes,
        display_time=game_mode.tft_display_time,
        external_version=device_info.external_version,
        fn_screen_bindings=tuple(bindings),
        bulk_endpoint=bulk_endpoint,
        can_read_pixels=False,
    )


def inspect_tft_bulk_endpoints(
    vid: int = VENDOR_ID,
    pids: Sequence[int] = KNOWN_PRODUCT_IDS,
) -> list[TftBulkEndpointInfo]:
    """Read-only enumeration + report descriptor check for `usage_page=0xFF67` (`rX()`).

    Opens the HID handle solely to read its report descriptor and closes immediately;
    no output or feature reports are transmitted.
    """
    import hid

    pid_set = set(pids)
    results: list[TftBulkEndpointInfo] = []
    for d in hid.enumerate():
        if (
            _hid_int(d, "vendor_id") != vid
            or _hid_int(d, "product_id") not in pid_set
            or _hid_int(d, "usage_page") != TFT_BULK_USAGE_PAGE
        ):
            continue
        dev = hid.device()
        desc = b""
        in_sz: Optional[int] = None
        out_sz: Optional[int] = None
        try:
            dev.open_path(d["path"])
            if hasattr(dev, "get_report_descriptor"):
                try:
                    desc = bytes(dev.get_report_descriptor())
                except (OSError, ValueError):
                    desc = b""
            in_sz, out_sz = parse_report_sizes(desc)
        except (OSError, ValueError):
            continue
        finally:
            try:
                dev.close()
            except Exception:
                pass
        chunk_sz = (out_sz - HEADER_SIZE) if (out_sz is not None and out_sz > HEADER_SIZE) else None
        results.append(
            TftBulkEndpointInfo(
                vendor_id=_hid_int(d, "vendor_id"),
                product_id=_hid_int(d, "product_id"),
                interface_number=_hid_int(d, "interface_number", -1),
                usage_page=_hid_int(d, "usage_page"),
                usage=_hid_int(d, "usage"),
                input_report_bytes=in_sz,
                output_report_bytes=out_sz,
                chunk_payload_bytes=chunk_sz,
                product_string=d.get("product_string") or "",
                descriptor_hex=desc.hex(),
                path=d.get("path") or b"",
            )
        )
    results.sort(key=lambda e: (e.product_id, e.interface_number if e.interface_number >= 0 else 0xFFFF))
    return results


def rgb565_pixel(r: int, g: int, b: int, big_endian: bool = False) -> bytes:
    """Convert 8-bit RGB to 2-byte RGB565 (`IB()`/`LB()` in bundle). Default is little-endian."""
    v = ((r & 0xF8) << 8) | ((g & 0xFC) << 3) | ((b & 0xF8) >> 3)
    hi, lo = (v >> 8) & 0xFF, v & 0xFF
    return bytes((hi, lo)) if big_endian else bytes((lo, hi))


def build_tft_frame_table(delays: Sequence[int]) -> bytes:
    """Build 256-byte TFT frame delay table (`RB()` in layout-classic-7emdNSzZ.js)."""
    n = len(delays)
    if not (1 <= n <= 255):
        raise ValueError(f"Frame count must be 1..255, got {n}")
    table = bytearray([0xFF]) * 256
    table[0] = n
    for i in range(n - 1):
        table[i + 1] = min(max(0, int(delays[i])) * 5, 255)
    table[n] = 0
    return bytes(table)


def build_tft_user_animation_packets(payload: bytes) -> list[bytes]:
    """Split `256B frame_table + RGB565 frames` into 4104B `0x50` HID reports (`fZ()`)."""
    if not payload:
        raise ValueError("TFT payload cannot be empty")
    total = (len(payload) + TFT_BULK_CHUNK_SIZE - 1) // TFT_BULK_CHUNK_SIZE
    packets: list[bytes] = []
    for idx in range(total):
        data = payload[idx * TFT_BULK_CHUNK_SIZE : (idx + 1) * TFT_BULK_CHUNK_SIZE].ljust(
            TFT_BULK_CHUNK_SIZE, b"\x00"
        )
        hdr = bytes(
            (
                REQ_HEADER,
                Cmd.SET_TFT_USER_ANIMATION,
                idx & 0xFF,
                (idx >> 8) & 0xFF,
                total & 0xFF,
                (total >> 8) & 0xFF,
                0x50,
                0x06,
            )
        )
        packets.append(hdr + data)
    return packets


def encode_tft_datetime(dt: Optional[datetime] = None) -> bytes:
    """Encode 10-byte TFT clock sync payload (`hZ()` in layout-classic-7emdNSzZ.js)."""
    now = dt or datetime.now()
    # JS dayjs.day(): 0 = Sunday .. 6 = Saturday
    weekday_sun0 = (now.weekday() + 1) % 7
    return bytes(
        (
            0x5A,
            0x01,
            0x5A,
            now.year % 100,
            now.month,
            now.day,
            now.hour,
            now.minute,
            now.second,
            weekday_sun0,
        )
    )


def open_tft_bulk_transport(
    vid: Optional[int] = None,
    pid: Optional[int] = None,
    profile: Optional[DeviceProfile] = None,
) -> tuple[RealHidTransport, TftBulkEndpointInfo]:
    """Open the USB HID interface whose report descriptor allows bulk TFT output reports."""
    prof = profile
    if prof is None and vid is not None and pid is not None:
        prof = find_device_profile(vid, pid)
    if prof is None:
        prof = get_default_profile()

    target_vid = vid if vid is not None else prof.vid
    target_pid = pid if pid is not None else prof.pid
    if target_pid in DONGLE_PIDS or prof.is_dongle or not prof.tft_upload_allowed:
        raise PermissionError(
            f"TFT upload is blocked on {target_vid:04x}:{target_pid:04x} "
            "(2.4G dongle / untested transport is not permitted for screen uploads)."
        )
    if target_vid != prof.vid or target_pid != prof.pid:
        raise PermissionError(
            f"TFT upload only permitted on known profile {prof.vid:04x}:{prof.pid:04x}, "
            f"got {target_vid:04x}:{target_pid:04x}"
        )

    report_size = prof.tft_bulk_report_size
    endpoints = inspect_tft_bulk_endpoints(vid=target_vid, pids=(target_pid,))
    valid = [ep for ep in endpoints if ep.output_report_bytes == report_size]
    if not valid:
        raise RuntimeError(
            f"No {target_vid:04x}:{target_pid:04x} HID interface with {report_size}B output report found. "
            "Connect the keyboard over USB cable (2.4G dongle is not supported for TFT upload)."
        )
    ep = valid[0]
    verify_hid_identity(
        ep.vendor_id,
        ep.product_id,
        ep.usage_page,
        allowed_pids=(target_pid,),
        allowed_usage_pages=(prof.tft_bulk_usage_page, *prof.driver_usage_pages),
    )
    import hid

    all_hid = hid.enumerate()
    target_dev: Optional[dict] = None
    if ep.path:
        for d in all_hid:
            if (
                d.get("path") == ep.path
                and _hid_int(d, "vendor_id") == ep.vendor_id
                and _hid_int(d, "product_id") == ep.product_id
                and _hid_int(d, "usage_page") == ep.usage_page
            ):
                target_dev = d
                break
    if target_dev is None:
        for d in all_hid:
            d_iface = _hid_int(d, "interface_number", -1)
            iface_ok = True if (ep.interface_number < 0 or d_iface < 0) else (d_iface == ep.interface_number)
            if (
                _hid_int(d, "vendor_id") == ep.vendor_id
                and _hid_int(d, "product_id") == ep.product_id
                and _hid_int(d, "usage_page") == ep.usage_page
                and iface_ok
            ):
                target_dev = d
                break
    if target_dev is not None:
        return (
            RealHidTransport(
                target_dev["path"],
                packet_size=report_size,
                allowed_pids=(target_pid,),
                allowed_usage_pages=(ep.usage_page,),
            ),
            ep,
        )
    raise RuntimeError("Matched TFT bulk HID interface disappeared before opening.")


class TftUploadCancelled(RuntimeError):
    """Raised when a TFT upload is cancelled by the user between packets."""


def upload_tft_user_animation(
    transport: HidTransport,
    payload: bytes,
    logger: Optional[PacketLogger] = None,
    timeout_ms: int = 2000,
    max_retries: int = 3,
    dry_run: bool = False,
    on_progress: Optional[Callable[[int, int], None]] = None,
    cancel_check: Optional[Callable[[], bool]] = None,
) -> list[bytes]:
    """Send a `SET_TFT_USER_ANIMATION` (0x50) stream over a 4104B bulk HID transport.

    Waits after each packet for a reply starting with `55 41` (timeout 2000 ms, up to 3 retries).
    Stops immediately on missing ACK or cancellation.
    """
    assert_cmd_allowed(Cmd.SET_TFT_USER_ANIMATION)
    if timeout_ms <= 0:
        raise ValueError(f"timeout_ms must be > 0, got {timeout_ms}")
    if not (0 <= max_retries <= MAX_RETRIES):
        raise ValueError(f"max_retries must be between 0 and {MAX_RETRIES}, got {max_retries}")
    packets = [guard(pkt, expected_length=TFT_BULK_REPORT_SIZE) for pkt in build_tft_user_animation_packets(payload)]
    total = len(packets)
    log = logger or PacketLogger()

    if dry_run:
        for idx, pkt in enumerate(packets):
            if cancel_check and cancel_check():
                raise TftUploadCancelled(f"TFT dry-run cancelled before packet {idx + 1}/{total}")
            log.record("DRY_TX", pkt, cmd=Cmd.SET_TFT_USER_ANIMATION, note=f"tft dry-run {idx + 1}/{total}")
            if on_progress:
                on_progress(idx + 1, total)
        return packets

    if transport.packet_size != TFT_BULK_REPORT_SIZE:
        raise ValueError(
            f"TFT upload requires {TFT_BULK_REPORT_SIZE}B transport, got {transport.packet_size}B"
        )

    for stale in transport.drain():
        log.record("RX", stale, note="drained stale")

    for idx, pkt in enumerate(packets):
        if cancel_check and cancel_check():
            raise TftUploadCancelled(f"TFT upload cancelled before packet {idx + 1}/{total}")

        acked = False
        unexpected: list[bytes] = []
        for attempt in range(max_retries + 1):
            pkt = guard(pkt, expected_length=TFT_BULK_REPORT_SIZE, allowed_cmds=ALLOWED_TFT_COMMANDS)
            note = f"tft pkt {idx + 1}/{total}" + (f" retry {attempt}" if attempt else "")
            log.record("TX", pkt, cmd=Cmd.SET_TFT_USER_ANIMATION, note=note)
            transport.write_report(pkt)

            deadline = time.monotonic() + (timeout_ms / 1000.0)
            while True:
                if cancel_check and cancel_check():
                    raise TftUploadCancelled(f"TFT upload cancelled while waiting for ACK {idx + 1}/{total}")
                rem_ms = int((deadline - time.monotonic()) * 1000)
                if rem_ms <= 0:
                    break
                raw = transport.read_report(min(rem_ms, 200))
                if raw is None:
                    if isinstance(transport, FakeHidTransport):
                        break
                    continue
                if len(raw) >= 2 and raw[0] == RESP_HEADER and raw[1] == Cmd.SET_LED_USER_ANIMATION:
                    log.record("RX", raw, cmd=raw[1], note=f"tft ack {idx + 1}/{total}")
                    acked = True
                    break
                log.record("RX", raw, note="unexpected tft packet")
                unexpected.append(raw)

            if acked:
                break

        if not acked:
            raise ProtocolTimeoutError(
                f"Missing 55 41 ACK for TFT packet {idx + 1}/{total} after {max_retries + 1} attempts",
                unexpected_packets=unexpected,
            )
        if on_progress:
            on_progress(idx + 1, total)

    return packets


def find_driver_interfaces(
    vid: Optional[int] = None,
    pids: Optional[Sequence[int]] = None,
    profiles: Optional[Sequence[DeviceProfile]] = None,
    allow_untested: bool = False,
) -> list[dict]:
    """Enumerate vendor HID interfaces matching loaded devices/*.json profiles (or untested devices if allowed)."""
    import hid

    loaded = list(profiles) if profiles is not None else load_device_profiles()
    all_hid = hid.enumerate()

    if vid is not None and pids is not None:
        pid_rank = {pid: idx for idx, pid in enumerate(pids)}
        pages = set()
        for p in loaded:
            if p.vid == vid and p.pid in pid_rank:
                pages.update(p.driver_usage_pages)
        if not pages:
            pages = set(DRIVER_USAGE_PAGES)
        matches = [
            d
            for d in all_hid
            if _hid_int(d, "vendor_id") == vid
            and _hid_int(d, "product_id") in pid_rank
            and _hid_int(d, "usage_page") in pages
        ]
        matches.sort(key=lambda d: (pid_rank[_hid_int(d, "product_id")], _iface_sort_key(d)))
        return matches

    profile_map = {(p.vid, p.pid): p for p in loaded}
    known_matches = [
        d
        for d in all_hid
        if (_hid_int(d, "vendor_id"), _hid_int(d, "product_id")) in profile_map
        and _hid_int(d, "usage_page") in profile_map[(_hid_int(d, "vendor_id"), _hid_int(d, "product_id"))].driver_usage_pages
    ]
    if known_matches:
        known_matches.sort(key=lambda d: (_hid_int(d, "vendor_id"), _hid_int(d, "product_id"), _iface_sort_key(d)))
        return known_matches

    if not allow_untested:
        vendor_candidates = [
            d
            for d in all_hid
            if _hid_int(d, "vendor_id") == VENDOR_ID and _hid_int(d, "usage_page") >= 0xFF00
        ]
        if vendor_candidates:
            seen = sorted({(_hid_int(d, "vendor_id"), _hid_int(d, "product_id"), d.get("product_string", "")) for d in vendor_candidates})
            desc = ", ".join(f"{v:04x}:{p:04x} ({name or 'unknown'})" for v, p, name in seen)
            raise UntestedDeviceError(
                f"Untested device detected: {desc}. Not in devices/ and refused by default.",
                candidates=vendor_candidates,
            )
        return []

    untested_matches = [
        d
        for d in all_hid
        if _hid_int(d, "vendor_id") == VENDOR_ID and _hid_int(d, "usage_page") >= 0xFF00
    ]
    untested_matches.sort(key=lambda d: (_hid_int(d, "product_id"), _iface_sort_key(d)))
    return untested_matches


def connect_first_responding(
    logger: Optional[PacketLogger] = None,
    vid: Optional[int] = None,
    pids: Optional[Sequence[int]] = None,
    timeout_ms: int = 800,
    retries: int = 1,
    allow_untested: bool = False,
) -> tuple[RealHidTransport, ProtocolClient, dict, DeviceInfo]:
    """Open the first matching interface that answers `GET_DEVICE_INFO`."""
    candidates = find_driver_interfaces(vid=vid, pids=pids, allow_untested=allow_untested)
    if not candidates:
        raise RuntimeError("No matching HID keyboard interfaces found from devices/*.json.")
    last_err: Optional[Exception] = None
    for dev in candidates:
        transport: Optional[RealHidTransport] = None
        try:
            allowed_pids = (dev["product_id"],)
            allowed_pages = (dev["usage_page"],)
            transport = RealHidTransport(
                dev["path"],
                allowed_pids=allowed_pids,
                allowed_usage_pages=allowed_pages,
            )
            client = ProtocolClient(transport, logger=logger)
            info = client.get_device_info(timeout_ms=timeout_ms, max_retries=retries)
            return transport, client, dev, info
        except Exception as exc:
            last_err = exc
            if transport is not None:
                transport.close()
    raise RuntimeError(f"No candidate interface answered GET_DEVICE_INFO: {last_err}")
