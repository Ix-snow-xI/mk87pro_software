"""Release verification tests: recorded-packet fake device, frame table, 1-frame/3-frame GIF packets, guard, and safe loader."""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from PIL import Image
from PySide6.QtWidgets import QApplication

from src.devices import UntestedDeviceError, find_device_profile, load_device_profiles
from src.guard import ALLOWED_TFT_COMMANDS, REQ_HEADER, guard
from src.protocol import (
    RESP_HEADER,
    TFT_BULK_REPORT_SIZE,
    Cmd,
    ProtocolClient,
    build_tft_frame_table,
    build_tft_user_animation_packets,
    find_driver_interfaces,
    open_tft_bulk_transport,
    upload_tft_user_animation,
)
from src.ui.tft_widget import qimage_to_rgb565_le, safe_read_image_frames


class RecordedPacketFakeDevice:
    """Fake HID device that replays recorded (expected_tx_prefix -> recorded_rx) packets."""

    def __init__(self, packet_size: int, recorded_replies: list[bytes]) -> None:
        self.packet_size = packet_size
        self._replies = list(recorded_replies)
        self._rx_queue: list[bytes] = []
        self.sent: list[bytes] = []
        self.closed = False

    def write_report(self, report: bytes) -> int:
        safe = guard(
            report,
            expected_length=self.packet_size,
            allowed_cmds=ALLOWED_TFT_COMMANDS,
        )
        self.sent.append(safe)
        if self._replies:
            self._rx_queue.append(self._replies.pop(0))
        return len(safe) + 1

    def read_report(self, timeout_ms: int) -> bytes | None:
        if not self._rx_queue:
            return None
        return self._rx_queue.pop(0)

    def drain(self) -> list[bytes]:
        return []

    def close(self) -> None:
        self.closed = True


