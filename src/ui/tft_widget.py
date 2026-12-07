"""PySide6 TFT Screen Editor widget (240x135, RGB565 LE, USB 0c45:8047 bulk upload)."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from typing import Callable, Optional
import warnings

from PySide6.QtCore import QPoint, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QColor, QImage, QImageReader, QPainter, QPixmap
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

from src.device_manager import DeviceManager
from src.devices import DONGLE_PIDS, DeviceProfile
from src.protocol import (
    Cmd,
    FakeHidTransport,
    MK87_PRO_TFT_BASE_HEIGHT,
    MK87_PRO_TFT_BASE_WIDTH,
    PacketLogger,
    RESP_HEADER,
    TFT_BULK_CHUNK_SIZE,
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
HARD_MAX_FRAMES = 255
MAX_IMAGE_FILE_BYTES = 25 * 1024 * 1024  # 25 MB
MAX_IMAGE_PIXELS = 40_000_000  # 40 million pixels
ALLOWED_IMAGE_FORMATS = frozenset({"gif", "png", "jpeg", "bmp", "webp"})
LAST_SCREEN_BACKUP_PATH = Path("backups") / "last_tft_screen.json"
LAST_SCREEN_SCHEMA_VERSION = 1


def save_last_tft_payload(payload: bytes, path: Path = LAST_SCREEN_BACKUP_PATH) -> Path:
    """Persist the last successfully uploaded TFT payload as validated JSON on disk."""
    frame_bytes = TFT_W * TFT_H * 2
    if len(payload) < 256 + frame_bytes or (len(payload) - 256) % frame_bytes != 0:
        raise ValueError(f"Invalid TFT payload length: {len(payload)} bytes")
    frame_count = (len(payload) - 256) // frame_bytes
    if not (1 <= frame_count <= HARD_MAX_FRAMES):
        raise ValueError(f"Invalid TFT frame count: {frame_count}")

    path.parent.mkdir(parents=True, exist_ok=True)
    record = {
        "schema_version": LAST_SCREEN_SCHEMA_VERSION,
        "saved_at": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
        "frame_count": frame_count,
        "byte_length": len(payload),
        "sha256": hashlib.sha256(payload).hexdigest(),
        "payload_hex": payload.hex(),
    }
    path.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    return path


def load_last_tft_payload(path: Path = LAST_SCREEN_BACKUP_PATH) -> bytes:
    """Load and strictly validate the last successfully uploaded TFT payload JSON."""
    if not path.exists() or not path.is_file():
        raise FileNotFoundError(f"No saved TFT screen found at {path}")
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("Invalid last-screen JSON: expected object")
    if data.get("schema_version") != LAST_SCREEN_SCHEMA_VERSION:
        raise ValueError(f"Unsupported last-screen schema_version: {data.get('schema_version')}")

    frame_count = data.get("frame_count")
    byte_length = data.get("byte_length")
    sha256_expected = data.get("sha256")
    payload_hex = data.get("payload_hex")
    if isinstance(frame_count, bool) or not isinstance(frame_count, int) or not (1 <= frame_count <= HARD_MAX_FRAMES):
        raise ValueError("Invalid frame_count in last-screen JSON")
    if isinstance(byte_length, bool) or not isinstance(byte_length, int) or byte_length <= 256:
        raise ValueError("Invalid byte_length in last-screen JSON")
    if not isinstance(sha256_expected, str) or not isinstance(payload_hex, str):
        raise ValueError("Invalid sha256 or payload_hex in last-screen JSON")

    raw = bytes.fromhex(payload_hex)
    expected_len = 256 + frame_count * TFT_W * TFT_H * 2
    if len(raw) != byte_length or len(raw) != expected_len:
        raise ValueError("Last-screen payload length mismatch")
    if hashlib.sha256(raw).hexdigest() != sha256_expected:
        raise ValueError("Last-screen payload SHA-256 checksum mismatch")
    return raw


def contain_fit_frame(img: QImage) -> QImage:
    """Scale image to fit inside 240x135 with black bars (matches tft_pack.py contain mode)."""
    src = img.convertToFormat(QImage.Format.Format_RGB888)
    scaled = src.scaled(
        TFT_W,
        TFT_H,
        Qt.AspectRatioMode.KeepAspectRatio,
        Qt.TransformationMode.SmoothTransformation,
    )
    canvas = QImage(TFT_W, TFT_H, QImage.Format.Format_RGB888)
    canvas.fill(QColor(0, 0, 0))
    painter = QPainter(canvas)
    painter.drawImage((TFT_W - scaled.width()) // 2, (TFT_H - scaled.height()) // 2, scaled)
    painter.end()
    return canvas


def safe_read_image_frames(
    path: Path,
    max_frames: Optional[int] = None,
) -> tuple[list[tuple[QImage, int]], Optional[int]]:
    """Safely decode an image or GIF with Pillow into ([(raw QImage, delay_cs)], exceeded_total_frames).

    Enforces:
    - Max file size: 25 MB
    - Max pixels: 40,000,000
    - Allowed formats: GIF, PNG, JPEG, BMP, WEBP
    - Decompression-bomb warnings treated as errors
    - Stops reading GIF frames at `max_frames` (tftMaxFrames) and reports total if exceeded
    """
    from PIL import Image, UnidentifiedImageError

    if not path.exists() or not path.is_file():
        raise FileNotFoundError(f"Image file not found: {path}")
    file_size = path.stat().st_size
    if file_size > MAX_IMAGE_FILE_BYTES:
        raise ValueError(
            f"Image file size ({file_size:,} bytes) exceeds 25 MB limit ({MAX_IMAGE_FILE_BYTES:,} bytes)."
        )

    prev_max_pixels = Image.MAX_IMAGE_PIXELS
    Image.MAX_IMAGE_PIXELS = MAX_IMAGE_PIXELS
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            try:
                pil_cm = Image.open(path)
            except UnidentifiedImageError as exc:
                raise ValueError(
                    f"Unsupported or disallowed image format for {path.name}; allowed: GIF, PNG, JPEG, BMP, WEBP."
                ) from exc
            with pil_cm as pil_img:
                fmt = (pil_img.format or "").lower()
                if fmt == "jpg":
                    fmt = "jpeg"
                if fmt not in ALLOWED_IMAGE_FORMATS:
                    raise ValueError(
                        f"Unsupported or disallowed image format {fmt!r}; allowed: GIF, PNG, JPEG, BMP, WEBP."
                    )

                w, h = pil_img.size
                if w <= 0 or h <= 0 or w * h > MAX_IMAGE_PIXELS:
                    raise ValueError(
                        f"Image dimensions {w}x{h} ({w * h:,} pixels) exceed 40,000,000 pixel limit."
                    )

                n_frames = int(getattr(pil_img, "n_frames", 1))
                is_animated = bool(getattr(pil_img, "is_animated", False)) and n_frames > 1
                frames: list[tuple[QImage, int]] = []

                total_to_read = n_frames if is_animated else 1
                for idx in range(total_to_read):
                    if max_frames is not None and len(frames) >= max_frames:
                        return frames, total_to_read
                    if is_animated:
                        pil_img.seek(idx)
                    fw, fh = pil_img.size
                    if fw <= 0 or fh <= 0 or fw * fh > MAX_IMAGE_PIXELS:
                        raise ValueError(
                            f"Decoded frame dimensions {fw}x{fh} exceed 40,000,000 pixel limit."
                        )
                    rgba = pil_img.convert("RGBA")
                    raw_bytes = rgba.tobytes("raw", "RGBA")
                    qimg = QImage(
                        raw_bytes,
                        rgba.width,
                        rgba.height,
                        rgba.width * 4,
                        QImage.Format.Format_RGBA8888,
                    ).copy()
                    delay_ms = int(pil_img.info.get("duration", 100) or 100)
                    cs = round(delay_ms / 10) or 10
                    frames.append((qimg, max(cs, 1)))
    finally:
        Image.MAX_IMAGE_PIXELS = prev_max_pixels

    if not frames:
        raise ValueError(f"No frames decoded from {path}")
    return frames, None


def read_image_frames(path: Path, max_frames: Optional[int] = None) -> list[tuple[QImage, int]]:
    """Decode an image or GIF into [(raw QImage, delay_cs)] using safe limits."""
    frames, _exceeded = safe_read_image_frames(path, max_frames=max_frames)
    return frames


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
    painter.drawImage(round(x), round(y), source.scaled(
        max(1, round(draw_w)),
        max(1, round(draw_h)),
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
        vid: Optional[int] = None,
        pid: Optional[int] = None,
        profile: Optional[DeviceProfile] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._payload = payload
        self._logger = logger
        self._dry_run = dry_run
        self._demo_mode = demo_mode
        self._vid = vid
        self._pid = pid
        self._profile = profile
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
                transport, _ep = open_tft_bulk_transport(
                    vid=self._vid,
                    pid=self._pid,
                    profile=self._profile,
                )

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
        self._gif_frames: Optional[list[tuple[QImage, int]]] = None
        self._gif_preview_idx: int = 0
        self._gif_timer = QTimer(self)
        self._gif_timer.setSingleShot(True)
        self._gif_timer.timeout.connect(self._advance_gif_preview)
        self._bg_color = QColor(0, 66, 65)
        self._rendered_image = QImage(TFT_W, TFT_H, QImage.Format.Format_RGB888)
        self._worker: Optional[_TftUploadWorker] = None
        self._last_screen_path: Path = LAST_SCREEN_BACKUP_PATH
        self._pending_upload_payload: Optional[bytes] = None

        self._build_ui()
        self._refresh_preview()
        self._update_restore_button()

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
        self.btn_pick = QPushButton("Pick Image / GIF...")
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

        self.btn_restore_last = QPushButton("Restore Last Screen")
        self.btn_restore_last.clicked.connect(self.restore_last_screen)

        act_row.addWidget(self.btn_upload)
        act_row.addWidget(self.btn_cancel)
        act_row.addWidget(self.btn_sync_clock)
        act_row.addWidget(self.btn_restore_last)
        ctrl_layout.addLayout(act_row)

        note = QLabel(
            "Note: Supports static images (zoom/pan) and animated GIFs (contain-fit with black bars, "
            "frame limit read from GET_DEVICE_INFO tftMaxFrames). "
            "2.4G dongle (0c45:fefe) is not supported for TFT upload."
        )
        note.setWordWrap(True)
        note.setStyleSheet("color: #6b7280; font-size: 11px;")
        ctrl_layout.addWidget(note)
        ctrl_layout.addStretch(1)

        layout.addWidget(ctrl_box, 1)

    # ------------------------------------------------------------------ Image & Preview

    def _get_tft_max_frames(self) -> Optional[int]:
        """Read tftMaxFrames from GET_DEVICE_INFO via DeviceInfo; never hard-code."""
        di = self._manager.status.device_info
        if di is None and self._manager.client is not None:
            try:
                di = self._manager.client.get_device_info()
                self._manager.status.device_info = di
            except Exception:
                di = None
        if di is None or di.tft_max_frames <= 0:
            return None
        return min(di.tft_max_frames, HARD_MAX_FRAMES)

    def _confirm_trim_frames(self, frame_count: int, max_frames: int) -> bool:
        reply = QMessageBox.question(
            self,
            "GIF Exceeds Frame Limit",
            f"This GIF has {frame_count} frames, which exceeds the keyboard's "
            f"tftMaxFrames limit of {max_frames} frames.\n\n"
            f"Trim to the first {max_frames} frames?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        return reply == QMessageBox.StandardButton.Yes

    def _set_crop_controls_enabled(self, enabled: bool) -> None:
        self.slider_zoom.setEnabled(enabled)
        self.slider_pan_x.setEnabled(enabled)
        self.slider_pan_y.setEnabled(enabled)
        self.btn_reset_crop.setEnabled(enabled)

    def _show_preview_image(self, img: QImage) -> None:
        pix = QPixmap.fromImage(img).scaled(
            TFT_W * 2,
            TFT_H * 2,
            Qt.AspectRatioMode.IgnoreAspectRatio,
            Qt.TransformationMode.FastTransformation,
        )
        self.preview_label.setPixmap(pix)

    def _start_gif_preview(self) -> None:
        self._gif_timer.stop()
        if not self._gif_frames:
            return
        self._gif_preview_idx = 0
        frame_img, delay_cs = self._gif_frames[0]
        self._show_preview_image(frame_img)
        self._gif_timer.start(max(delay_cs * 10, 10))

    def _advance_gif_preview(self) -> None:
        if not self._gif_frames:
            return
        self._gif_preview_idx = (self._gif_preview_idx + 1) % len(self._gif_frames)
        frame_img, delay_cs = self._gif_frames[self._gif_preview_idx]
        self._show_preview_image(frame_img)
        self._gif_timer.start(max(delay_cs * 10, 10))

    def _update_info_label(self) -> None:
        if self._gif_frames:
            n = len(self._gif_frames)
            payload_bytes = 256 + n * TFT_W * TFT_H * 2
            pkts = (payload_bytes + TFT_BULK_CHUNK_SIZE - 1) // TFT_BULK_CHUNK_SIZE
            self.lbl_info.setText(
                f"Format: RGB565 Little-Endian  |  {n} frames = {payload_bytes:,} B ({pkts} x 4104 B USB packets)"
            )
        else:
            self.lbl_info.setText("Format: RGB565 Little-Endian  |  1 frame = 65,056 B (16 x 4104 B USB packets)")

    def _load_image_path(self, path: Path) -> tuple[bool, Optional[str]]:
        max_frames = self._get_tft_max_frames()
        try:
            raw_frames, exceeded_total = safe_read_image_frames(path, max_frames=max_frames)
        except Exception as exc:
            return False, str(exc)

        if len(raw_frames) == 1 and exceeded_total is None:
            self._gif_timer.stop()
            self._gif_frames = None
            self._set_crop_controls_enabled(True)
            img = raw_frames[0][0]
            self._source_image = img
            self._reset_crop()
            self._update_info_label()
            self.lbl_status.setText(f"Loaded {path.name} ({img.width()}x{img.height()}).")
            return True, None

        orig_count = exceeded_total if exceeded_total is not None else len(raw_frames)
        if exceeded_total is not None and max_frames is not None:
            if not self._confirm_trim_frames(orig_count, max_frames):
                self.lbl_status.setText(
                    f"GIF load cancelled ({orig_count} frames exceeds tftMaxFrames={max_frames})."
                )
                return False, None

        self._source_image = None
        self._gif_frames = [(contain_fit_frame(img), delay_cs) for img, delay_cs in raw_frames]
        self._set_crop_controls_enabled(False)
        self._update_info_label()
        self._start_gif_preview()
        trimmed_note = f" (trimmed from {orig_count})" if exceeded_total is not None else ""
        self.lbl_status.setText(f"Loaded GIF {path.name}: {len(self._gif_frames)} frames{trimmed_note}.")
        return True, None

    def load_image_file(self, path: Path) -> bool:
        ok, _err = self._load_image_path(path)
        return ok

    def set_solid_color(self, color: QColor) -> None:
        self._gif_timer.stop()
        self._gif_frames = None
        self._set_crop_controls_enabled(True)
        self._source_image = None
        self._bg_color = QColor(color)
        self._refresh_preview()
        self._update_info_label()
        self.lbl_status.setText(
            f"Solid colour RGB({color.red()}, {color.green()}, {color.blue()}) -> "
            f"{rgb565_pixel(color.red(), color.green(), color.blue()).hex(' ')}"
        )

    def _pick_image(self) -> None:
        path_str, _ = QFileDialog.getOpenFileName(
            self,
            "Select Image or GIF for TFT Screen",
            "",
            "Images & GIFs (*.png *.jpg *.jpeg *.bmp *.webp *.gif);;GIF Animations (*.gif);;All Files (*)",
        )
        if not path_str:
            return
        ok, err = self._load_image_path(Path(path_str))
        if not ok and err is not None:
            QMessageBox.warning(self, "Image Error", f"Could not load image:\n{path_str}\n\n{err}")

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
        if self._gif_frames is None:
            self._show_preview_image(self._rendered_image)

    def _get_tft_color_byte_order_be(self) -> bool:
        """Read tftColorByteOrder from GET_DEVICE_INFO at runtime (1=big-endian, 0=little-endian)."""
        di = self._manager.status.device_info
        if di is not None:
            return di.tft_color_byte_order == 1
        prof = self._manager.status.device_profile
        return prof.big_endian if prof is not None else False

    def build_current_payload(self) -> bytes:
        """Return `256B frame_table + RGB565 frames` using runtime tftColorByteOrder."""
        big_endian = self._get_tft_color_byte_order_be()
        if self._gif_frames:
            delays = [delay_cs for _, delay_cs in self._gif_frames]
            frames_bytes = b"".join(qimage_to_rgb565_le(img, big_endian=big_endian) for img, _ in self._gif_frames)
            return build_tft_frame_table(delays) + frames_bytes
        return build_tft_frame_table([0]) + qimage_to_rgb565_le(self._rendered_image, big_endian=big_endian)

    # ------------------------------------------------------------------ Upload & Clock

    def _update_restore_button(self) -> None:
        uploading = self._worker is not None and self._worker.isRunning()
        self.btn_restore_last.setEnabled((not uploading) and self._last_screen_path.is_file())

    def _set_uploading(self, active: bool) -> None:
        self.btn_upload.setEnabled(not active)
        self.btn_pick.setEnabled(not active)
        self.btn_solid.setEnabled(not active)
        self.btn_cancel.setEnabled(active)
        if active:
            self.btn_restore_last.setEnabled(False)
        else:
            self._update_restore_button()

    def _start_payload_upload(self, payload: bytes) -> None:
        st = self._manager.status
        dry = self._manager.dry_run
        total_packets = (len(payload) + TFT_BULK_CHUNK_SIZE - 1) // TFT_BULK_CHUNK_SIZE
        self._pending_upload_payload = payload
        self.progress_bar.setRange(0, total_packets)
        self.progress_bar.setValue(0)
        self._set_uploading(True)
        self.lbl_status.setText("Dry-run packing..." if dry else f"Uploading {total_packets} packets (0x50)...")

        self._worker = _TftUploadWorker(
            payload=payload,
            logger=self._manager.logger,
            dry_run=dry,
            demo_mode=st.demo_mode,
            vid=st.vid or None,
            pid=st.pid or None,
            profile=st.device_profile,
            parent=self,
        )
        self._worker.progress.connect(self._on_upload_progress)
        self._worker.finished_ok.connect(self._on_upload_done)
        self._worker.cancelled.connect(self._on_upload_cancelled)
        self._worker.failed.connect(self._on_upload_failed)
        self._worker.start()

    def start_upload(self) -> None:
        if self._worker is not None and self._worker.isRunning():
            return
        st = self._manager.status
        dry = self._manager.dry_run
        if not dry and not st.demo_mode and st.connected:
            prof = st.device_profile
            blocked = (
                st.pid in DONGLE_PIDS
                or prof is None
                or prof.is_dongle
                or not prof.tft_upload_allowed
            )
            if blocked:
                QMessageBox.warning(
                    self,
                    "Upload Blocked",
                    "TFT screen upload is only permitted on verified USB cable devices in devices/.\n"
                    "2.4G dongle and untested devices are blocked for screen uploads.",
                )
                return

        if self._gif_frames:
            max_frames = self._get_tft_max_frames()
            if max_frames is None:
                QMessageBox.warning(
                    self,
                    "Device Info Required",
                    "Connect the keyboard (or Demo Mode) to read tftMaxFrames from GET_DEVICE_INFO "
                    "before uploading a multi-frame GIF.",
                )
                return
            if len(self._gif_frames) > max_frames:
                if not self._confirm_trim_frames(len(self._gif_frames), max_frames):
                    return
                self._gif_frames = self._gif_frames[:max_frames]
                self._update_info_label()
                self._start_gif_preview()

        self._start_payload_upload(self.build_current_payload())

    def restore_last_screen(self) -> None:
        """Load the last successfully uploaded TFT payload from disk and re-upload it."""
        if self._worker is not None and self._worker.isRunning():
            return
        st = self._manager.status
        dry = self._manager.dry_run
        if not dry and not st.demo_mode and st.connected:
            prof = st.device_profile
            blocked = (
                st.pid in DONGLE_PIDS
                or prof is None
                or prof.is_dongle
                or not prof.tft_upload_allowed
            )
            if blocked:
                QMessageBox.warning(
                    self,
                    "Restore Blocked",
                    "TFT screen restore is only permitted on verified USB cable devices in devices/.\n"
                    "2.4G dongle and untested devices are blocked for screen uploads.",
                )
                return
        try:
            payload = load_last_tft_payload(self._last_screen_path)
        except Exception as exc:
            QMessageBox.warning(self, "Restore Last Screen Failed", f"Cannot load saved screen:\n{exc}")
            self._update_restore_button()
            return
        self._start_payload_upload(payload)

    def cancel_upload(self) -> None:
        if self._worker is not None and self._worker.isRunning():
            self._worker.request_cancel()
            self.btn_cancel.setEnabled(False)
            self.lbl_status.setText("Cancelling after current packet...")

    def _on_upload_progress(self, cur: int, total: int) -> None:
        self.progress_bar.setMaximum(total)
        self.progress_bar.setValue(cur)

    def _on_upload_done(self, count: int, was_dry: bool) -> None:
        if (not was_dry) and self._pending_upload_payload is not None:
            try:
                save_last_tft_payload(self._pending_upload_payload, self._last_screen_path)
            except Exception as exc:
                self.lbl_status.setText(f"Upload complete, but failed saving last screen: {exc}")
                self._pending_upload_payload = None
                self._set_uploading(False)
                return
        self._pending_upload_payload = None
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
