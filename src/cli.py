"""CLI for inspecting, backing up, restoring, and configuring the Ajazz / Nacodex MK87 Pro."""

from __future__ import annotations

import argparse
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Optional

from src.backup import diff_configs, load_backup, save_backup
from src.configs import DEFAULT_BUNDLE_PATH, load_dongle_configs, match_dongle_config
from src.layout import (
    CONSUMER_NAMES,
    SLOT_TO_KEYDEF,
    describe_key_slot,
    format_layout_table,
    hid_code_from_name,
)
from src.profiles import ProfileStore
from src.protocol import (
    MK87_PRO_TFT_BASE_HEIGHT,
    MK87_PRO_TFT_BASE_WIDTH,
    FullConfigDump,
    KeySlot,
    PacketLogger,
    TftScreenStatus,
    connect_first_responding,
    inspect_tft_bulk_endpoints,
)


def format_full_dump(dump: FullConfigDump) -> str:
    info = dump.device_info
    gm = dump.game_mode
    led = dump.led_effect
    work_modes = {0: "USB", 1: "Bluetooth", 2: "2.4G"}
    lines = [
        "=== Device Info ===",
        f"  VID:PID={info.vid:04x}:{info.pid:04x}  FW={info.version}  "
        f"Model={info.manufacturer}-{info.product}  Mode={work_modes.get(info.work_mode, info.work_mode)}  "
        f"Battery={info.battery_level}% (charge={info.charge_status})  "
        f"Profile={info.current_profile} (max={info.max_profile})  Magnetic={info.is_magnetic}",
        "",
        "=== Game Mode / Settings ===",
        f"  disableWin={gm.disable_win_key}  disableAltTab={gm.disable_alt_tab}  disableAltF4={gm.disable_alt_f4}  "
        f"sleepTime={gm.sleep_time}  keyDelay={gm.key_delay}  reportRate={gm.report_rate}  "
        f"systemMode={gm.system_mode}  nkro={gm.nkro_switch}",
        "",
        "=== Lighting Effect ===",
        f"  mode={led.mode}  RGB=({led.red},{led.green},{led.blue})  "
        f"secRGB=({led.secondary_red},{led.secondary_green},{led.secondary_blue})  "
        f"colorMode={led.color_mode}  brightness={led.brightness}/6  speed={led.speed}/6  direction={led.direction}",
        f"  customLed non-zero slots: {sum(1 for e in dump.custom_led if (e.red or e.green or e.blue))}/128",
        "",
        "=== Base Keymap (87-key MK87 Pro) ===",
        format_layout_table([s.as_tuple() for s in dump.key_matrix]),
        "",
        "=== Fn Layer (non-default entries highlighted) ===",
        format_layout_table([s.as_tuple() for s in dump.fn_key_matrix], show_only_nondefault=True),
        "",
        f"=== Macros ({len(dump.macros)} active) ===",
    ]
    if not dump.macros:
        lines.append("  (none)")
    else:
        for m in dump.macros:
            lines.append(f"  Macro M{m.macro_id + 1} (id={m.macro_id}, offset={m.offset}, {len(m.actions)} actions)")
    return "\n".join(lines)


def resolve_slot_arg(spec: str) -> int:
    """Resolve either an integer slot (0..127) or key label (e.g. 'Pause', 'ScrLk', 'Caps')."""
    if spec.isdigit():
        slot = int(spec)
        if not (0 <= slot < 128):
            raise ValueError(f"Slot out of range: {slot}")
        return slot
    target = spec.strip().lower()
    for kd in SLOT_TO_KEYDEF.values():
        if kd.label.lower() == target:
            return kd.slot
    raise ValueError(f"Unknown key/slot {spec!r}")


def parse_target_key_spec(spec: str) -> KeySlot:
    """Parse target key spec: HID name ('F13', 'A', 'Pause'), 'hid:0x68', 'media:Vol+', or 'raw:02002900'."""
    s = spec.strip()
    low = s.lower()
    if low.startswith("raw:"):
        b = bytes.fromhex(s[4:].replace(" ", ""))
        if len(b) != 4:
            raise ValueError("raw: spec must be 4 bytes hex (8 hex chars)")
        return KeySlot(b[0], b[1], b[2], b[3])
    if low.startswith("hid:"):
        code = int(s[4:], 0)
        return KeySlot(2, 0, code & 0xFF, 0)
    if low.startswith("media:"):
        name = s[6:].strip().lower()
        for usage, label in CONSUMER_NAMES.items():
            if label.lower() == name:
                return KeySlot(3, usage & 0xFF, (usage >> 8) & 0xFF, 0)
        usage = int(s[6:], 0)
        return KeySlot(3, usage & 0xFF, (usage >> 8) & 0xFF, 0)
    code = hid_code_from_name(s)
    if code is None:
        raise ValueError(f"Unknown key name {spec!r}; try HID name (e.g. F13, Pause), hid:0x.., media:.., or raw:..")
    return KeySlot(2, 0, code, 0)


