"""Headless smoke tests for the PySide6 MK87 Pro Configurator UI in Demo Mode."""

from __future__ import annotations

import os
import unittest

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


if __name__ == "__main__":
    unittest.main()