class TestReleaseRequirements(unittest.TestCase):
    def test_devices_json_and_unknown_device_refusal(self) -> None:
        profiles = load_device_profiles()
        self.assertGreaterEqual(len(profiles), 1)
        mk87 = find_device_profile(0x0C45, 0x8047, profiles)
        self.assertIsNotNone(mk87)
        assert mk87 is not None
        self.assertEqual((mk87.screen_width, mk87.screen_height), (240, 135))
        self.assertEqual(mk87.color_byte_order, "little")
        self.assertTrue(mk87.tested)
        self.assertTrue(mk87.tft_upload_allowed)

        dongle = find_device_profile(0x0C45, 0xFEFE, profiles)
        self.assertIsNotNone(dongle)
        assert dongle is not None
        self.assertTrue(dongle.is_dongle)
        self.assertFalse(dongle.tft_upload_allowed)

        # 2.4G dongle stays blocked for TFT uploads
        with self.assertRaises(PermissionError):
            open_tft_bulk_transport(0x0C45, 0xFEFE)

        # Unknown 0c45:* device is refused by default when allow_untested=False
        from unittest.mock import patch

        fake_enum = [
            {
                "path": b"untested-kbd",
                "vendor_id": 0x0C45,
                "product_id": 0x9999,
                "usage_page": 0xFF68,
                "interface_number": 2,
                "product_string": "Unknown AJAZZ",
            }
        ]
        with patch("hid.enumerate", return_value=fake_enum):
            with self.assertRaises(UntestedDeviceError):
                find_driver_interfaces(allow_untested=False)
            allowed = find_driver_interfaces(allow_untested=True)
            self.assertEqual(len(allowed), 1)

    def test_frame_table_and_single_frame_16_packets(self) -> None:
        tbl_1 = build_tft_frame_table([0])
        self.assertEqual(len(tbl_1), 256)
        self.assertEqual(tbl_1[:4], bytes.fromhex("01 00 ff ff"))
        self.assertEqual(tbl_1[4:], bytes([0xFF]) * 252)

        tbl_3 = build_tft_frame_table([10, 20, 30])
        self.assertEqual(tbl_3[:8], bytes.fromhex("03 32 64 00 ff ff ff ff"))

        payload_1 = tbl_1 + (b"\x00\x00" * (240 * 135))
        packets = build_tft_user_animation_packets(payload_1)
        self.assertEqual(len(packets), 16)
        self.assertTrue(all(len(p) == TFT_BULK_REPORT_SIZE for p in packets))
        self.assertEqual(packets[0][:12], bytes.fromhex("aa 50 00 00 10 00 50 06 01 00 ff ff"))

    def test_three_frame_gif_48_packets_and_fake_device_replay(self) -> None:
        _app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as tmp:
            gif_path = Path(tmp) / "test3.gif"
            imgs = [
                Image.new("RGB", (240, 135), (255, 0, 0)),
                Image.new("RGB", (240, 135), (0, 255, 0)),
                Image.new("RGB", (240, 135), (0, 0, 255)),
            ]
            imgs[0].save(
                gif_path,
                save_all=True,
                append_images=imgs[1:],
                duration=[100, 200, 300],
                loop=0,
            )
            frames, exceeded = safe_read_image_frames(gif_path, max_frames=140)
            self.assertIsNone(exceeded)
            self.assertEqual(len(frames), 3)

            delays = [d for _, d in frames]
            self.assertEqual(delays, [10, 20, 30])
            payload = build_tft_frame_table(delays) + b"".join(
                qimage_to_rgb565_le(img, big_endian=False) for img, _ in frames
            )
            packets = build_tft_user_animation_packets(payload)
            self.assertEqual(len(packets), 48)
            self.assertEqual(
                packets[0][:16],
                bytes.fromhex("aa 50 00 00 30 00 50 06 03 32 64 00 ff ff ff ff"),
            )

            ack = bytes([RESP_HEADER, Cmd.SET_LED_USER_ANIMATION]) + bytes(62)
            fake_dev = RecordedPacketFakeDevice(
                packet_size=TFT_BULK_REPORT_SIZE,
                recorded_replies=[ack] * 48,
            )
            sent = upload_tft_user_animation(fake_dev, payload, timeout_ms=50, max_retries=0)
            self.assertEqual(len(sent), 48)
            self.assertEqual(len(fake_dev.sent), 48)
            self.assertEqual(fake_dev.sent[0][:16], packets[0][:16])

    def test_recorded_get_device_info_replay(self) -> None:
        recorded_info = (
            bytes.fromhex("55 10 30 00 00 00 01 00")
            + bytes.fromhex(
                "40 00 00 0c 45 0c 47 80 19 01 ff ff 01 00 12 00 "
                "00 64 02 00 00 00 8c 00 00 00 00 00 00 00 00 00 "
                "00 00 00 00 ff ff"
            )
            + bytes(10)
        )
        fake_dev = RecordedPacketFakeDevice(packet_size=64, recorded_replies=[recorded_info])
        client = ProtocolClient(fake_dev)
        info = client.get_device_info(timeout_ms=50, max_retries=0)
        self.assertEqual(info.vid, 0x0C45)
        self.assertEqual(info.pid, 0x8047)
        self.assertEqual(info.tft_max_frames, 140)
        self.assertEqual(info.tft_color_byte_order, 0)

    def test_guard_rejects_forbidden_and_safe_loader_rejects_oversize(self) -> None:
        for cmd in (0x0F, 0x4F, 0x80, 0x99, 0xFF):
            with self.assertRaises(PermissionError):
                guard(bytes([REQ_HEADER, cmd]) + bytes(30), expected_length=32)

        with self.assertRaises(ValueError):
            guard(bytes([0x55, 0x10]) + bytes(30), expected_length=32)

        with tempfile.TemporaryDirectory() as tmp:
            big_file = Path(tmp) / "oversize.png"
            big_file.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * (25 * 1024 * 1024 + 1))
            with self.assertRaises(ValueError):
                safe_read_image_frames(big_file)

    def test_cross_platform_hid_macos_negative_interface_and_path_match(self) -> None:
        from unittest.mock import patch
        import sys
        from src.devices import _resolve_default_devices_dir

        desc_4104 = bytes.fromhex(
            "0667ff0901a101"
            "0961150026ff00750895408102"
            "0963150026ff0075089608109102c0"
        )
        desc_64 = bytes.fromhex(
            "0667ff0901a101"
            "0961150026ff00750895408102"
            "0963150026ff00750895409102c0"
        )
        fake_enum = [
            {
                "path": b"IOService:/wrong-ff67",
                "vendor_id": 0x0C45,
                "product_id": 0x8047,
                "usage_page": 0xFF67,
                "usage": 0x01,
                "interface_number": -1,
                "product_string": "MK87 Pro",
            },
            {
                "path": b"IOService:/bulk-ff67-4104",
                "vendor_id": 0x0C45,
                "product_id": 0x8047,
                "usage_page": 0xFF67,
                "usage": 0x61,
                "interface_number": -1,
                "product_string": "MK87 Pro",
            },
            {
                "path": b"IOService:/drv-ff68",
                "vendor_id": 0x0C45,
                "product_id": 0x8047,
                "usage_page": 0xFF68,
                "usage": 0x01,
                "interface_number": -1,
                "product_string": "MK87 Pro",
            },
        ]

        class _FakeRawHidDevice:
            def __init__(self) -> None:
                self.opened_path: bytes = b""

            def open_path(self, path: bytes) -> None:
                self.opened_path = path

            def set_nonblocking(self, _nb: bool) -> None:
                pass

            def get_report_descriptor(self) -> bytes:
                return desc_4104 if self.opened_path == b"IOService:/bulk-ff67-4104" else desc_64

            def close(self) -> None:
                pass

        with patch("hid.enumerate", return_value=fake_enum), patch("hid.device", side_effect=_FakeRawHidDevice):
            drivers = find_driver_interfaces()
            self.assertEqual(len(drivers), 1)
            self.assertEqual(drivers[0]["path"], b"IOService:/drv-ff68")

            transport, ep = open_tft_bulk_transport(0x0C45, 0x8047)
            try:
                self.assertEqual(ep.interface_number, -1)
                self.assertEqual(ep.path, b"IOService:/bulk-ff67-4104")
                self.assertEqual(transport.packet_size, 4104)
                self.assertEqual(transport.interface_number, -1)
            finally:
                transport.close()

        # Verify _MEIPASS bundled devices/ resolution for PyInstaller
        with tempfile.TemporaryDirectory() as tmp:
            bundled = Path(tmp) / "devices"
            bundled.mkdir()
            with patch.object(sys, "_MEIPASS", tmp, create=True):
                self.assertEqual(_resolve_default_devices_dir(), bundled)


if __name__ == "__main__":
    unittest.main()
