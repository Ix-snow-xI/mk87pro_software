"""JSON backup/restore serialization and round-trip verification for MK87 Pro configs."""

from __future__ import annotations

from dataclasses import asdict
from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any, Optional

from mk87pro.protocol import (
    CustomLedEntry,
    DeviceInfo,
    FullConfigDump,
    GameModeInfo,
    KeySlot,
    LedEffect,
    MacroAction,
    MacroEntry,
    decode_custom_led,
    decode_device_info,
    decode_game_mode,
    decode_key_matrix,
    decode_led_effect,
)

BACKUP_SCHEMA_VERSION = 1


def dump_to_dict(dump: FullConfigDump) -> dict[str, Any]:
    """Convert a `FullConfigDump` to a JSON-serializable dict preserving exact raw blocks."""
    return {
        "schema_version": BACKUP_SCHEMA_VERSION,
        "captured_at": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
        "device_info": {
            **{k: v for k, v in asdict(dump.device_info).items() if k != "raw_payload"},
            "raw_hex": dump.device_info.raw_payload.hex(),
        },
        "game_mode": {
            **{k: v for k, v in asdict(dump.game_mode).items() if k != "raw_payload"},
            "raw_hex": dump.game_mode.raw_payload.hex(),
        },
        "led_effect": {
            **{k: v for k, v in asdict(dump.led_effect).items() if k != "raw_payload"},
            "raw_hex": dump.led_effect.raw_payload.hex(),
        },
        "key_matrix": {
            "raw_hex": dump.raw_key_matrix.hex(),
            "slots": [list(s.as_tuple()) for s in dump.key_matrix],
        },
        "fn_key_matrix": {
            "raw_hex": dump.raw_fn_key_matrix.hex(),
            "slots": [list(s.as_tuple()) for s in dump.fn_key_matrix],
        },
        "default_fn_key_matrix": (
            {
                "raw_hex": dump.raw_default_fn_key_matrix.hex(),
                "slots": [list(s.as_tuple()) for s in dump.default_fn_key_matrix],
            }
            if dump.default_fn_key_matrix is not None and dump.raw_default_fn_key_matrix is not None
            else None
        ),
        "custom_led": {
            "raw_hex": dump.raw_custom_led.hex(),
            "entries": [asdict(e) for e in dump.custom_led],
        },
        "macros": {
            "index_raw_hex": dump.raw_macro_index.hex(),
            "items": [
                {
                    "macro_id": m.macro_id,
                    "offset": m.offset,
                    "actions": [asdict(a) for a in m.actions],
                }
                for m in dump.macros
            ],
        },
    }


def _require_dict(val: Any, name: str) -> dict[str, Any]:
    if not isinstance(val, dict):
        raise ValueError(f"Expected object for {name}, got {type(val).__name__}")
    return val


def _require_hex(val: Any, name: str, *, exact_bytes: Optional[int] = None, min_bytes: int = 1) -> bytes:
    if not isinstance(val, str):
        raise ValueError(f"Expected hex string for {name}, got {type(val).__name__}")
    try:
        raw = bytes.fromhex(val)
    except ValueError as exc:
        raise ValueError(f"Invalid hex in {name}: {exc}") from exc
    if exact_bytes is not None and len(raw) != exact_bytes:
        raise ValueError(f"{name} must be {exact_bytes} bytes, got {len(raw)}")
    if len(raw) < min_bytes:
        raise ValueError(f"{name} must be at least {min_bytes} bytes, got {len(raw)}")
    return raw


def _require_int(val: Any, name: str, *, min_val: int = 0, max_val: int = 0xFFFFFFFF) -> int:
    if isinstance(val, bool) or not isinstance(val, int):
        raise ValueError(f"Expected integer for {name}, got {type(val).__name__}")
    if val < min_val or val > max_val:
        raise ValueError(f"{name} out of range [{min_val}, {max_val}]: {val}")
    return val


