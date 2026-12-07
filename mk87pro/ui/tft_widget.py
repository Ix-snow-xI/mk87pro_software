"""PySide6 TFT Screen Editor widget (240x135, RGB565 LE, USB 0c45:8047 bulk upload)."""

from __future__ import annotations

from pathlib import Path
from typing import Callable, Optional

from PySide6.QtCore import QPoint, Qt, QThread, Signal
from PySide6.QtGui import QColor, QImage, QPainter, QPixmap
from PySide6.QtWidgets import (
    QColorDialog,
    QFileDialog,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from mk87pro.device_manager import DeviceManager
from mk87pro.protocol import (
    Cmd,
    FakeHidTransport,
    MK87_PRO_TFT_BASE_HEIGHT,
    MK87_PRO_TFT_BASE_WIDTH,
    PacketLogger,
    RESP_HEADER,
    TFT_BULK_REPORT_SIZE,
    TftUploadCancelled,
    USB_PRODUCT_ID,
    VENDOR_ID,
    build_tft_frame_table,
    open_tft_bulk_transport,
    rgb565_pixel,
    upload_tft_user_animation,
)

TFT_W = MK87_PRO_TFT_BASE_WIDTH
TFT_H = MK87_PRO_TFT_BASE_HEIGHT


def qimage_to_rgb565_le(img: QImage, big_endian: bool = False) -> bytes:
    """Convert a 240x135 QImage to raw RGB565 bytes (little-endian by default)."""
    rgb = img.convertToFormat(QImage.Format.Format_RGB888)
    if (rgb.width(), rgb.height()) != (TFT_W, TFT_H):
        raise ValueError(f"Expected {TFT_W}x{TFT_H} QImage, got {rgb.width()}x{rgb.height()}")
    out = bytearray(TFT_W * TFT_H * 2)
    bpl = rgb.bytesPerLine()
    buf = bytes(rgb.constBits())
    pos = 0
    for y in range(TFT_H):
        row_start = y * bpl
        for x in range(TFT_W):
            p = row_start + x * 3
            r, g, b = buf[p], buf[p + 1], buf[p + 2]
            v = ((r & 0xF8) << 8) | ((g & 0xFC) << 3) | ((b & 0xF8) >> 3)
            if big_endian:
                out[pos] = (v >> 8) & 0xFF
                out[pos + 1] = v & 0xFF
            else:
                out[pos] = v & 0xFF
                out[pos + 1] = (v >> 8) & 0xFF
            pos += 2
    return bytes(out)


def render_cropped_frame(
    source: Optional[QImage],
    zoom_pct: int,
    pan_x: int,
    pan_y: int,
    bg_color: QColor,
) -> QImage:
    """Render source image onto a 240x135 canvas with cover-fit base scale, zoom, and pan."""
    canvas = QImage(TFT_W, TFT_H, QImage.Format.Format_RGB888)
    canvas.fill(bg_color)
    if source is None or source.isNull():
        return canvas

    painter = QPainter(canvas)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

    # Base scale: cover 240x135
    base_scale = max(TFT_W / source.width(), TFT_H / source.height())
    scale = base_scale * (max(25, zoom_pct) / 100.0)
    draw_w = source.width() * scale
    draw_h = source.height() * scale

    x = (TFT_W - draw_w) / 2.0 + pan_x
    y = (TFT_H - draw_h) / 2.0 + pan_y
    painter.drawImage(int(round(x)), int(round(y)), source.scaled(
        max(1, int(round(draw_w))),
        max(1, int(round(draw_h))),
        Qt.AspectRatioMode.IgnoreAspectRatio,
        Qt.TransformationMode.SmoothTransformation,
    ))
    painter.end()
    return canvas


def build_demo_tft_transport() -> FakeHidTransport:
    """Offline 4104B FakeHidTransport that replies `55 41` to each `0x50` packet."""

    def responder(req: bytes) -> bytes:
        if len(req) >= 2 and req[0] == 0xAA and req[1] == Cmd.SET_TFT_USER_ANIMATION:
            return bytes((RESP_HEADER, Cmd.SET_LED_USER_ANIMATION, req[2], req[3], req[4], req[5], 0, 0)) + bytes(56)
        return bytes((RESP_HEADER, 0x00)) + bytes(62)

    return FakeHidTransport(packet_size=TFT_BULK_REPORT_SIZE, responder=responder)


class _TftUploadWorker(QThread):
    progress = Signal(int, int)
    finished_ok = Signal(int, bool)  # packet_count, was_dry_run
    failed = Signal(str)
    cancelled = Signal(str)

    def __init__(
        self,
        payload: bytes,
        logger: PacketLogger,
        dry_run: bool,
        demo_mode: bool,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._payload = payload
        self._logger = logger
        self._dry_run = dry_run
        self._demo_mode = demo_mode
        self._cancel_requested = False

    def request_cancel(self) -> None:
        self._cancel_requested = True

    def run(self) -> None:
        transport = None
        try:
            if self._dry_run:
                pkts = upload_tft_user_animation(
                    transport=None,  # type: ignore[arg-type]
                    payload=self._payload,
                    logger=self._logger,
                    dry_run=True,
                    on_progress=lambda cur, tot: self.progress.emit(cur, tot),
                    cancel_check=lambda: self._cancel_requested,
                )
                self.finished_ok.emit(len(pkts), True)
                return

            if self._demo_mode:
                transport = build_demo_tft_transport()
            else:
                transport, _ep = open_tft_bulk_transport(VENDOR_ID, USB_PRODUCT_ID)

            pkts = upload_tft_user_animation(
                transport=transport,
                payload=self._payload,
                logger=self._logger,
                timeout_ms=2000,
                max_retries=3,
                dry_run=False,
                on_progress=lambda cur, tot: self.progress.emit(cur, tot),
                cancel_check=lambda: self._cancel_requested,
            )
            self.finished_ok.emit(len(pkts), False)
        except TftUploadCancelled as exc:
            self.cancelled.emit(str(exc))
        except Exception as exc:
            self.failed.emit(str(exc))
        finally:
            if transport is not None:
                try:
                    transport.close()
                except Exception:
                    pass


class _TftPreviewLabel(QLabel):
    """2x scaled (480x270) preview widget that supports click-drag panning."""

    panned = Signal(int, int)

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setFixedSize(TFT_W * 2, TFT_H * 2)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setStyleSheet("border: 2px solid #384152; background: #000000; border-radius: 4px;")
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self._drag_origin: Optional[QPoint] = None

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_origin = event.position().toPoint()
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._drag_origin is not None:
            cur = event.position().toPoint()
            delta = cur - self._drag_origin
            self._drag_origin = cur
            # Preview is 2x screen size, so divide delta by 2 for 240x135 pixels
            self.panned.emit(int(round(delta.x() / 2.0)), int(round(delta.y() / 2.0)))
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_origin = None
            self.setCursor(Qt.CursorShape.OpenHandCursor)
        super().mouseReleaseEvent(event)


class TftEditorWidget(QWidget):
    """TFT Screen Editor tab: pick image, crop/zoom/pan to 240x135, preview, upload with progress/cancel."""

    def __init__(
        self,
        manager: DeviceManager,
        on_error: Optional[Callable[[str, Exception], None]] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._manager = manager
        self._on_error = on_error
        self._source_image: Optional[QImage] = None
        self._bg_color = QColor(0, 66, 65)
        self._rendered_image = QImage(TFT_W, TFT_H, QImage.Format.Format_RGB888)
        self._worker: Optional[_TftUploadWorker] = None

        self._build_ui()
        self._refresh_preview()

    def _build_ui(self) -> None:
        layout = QHBoxLayout(self)
        layout.setSpacing(14)

        # Left: 240x135 live preview (scaled 2x)
        prev_box = QGroupBox("Screen Preview (240 x 135, drag to pan)")
        prev_layout = QVBoxLayout(prev_box)
        self.preview_label = _TftPreviewLabel()
        self.preview_label.panned.connect(self._on_preview_panned)
        prev_layout.addWidget(self.preview_label, alignment=Qt.AlignmentFlag.AlignCenter)

        self.lbl_info = QLabel("Format: RGB565 Little-Endian  |  1 frame = 65,056 B (16 x 4104 B USB packets)")
        self.lbl_info.setStyleSheet("color: #9ca3af; font-size: 12px;")
        prev_layout.addWidget(self.lbl_info)
        prev_layout.addStretch(1)
        layout.addWidget(prev_box)

        # Right: controls, crop/zoom, upload & progress
        ctrl_box = QGroupBox("Image & Upload Controls (USB Cable 0c45:8047)")
        ctrl_layout = QVBoxLayout(ctrl_box)
        ctrl_layout.setSpacing(10)

        pick_row = QHBoxLayout()
        self.btn_pick = QPushButton("Pick Image...")
        self.btn_pick.clicked.connect(self._pick_image)
        self.btn_solid = QPushButton("Solid Colour...")
        self.btn_solid.clicked.connect(self._pick_solid_color)
        self.btn_reset_crop = QPushButton("Reset Crop")
        self.btn_reset_crop.clicked.connect(self._reset_crop)
        pick_row.addWidget(self.btn_pick)
        pick_row.addWidget(self.btn_solid)
        pick_row.addWidget(self.btn_reset_crop)
        ctrl_layout.addLayout(pick_row)

        # Zoom slider
        zoom_row = QHBoxLayout()
        zoom_row.addWidget(QLabel("Zoom:"))
        self.slider_zoom = QSlider(Qt.Orientation.Horizontal)
        self.slider_zoom.setRange(25, 400)
        self.slider_zoom.setValue(100)
        self.slider_zoom.valueChanged.connect(self._refresh_preview)
        self.lbl_zoom = QLabel("100%")
        self.lbl_zoom.setFixedWidth(44)
        zoom_row.addWidget(self.slider_zoom, 1)
        zoom_row.addWidget(self.lbl_zoom)
        ctrl_layout.addLayout(zoom_row)

        # Pan X / Y sliders
        panx_row = QHBoxLayout()
        panx_row.addWidget(QLabel("Pan X:"))
        self.slider_pan_x = QSlider(Qt.Orientation.Horizontal)
        self.slider_pan_x.setRange(-240, 240)
        self.slider_pan_x.setValue(0)
        self.slider_pan_x.valueChanged.connect(self._refresh_preview)
        self.lbl_pan_x = QLabel("0")
        self.lbl_pan_x.setFixedWidth(44)
        panx_row.addWidget(self.slider_pan_x, 1)
        panx_row.addWidget(self.lbl_pan_x)
        ctrl_layout.addLayout(panx_row)

        pany_row = QHBoxLayout()
        pany_row.addWidget(QLabel("Pan Y:"))
        self.slider_pan_y = QSlider(Qt.Orientation.Horizontal)
        self.slider_pan_y.setRange(-135, 135)
        self.slider_pan_y.setValue(0)
        self.slider_pan_y.valueChanged.connect(self._refresh_preview)
        self.lbl_pan_y = QLabel("0")
        self.lbl_pan_y.setFixedWidth(44)
        pany_row.addWidget(self.slider_pan_y, 1)
        pany_row.addWidget(self.lbl_pan_y)
        ctrl_layout.addLayout(pany_row)

        # Progress bar + status
        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 16)
        self.progress_bar.setValue(0)
        self.progress_bar.setFormat("%v / %m packets (%p%)")
        ctrl_layout.addWidget(self.progress_bar)

        self.lbl_status = QLabel("Ready. Screen flash cannot be read back from keyboard.")
        self.lbl_status.setWordWrap(True)
        self.lbl_status.setStyleSheet("color: #93c5fd;")
        ctrl_layout.addWidget(self.lbl_status)

        # Action buttons
        act_row = QHBoxLayout()
        self.btn_upload = QPushButton("Upload to Screen (USB)")
        self.btn_upload.setProperty("primary", True)
        self.btn_upload.clicked.connect(self.start_upload)

        self.btn_cancel = QPushButton("Cancel")
        self.btn_cancel.setEnabled(False)
        self.btn_cancel.clicked.connect(self.cancel_upload)

        self.btn_sync_clock = QPushButton("Sync Clock")
        self.btn_sync_clock.clicked.connect(self.sync_clock)

        act_row.addWidget(self.btn_upload)
        act_row.addWidget(self.btn_cancel)
        act_row.addWidget(self.btn_sync_clock)
        ctrl_layout.addLayout(act_row)

        note = QLabel(
            "Note: Single-frame static images only (240x135). "
            "Multi-frame GIF/video is disabled until a multi-frame upload log is recorded. "
            "2.4G dongle (0c45:fefe) is not supported for TFT upload."
        )
        note.setWordWrap(True)
        note.setStyleSheet("color: #6b7280; font-size: 11px;")
        ctrl_layout.addWidget(note)
        ctrl_layout.addStretch(1)

        layout.addWidget(ctrl_box, 1)

    # ------------------------------------------------------------------ Image & Preview

    def load_image_file(self, path: Path) -> bool:
        img = QImage(str(path))
        if img.isNull():
            return False
        self._source_image = img
        self._reset_crop()
        self.lbl_status.setText(f"Loaded {path.name} ({img.width()}x{img.height()}).")
        return True

    def set_solid_color(self, color: QColor) -> None:
        self._source_image = None
        self._bg_color = QColor(color)
        self._refresh_preview()
        self.lbl_status.setText(
            f"Solid colour RGB({color.red()}, {color.green()}, {color.blue()}) -> "
            f"{rgb565_pixel(color.red(), color.green(), color.blue()).hex(' ')}"
        )

    def _pick_image(self) -> None:
        path_str, _ = QFileDialog.getOpenFileName(
            self,
            "Select Image for TFT Screen",
            "",
            "Images (*.png *.jpg *.jpeg *.bmp *.webp);;All Files (*)",
        )
        if not path_str:
            return
        if not self.load_image_file(Path(path_str)):
            QMessageBox.warning(self, "Image Error", f"Could not load image:\n{path_str}")

    def _pick_solid_color(self) -> None:
        c = QColorDialog.getColor(self._bg_color, self, "Pick Solid Screen Colour")
        if c.isValid():
            self.set_solid_color(c)

    def _reset_crop(self) -> None:
        self.slider_zoom.blockSignals(True)
        self.slider_pan_x.blockSignals(True)
        self.slider_pan_y.blockSignals(True)
        self.slider_zoom.setValue(100)
        self.slider_pan_x.setValue(0)
        self.slider_pan_y.setValue(0)
        self.slider_zoom.blockSignals(False)
        self.slider_pan_x.blockSignals(False)
        self.slider_pan_y.blockSignals(False)
        self._refresh_preview()

    def _on_preview_panned(self, dx: int, dy: int) -> None:
        self.slider_pan_x.setValue(max(-240, min(240, self.slider_pan_x.value() + dx)))
        self.slider_pan_y.setValue(max(-135, min(135, self.slider_pan_y.value() + dy)))

    def _refresh_preview(self) -> None:
        zoom = self.slider_zoom.value()
        px = self.slider_pan_x.value()
        py = self.slider_pan_y.value()
        self.lbl_zoom.setText(f"{zoom}%")
        self.lbl_pan_x.setText(str(px))
        self.lbl_pan_y.setText(str(py))

        self._rendered_image = render_cropped_frame(self._source_image, zoom, px, py, self._bg_color)
        pix = QPixmap.fromImage(self._rendered_image).scaled(
            TFT_W * 2,
            TFT_H * 2,
            Qt.AspectRatioMode.IgnoreAspectRatio,
            Qt.TransformationMode.FastTransformation,
        )
        self.preview_label.setPixmap(pix)

    def build_current_payload(self) -> bytes:
        """Return `256B frame_table([0]) + 64800B RGB565 LE` for the current preview."""
        return build_tft_frame_table([0]) + qimage_to_rgb565_le(self._rendered_image, big_endian=False)

    # ------------------------------------------------------------------ Upload & Clock

    def _set_uploading(self, active: bool) -> None:
        self.btn_upload.setEnabled(not active)
        self.btn_pick.setEnabled(not active)
        self.btn_solid.setEnabled(not active)
        self.btn_cancel.setEnabled(active)

    def start_upload(self) -> None:
        if self._worker is not None and self._worker.isRunning():
            return
        st = self._manager.status
        dry = self._manager.dry_run
        if not dry and not st.demo_mode and st.connected and st.pid != USB_PRODUCT_ID:
            QMessageBox.warning(
                self,
                "USB Cable Required",
                "TFT screen upload is only verified over USB cable (0c45:8047).\n"
                "2.4G dongle (0c45:fefe) is not supported.",
            )
            return

        payload = self.build_current_payload()
        self.progress_bar.setRange(0, 16)
        self.progress_bar.setValue(0)
        self._set_uploading(True)
        self.lbl_status.setText("Dry-run packing..." if dry else "Uploading 16 packets (0x50)...")

        self._worker = _TftUploadWorker(
            payload=payload,
            logger=self._manager.logger,
            dry_run=dry,
            demo_mode=st.demo_mode,
            parent=self,
        )
        self._worker.progress.connect(self._on_upload_progress)
        self._worker.finished_ok.connect(self._on_upload_done)
        self._worker.cancelled.connect(self._on_upload_cancelled)
        self._worker.failed.connect(self._on_upload_failed)
        self._worker.start()

    def cancel_upload(self) -> None:
        if self._worker is not None and self._worker.isRunning():
            self._worker.request_cancel()
            self.btn_cancel.setEnabled(False)
            self.lbl_status.setText("Cancelling after current packet...")

    def _on_upload_progress(self, cur: int, total: int) -> None:
        self.progress_bar.setMaximum(total)
        self.progress_bar.setValue(cur)

    def _on_upload_done(self, count: int, was_dry: bool) -> None:
        self._set_uploading(False)
        if was_dry:
            self.lbl_status.setText(f"Dry-run complete: logged {count} packets (0 bytes sent).")
        else:
            self.lbl_status.setText(f"Upload complete: {count}/{count} packets acknowledged (55 41).")

    def _on_upload_cancelled(self, msg: str) -> None:
        self._set_uploading(False)
        self.lbl_status.setText(f"Cancelled: {msg}")

    def _on_upload_failed(self, msg: str) -> None:
        self._set_uploading(False)
        self.lbl_status.setText(f"Upload failed: {msg}")
        QMessageBox.warning(self, "TFT Upload Failed", msg)

    def sync_clock(self) -> None:
        if not self._manager.client:
            QMessageBox.information(self, "Not Connected", "Connect the keyboard (or Demo Mode) first.")
            return
        try:
            planned = self._manager.client.set_tft_date_time()
            if self._manager.dry_run:
                self.lbl_status.setText(f"Dry-run: logged {len(planned)} clock sync packet (0x34).")
            else:
                self.lbl_status.setText("Clock synced to keyboard (0x34).")
        except Exception as exc:
            if self._on_error:
                self._on_error("Clock Sync Failed", exc)
            else:
                QMessageBox.warning(self, "Clock Sync Failed", str(exc))
