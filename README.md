# MK87 Pro Desktop Tool (Unofficial)

> **WARNING: Unofficial software. No warranty. Writes to your keyboard's internal storage.**
>
> Use at your own risk. Sending malformed or wrong-model packets to keyboard flash can cause unexpected behaviour. Screen uploads are only enabled for devices explicitly verified and listed in `devices/`.

Unofficial Windows desktop tool for the **Ajazz x Nacodex MK87 Pro** (USB cable `0c45:8047`), focused on uploading images and animated GIFs to the built-in `240x135` TFT screen, with keymap, Fn layer, lighting, macro, and JSON backup utilities.

## What It Does

- **TFT Screen Uploader:** Load `PNG`, `JPEG`, `BMP`, `WEBP`, or animated `GIF` files, crop/zoom/pan to `240x135`, preview animations, and upload over USB HID (`0xFF67`, 4096-byte chunks, RGB565).
- **Safe Limits & Backup:** Enforces file size (25 MB), pixel count (40M px), and `tftMaxFrames` read from `GET_DEVICE_INFO` at runtime; saves the last good payload as SHA-256-verified JSON with a **Restore Last Screen** button.
- **Read-Only Probe (`tools/read_info.py`):** Safely queries `GET_DEVICE_INFO (0x10)` on vendor HID interfaces without writing to flash.
- **Offline Demo Mode (`--demo`):** Test the full UI and packet builder without hardware connected.
- **100% Offline:** Zero network calls, zero telemetry, no `subprocess`/`eval`/`exec`/`pickle`.

## Supported Devices

| Model / Connection | Tested by author | Reported by users | Untested |
| --- | --- | --- | --- |
| Ajazz x Nacodex MK87 Pro (USB cable `0c45:8047`) | **Yes** (`devices/mk87_pro_usb.json`) | — | — |
| Ajazz x Nacodex MK87 Pro (2.4G dongle `0c45:fefe`) | — | — | **Yes** (screen uploads blocked) |
| Other AJAZZ / Nacodex keyboards | — | — | **Yes** (refused by default) |

Unknown devices are **refused by default**. Connecting an unlisted device requires an explicit *"untested device, use at your own risk"* confirmation, and screen uploads remain blocked for untested devices and 2.4G dongles.

## Windows 10 Install

1. Install **Python 3.13** (from python.org, with `pip` enabled).
2. Clone or download this repository and open PowerShell in the project folder:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

## How to Run

### Desktop App

```powershell
# Connect to MK87 Pro over USB cable (0c45:8047)
python app.py

# Launch in offline Demo Mode (no keyboard required)
python app.py --demo
```

### Dry-Run TFT Packet Builder (`tools/tft_pack.py`)

Builds and inspects `0x50` packets offline without talking to hardware:

```powershell
python tools/tft_pack.py path\to\image.png
python tools/tft_pack.py path\to\anim.gif --max-frames 140
python tools/tft_pack.py --solid 0 66 65
```

### Run Unit Tests

```powershell
python -m unittest discover -s tests
```

## My Keyboard Is Not Supported

If your AJAZZ-based keyboard is not listed in `devices/`:

1. Connect the keyboard via **USB cable**.
2. Run the read-only probe tool:

```powershell
python tools/read_info.py
```

3. Open a GitHub issue using the **Device Report** template (`.github/ISSUE_TEMPLATE/device_report.md`) and paste the terminal output of `tools/read_info.py`.
4. Before posting, check the output and remove any personal file paths or serial numbers if any appear.

## License & Third-Party Notices

- License: see [LICENSE](LICENSE) (placeholder until selected).
- Third-party libraries (PySide6 LGPL-3.0, Pillow, hidapi): see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
- Security reporting: see [SECURITY.md](SECURITY.md).
