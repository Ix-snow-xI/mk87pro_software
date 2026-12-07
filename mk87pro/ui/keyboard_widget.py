"""Interactive 87-key MK87 Pro TKL keyboard layout widget for PySide6."""

from __future__ import annotations

from typing import Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import QWidget

from mk87pro.layout import MK87_PRO_ROWS, KeyDef, describe_key_slot
from mk87pro.protocol import CustomLedEntry, KeySlot

# Extra rotary knob slots observed in live MK87 Pro dump (slots 13, 14, 15)
KNOB_KEYS: tuple[KeyDef, ...] = (
    KeyDef(13, "Knob +", 0, width_u=1.0),
    KeyDef(14, "Knob -", 0, width_u=1.0),
    KeyDef(15, "Knob Press", 152, width_u=1.25),
)


class KeyboardWidget(QWidget):
    """Draws the 87-key ANSI TKL layout + knob and emits `slot_selected(int)` on click."""

    slot_selected = Signal(int)

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setMinimumSize(780, 270)
        self.setMouseTracking(True)

        self._slots: list[KeySlot] = [KeySlot(0, 0, 0, 0) for _ in range(128)]
        self._custom_leds: list[CustomLedEntry] = [CustomLedEntry(i, 0, 0, 0) for i in range(128)]
        self._selected_slot: int = 0
        self._hover_slot: Optional[int] = None
        self._fn_layer: bool = False
        self._show_led_colors: bool = False
        self._rects: list[tuple[int, KeyDef, float, float, float, float]] = []

    def set_layer_data(self, slots: list[KeySlot], fn_layer: bool = False) -> None:
        self._slots = list(slots)
        self._fn_layer = fn_layer
        self.update()

    def set_custom_leds(self, leds: list[CustomLedEntry], show_colors: bool = False) -> None:
        self._custom_leds = list(leds)
        self._show_led_colors = show_colors
        self.update()

    def set_show_led_colors(self, show: bool) -> None:
        self._show_led_colors = show
        self.update()

    def select_slot(self, slot: int) -> None:
        self._selected_slot = slot
        self.update()

    @property
    def selected_slot(self) -> int:
        return self._selected_slot

    def _compute_layout(self) -> list[tuple[int, KeyDef, float, float, float, float]]:
        pad = 12.0
        usable_w = max(200.0, self.width() - pad * 2)
        usable_h = max(140.0, self.height() - pad * 2)
        # TKL width is 18.25u (15u main + 0.25u gap + 3u nav); height is 6.35u + knob strip
        unit = min(usable_w / 18.4, usable_h / 7.1)
        gap = max(3.0, unit * 0.08)

        rects: list[tuple[int, KeyDef, float, float, float, float]] = []
        y = pad
        for r_idx, row in enumerate(MK87_PRO_ROWS):
            x = pad
            for kd in row:
                x += kd.gap_left_u * unit
                w = kd.width_u * unit - gap
                h = unit - gap
                rects.append((kd.slot, kd, x, y, w, h))
                x += kd.width_u * unit
            y += unit + (unit * 0.25 if r_idx == 0 else 0.0)

        # Rotary knob strip at bottom-right / below arrows
        knob_y = y + 4.0
        knob_x = pad
        for kd in KNOB_KEYS:
            w = max(56.0, kd.width_u * unit * 1.4) - gap
            h = max(24.0, unit * 0.62)
            rects.append((kd.slot, kd, knob_x, knob_y, w, h))
            knob_x += w + gap + 4.0

        return rects

    def paintEvent(self, event) -> None:  # noqa: N802
        self._rects = self._compute_layout()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillRect(self.rect(), QColor("#16191f"))

        label_font = QFont("Segoe UI", 8)
        sub_font = QFont("Segoe UI", 7)

        for slot_idx, kd, x, y, w, h in self._rects:
            slot = self._slots[slot_idx] if slot_idx < len(self._slots) else KeySlot(0, 0, 0, 0)
            active_text = describe_key_slot(*slot.as_tuple())
            is_default = (slot.page_type == 2 and slot.param1 == 0 and slot.param2 == kd.default_hid and kd.default_hid != 0)
            is_locked = self._fn_layer and kd.fn_disabled
            is_selected = slot_idx == self._selected_slot
            is_hover = slot_idx == self._hover_slot

            # Key background color
            if self._show_led_colors and slot_idx < len(self._custom_leds):
                led = self._custom_leds[slot_idx]
                if led.red or led.green or led.blue:
                    bg = QColor(led.red, led.green, led.blue)
                else:
                    bg = QColor("#232833")
            elif is_locked:
                bg = QColor("#1f232c")
            elif not is_default and slot.page_type != 0:
                bg = QColor("#25374a")
            else:
                bg = QColor("#272c36")

            if is_hover and not is_selected:
                bg = bg.lighter(118)

            border = QColor("#38bdf8") if is_selected else (QColor("#f59e0b") if (not is_default and slot.page_type != 0 and not self._show_led_colors) else QColor("#3c4352"))
            pen_w = 2.2 if is_selected else 1.0
            p.setPen(QPen(border, pen_w))
            p.setBrush(bg)
            p.drawRoundedRect(int(x), int(y), int(w), int(h), 5, 5)

            # Contrast-aware text color
            lum = 0.299 * bg.red() + 0.587 * bg.green() + 0.114 * bg.blue()
            fg = QColor("#11141a") if lum > 155 else (QColor("#6b7280") if is_locked else QColor("#e5e7eb"))
            p.setPen(fg)

            if active_text != kd.label and not self._show_led_colors:
                p.setFont(sub_font)
                p.drawText(int(x + 3), int(y + 2), int(w - 6), int(h * 0.45), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop, kd.label)
                p.setFont(label_font)
                p.setPen(QColor("#7dd3fc") if lum <= 155 else QColor("#0f172a"))
                p.drawText(int(x + 2), int(y + h * 0.42), int(w - 4), int(h * 0.56), Qt.AlignmentFlag.AlignCenter, active_text)
            else:
                p.setFont(label_font)
                p.drawText(int(x + 2), int(y + 2), int(w - 4), int(h - 4), Qt.AlignmentFlag.AlignCenter, kd.label)

        p.end()

    def _hit_test(self, px: float, py: float) -> Optional[int]:
        for slot_idx, _kd, x, y, w, h in self._rects:
            if x <= px <= x + w and y <= py <= y + h:
                return slot_idx
        return None

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        pos = event.position()
        hit = self._hit_test(pos.x(), pos.y())
        if hit != self._hover_slot:
            self._hover_slot = hit
            self.update()

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            pos = event.position()
            hit = self._hit_test(pos.x(), pos.y())
            if hit is not None:
                self._selected_slot = hit
                self.update()
                self.slot_selected.emit(hit)
