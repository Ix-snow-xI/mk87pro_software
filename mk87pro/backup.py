"""JSON backup/restore serialization and round-trip verification for MK87 Pro configs."""

from __future__ import annotations

from dataclasses import asdict
from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any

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


def dict_to_dump(data: dict[str, Any]) -> FullConfigDump:
    """Reconstruct a `FullConfigDump` from a saved backup JSON dict."""
    if data.get("schema_version") != BACKUP_SCHEMA_VERSION:
        raise ValueError(f"Unsupported backup schema_version: {data.get('schema_version')}")

    dev_raw = bytes.fromhex(data["device_info"]["raw_hex"])
    gm_raw = bytes.fromhex(data["game_mode"]["raw_hex"])
    led_raw = bytes.fromhex(data["led_effect"]["raw_hex"])
    key_raw = bytes.fromhex(data["key_matrix"]["raw_hex"])
    fn_raw = bytes.fromhex(data["fn_key_matrix"]["raw_hex"])
    def_fn_block = data.get("default_fn_key_matrix")
    def_fn_raw = bytes.fromhex(def_fn_block["raw_hex"]) if def_fn_block else None
    cled_raw = bytes.fromhex(data["custom_led"]["raw_hex"])
    macro_idx_raw = bytes.fromhex(data["macros"]["index_raw_hex"])

    macros = [
        MacroEntry(
            macro_id=item["macro_id"],
            offset=item["offset"],
            actions=[MacroAction(**a) for a in item["actions"]],
        )
        for item in data["macros"]["items"]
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
