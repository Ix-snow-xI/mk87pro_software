"""Phase 0 CLI: enumerate 0c45:fefe vendor interfaces and run read-only GET_DEVICE_INFO probe."""

from __future__ import annotations

import argparse
from datetime import datetime
from pathlib import Path
import sys
import time
from typing import Optional

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from src.configs import DEFAULT_BUNDLE_PATH, load_dongle_configs, match_dongle_config
from src.protocol import (
    DRIVER_USAGE_PAGES,
    KNOWN_PRODUCT_IDS,
    PRODUCT_ID,
    VENDOR_ID,
    DeviceInfo,
    PacketLogger,
    ProtocolClient,
    ProtocolTimeoutError,
    RealHidTransport,
    parse_report_sizes,
)


def enumerate_vendor_interfaces(vid: int = VENDOR_ID, pid: Optional[int] = None) -> list[dict]:
    import hid

    target_pids = (pid,) if pid is not None else KNOWN_PRODUCT_IDS
    pid_rank = {p: i for i, p in enumerate(target_pids)}
    devices = [
        d
        for d in hid.enumerate()
        if d.get("vendor_id") == vid
        and d.get("product_id") in pid_rank
        and (d.get("usage_page") or 0) >= 0xFF00
    ]
    devices.sort(
        key=lambda d: (
            pid_rank[d["product_id"]],
            0 if (d.get("usage_page") or 0) in DRIVER_USAGE_PAGES else 1,
            d["interface_number"] if d.get("interface_number") is not None and d["interface_number"] >= 0 else 0xFFFF,
            d.get("usage_page") or 0,
        )
    )
    return devices


def inspect_interface_sizes(path: bytes) -> tuple[Optional[int], Optional[int], bytes]:
    import hid

    dev = hid.device()
    try:
        dev.open_path(path)
        desc = bytes(dev.get_report_descriptor()) if hasattr(dev, "get_report_descriptor") else b""
        in_sz, out_sz = parse_report_sizes(desc)
        return in_sz, out_sz, desc
    finally:
        dev.close()


def format_device_info(info: DeviceInfo) -> str:
    work_modes = {0: "USB", 1: "Bluetooth", 2: "2.4G"}
    mode_label = work_modes.get(info.work_mode, f"unknown({info.work_mode})")
    lines = [
        "=== Decoded GET_DEVICE_INFO (0x10) ===",
        f"  VID:PID           : {info.vid:04x}:{info.pid:04x}",
        f"  Firmware version  : {info.version} (raw=0x{info.version_raw:04x})"
        + (f"  ext={info.external_version}" if info.external_version else ""),
        f"  Manufacturer / ID : {info.manufacturer} / {info.product}  (suffix: {info.config_key_suffix})",
        f"  Work mode         : {mode_label} ({info.work_mode})",
        f"  Battery / Charge  : {info.battery_level}% / status={info.charge_status}",
        f"  Profile           : {info.current_profile} (max={info.max_profile})",
        f"  ROM / Macro space : rom={info.rom_size}, macro={info.macro_space_size}B "
        f"(flag={info.macro_space_flag}, raw={info.macro_space_raw})",
        f"  Sensor / Axis     : sensor={info.sensor}, axisInfo={info.axis_info}, rtPrecision={info.rt_precision}",
        f"  Frame / Light ver : frame={info.frame_version}, lighting={info.lighting_version}, "
        f"fwStatus={info.firmware_status}",
        f"  TFT / GIF / LED   : tftFrames={info.tft_max_frames}, tftDir={info.tft_direction}, "
        f"tftByteOrder={info.tft_color_byte_order}, gifFrames={info.gif_max_frames}, "
        f"ledFrames={info.led_max_frames}",
        f"  Raw payload (48B) : {info.raw_payload.hex(' ')}",
    ]
    return "\n".join(lines)


