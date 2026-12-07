"""Security regression tests covering all 7 project security requirements."""

from __future__ import annotations

import ast
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import warnings

from src.backup import validate_backup_dict
from src.protocol import (
    DONGLE_PRODUCT_ID,
    DRIVER_USAGE_PAGES,
    FakeHidTransport,
    MAX_RETRIES,
    REQ_HEADER,
    RESP_HEADER,
    RealHidTransport,
    TFT_BULK_REPORT_SIZE,
    TFT_BULK_USAGE_PAGE,
    USB_PRODUCT_ID,
    VENDOR_ID,
    Cmd,
    ProtocolTimeoutError,
    build_tft_frame_table,
    guard,
    upload_tft_user_animation,
    verify_hid_identity,
)


class TestSecurityRequirements(unittest.TestCase):
    def test_guard_blocks_bad_header_length_and_commands(self) -> None:
        valid_32 = bytes([REQ_HEADER, Cmd.GET_DEVICE_INFO]) + bytes(30)
        self.assertEqual(guard(valid_32, expected_length=32), valid_32)

        valid_tft = bytes([REQ_HEADER, Cmd.SET_TFT_USER_ANIMATION]) + bytes(TFT_BULK_REPORT_SIZE - 2)
        self.assertEqual(guard(valid_tft, expected_length=TFT_BULK_REPORT_SIZE), valid_tft)

        # Bad header
        with self.assertRaises(ValueError):
            guard(bytes([0x55, Cmd.GET_DEVICE_INFO]) + bytes(30), expected_length=32)

        # Bad length
        with self.assertRaises(ValueError):
            guard(bytes([REQ_HEADER, Cmd.GET_DEVICE_INFO]) + bytes(5))
        with self.assertRaises(ValueError):
            guard(valid_32, expected_length=64)

        # Forbidden commands: 0x0F, 0x4F, and anything >= 0x80
        for bad in (0x0F, 0x4F, 0x80, 0x81, 0x90, 0xFF):
            pkt = bytes([REQ_HEADER, bad]) + bytes(30)
            with self.assertRaises(PermissionError):
                guard(pkt, expected_length=32)

        # Unlisted / unverified commands (including 0x41 which is RX ACK only)
        for unlisted in (0x01, 0x41, 0x4D, 0x51):
            pkt = bytes([REQ_HEADER, unlisted]) + bytes(30)
            with self.assertRaises(ValueError):
                guard(pkt, expected_length=32)

        # Transport enforces guard() on write_report
        t = FakeHidTransport(packet_size=32)
        with self.assertRaises(PermissionError):
            t.write_report(bytes([REQ_HEADER, 0x0F]) + bytes(30))

    def test_tft_upload_requires_55_41_and_caps_retries(self) -> None:
        payload = build_tft_frame_table([0]) + b"\x00\x00" * (240 * 135)
        with self.assertRaises(ValueError):
            upload_tft_user_animation(
                FakeHidTransport(packet_size=TFT_BULK_REPORT_SIZE),
                payload,
                max_retries=MAX_RETRIES + 1,
            )

        # Different reply (55 50 instead of 55 41) must fail
        bad_transport = FakeHidTransport(
            packet_size=TFT_BULK_REPORT_SIZE,
            responder=lambda _req: bytes([RESP_HEADER, 0x50]) + bytes(62),
        )
        with self.assertRaises(ProtocolTimeoutError):
            upload_tft_user_animation(bad_transport, payload, timeout_ms=50, max_retries=1)

    def test_hid_vid_pid_and_interface_checked_before_opening(self) -> None:
        verify_hid_identity(VENDOR_ID, USB_PRODUCT_ID, TFT_BULK_USAGE_PAGE)
        with self.assertRaises(PermissionError):
            verify_hid_identity(VENDOR_ID, DONGLE_PRODUCT_ID, DRIVER_USAGE_PAGES[0])
        verify_hid_identity(
            VENDOR_ID,
            DONGLE_PRODUCT_ID,
            DRIVER_USAGE_PAGES[0],
            allowed_pids=(USB_PRODUCT_ID, DONGLE_PRODUCT_ID),
        )

        with self.assertRaises(PermissionError):
            verify_hid_identity(0x1234, USB_PRODUCT_ID, TFT_BULK_USAGE_PAGE)
        with self.assertRaises(PermissionError):
            verify_hid_identity(VENDOR_ID, 0x9999, TFT_BULK_USAGE_PAGE)
        with self.assertRaises(PermissionError):
            verify_hid_identity(VENDOR_ID, USB_PRODUCT_ID, 0x0001)

        fake_enum = [
            {
                "path": b"bad-dev",
                "vendor_id": 0x1234,
                "product_id": USB_PRODUCT_ID,
                "usage_page": TFT_BULK_USAGE_PAGE,
                "interface_number": 0,
            }
        ]
        with patch("hid.enumerate", return_value=fake_enum):
            with self.assertRaises(PermissionError):
                RealHidTransport(b"bad-dev")

    def test_safe_image_loader_limits_and_gif_stop(self) -> None:
        from PySide6.QtGui import QImage
        from PySide6.QtWidgets import QApplication
        from src.ui.tft_widget import safe_read_image_frames
        from tests.test_ui import TestDesktopUI

        _app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)

            # Disallowed format (SVG)
            svg = tmp_dir / "bad.svg"
            svg.write_text('<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"></svg>', encoding="utf-8")
            with self.assertRaises(ValueError):
                safe_read_image_frames(svg)

            # Over 25 MB file size
            big = tmp_dir / "big.png"
            big.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * (25 * 1024 * 1024 + 1))
            with self.assertRaises(ValueError):
                safe_read_image_frames(big)

            # Over 40M pixels (10000 x 5000 = 50M) via Pillow Image.DecompressionBombError
            png = tmp_dir / "ok.png"
            QImage(8, 8, QImage.Format.Format_RGB888).save(str(png))
            from PIL import Image

            with patch.object(Image.Image, "size", new_callable=lambda: property(lambda self: (10000, 5000))):
                with self.assertRaises((ValueError, Image.DecompressionBombWarning)):
                    safe_read_image_frames(png)

            # Decompression-bomb warning treated as error
            def _warn_bomb(*_a, **_kw):
                warnings.warn("bomb", Image.DecompressionBombWarning)
                raise AssertionError("should have raised on warning")

            with patch("PIL.Image.open", side_effect=_warn_bomb):
                with self.assertRaises(Image.DecompressionBombWarning):
                    safe_read_image_frames(png)

            # Stop reading GIF frames at tftMaxFrames=2
            gif = tmp_dir / "five.gif"
            TestDesktopUI()._make_test_gif(gif, [5, 5, 5, 5, 5], width=4, height=4)
            frames, exceeded = safe_read_image_frames(gif, max_frames=2)
            self.assertEqual(len(frames), 2)
            self.assertEqual(exceeded, 5)

    def test_last_screen_save_validate_and_restore_button(self) -> None:
        from PySide6.QtWidgets import QApplication
        from src.ui.main_window import MainWindow
        from src.ui.tft_widget import load_last_tft_payload

        app = QApplication.instance() or QApplication([])
        win = MainWindow(demo_mode=True, auto_connect=False)
        try:
            with tempfile.TemporaryDirectory() as tmp:
                last_path = Path(tmp) / "last_tft_screen.json"
                win.tft_editor._last_screen_path = last_path
                win.tft_editor._update_restore_button()
                self.assertFalse(win.tft_editor.btn_restore_last.isEnabled())

                # Upload in demo mode -> saves last_tft_screen.json and enables button
                win.tft_editor.start_upload()
                if win.tft_editor._worker is not None:
                    win.tft_editor._worker.wait(5000)
                app.processEvents()
                self.assertTrue(last_path.is_file())
                self.assertTrue(win.tft_editor.btn_restore_last.isEnabled())
                saved_payload = load_last_tft_payload(last_path)
                self.assertEqual(saved_payload, win.tft_editor.build_current_payload())

                # Restore Last Screen button re-uploads the saved payload
                win.tft_editor.restore_last_screen()
                if win.tft_editor._worker is not None:
                    win.tft_editor._worker.wait(5000)
                app.processEvents()
                self.assertIn("Upload complete", win.tft_editor.lbl_status.text())

                # Tampered JSON is rejected
                last_path.write_text('{"schema_version": 1, "frame_count": 1, "byte_length": 10}', encoding="utf-8")
                with self.assertRaises(ValueError):
                    load_last_tft_payload(last_path)
        finally:
            win.close()
            app.processEvents()

    def test_backup_json_validation_rejects_malformed_data(self) -> None:
        with self.assertRaises(ValueError):
            validate_backup_dict({"schema_version": 999})
        with self.assertRaises(ValueError):
            validate_backup_dict({"schema_version": 1, "device_info": {"raw_hex": "not-hex"}})

    def test_no_banned_imports_or_calls_in_package(self) -> None:
        banned_modules = {"subprocess", "pickle", "urllib", "requests", "socket", "http", "ftplib", "telnetlib"}
        banned_calls = {"eval", "exec"}
        pkg_root = Path(__file__).resolve().parent.parent / "src"
        for py_file in pkg_root.rglob("*.py"):
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        top = alias.name.split(".")[0]
                        self.assertNotIn(top, banned_modules, f"Banned import {top} in {py_file}")
                elif isinstance(node, ast.ImportFrom) and node.module:
                    top = node.module.split(".")[0]
                    self.assertNotIn(top, banned_modules, f"Banned import {top} in {py_file}")
                elif isinstance(node, ast.Call):
                    if isinstance(node.func, ast.Name) and node.func.id in banned_calls:
                        self.fail(f"Banned call {node.func.id}() in {py_file}")
                    if (
                        isinstance(node.func, ast.Attribute)
                        and isinstance(node.func.value, ast.Name)
                        and node.func.value.id == "os"
                        and node.func.attr == "system"
                    ):
                        self.fail(f"Banned call os.system() in {py_file}")

    def test_requirements_txt_all_pinned(self) -> None:
        req_path = Path(__file__).resolve().parent.parent / "requirements.txt"
        lines = [
            ln.strip()
            for ln in req_path.read_text(encoding="utf-8").splitlines()
            if ln.strip() and not ln.strip().startswith("#")
        ]
        self.assertGreater(len(lines), 0)
        for ln in lines:
            self.assertIn("==", ln, f"Unpinned dependency in requirements.txt: {ln!r}")


if __name__ == "__main__":
    unittest.main()
