"""Device profile loader for JSON definitions in devices/."""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import sys
from typing import Optional, Sequence


def _resolve_default_devices_dir() -> Path:
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        bundled = Path(meipass) / "devices"
        if bundled.is_dir():
            return bundled
    return Path(__file__).resolve().parent.parent / "devices"


DEFAULT_DEVICES_DIR = _resolve_default_devices_dir()
DONGLE_PIDS = frozenset({0xFEFE})


class UntestedDeviceError(RuntimeError):
    """Raised when a connected HID device is not in devices/ and not confirmed by the user."""

    def __init__(self, message: str, candidates: Sequence[dict] = ()) -> None:
        super().__init__(message)
        self.candidates = list(candidates)


@dataclass(frozen=True)
class DeviceProfile:
    id: str
    name: str
    vid: int
    pid: int
    connection_type: str
    tested: bool
    tft_upload_allowed: bool
    screen_width: int
    screen_height: int
    color_byte_order: str
    chunk_size: int
    driver_usage_pages: tuple[int, ...]
    tft_bulk_usage_page: int
    tft_bulk_report_size: int
    notes: str = ""

    @property
    def big_endian(self) -> bool:
        return self.color_byte_order == "big"

    @property
    def is_dongle(self) -> bool:
        return self.connection_type == "2.4g" or self.pid in DONGLE_PIDS


def _parse_int(value: object, field_name: str) -> int:
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    if isinstance(value, str):
        return int(value.strip(), 0)
    raise ValueError(f"Expected int or hex string for '{field_name}', got {type(value).__name__}")


def load_device_profile(path: Path) -> DeviceProfile:
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"Device JSON {path.name} must be an object.")

    screen = raw.get("screen", {})
    hid_cfg = raw.get("hid", {})
    if not isinstance(screen, dict) or not isinstance(hid_cfg, dict):
        raise ValueError(f"Device JSON {path.name} has invalid 'screen' or 'hid' section.")

    byte_order = str(screen.get("color_byte_order", "little")).lower()
    if byte_order not in ("little", "big"):
        raise ValueError(f"Device JSON {path.name}: color_byte_order must be 'little' or 'big'.")

    conn_type = str(raw.get("connection_type", "usb")).lower()
    if conn_type not in ("usb", "2.4g"):
        raise ValueError(f"Device JSON {path.name}: connection_type must be 'usb' or '2.4g'.")

    pages_raw = hid_cfg.get("driver_usage_pages", [])
    if not isinstance(pages_raw, list) or not pages_raw:
        raise ValueError(f"Device JSON {path.name}: driver_usage_pages must be a non-empty list.")

    return DeviceProfile(
        id=str(raw["id"]),
        name=str(raw["name"]),
        vid=_parse_int(raw["vid"], "vid"),
        pid=_parse_int(raw["pid"], "pid"),
        connection_type=conn_type,
        tested=bool(raw.get("tested", False)),
        tft_upload_allowed=bool(raw.get("tft_upload_allowed", False)),
        screen_width=_parse_int(screen["width"], "screen.width"),
        screen_height=_parse_int(screen["height"], "screen.height"),
        color_byte_order=byte_order,
        chunk_size=_parse_int(screen.get("chunk_size", 4096), "screen.chunk_size"),
        driver_usage_pages=tuple(_parse_int(p, "hid.driver_usage_pages") for p in pages_raw),
        tft_bulk_usage_page=_parse_int(hid_cfg.get("tft_bulk_usage_page", "0xff67"), "hid.tft_bulk_usage_page"),
        tft_bulk_report_size=_parse_int(hid_cfg.get("tft_bulk_report_size", 4104), "hid.tft_bulk_report_size"),
        notes=str(raw.get("notes", "")),
    )


def load_device_profiles(devices_dir: Optional[Path] = None) -> list[DeviceProfile]:
    root = devices_dir or DEFAULT_DEVICES_DIR
    if not root.is_dir():
        return []
    profiles: list[DeviceProfile] = []
    for path in sorted(root.glob("*.json")):
        profiles.append(load_device_profile(path))
    return profiles


def find_device_profile(
    vid: int,
    pid: int,
    profiles: Optional[Sequence[DeviceProfile]] = None,
) -> Optional[DeviceProfile]:
    items = profiles if profiles is not None else load_device_profiles()
    for prof in items:
        if prof.vid == vid and prof.pid == pid:
            return prof
    return None


def get_default_profile(devices_dir: Optional[Path] = None) -> DeviceProfile:
    profiles = load_device_profiles(devices_dir)
    if not profiles:
        raise FileNotFoundError(f"No device JSON profiles found in {devices_dir or DEFAULT_DEVICES_DIR}")
    for prof in profiles:
        if not prof.is_dongle and prof.tested:
            return prof
    for prof in profiles:
        if not prof.is_dongle:
            return prof
    return profiles[0]
