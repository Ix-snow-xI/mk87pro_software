"""Offline unit tests for the MK87 Pro protocol, layout, and backup layers."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
import tempfile
import unittest

from mk87pro.backup import diff_configs, load_backup, save_backup
from mk87pro.configs import DEFAULT_BUNDLE_PATH, load_dongle_configs, match_dongle_config
from mk87pro.layout import MK87_PRO_ROWS, SLOT_TO_KEYDEF, describe_key_slot, format_layout_table
from mk87pro.profiles import ProfileStore
from mk87pro.protocol import (
    Cmd,
    CustomLedEntry,
    FakeHidTransport,
    KeySlot,
    MacroAction,
    MacroEntry,
    PacketLogger,
    ProtocolClient,
    ProtocolTimeoutError,
    TftBulkEndpointInfo,
    TftUploadCancelled,
    build_request,
    build_tft_frame_table,
    build_tft_user_animation_packets,
    classify_async_packet,
    decode_device_info,
    decode_game_mode,
    encode_led_effect,
    encode_macros,
    encode_tft_datetime,
    format_bcd_version,
    parse_reply,
    parse_report_sizes,
    resolve_tft_status,
    rgb565_pixel,
    upload_tft_user_animation,
)


def _make_captured_device_info_payload() -> bytes:
    # Exact 48-byte payload from real 0c45:8047 WebHID capture (2026-12-07)
    return bytes.fromhex(
        "40 00 00 0c 45 0c 47 80 19 01 ff ff 01 00 12 00 "
        "00 64 02 00 00 00 8c 00 00 00 00 00 00 00 00 00 "
        "00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00"
    )


def _make_fake_keyboard_responder(packet_size: int = 64):
    chunk_cap = packet_size - 8
    dev_info = _make_captured_device_info_payload()
    game_mode = bytes.fromhex("00 00 00 05 02") + bytes(51)
    led_effect = bytes.fromhex("03 00 ff ff 00 00 00 00 00 06 03 00 00 00 00 00")

    key_buf = bytearray(512)
    for kd in SLOT_TO_KEYDEF.values():
        key_buf[kd.slot * 4 : kd.slot * 4 + 4] = bytes((2, 0, kd.default_hid, 0))
    # Volume knob consumer keys seen in capture (slots 13, 14)
    key_buf[13 * 4 : 13 * 4 + 4] = bytes((3, 0xE9, 0x00, 0x00))
    key_buf[14 * 4 : 14 * 4 + 4] = bytes((3, 0xEA, 0x00, 0x00))

    fn_buf = bytearray(key_buf)
    fn_buf[33 * 4 : 33 * 4 + 4] = bytes((13, 0, 0, 2))  # Fn+Q = BT1
    fn_buf[67 * 4 : 67 * 4 + 4] = bytes((13, 0, 0, 0x54))  # Fn+C = Screen Chinese
    fn_buf[68 * 4 : 68 * 4 + 4] = bytes((13, 0, 0, 0x55))  # Fn+V = Screen English
    fn_buf[83 * 4 : 83 * 4 + 4] = bytes((13, 0, 0, 1))  # Fn+Space = FactoryReset
    fn_buf[103 * 4 : 103 * 4 + 4] = bytes((13, 0, 0, 0x27))  # Fn+Ins = Screen Off/On
    fn_buf[104 * 4 : 104 * 4 + 4] = bytes((13, 0, 0, 0x3F))  # Fn+Home = GIF Mode
    fn_buf[107 * 4 : 107 * 4 + 4] = bytes((13, 0, 0, 0x8A))  # Fn+End = Under-Screen LED

    custom_led = bytearray(512)
    custom_led[0:4] = bytes((0, 0, 255, 255))

    # Macro 0 at offset 400 with 2 actions (A press + A release)
    macro_mem = bytearray(512)
    macro_mem[0:4] = (400).to_bytes(4, "little")
    macro_mem[400:404] = (4).to_bytes(2, "little") + b"\x00\x00"  # word_count=4 -> 2 actions
    macro_mem[404:408] = (15).to_bytes(2, "little") + bytes((4, 0xB0))  # press A, 15ms
    macro_mem[408:412] = (20).to_bytes(2, "little") + bytes((4, 0x30))  # release A, 20ms

    blocks = {
        Cmd.GET_DEVICE_INFO: bytearray(dev_info),
        Cmd.GET_GAME_MODE: bytearray(game_mode),
        Cmd.GET_KEY: bytearray(key_buf),
        Cmd.GET_FN_KEY: bytearray(fn_buf),
        Cmd.GET_DEFAULT_FN_KEY_MATRIX: bytearray(fn_buf),
        Cmd.GET_LED_EFFECT: bytearray(led_effect),
        Cmd.GET_CUSTOM_LED_DATA: bytearray(custom_led),
        Cmd.GET_MACRO: bytearray(macro_mem),
    }
    write_map = {
        Cmd.SET_GAME_MODE: Cmd.GET_GAME_MODE,
        Cmd.SET_KEY: Cmd.GET_KEY,
        Cmd.SET_FN_KEY: Cmd.GET_FN_KEY,
        Cmd.SET_LED_EFFECT: Cmd.GET_LED_EFFECT,
        Cmd.SET_CUSTOM_LED_DATA: Cmd.GET_CUSTOM_LED_DATA,
        Cmd.SET_MACRO: Cmd.GET_MACRO,
    }

    def responder(req: bytes) -> bytes:
        cmd = Cmd(req[1])
        length = req[2]
        addr = req[3] | (req[4] << 8)
        if cmd in write_map:
            dst = blocks[write_map[cmd]]
            if addr + length > len(dst):
                dst.extend(bytes(addr + length - len(dst)))
            dst[addr : addr + length] = req[8 : 8 + length]
            return bytes((0x55, cmd, length, req[3], req[4], req[5], req[6], req[7])) + bytes(chunk_cap)
        src = blocks[cmd]
        chunk = bytes(src[addr : addr + length]).ljust(chunk_cap, b"\x00")
        return bytes((0x55, cmd, length, req[3], req[4], req[5], req[6], req[7])) + chunk

    return responder


class TestProtocol(unittest.TestCase):
    def test_parse_report_sizes_from_real_descriptors(self) -> None:
        desc_32 = bytes.fromhex("0660ff0961a1010962150026ff007508952081020963150026ff00750895209102c0")
        self.assertEqual(parse_report_sizes(desc_32), (32, 32))

        desc_64 = bytes.fromhex("0659ff0961a1010962150026ff007508954081020963150026ff00750895409102c0")
        self.assertEqual(parse_report_sizes(desc_64), (64, 64))

        desc_in = bytes.fromhex("06ffff0901a10185050901150026ff0036b80b46b80b550d6513750895038102c0")
        self.assertEqual(parse_report_sizes(desc_in), (3, None))

    def test_build_request_and_parse_reply(self) -> None:
        pkt = build_request(Cmd.GET_DEVICE_INFO, length=24, addr=24, packet_size=32, is_last_packet=True)
        self.assertEqual(len(pkt), 32)
        self.assertEqual(pkt[:8], bytes([0xAA, 0x10, 24, 24, 0, 0, 1, 0]))

        reply_raw = bytes([0x55, 0x10, 24, 24, 0, 0, 1, 0]) + bytes(range(24))
        parsed = parse_reply(reply_raw)
        self.assertIsNotNone(parsed)
        assert parsed is not None
        self.assertEqual(parsed.cmd, Cmd.GET_DEVICE_INFO)
        self.assertEqual(parsed.addr, 24)
        self.assertEqual(parsed.data, bytes(range(24)))

    def test_get_device_info_chunked_32b_and_logged(self) -> None:
        transport = FakeHidTransport(packet_size=32, responder=_make_fake_keyboard_responder(32))
        logger = PacketLogger()
        client = ProtocolClient(transport, logger=logger)
        info = client.get_device_info(timeout_ms=50, max_retries=1)

        self.assertEqual(len(transport.sent), 2)
        self.assertEqual(transport.sent[0][:7], bytes([0xAA, 0x10, 24, 0, 0, 0, 0]))
        self.assertEqual(transport.sent[1][:7], bytes([0xAA, 0x10, 24, 24, 0, 0, 1]))
        self.assertEqual(info.vid, 0x0C45)
        self.assertEqual(info.pid, 0x8047)
        self.assertEqual(info.version, "1.19")
        self.assertEqual(info.manufacturer, 1)
        self.assertEqual(info.product, 18)
        self.assertEqual(info.battery_level, 100)
        self.assertFalse(info.is_magnetic)
        self.assertEqual(len(logger.entries), 4)

    def test_full_config_read_and_backup_round_trip(self) -> None:
        for pkt_size in (64, 32):
            transport = FakeHidTransport(packet_size=pkt_size, responder=_make_fake_keyboard_responder(pkt_size))
            client = ProtocolClient(transport)
            dump = client.read_full_config(timeout_ms=50)

            self.assertEqual(dump.device_info.version, "1.19")
            self.assertEqual(dump.game_mode.sleep_time, 5)
            self.assertEqual(dump.game_mode.key_delay, 2)
            self.assertEqual(dump.led_effect.mode, 3)
            self.assertEqual((dump.led_effect.red, dump.led_effect.green, dump.led_effect.blue), (0, 255, 255))
            self.assertEqual(dump.led_effect.brightness, 6)
            self.assertEqual(len(dump.macros), 1)
            self.assertEqual(dump.macros[0].macro_id, 0)
            self.assertEqual(len(dump.macros[0].actions), 2)
            self.assertTrue(dump.macros[0].actions[0].is_press)
            self.assertFalse(dump.macros[0].actions[1].is_press)
            self.assertEqual(describe_key_slot(*dump.key_matrix[13].as_tuple()), "Vol+")
            self.assertEqual(describe_key_slot(*dump.fn_key_matrix[33].as_tuple()), "BT1")

            with tempfile.TemporaryDirectory() as tmp:
                bak = Path(tmp) / "backup.json"
                save_backup(dump, bak)
                reloaded = load_backup(bak)
                self.assertEqual(diff_configs(dump, reloaded), [])

    def test_layout_has_87_keys_and_renders(self) -> None:
        self.assertEqual(sum(len(r) for r in MK87_PRO_ROWS), 87)
        self.assertEqual(len(SLOT_TO_KEYDEF), 87)
        transport = FakeHidTransport(packet_size=64, responder=_make_fake_keyboard_responder(64))
        dump = ProtocolClient(transport).read_full_config(timeout_ms=50)
        rendered = format_layout_table([s.as_tuple() for s in dump.key_matrix])
        self.assertIn("[Esc]", rendered)
        self.assertIn("[Space]", rendered)
        self.assertIn("Vol+", rendered)

    def test_retry_on_timeout_then_succeed(self) -> None:
        payload = _make_captured_device_info_payload()
        calls = {"n": 0}

        def flaky(req: bytes):
            calls["n"] += 1
            if calls["n"] == 1:
                return None
            addr = req[3] | (req[4] << 8)
            length = req[2]
            return bytes([0x55, req[1], length, req[3], req[4], 0, req[6], 0]) + payload[addr : addr + length].ljust(
                56, b"\x00"
            )

        transport = FakeHidTransport(packet_size=64, responder=flaky)
        info = ProtocolClient(transport).get_device_info(timeout_ms=20, max_retries=2)
        self.assertEqual(calls["n"], 2)
        self.assertEqual(info.product, 18)

    def test_timeout_records_unexpected_packets(self) -> None:
        weird = bytes.fromhex("0f010111") + bytes(60)
        transport = FakeHidTransport(packet_size=64, responder=lambda _: weird)
        with self.assertRaises(ProtocolTimeoutError) as ctx:
            ProtocolClient(transport).get_device_info(timeout_ms=10, max_retries=1)
        self.assertEqual(len(ctx.exception.unexpected_packets), 2)

    def test_bcd_version_and_bundle_config_lookup(self) -> None:
        self.assertEqual(format_bcd_version(0x0119), "1.19")
        self.assertEqual(format_bcd_version(0x0042), "0.42")
        if DEFAULT_BUNDLE_PATH.exists():
            usb_cfgs = load_dongle_configs(DEFAULT_BUNDLE_PATH, vendor_id=0x0C45, product_id=0x8047)
            matched_usb = match_dongle_config(usb_cfgs, 0x0C45, 0x8047, "AJAZZ KEYBOARD", 1, 18)
            self.assertIsNotNone(matched_usb)
            assert matched_usb is not None
            self.assertEqual(matched_usb.filename, "3141-32839-AJAZZ KEYBOARD.ts")
            self.assertEqual(matched_usb.key_count, 87)

            dongle_cfgs = load_dongle_configs(DEFAULT_BUNDLE_PATH, vendor_id=0x0C45, product_id=0xFEFE)
            matched_24g = match_dongle_config(dongle_cfgs, 0x0C45, 0xFEFE, "2.4G Dongle", 1, 18)
            self.assertIsNotNone(matched_24g)
            assert matched_24g is not None
            self.assertEqual(matched_24g.filename, "3141-65278-2.4G Dongle-1-18.ts")
            self.assertEqual(matched_24g.key_count, 87)

    def test_forbidden_commands_blocked(self) -> None:
        transport = FakeHidTransport(packet_size=64, responder=_make_fake_keyboard_responder(64))
        client = ProtocolClient(transport)
        for bad in (0x0F, 0x4F, 0x80, 0x82, 0x86):
            with self.assertRaises(PermissionError):
                client.send_command(bad, content_size=8)
        with self.assertRaises(ValueError):
            client.send_command(0x77, content_size=8)
        self.assertEqual(transport.sent, [])

    def test_dry_run_sends_zero_write_packets(self) -> None:
        transport = FakeHidTransport(packet_size=64, responder=_make_fake_keyboard_responder(64))
        client = ProtocolClient(transport, dry_run=True)
        planned = client.set_single_key(102, KeySlot(2, 0, 104, 0), verify=True)
        self.assertEqual(len(planned), 10)  # 512B across 9x56B + 1x8B chunks
        # Only GET_KEY (0x12) reads should have touched transport; zero SET_KEY (0x22) writes!
        self.assertTrue(all(pkt[1] == Cmd.GET_KEY for pkt in transport.sent))

    def test_write_round_trips_key_led_macro_fn_profile(self) -> None:
        transport = FakeHidTransport(packet_size=64, responder=_make_fake_keyboard_responder(64))
        client = ProtocolClient(transport)

        # Single key remap + verify
        client.set_single_key(102, KeySlot(2, 0, 104, 0), verify=True)
        slots, _ = client.get_key_matrix()
        self.assertEqual(slots[102], KeySlot(2, 0, 104, 0))
        self.assertEqual(slots[13], KeySlot(3, 0xE9, 0, 0))  # knob preserved

        # Single Fn key remap + verify
        client.set_single_fn_key(102, KeySlot(3, 0xCD, 0, 0), verify=True)
        fn_slots, _ = client.get_fn_key_matrix()
        self.assertEqual(fn_slots[102], KeySlot(3, 0xCD, 0, 0))

        # Lighting write + marker verification
        cur_led = client.get_led_effect()
        new_led = replace(cur_led, mode=1, red=255, green=64, blue=0, brightness=4, speed=5)
        enc = encode_led_effect(new_led)
        self.assertEqual((enc[4], enc[14], enc[15]), (0xFF, 0xAA, 0x55))
        client.set_led_effect(new_led, verify=True)

        # Custom per-key LED write
        cled = [CustomLedEntry(i, 10, 20, 30) if i == 0 else CustomLedEntry(i, 0, 0, 0) for i in range(128)]
        client.set_custom_led_data(cled)
        rb_cled, _ = client.get_custom_led_data()
        self.assertEqual((rb_cled[0].red, rb_cled[0].green, rb_cled[0].blue), (10, 20, 30))

        # Macro write + read back
        m_list = [
            MacroEntry(
                macro_id=2,
                offset=400,
                actions=[
                    MacroAction(True, 3, 4, 12),
                    MacroAction(False, 3, 4, 18),
                    MacroAction(True, 1, 1, 25),
                    MacroAction(False, 1, 1, 10),
                ],
            )
        ]
        idx_b, body_b = encode_macros(m_list)
        self.assertEqual(len(idx_b), 400)
        self.assertEqual(len(body_b), 4 + 4 * 4)
        client.set_macros(m_list)
        rb_macros, _ = client.get_macros()
        self.assertEqual(len(rb_macros), 1)
        self.assertEqual(rb_macros[0].macro_id, 2)
        self.assertEqual(len(rb_macros[0].actions), 4)
        self.assertEqual(rb_macros[0].actions[2].action_type, 1)

        # Software profile save & apply round-trip
        with tempfile.TemporaryDirectory() as tmp:
            store = ProfileStore(Path(tmp))
            snap = client.read_full_config()
            store.save_profile("Gaming", snap)
            self.assertEqual([p.name for p in store.list_profiles()], ["Gaming"])
            dry_pkts = store.apply_profile("Gaming", client, dry_run=True)
            self.assertGreater(len(dry_pkts), 20)
            store.apply_profile("Gaming", client, dry_run=False)
            self.assertEqual(diff_configs(snap, client.read_full_config()), [])

    def test_async_24g_packet_classification(self) -> None:
        self.assertEqual(classify_async_packet(bytes([0x55, 0xFC, 0x04])), "24g_disconnect")
        self.assertEqual(classify_async_packet(bytes([0x55, 0xFC, 0x05])), "device_reset")
        self.assertEqual(classify_async_packet(bytes([0x55, 0xFC, 0x06])), "24g_sleep")
        self.assertEqual(classify_async_packet(bytes([0xA6, 0xFF, 0x01])), "24g_wake")
        self.assertIsNone(classify_async_packet(bytes([0x55, 0x10, 0x30])))

    def test_tft_read_only_status_and_descriptor_4104(self) -> None:
        # 2-byte Report Count (0x96 0x08 0x10 = 4104 bytes) on usage page 0xFF67
        desc_4104 = bytes.fromhex(
            "0667ff0961a101"
            "0962150026ff00750895408102"
            "0963150026ff0075089608109102c0"
        )
        self.assertEqual(parse_report_sizes(desc_4104), (64, 4104))

        transport = FakeHidTransport(packet_size=64, responder=_make_fake_keyboard_responder(64))
        client = ProtocolClient(transport)
        ep = TftBulkEndpointInfo(
            vendor_id=0x0C45,
            product_id=0x8047,
            interface_number=3,
            usage_page=0xFF67,
            usage=0x61,
            input_report_bytes=64,
            output_report_bytes=4104,
            chunk_payload_bytes=4096,
            product_string="AJAZZ KEYBOARD",
            descriptor_hex=desc_4104.hex(),
        )
        tft = client.get_tft_status(bulk_endpoint=ep, timeout_ms=50)
        self.assertTrue(tft.present)
        self.assertEqual((tft.width, tft.height), (240, 135))
        self.assertEqual(tft.bytes_per_frame, 64_800)
        self.assertEqual(tft.max_frames, 140)
        self.assertEqual(tft.max_stream_bytes, 256 + 140 * 64_800)
        self.assertEqual(tft.pixel_format, "rgb565_le")
        self.assertEqual(tft.color_byte_order, 0)
        self.assertEqual(tft.tft_direction, 0)
        self.assertEqual(tft.display_time, 0)
        self.assertFalse(tft.can_read_pixels)
        self.assertEqual([b.func_id for b in tft.fn_screen_bindings], [84, 85, 39, 63, 138])
        # Verify strictly read-only commands were sent (0x10, 0x11, 0x16)
        self.assertTrue(all(pkt[1] in (Cmd.GET_DEVICE_INFO, Cmd.GET_GAME_MODE, Cmd.GET_FN_KEY) for pkt in transport.sent))

        # Verify portrait swap (tftDirection=1, tftColorByteOrder=1) and absent screen (tftDirection=255)
        raw_portrait = bytearray(_make_captured_device_info_payload())
        raw_portrait[28] = 1
        raw_portrait[35] = 1
        gm = decode_game_mode(bytes.fromhex("00 00 00 05 02 00 00 0a") + bytes(48))
        st_p = resolve_tft_status(decode_device_info(bytes(raw_portrait)), gm, [])
        self.assertTrue(st_p.present)
        self.assertEqual((st_p.width, st_p.height), (135, 240))
        self.assertEqual(st_p.pixel_format, "rgb565_be")
        self.assertEqual(st_p.display_time, 10)

        raw_none = bytearray(_make_captured_device_info_payload())
        raw_none[28] = 0xFF
        st_none = resolve_tft_status(decode_device_info(bytes(raw_none)), gm, [])
        self.assertFalse(st_none.present)
        self.assertEqual((st_none.width, st_none.height, st_none.max_stream_bytes), (0, 0, 0))

        if DEFAULT_BUNDLE_PATH.exists():
            for pid, prod_str, has_route in ((0x8047, "AJAZZ KEYBOARD", True), (0xFEFE, "2.4G Dongle", False)):
                cfgs = load_dongle_configs(DEFAULT_BUNDLE_PATH, vendor_id=0x0C45, product_id=pid)
                matched = match_dongle_config(cfgs, 0x0C45, pid, prod_str, 1, 18)
                assert matched is not None and matched.tft_config is not None
                self.assertEqual(matched.tft_config.name, "AK980_PRO")
                self.assertEqual(matched.tft_config.localforage_key, "w240h135")
                self.assertEqual((matched.tft_config.width, matched.tft_config.height), (240, 135))
                self.assertEqual("tft" in matched.routes, has_route)

    def test_tft_upload_packets_dry_run_ack_and_timeout(self) -> None:
        from datetime import datetime

        # Verified solid colour (0, 66, 65) = 0x0208 -> little-endian "08 02"
        px = rgb565_pixel(0, 66, 65)
        self.assertEqual(px, b"\x08\x02")
        self.assertEqual(rgb565_pixel(0, 66, 65, big_endian=True), b"\x02\x08")

        tbl = build_tft_frame_table([0])
        self.assertEqual(len(tbl), 256)
        self.assertEqual(tbl[:4], b"\x01\x00\xff\xff")
        self.assertTrue(all(b == 0xFF for b in tbl[2:]))

        payload = tbl + px * (240 * 135)
        self.assertEqual(len(payload), 65_056)
        packets = build_tft_user_animation_packets(payload)
        self.assertEqual(len(packets), 16)
        self.assertTrue(all(len(p) == 4104 for p in packets))
        self.assertEqual(packets[0][:16], bytes.fromhex("aa 50 00 00 10 00 50 06 01 00 ff ff ff ff ff ff"))
        self.assertEqual(packets[1][:16], bytes.fromhex("aa 50 01 00 10 00 50 06 08 02 08 02 08 02 08 02"))
        self.assertEqual(packets[15][:8], bytes.fromhex("aa 50 0f 00 10 00 50 06"))
        # Last packet has 3616 payload bytes + 480 zero-pad bytes
        self.assertEqual(packets[15][-480:], bytes(480))

        # Dry-run sends 0 packets
        dry_transport = FakeHidTransport(packet_size=4104)
        dry_logger = PacketLogger()
        planned = upload_tft_user_animation(dry_transport, payload, logger=dry_logger, dry_run=True)
        self.assertEqual(len(planned), 16)
        self.assertEqual(dry_transport.sent, [])
        self.assertEqual(len(dry_logger.entries), 16)
        self.assertTrue(all(e.direction == "DRY_TX" for e in dry_logger.entries))

        # Real send with 55 41 ACKs
        def ack_responder(req: bytes) -> bytes:
            return bytes((0x55, 0x41, req[2], req[3], req[4], req[5], 0, 0)) + bytes(56)

        ok_transport = FakeHidTransport(packet_size=4104, responder=ack_responder)
        progress_steps: list[tuple[int, int]] = []
        with tempfile.TemporaryDirectory() as tmp:
            log_file = Path(tmp) / "tft.log"
            ok_logger = PacketLogger(log_path=log_file)
            upload_tft_user_animation(
                ok_transport,
                payload,
                logger=ok_logger,
                timeout_ms=50,
                max_retries=1,
                dry_run=False,
                on_progress=lambda cur, tot: progress_steps.append((cur, tot)),
            )
            log_text = log_file.read_text(encoding="utf-8")
            self.assertIn("(4104B) aa 50 00 00 10 00 50 06", log_text)
            self.assertIn("(64B) 55 41", log_text)

        self.assertEqual(len(ok_transport.sent), 16)
        self.assertEqual(progress_steps[-1], (16, 16))

        # Missing ACK stops immediately after retries (never loops forever)
        no_ack_transport = FakeHidTransport(packet_size=4104, responder=lambda _: None)
        with self.assertRaises(ProtocolTimeoutError):
            upload_tft_user_animation(no_ack_transport, payload, timeout_ms=10, max_retries=1, dry_run=False)
        self.assertEqual(len(no_ack_transport.sent), 2)

        # Cancel mid-stream stops before sending remaining packets
        cancel_transport = FakeHidTransport(packet_size=4104, responder=ack_responder)
        with self.assertRaises(TftUploadCancelled):
            upload_tft_user_animation(
                cancel_transport,
                payload,
                timeout_ms=10,
                dry_run=False,
                cancel_check=lambda: len(cancel_transport.sent) >= 2,
            )
        self.assertEqual(len(cancel_transport.sent), 2)

        # Clock sync payload (Sun=0..Sat=6)
        # 2026-12-07 is Monday -> weekday_sun0 = 1
        clk = encode_tft_datetime(datetime(2026, 12, 7, 14, 30, 5))
        self.assertEqual(clk, bytes((0x5A, 0x01, 0x5A, 26, 12, 7, 14, 30, 5, 1)))


if __name__ == "__main__":
    unittest.main()