def validate_backup_dict(data: Any) -> dict[str, Any]:
    """Strictly validate a backup/profile JSON object before decoding or applying."""
    root = _require_dict(data, "backup")
    if root.get("schema_version") != BACKUP_SCHEMA_VERSION:
        raise ValueError(f"Unsupported backup schema_version: {root.get('schema_version')}")

    dev = _require_dict(root.get("device_info"), "device_info")
    _require_hex(dev.get("raw_hex"), "device_info.raw_hex", min_bytes=38)

    gm = _require_dict(root.get("game_mode"), "game_mode")
    _require_hex(gm.get("raw_hex"), "game_mode.raw_hex", min_bytes=25)

    led = _require_dict(root.get("led_effect"), "led_effect")
    _require_hex(led.get("raw_hex"), "led_effect.raw_hex", min_bytes=16)

    km = _require_dict(root.get("key_matrix"), "key_matrix")
    _require_hex(km.get("raw_hex"), "key_matrix.raw_hex", exact_bytes=512)
    if "slots" in km:
        slots = km["slots"]
        if not isinstance(slots, list) or len(slots) != 128:
            raise ValueError("key_matrix.slots must be a list of 128 entries")
        for idx, slot in enumerate(slots):
            if not isinstance(slot, list) or len(slot) != 4:
                raise ValueError(f"key_matrix.slots[{idx}] must be a 4-element list")
            for b_idx, byte_val in enumerate(slot):
                _require_int(byte_val, f"key_matrix.slots[{idx}][{b_idx}]", min_val=0, max_val=255)

    fn = _require_dict(root.get("fn_key_matrix"), "fn_key_matrix")
    _require_hex(fn.get("raw_hex"), "fn_key_matrix.raw_hex", exact_bytes=512)

    def_fn = root.get("default_fn_key_matrix")
    if def_fn is not None:
        def_fn_obj = _require_dict(def_fn, "default_fn_key_matrix")
        _require_hex(def_fn_obj.get("raw_hex"), "default_fn_key_matrix.raw_hex", exact_bytes=512)

    cled = _require_dict(root.get("custom_led"), "custom_led")
    _require_hex(cled.get("raw_hex"), "custom_led.raw_hex", min_bytes=512)

    macros = _require_dict(root.get("macros"), "macros")
    _require_hex(macros.get("index_raw_hex"), "macros.index_raw_hex", min_bytes=1)
    items = macros.get("items")
    if not isinstance(items, list):
        raise ValueError("macros.items must be a list")
    for idx, item in enumerate(items):
        m_obj = _require_dict(item, f"macros.items[{idx}]")
        _require_int(m_obj.get("macro_id"), f"macros.items[{idx}].macro_id", min_val=0, max_val=255)
        _require_int(m_obj.get("offset"), f"macros.items[{idx}].offset", min_val=0, max_val=0xFFFF)
        actions = m_obj.get("actions")
        if not isinstance(actions, list):
            raise ValueError(f"macros.items[{idx}].actions must be a list")
        for a_idx, act in enumerate(actions):
            a_obj = _require_dict(act, f"macros.items[{idx}].actions[{a_idx}]")
            if not isinstance(a_obj.get("is_press"), bool):
                raise ValueError(
                    f"Expected bool for macros.items[{idx}].actions[{a_idx}].is_press, "
                    f"got {type(a_obj.get('is_press')).__name__}"
                )
            _require_int(
                a_obj.get("action_type"), f"macros.items[{idx}].actions[{a_idx}].action_type", min_val=0, max_val=255
            )
            _require_int(a_obj.get("key_code"), f"macros.items[{idx}].actions[{a_idx}].key_code", min_val=0, max_val=255)
            _require_int(
                a_obj.get("delay_ms"), f"macros.items[{idx}].actions[{a_idx}].delay_ms", min_val=0, max_val=0xFFFFFFFF
            )

    return root


