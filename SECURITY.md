# Security Policy

## Scope

This is an offline desktop utility that sends USB HID packets directly to compatible keyboard hardware. Security and safety issues include:

- Bypassing `src/guard.py` (for example allowing `0x0F`, `0x4F`, commands `>= 0x80`, or malformed headers/lengths)
- Sending packets to unverified VID/PIDs or 2.4G dongles without explicit user confirmation / safety blocks
- Image parser or decompression-bomb bypasses in `safe_read_image_frames()`
- Deserialization or path-traversal issues in JSON backups/profiles/device files
- Accidental network calls, telemetry, or dynamic code execution (`subprocess`, `eval`, `exec`, `pickle`)

## Reporting a Problem

Please **do not** open a public issue with exploit payloads or personal hardware logs.

1. If the repository has GitHub **Private Vulnerability Reporting** enabled, use **Security -> Advisories -> Report a vulnerability**.
2. Otherwise, open an issue with minimal reproduction details (omit serial numbers, local `C:\Users\...` paths, and raw personal logs) and ask for a private contact channel.

## Built-in Safety Boundaries

- Every outgoing HID packet must pass `guard()` in `src/guard.py`.
- Unknown devices are refused by default; 2.4G dongles are blocked for TFT uploads.
- Image decoding enforces a 25 MB file cap, 40M pixel cap, format allow-list (`GIF`, `PNG`, `JPEG`, `BMP`, `WEBP`), and treats `DecompressionBombWarning` as an error.
- All backups and device profiles are schema-validated JSON; no `pickle`, `eval`, `exec`, `subprocess`, or network code is used.