def probe_once(
    dev_entry: dict,
    packet_size: int,
    logger: PacketLogger,
    timeout_ms: int,
    retries: int,
) -> tuple[Optional[DeviceInfo], list[bytes], Optional[str]]:
    transport: Optional[RealHidTransport] = None
    try:
        transport = RealHidTransport(dev_entry["path"], packet_size=packet_size)
        client = ProtocolClient(transport, logger=logger)
        info = client.get_device_info(timeout_ms=timeout_ms, max_retries=retries)
        return info, [], None
    except ProtocolTimeoutError as exc:
        return None, exc.unexpected_packets, str(exc)
    except Exception as exc:
        return None, [], f"HID error: {exc}"
    finally:
        if transport is not None:
            transport.close()


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Read-only Phase 0 probe for Ajazz / Nacodex MK87 Pro (0c45:fefe)")
    parser.add_argument("--vid", type=lambda x: int(x, 0), default=VENDOR_ID, help="USB VID (default 0x0c45)")
    parser.add_argument(
        "--pid",
        type=lambda x: int(x, 0),
        default=None,
        help="USB PID (default: scan both 0x8047 USB and 0xfefe 2.4G)",
    )
    parser.add_argument("--timeout-ms", type=int, default=1000, help="Reply timeout per attempt in ms (default 1000)")
    parser.add_argument("--retries", type=int, default=2, help="Retries per chunk (default 2)")
    parser.add_argument(
        "--all-sizes",
        action="store_true",
        help="Try both 32-byte and 64-byte packets on every vendor interface with Output reports",
    )
    parser.add_argument(
        "--wait-wake",
        type=float,
        default=0.0,
        help="Keep retrying GET_DEVICE_INFO for N seconds (tap a key to wake 2.4G keyboard)",
    )
    parser.add_argument(
        "--bundle",
        type=Path,
        default=DEFAULT_BUNDLE_PATH,
        help="Path to layout-classic-*.js for config matching",
    )
    parser.add_argument(
        "--log",
        type=Path,
        default=None,
        help="Packet log file path (default: logs/probe-<timestamp>.log)",
    )
    args = parser.parse_args(argv)

    log_path = args.log
    if log_path is None:
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        log_path = Path("logs") / f"probe-{stamp}.log"
    logger = PacketLogger(log_path=log_path)

    devs = enumerate_vendor_interfaces(args.vid, args.pid)
    pid_desc = f"0x{args.pid:04x}" if args.pid is not None else "0x8047/0xfefe"
    if not devs:
        print(f"No vendor HID interfaces found for {args.vid:04x}:{pid_desc}.")
        return 1

    print(f"Found {len(devs)} vendor interface(s) for {args.vid:04x}:{pid_desc}:")
    probe_targets: list[tuple[dict, list[int]]] = []
    for d in devs:
        in_sz, out_sz, desc = inspect_interface_sizes(d["path"])
        driver_match = "driver-match" if (d.get("usage_page") or 0) in DRIVER_USAGE_PAGES else "non-driver"
        print(
            f"  iface={d.get('interface_number', -1)} usage_page=0x{d.get('usage_page') or 0:04x} usage=0x{d.get('usage') or 0:02x} "
            f"[{driver_match}] in={in_sz}B out={out_sz}B prod={d.get('product_string', '')!r}"
        )
        if out_sz is None:
            print("    -> input-only, skipping write probe")
            continue
        sizes = [out_sz]
        if args.all_sizes:
            for s in (32, 64):
                if s not in sizes:
                    sizes.append(s)
        probe_targets.append((d, sizes))

    deadline = time.monotonic() + max(0.0, args.wait_wake)
    attempt_round = 0
    matched_info: Optional[DeviceInfo] = None
    matched_dev: Optional[dict] = None
    matched_size: Optional[int] = None

    while True:
        attempt_round += 1
        if args.wait_wake > 0:
            print(f"\n--- Probe round {attempt_round} (tap a key if keyboard is asleep) ---")
        for d, sizes in probe_targets:
            for sz in sizes:
                print(
                    f"\nProbing iface={d.get('interface_number', -1)} (0x{d.get('usage_page') or 0:04x}/0x{d.get('usage') or 0:02x}) "
                    f"pkt_size={sz}B ..."
                )
                info, unexpected, err = probe_once(
                    d,
                    packet_size=sz,
                    logger=logger,
                    timeout_ms=args.timeout_ms,
                    retries=args.retries,
                )
                if info is not None:
                    matched_info = info
                    matched_dev = d
                    matched_size = sz
                    break
                if unexpected:
                    print(f"  Received {len(unexpected)} non-0x55/0x10 packet(s); first: {unexpected[0].hex(' ')}")
                if err:
                    print(f"  {err}")
            if matched_info is not None:
                break

        if matched_info is not None or time.monotonic() >= deadline:
            break
        time.sleep(0.5)

    print(f"\nPacket log written to: {log_path}")

    if matched_info is None or matched_dev is None:
        print("\nNo interface replied with 55 10 (GET_DEVICE_INFO).")
        print("Possible causes:")
        print("  1. Keyboard is asleep on 2.4G, powered off, or switched to USB/BT.")
        print("     -> Tap a key on the keyboard and run: py -3.13 probe.py --wait-wake 15")
        print("  2. This dongle/firmware uses a different handshake or hub protocol.")
        print("     -> Capture the official web driver connect log in Chrome/Edge DevTools (Phase 1).")
        return 2

    print(
        f"\nSUCCESS on iface={matched_dev.get('interface_number', -1)} "
        f"(usage_page=0x{matched_dev.get('usage_page') or 0:04x}, pkt_size={matched_size}B)"
    )
    print(format_device_info(matched_info))

    found_pid = matched_dev["product_id"]
    configs = load_dongle_configs(args.bundle, vendor_id=args.vid, product_id=found_pid)
    cfg = match_dongle_config(
        configs,
        vendor_id=args.vid,
        product_id=found_pid,
        product_name=matched_dev.get("product_string", "2.4G Dongle"),
        manufacturer=matched_info.manufacturer,
        product=matched_info.product,
    )
    print("\n=== Matched Web Driver Config ===")
    if cfg is None:
        print(
            f"  No exact config found for {args.vid}-{found_pid}-"
            f"{matched_dev.get('product_string', '2.4G Dongle')}-{matched_info.config_key_suffix}.ts "
            f"(checked {len(configs)} bundle entries)."
        )
    else:
        print(f"  File       : {cfg.filename}")
        print(f"  Name       : {cfg.name}")
        print(f"  Connect    : {cfg.connect_type}")
        print(f"  Protocol   : {cfg.protocol}")
        print(f"  Keys       : {cfg.key_count}")
        print(f"  Routes     : {', '.join(cfg.routes)}")
        if cfg.image:
            print(f"  Image      : {cfg.image}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
