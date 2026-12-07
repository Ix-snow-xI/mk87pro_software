"""
Dry-run TFT packet builder for the 240x135 RGB565 screen. Handles images and GIFs.
It only BUILDS and PRINTS packets. It never talks to the keyboard.

Format (from the web driver's code + a recorded upload):
  packet = AA 50 <n lo> <n hi> <total lo> <total hi> 50 06 + 4096 data bytes
  data   = 256-byte frame table + frames of 240*135*2 bytes (RGB565, little-endian)
  table  = 256 x 0xFF; [0]=frame count; [i+1]=min(delay_cs*5,255) for i<n-1; [n]=0
           (delay_cs = GIF delay in 1/100 s; exactly as the driver's RB() does it)

Usage:
  python tft_pack.py --solid 0 66 65
  python tft_pack.py picture.png
  python tft_pack.py anim.gif --max-frames 20     # value from read_info.py
  options: --fit contain|cover   --big-endian   --save out.bin
"""
import argparse, sys, traceback

W, H = 240, 135
CHUNK = 4096
CMD_USER_ANIMATION = 0x50
HARD_MAX_FRAMES = 255            # the 256-byte table cannot describe more


def rgb565(r, g, b, big_endian=False):
    v = ((r & 248) << 8) | ((g & 252) << 3) | ((b & 248) >> 3)
    hi, lo = (v >> 8) & 255, v & 255
    return bytes([hi, lo]) if big_endian else bytes([lo, hi])


def frame_table(delays_cs):
    n = len(delays_cs)
    t = bytearray([255]) * 256
    t[0] = n
    for i in range(n - 1):
        t[i + 1] = min(delays_cs[i] * 5, 255)
    t[n] = 0
    return bytes(t)


