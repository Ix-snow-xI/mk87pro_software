# Third-Party Notices

This project uses the following third-party open-source packages (pinned in `requirements.txt`):

## PySide6 / shiboken6 (Qt for Python)

- **Version:** `6.12.1`
- **License:** GNU Lesser General Public License v3.0 (LGPL-3.0) / GPL-3.0 / Qt Commercial
- **Copyright:** The Qt Company Ltd. and contributors
- **Notes:** Used for the desktop GUI (`QtCore`, `QtGui`, `QtWidgets`) via standard dynamic linking to the PySide6 / Qt6 shared libraries installed by `pip`. Under LGPL-3.0, users may replace or relink the PySide6 / Qt6 libraries in their own environment.

## Pillow

- **Version:** `13.0.0`
- **License:** Historical Permission Notice and Disclaimer (HPND / MIT-CMU)
- **Copyright:** Fredrik Lundh, Alex Clark, and Pillow contributors
- **Notes:** Used for safe image and animated GIF decoding (`GIF`, `PNG`, `JPEG`, `BMP`, `WEBP`) with pixel-count and decompression-bomb limits.

## hidapi (cython-hidapi)

- **Version:** `0.15.0`
- **License:** Dual-licensed under GPL-3.0, BSD-3-Clause, or the original HIDAPI license (selected under BSD-3-Clause terms where applicable)
- **Copyright:** Alan Ott, Signal 11 Software, and contributors
- **Notes:** Used for cross-platform USB HID enumeration and report I/O.