def dict_to_dump(data: dict[str, Any]) -> FullConfigDump:
    """Reconstruct a `FullConfigDump` from a validated backup JSON dict."""
    validated = validate_backup_dict(data)

    dev_raw = bytes.fromhex(validated["device_info"]["raw_hex"])
    gm_raw = bytes.fromhex(validated["game_mode"]["raw_hex"])
    led_raw = bytes.fromhex(validated["led_effect"]["raw_hex"])
    key_raw = bytes.fromhex(validated["key_matrix"]["raw_hex"])
    fn_raw = bytes.fromhex(validated["fn_key_matrix"]["raw_hex"])
    def_fn_block = validated.get("default_fn_key_matrix")
    def_fn_raw = bytes.fromhex(def_fn_block["raw_hex"]) if def_fn_block else None
    cled_raw = bytes.fromhex(validated["custom_led"]["raw_hex"])
    macro_idx_raw = bytes.fromhex(validated["macros"]["index_raw_hex"])

    macros = [
        MacroEntry(
            macro_id=item["macro_id"],
            offset=item["offset"],
            actions=[
                MacroAction(
                    is_press=a["is_press"],
                    action_type=a["action_type"],
                    key_code=a["key_code"],
                    delay_ms=a["delay_ms"],
                )
                for a in item["actions"]
            ],
        )
        for item in validated["macros"]["items"]
    ]

    return FullConfigDump(
        device_info=decode_device_info(dev_raw),
        game_mode=decode_game_mode(gm_raw),
        key_matrix=decode_key_matrix(key_raw),
        fn_key_matrix=decode_key_matrix(fn_raw),
        default_fn_key_matrix=decode_key_matrix(def_fn_raw) if def_fn_raw is not None else None,
        led_effect=decode_led_effect(led_raw),
        custom_led=decode_custom_led(cled_raw),
        macros=macros,
        raw_key_matrix=key_raw,
        raw_fn_key_matrix=fn_raw,
        raw_default_fn_key_matrix=def_fn_raw,
        raw_custom_led=cled_raw,
        raw_macro_index=macro_idx_raw,
    )


def save_backup(dump: FullConfigDump, path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = dump_to_dict(dump)
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return path


def load_backup(path: Path) -> FullConfigDump:
    data = json.loads(path.read_text(encoding="utf-8"))
    return dict_to_dump(data)


def diff_configs(a: FullConfigDump, b: FullConfigDump) -> list[str]:
    """Compare two `FullConfigDump` snapshots (ignoring volatile battery/charge bytes).

    Returns a list of human-readable differences; empty list means exact match.
    """
    diffs: list[str] = []
    if (a.device_info.vid, a.device_info.pid, a.device_info.version, a.device_info.manufacturer, a.device_info.product) != (
        b.device_info.vid,
        b.device_info.pid,
        b.device_info.version,
        b.device_info.manufacturer,
        b.device_info.product,
    ):
        diffs.append("device_info identity mismatch")
    if a.game_mode.raw_payload != b.game_mode.raw_payload:
        diffs.append("game_mode raw bytes differ")
    if a.raw_key_matrix != b.raw_key_matrix:
        changed = [i for i in range(128) if a.key_matrix[i] != b.key_matrix[i]]
        diffs.append(f"key_matrix differs at slots {changed}")
    if a.raw_fn_key_matrix != b.raw_fn_key_matrix:
        changed = [i for i in range(128) if a.fn_key_matrix[i] != b.fn_key_matrix[i]]
        diffs.append(f"fn_key_matrix differs at slots {changed}")
    if a.raw_default_fn_key_matrix != b.raw_default_fn_key_matrix:
        diffs.append("default_fn_key_matrix differs")
    if a.led_effect.raw_payload != b.led_effect.raw_payload:
        diffs.append("led_effect raw bytes differ")
    if a.raw_custom_led != b.raw_custom_led:
        diffs.append("custom_led raw bytes differ")
    if a.raw_macro_index != b.raw_macro_index or a.macros != b.macros:
        diffs.append("macros differ")
    return diffs