def fit_frame(img, mode):
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QColor, QImage, QPainter

    src = img.convertToFormat(QImage.Format.Format_RGB888)
    if mode == "cover":
        scaled = src.scaled(
            W, H, Qt.AspectRatioMode.KeepAspectRatioByExpanding, Qt.TransformationMode.SmoothTransformation
        )
        x0 = max(0, (scaled.width() - W) // 2)
        y0 = max(0, (scaled.height() - H) // 2)
        return scaled.copy(x0, y0, W, H).convertToFormat(QImage.Format.Format_RGB888)

    scaled = src.scaled(
        W, H, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation
    )
    canvas = QImage(W, H, QImage.Format.Format_RGB888)
    canvas.fill(QColor(0, 0, 0))
    painter = QPainter(canvas)
    painter.drawImage((W - scaled.width()) // 2, (H - scaled.height()) // 2, scaled)
    painter.end()
    return canvas


def pixels_of(img, big_endian):
    from PySide6.QtGui import QImage

    rgb = img.convertToFormat(QImage.Format.Format_RGB888)
    out = bytearray(W * H * 2)
    bpl = rgb.bytesPerLine()
    buf = bytes(rgb.constBits())
    pos = 0
    for y in range(H):
        row = y * bpl
        for x in range(W):
            p = row + x * 3
            out[pos : pos + 2] = rgb565(buf[p], buf[p + 1], buf[p + 2], big_endian)
            pos += 2
    return bytes(out)


def load_frames(path, fit, max_frames=None):
    """Returns [(240x135 RGB QImage, delay in 1/100 s)] with safe image limits."""
    from pathlib import Path
    import warnings
    from PySide6.QtGui import QImageReader

    p = Path(path)
    if not p.exists() or not p.is_file():
        raise FileNotFoundError(f"Image file not found: {path}")
    if p.stat().st_size > 25 * 1024 * 1024:
        raise ValueError(f"Image file exceeds 25 MB limit: {path}")
    if hasattr(QImageReader, "setAllocationLimit"):
        QImageReader.setAllocationLimit(256)

    with warnings.catch_warnings():
        warnings.simplefilter("error")
        reader = QImageReader(str(p))
        fmt = reader.format().data().decode("ascii", errors="ignore").lower()
        if fmt == "jpg":
            fmt = "jpeg"
        if fmt not in {"gif", "png", "jpeg", "bmp", "webp"}:
            raise ValueError(f"Unsupported image format {fmt!r}")
        if not reader.canRead():
            raise ValueError(f"Cannot read image/GIF: {path} ({reader.errorString()})")
        sz = reader.size()
        if sz.isValid() and (sz.width() <= 0 or sz.height() <= 0 or sz.width() * sz.height() > 40_000_000):
            raise ValueError(f"Image dimensions {sz.width()}x{sz.height()} exceed 40M pixel limit")

        frames = []
        while True:
            if max_frames is not None and len(frames) >= max_frames:
                break
            img = reader.read()
            if img.isNull():
                break
            if img.width() <= 0 or img.height() <= 0 or img.width() * img.height() > 40_000_000:
                raise ValueError(f"Decoded image dimensions {img.width()}x{img.height()} exceed 40M pixel limit")
            delay_ms = reader.nextImageDelay()
            cs = round(delay_ms / 10) or 10   # driver: delay||10
            frames.append((fit_frame(img, fit), max(cs, 1)))
            if not reader.supportsAnimation() or not reader.jumpToNextImage():
                break
    if not frames:
        raise ValueError(f"No frames decoded from {path}")
    return frames


def build_packets(payload):
    total = -(-len(payload) // CHUNK)
    packets = []
    for i in range(total):
        data = payload[i * CHUNK:(i + 1) * CHUNK].ljust(CHUNK, b"\x00")
        hdr = bytes([0xAA, CMD_USER_ANIMATION, i & 255, i >> 8,
                     total & 255, total >> 8, 0x50, 0x06])
        packets.append(hdr + data)
    return packets


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("file", nargs="?")
    ap.add_argument("--solid", nargs=3, type=int, metavar=("R", "G", "B"))
    ap.add_argument("--fit", choices=["contain", "cover"], default="contain")
    ap.add_argument("--max-frames", type=int, help="tftMaxFrames from read_info.py")
    ap.add_argument("--big-endian", action="store_true")
    ap.add_argument("--save")
    a = ap.parse_args()

    if a.solid:
        r, g, b = a.solid
        frames = [(None, 10)]
        pix = [rgb565(r, g, b, a.big_endian) * (W * H)]
    elif a.file:
        frames = load_frames(a.file, a.fit)
        pix = None
    else:
        ap.error("give an image/GIF file or --solid R G B")

    if len(frames) > 1 and a.max_frames is None:
        ap.error(f"{len(frames)} frames: pass --max-frames N (run read_info.py to get "
                 f"the keyboard's real limit). Refusing to guess.")
    limit = min(a.max_frames or HARD_MAX_FRAMES, HARD_MAX_FRAMES)
    if len(frames) > limit:
        print(f"note: {len(frames)} frames in file, keeping the first {limit}")
        frames = frames[:limit]
        if pix: pix = pix[:limit]

    if pix is None:
        pix = [pixels_of(img, a.big_endian) for img, _ in frames]
    payload = frame_table([d for _, d in frames]) + b"".join(pix)
    if a.save:
        open(a.save, "wb").write(payload)
    packets = build_packets(payload)
    print(f"{len(frames)} frame(s), payload {len(payload)} bytes -> "
          f"{len(packets)} packets of {len(packets[0])} bytes")
    print(f"frame delays (1/100 s): {[d for _, d in frames][:12]}"
          f"{' ...' if len(frames) > 12 else ''}\n")
    for p in packets[:6] + (packets[-2:] if len(packets) > 6 else []):
        print(f"OUT len {len(p)}  {' '.join(f'{b:02x}' for b in p[:16])}")
    if len(packets) > 8:
        print(f"... ({len(packets) - 8} more)")


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception:
        traceback.print_exc()
    if sys.stdin.isatty():
        input("\nPress Enter to close...")
