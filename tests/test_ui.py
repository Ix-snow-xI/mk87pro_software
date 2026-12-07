"""Headless smoke tests for the PySide6 MK87 Pro Configurator UI in Demo Mode."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


class TestDesktopUI(unittest.TestCase):
    def test_main_window_demo_mode_workflows(self) -> None:
        from PySide6.QtWidgets import QApplication
        from mk87pro.ui.main_window import MainWindow

        app = QApplication.instance() or QApplication([])
        win = MainWindow(demo_mode=True, auto_connect=False)
        try:
            self.assertTrue(win._manager.status.connected)
            self.assertTrue(win._manager.status.demo_mode)
            self.assertIsNotNone(win._dump)
            self.assertEqual(win.status_badge.text(), "Demo Mode")

            # Switch to Fn layer and verify F1 (slot 1) is locked
            win.rb_fn.setChecked(True)
            win._on_slot_selected(1)
            self.assertFalse(win.btn_apply_key.isEnabled())

            # Select Pause (slot 102) on Base layer and apply a key remap in Demo Mode
            win.rb_base.setChecked(True)
            win._on_slot_selected(102)
            self.assertTrue(win.btn_apply_key.isEnabled())

            # Enable Dry-Run and verify client dry_run tracks UI checkbox
            win.dry_run_cb.setChecked(True)
            self.assertTrue(win._manager.dry_run)
            assert win._manager.client is not None
            self.assertTrue(win._manager.client.dry_run)

            # Paint a key in custom LED mode
            win.paint_mode_cb.setChecked(True)
            win._on_slot_selected(0)
            self.assertEqual(
                (win._custom_led_draft[0].red, win._custom_led_draft[0].green, win._custom_led_draft[0].blue),
                (0, 255, 255),
            )

            # Add a macro tap step to M1
            win.macro_list.setCurrentRow(0)
            win._macro_add_tap()
            self.assertEqual(len(win._macro_draft[0]), 2)
            self.assertIn("2 steps", win.macro_list.item(0).text())

            # TFT Screen Editor: solid colour (0, 66, 65) -> 65056B payload, dry-run & Demo upload
            from PySide6.QtGui import QColor

            win.tft_editor.set_solid_color(QColor(0, 66, 65))
            payload = win.tft_editor.build_current_payload()
            self.assertEqual(len(payload), 65_056)
            self.assertEqual(payload[:4], b"\x01\x00\xff\xff")
            self.assertEqual(payload[256:260], b"\x08\x02\x08\x02")
            win.tft_editor.slider_zoom.setValue(150)
            win.tft_editor.slider_pan_x.setValue(10)
            self.assertEqual(win.tft_editor.lbl_zoom.text(), "150%")

            win.tft_editor.start_upload()
            if win.tft_editor._worker is not None:
                win.tft_editor._worker.wait(5000)
            app.processEvents()
            self.assertEqual(win.tft_editor.progress_bar.value(), 16)

            win.tft_editor.sync_clock()

            # Packet log populated
            self.assertGreater(len(win.log_text.toPlainText()), 100)
        finally:
            win.close()
            app.processEvents()

    @staticmethod
    def _make_test_gif(path: Path, frame_delays_cs: list[int], width: int = 4, height: int = 4) -> None:
        """Write a minimal valid GIF89a with N solid-color frames and specified centisecond delays."""
        import struct

        out = bytearray(b"GIF89a")
        out += struct.pack("<HHBBB", width, height, 0x80, 0, 0)  # 2-color GCT
        out += b"\x00\x42\x41"  # color 0: (0, 66, 65)
        out += b"\xff\x00\x00"  # color 1: (255, 0, 0)
        out += b"\x21\xff\x0bNETSCAPE2.0\x03\x01\x00\x00\x00"  # loop ext

        # LZW min code size = 2; encode all pixels as color 0 (or alternating 0/1 per frame)
        for idx, delay_cs in enumerate(frame_delays_cs):
            out += b"\x21\xf9\x04\x04" + struct.pack("<H", delay_cs) + b"\x00\x00"
            out += b"\x2c" + struct.pack("<HHHHB", 0, 0, width, height, 0x00)
            # LZW: clear code=4, pixel=0 or 1, EOI=5 -> 3-bit codes packed into bytes
            color = idx % 2
            # 3-bit LSB-first LZW stream; emit clear code (4) every 2 pixels to stay at 3-bit width
            bits = 0
            bit_count = 0
            lzw = bytearray()
            codes = [4]
            for p_idx in range(width * height):
                if p_idx > 0 and p_idx % 2 == 0:
                    codes.append(4)
                codes.append(color)
            codes.append(5)
            for code in codes:
                bits |= code << bit_count
                bit_count += 3
                while bit_count >= 8:
                    lzw.append(bits & 0xFF)
                    bits >>= 8
                    bit_count -= 8
            if bit_count:
                lzw.append(bits & 0xFF)
            out.append(2)  # LZW minimum code size
            out.append(len(lzw))
            out += lzw
            out.append(0)  # block terminator
        out.append(0x3B)  # GIF trailer
        path.write_bytes(bytes(out))

    def test_tft_gif_upload_and_frame_limit(self) -> None:
        from PySide6.QtWidgets import QApplication
        from mk87pro.ui.main_window import MainWindow
        from mk87pro.protocol import build_tft_user_animation_packets

        app = QApplication.instance() or QApplication([])
        win = MainWindow(demo_mode=True, auto_connect=False)
        try:
            with tempfile.TemporaryDirectory() as tmp:
                gif_path = Path(tmp) / "anim.gif"
                # 3 frames: delays 5cs (50ms), 0cs (0ms -> driver rule 10cs), 60cs (600ms -> 255 in table)
                self._make_test_gif(gif_path, [5, 0, 60], width=4, height=4)

                # Verify payload: 256B frame table + 3 contain-fitted 240x135 RGB565 LE frames
                ok = win.tft_editor.load_image_file(gif_path)
                self.assertTrue(ok)
                self.assertFalse(win.tft_editor.slider_zoom.isEnabled())
                payload = win.tft_editor.build_current_payload()

                expected_frame_bytes = 240 * 135 * 2
                self.assertEqual(len(payload), 256 + 3 * expected_frame_bytes)
                self.assertEqual(payload[0:4], bytes([3, 25, 50, 0]))  # 3 frames: 5*5=25, 10*5=50, table[3]=0
                self.assertEqual(payload[4:256], b"\xff" * 252)
                # Contain-fit black bar at (0,0) and color 0 (0, 66, 65 -> 0x0208 LE) at center (120, 67)
                f0_start = 256
                self.assertEqual(payload[f0_start : f0_start + 2], b"\x00\x00")
                center_off = (67 * 240 + 120) * 2
                self.assertEqual(payload[f0_start + center_off : f0_start + center_off + 2], b"\x08\x02")
                # Frame 1 center is color 1 (255, 0, 0 -> 0xF800 LE = 00 f8)
                f1_start = 256 + expected_frame_bytes
                self.assertEqual(payload[f1_start + center_off : f1_start + center_off + 2], b"\x00\xf8")

                # Upload in Demo Mode and verify progress bar reaches total packets
                expected_pkts = len(build_tft_user_animation_packets(payload))
                self.assertGreater(expected_pkts, 16)
                win.tft_editor.start_upload()
                if win.tft_editor._worker is not None:
                    win.tft_editor._worker.wait(5000)
                app.processEvents()
                self.assertEqual(win.tft_editor.progress_bar.maximum(), expected_pkts)
                self.assertEqual(win.tft_editor.progress_bar.value(), expected_pkts)

                # Test tftMaxFrames from GET_DEVICE_INFO: set tft_max_frames = 2 and test prompt
                import dataclasses
                assert win._manager.status.device_info is not None
                win._manager.status.device_info = dataclasses.replace(
                    win._manager.status.device_info, tft_max_frames=2
                )
                with patch.object(win.tft_editor, "_confirm_trim_frames", return_value=False) as mock_ask:
                    self.assertFalse(win.tft_editor.load_image_file(gif_path))
                    mock_ask.assert_called_once_with(3, 2)
                    # Previous 3-frame GIF remains intact when user declines
                    assert win.tft_editor._gif_frames is not None
                    self.assertEqual(len(win.tft_editor._gif_frames), 3)

                with patch.object(win.tft_editor, "_confirm_trim_frames", return_value=True) as mock_ask:
                    self.assertTrue(win.tft_editor.load_image_file(gif_path))
                    mock_ask.assert_called_once_with(3, 2)
                    assert win.tft_editor._gif_frames is not None
                    self.assertEqual(len(win.tft_editor._gif_frames), 2)

                # Test cancel during multi-frame upload
                win.tft_editor.start_upload()
                win.tft_editor.cancel_upload()
                if win.tft_editor._worker is not None:
                    win.tft_editor._worker.wait(5000)
                app.processEvents()
                self.assertTrue(win.tft_editor.btn_upload.isEnabled())
                self.assertFalse(win.tft_editor.btn_cancel.isEnabled())
        finally:
            win.close()
            app.processEvents()


if __name__ == "__main__":
    unittest.main()