def _print_dry_run_packets(packets: list[bytes]) -> None:
    print(f"[DRY-RUN] Would send {len(packets)} packet(s) (nothing written to hardware):")
    for idx, pkt in enumerate(packets, 1):
        print(f"  [{idx:02d}] {pkt.hex(' ')}")


def format_tft_status(status: TftScreenStatus) -> str:
    dir_labels = {0: "landscape (0)", 1: "portrait-swapped (1)", 255: "not installed (255)"}
    order_labels = {0: "little-endian [lo, hi] (0)", 1: "big-endian [hi, lo] (1)"}
    lines = [
        "=== Read-Only TFT Screen Status ===",
        f"  Screen present    : {status.present}",
        f"  Resolution        : {status.width} x {status.height} px  ({status.bytes_per_frame:,} B/frame)",
        f"  Direction         : {dir_labels.get(status.tft_direction, status.tft_direction)}",
        f"  Pixel format      : {status.pixel_format}  (byte order: {order_labels.get(status.color_byte_order, status.color_byte_order)})",
        f"  Max frames        : {status.max_frames}  (max stream: {status.max_stream_bytes:,} B incl. 256B RB header)",
        f"  Display timeout   : {status.display_time} (GET_GAME_MODE byte[7])",
        f"  External version  : {status.external_version or '0.00'}",
        f"  Pixel read-back   : {'supported' if status.can_read_pixels else 'NOT SUPPORTED by firmware protocol (no GET_TFT_* command in lX)'}",
    ]
    if status.bulk_endpoint is not None:
        ep = status.bulk_endpoint
        lines.append(
            f"  USB bulk endpoint : {ep.vendor_id:04x}:{ep.product_id:04x} iface={ep.interface_number} "
            f"usage_page=0x{ep.usage_page:04x} usage=0x{ep.usage:02x} "
            f"in={ep.input_report_bytes}B out={ep.output_report_bytes}B (payload={ep.chunk_payload_bytes}B/pkt)"
        )
    else:
        lines.append("  USB bulk endpoint : NOT PRESENT (0xFF67 bulk interface is only exposed over USB cable 0c45:8047)")
    lines.append("  Fn screen keys    :")
    if not status.fn_screen_bindings:
        lines.append("    (none mapped in current Fn layer)")
    else:
        for b in status.fn_screen_bindings:
            kd = SLOT_TO_KEYDEF.get(b.slot)
            key_lbl = f"Fn+{kd.label}" if kd else f"Fn+slot{b.slot}"
            lines.append(f"    {key_lbl:<12} (slot {b.slot:3d}) -> FUNC {b.func_id:3d} ({b.raw_bytes.hex(' ')}): {b.description}")
    return "\n".join(lines)


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Ajazz / Nacodex MK87 Pro configurator CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    p_dump = sub.add_parser("dump", help="Read full configuration and print MK87 Pro layout")
    p_dump.add_argument("--log", type=Path, default=None)

    p_tft = sub.add_parser("tft-info", help="Read-only TFT screen capabilities, Fn shortcuts, and USB bulk descriptor check")
    p_tft.add_argument("--log", type=Path, default=None)

    p_bak = sub.add_parser("backup", help="Dump full config to JSON, re-read device, and verify round-trip match")
    p_bak.add_argument("--out", type=Path, default=None)
    p_bak.add_argument("--log", type=Path, default=None)
    p_bak.add_argument("--no-verify", action="store_true")

    p_key = sub.add_parser("set-key", help="Remap one key on the base layer (with --dry-run support)")
    p_key.add_argument("slot", help="Matrix slot index (0..127) or key label (e.g. Pause, ScrLk)")
    p_key.add_argument("target", help="Target key (e.g. F13, Pause, hid:0x68, media:PlayPause, raw:02006800)")
    p_key.add_argument("--fn", action="store_true", help="Write to Fn layer instead of base layer")
    p_key.add_argument("--dry-run", action="store_true", help="Print packets without sending to keyboard")
    p_key.add_argument("--log", type=Path, default=None)

    p_led = sub.add_parser("set-led", help="Update lighting mode / RGB / brightness / speed (with --dry-run)")
    p_led.add_argument("--mode", type=int, default=None)
    p_led.add_argument("--rgb", type=str, default=None, help="R,G,B (e.g. 0,255,255)")
    p_led.add_argument("--brightness", type=int, default=None, help="0..6")
    p_led.add_argument("--speed", type=int, default=None, help="1..6")
    p_led.add_argument("--color-mode", type=int, default=None)
    p_led.add_argument("--direction", type=int, default=None)
    p_led.add_argument("--dry-run", action="store_true")
    p_led.add_argument("--log", type=Path, default=None)

    p_res = sub.add_parser("restore", help="Restore keyboard config from a JSON backup (with --dry-run)")
    p_res.add_argument("backup_file", type=Path)
    p_res.add_argument("--dry-run", action="store_true")
    p_res.add_argument("--log", type=Path, default=None)

    p_prof = sub.add_parser("profile", help="Manage software-saved profiles")
    prof_sub = p_prof.add_subparsers(dest="profile_cmd", required=True)
    prof_sub.add_parser("list", help="List saved profiles")
    p_psave = prof_sub.add_parser("save", help="Save current keyboard config as a named profile")
    p_psave.add_argument("name")
    p_papply = prof_sub.add_parser("apply", help="Apply a saved profile to the keyboard")
    p_papply.add_argument("name")
    p_papply.add_argument("--dry-run", action="store_true")
    p_pdel = prof_sub.add_parser("delete", help="Delete a saved profile")
    p_pdel.add_argument("name")

    args = parser.parse_args(argv)
    store = ProfileStore()

    if args.command == "profile" and args.profile_cmd == "list":
        profs = store.list_profiles()
        if not profs:
            print("No saved profiles.")
        for p in profs:
            print(f"  {p.name:<24} saved={p.saved_at}  ({p.path})")
        return 0
    if args.command == "profile" and args.profile_cmd == "delete":
        print(f"Deleted profile {args.name!r}." if store.delete_profile(args.name) else f"Profile {args.name!r} not found.")
        return 0

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    log_path = getattr(args, "log", None) or (Path("logs") / f"{args.command}-{stamp}.log")
    logger = PacketLogger(log_path=log_path)

    transport, client, dev, info = connect_first_responding(logger=logger)
    try:
        print(
            f"Connected: {dev.get('vendor_id', 0):04x}:{dev.get('product_id', 0):04x} "
            f"iface={dev.get('interface_number', -1)} up=0x{dev.get('usage_page', 0) or 0:04x} "
            f"pkt={transport.packet_size}B prod={dev.get('product_string', '')!r}"
        )

        if args.command == "tft-info":
            cfgs = load_dongle_configs(DEFAULT_BUNDLE_PATH, vendor_id=dev["vendor_id"], product_id=dev["product_id"])
            matched = match_dongle_config(
                cfgs, dev["vendor_id"], dev["product_id"], dev.get("product_string", ""), info.manufacturer, info.product
            )
            base_w = MK87_PRO_TFT_BASE_WIDTH
            base_h = MK87_PRO_TFT_BASE_HEIGHT
            if matched and matched.tft_config is not None:
                tc = matched.tft_config
                base_w, base_h = tc.width, tc.height
                tft_route_enabled = "tft" in matched.routes
                print(
                    f"Matched config: {matched.filename} -> tftConfig(name={tc.name!r}, "
                    f"key={tc.localforage_key!r}, {tc.width}x{tc.height}, builtInCount={tc.built_in_count}, "
                    f"tftRouteInWebDriver={tft_route_enabled})"
                )
            bulk_eps = inspect_tft_bulk_endpoints(vid=dev["vendor_id"], pids=(dev["product_id"],))
            bulk_ep = bulk_eps[0] if bulk_eps else None
            status = client.get_tft_status(base_width=base_w, base_height=base_h, bulk_endpoint=bulk_ep)
            print()
            print(format_tft_status(status))
            print(f"\nPacket log: {log_path}")
            return 0

        if args.command == "dump":
            cfgs = load_dongle_configs(DEFAULT_BUNDLE_PATH, vendor_id=dev["vendor_id"], product_id=dev["product_id"])
            matched = match_dongle_config(
                cfgs, dev["vendor_id"], dev["product_id"], dev.get("product_string", ""), info.manufacturer, info.product
            )
            if matched:
                print(f"Matched config: {matched.filename} ({matched.key_count} keys, routes={', '.join(matched.routes)})")
            dump = client.read_full_config()
            print()
            print(format_full_dump(dump))
            print(f"\nPacket log: {log_path}")
            return 0

        if args.command == "backup":
            dump = client.read_full_config()
            out_path = args.out or (Path("backups") / f"mk87pro-backup-{stamp}.json")
            save_backup(dump, out_path)
            reloaded = load_backup(out_path)
            file_diffs = diff_configs(dump, reloaded)
            if file_diffs:
                print(f"ERROR: JSON reload mismatch: {file_diffs}")
                return 2
            print(f"Backup saved and JSON round-trip verified: {out_path}")
            if not args.no_verify:
                dump2 = client.read_full_config()
                hw_diffs = diff_configs(reloaded, dump2)
                if hw_diffs:
                    print(f"ERROR: Hardware re-read mismatch: {hw_diffs}")
                    return 3
                print("Hardware re-read verification PASSED (100% match across all blocks).")
            print(f"Packet log: {log_path}")
            return 0

        if args.command == "set-key":
            slot_idx = resolve_slot_arg(args.slot)
            new_slot = parse_target_key_spec(args.target)
            layer = "Fn" if args.fn else "Base"
            print(f"Target: {layer} slot {slot_idx} -> {describe_key_slot(*new_slot.as_tuple())} ({new_slot.to_bytes().hex()})")
            if args.fn:
                planned = client.set_single_fn_key(slot_idx, new_slot, verify=True, dry_run=args.dry_run)
            else:
                planned = client.set_single_key(slot_idx, new_slot, verify=True, dry_run=args.dry_run)
            if args.dry_run:
                _print_dry_run_packets(planned)
            else:
                print(f"Write and read-back verification PASSED for {layer} slot {slot_idx}.")
            print(f"Packet log: {log_path}")
            return 0

        if args.command == "set-led":
            cur = client.get_led_effect()
            r, g, b = cur.red, cur.green, cur.blue
            if args.rgb is not None:
                parts = [int(p.strip()) for p in args.rgb.split(",")]
                if len(parts) != 3 or any(not (0 <= c <= 255) for c in parts):
                    raise ValueError("--rgb must be R,G,B with values 0..255")
                r, g, b = parts
            updated = replace(
                cur,
                mode=cur.mode if args.mode is None else args.mode,
                red=r,
                green=g,
                blue=b,
                brightness=cur.brightness if args.brightness is None else args.brightness,
                speed=cur.speed if args.speed is None else args.speed,
                color_mode=cur.color_mode if args.color_mode is None else args.color_mode,
                direction=cur.direction if args.direction is None else args.direction,
            )
            planned = client.set_led_effect(updated, verify=True, dry_run=args.dry_run)
            if args.dry_run:
                _print_dry_run_packets(planned)
            else:
                print(
                    f"Lighting updated and verified: mode={updated.mode} RGB=({updated.red},{updated.green},{updated.blue}) "
                    f"brightness={updated.brightness}/6 speed={updated.speed}/6"
                )
            print(f"Packet log: {log_path}")
            return 0

        if args.command == "restore":
            dump = load_backup(args.backup_file)
            planned = client.restore_config(dump, dry_run=args.dry_run)
            if args.dry_run:
                _print_dry_run_packets(planned)
            else:
                print(f"Restored configuration from {args.backup_file}.")
            print(f"Packet log: {log_path}")
            return 0

        if args.command == "profile":
            if args.profile_cmd == "save":
                dump = client.read_full_config()
                path = store.save_profile(args.name, dump)
                print(f"Saved profile {args.name!r} -> {path}")
                return 0
            if args.profile_cmd == "apply":
                planned = store.apply_profile(args.name, client, dry_run=args.dry_run)
                if args.dry_run:
                    _print_dry_run_packets(planned)
                else:
                    print(f"Applied profile {args.name!r}.")
                print(f"Packet log: {log_path}")
                return 0

        return 0
    finally:
        transport.close()


if __name__ == "__main__":
    raise SystemExit(main())
