# Ajazz / Nacodex MK87 Pro HID Protocol

This document describes the USB HID protocol used by this tool in original words. Every fact is tagged with its evidence level:

- **[Verified on real keyboard]**: Observed directly in live HID traffic on a physical Ajazz x Nacodex MK87 Pro (`0c45:8047`, firmware `1.19`).
- **[From web driver behaviour]**: Inferred from observing how the official web configurator behaves when talking to compatible keyboards.
- **[Unverified]**: Not yet tested on physical hardware.

---

## 1. USB & 2.4G Interfaces

- **USB cable (`0c45:8047`)** — **[Verified on real keyboard]**:
  - Configuration interface: `usage_page = 0xFF68`, `usage = 0x61`, 64-byte input/output reports (Report ID `0x00` prepended on `hidapi` writes).
  - TFT bulk interface: `usage_page = 0xFF67`, `usage = 0x61`, 64-byte input report / 4104-byte output report (Report ID `0x00` prepended on `hidapi` writes).
- **2.4G wireless dongle (`0c45:fefe`)** — **[Verified on real keyboard / Unverified for TFT]**:
  - Configuration interface: `usage_page = 0xFF60`, `usage = 0x61`, 32-byte input/output reports.
  - No `0xFF67` bulk interface is exposed over 2.4G. TFT screen uploads over 2.4G are **[Unverified]** and blocked in this tool.
- **Accepted vendor usage pages** — **[From web driver behaviour]**:
  - `0xFF68`, `0xFF80`, `0xFF60`, `0xFF00`, `0xFF01`, `0xFF1B` for configuration; `0xFF67` for bulk TFT transfer.

---

## 2. Standard Command Framing (Configuration Interface)

- **[Verified on real keyboard]**:
  - Packet size `P`: `64` bytes on USB (`0xFF68`), `32` bytes on 2.4G (`0xFF60`).
  - Chunk capacity: `P - 8` payload bytes (`56` bytes on USB, `24` bytes on 2.4G).
  - **Request header (bytes `0..7`)**:
    - `0`: `0xAA`
    - `1`: command ID
    - `2`: chunk payload length (`<= P - 8`)
    - `3..4`: byte offset `addr` (uint16 little-endian, advances by `P - 8` per chunk)
    - `5`: extra header byte 0 (usually `0x00`)
    - `6`: `0x01` on final chunk, `0x00` otherwise (unless overridden)
    - `7`: extra header byte 2 (usually `0x00`)
    - `8..P-1`: payload bytes, zero-padded
  - **Reply header (bytes `0..7`)**:
    - `0`: `0x55`
    - `1`: echoed command ID
    - `2`: echoed length / status
    - `3..4`: echoed `addr` (uint16 LE)
    - `8..P-1`: reply payload

---

## 3. `GET_DEVICE_INFO` (`0x10`, 48-byte reply payload)

- **[Verified on real keyboard]**:
  - Request: `AA 10 30 00 00 00 01 00 ...`
  - Reply starts with `55 10 30 00 00 00 01 00`.
  - Key payload offsets (starting at byte `8` of the HID report):
    - `0`: `romSize` (`0x40` = 64)
    - `1`: `macroSpaceFlag`
    - `2..3`: `macroSpaceRaw` (uint16 LE)
    - `4..5`: `vid` (uint16 LE, `0x0C45`)
    - `6..7`: `pid` (uint16 LE, `0x8047`)
    - `8..9`: firmware version (BCD uint16 LE, e.g. `0x0119` = `1.19`)
    - `10..11`: `sensor` (uint16 LE, `0xFFFF` on non-magnetic switches)
    - `12..13`: `manufacturer` ID (uint16 LE)
    - `14..15`: `product` ID (uint16 LE)
    - `16`: `workMode` (`0` = USB, `1` = Bluetooth, `2` = 2.4G)
    - `17`: `batteryLevel` (`0..100`)
    - `18`: `chargeStatus`
    - `19`: `currentProfile`
    - `22..23`: `tftMaxFrames` (uint16 LE; `140` on MK87 Pro `1.19`)
    - `24..25`: `gifMaxFrames` (uint16 LE)
    - `26..27`: `ledMaxFrames` (uint16 LE)
    - `28`: `tftDirection` (`0` = landscape `240x135`, `1` = portrait `135x240`, `255` = no TFT) — **[From web driver behaviour]** for values `1` and `255`; `0` **[Verified on real keyboard]**
    - `35`: `tftColorByteOrder` (`0` = RGB565 little-endian `[lo, hi]`, `1` = big-endian `[hi, lo]`) — `0` **[Verified on real keyboard]**; `1` **[From web driver behaviour]**
    - `36..37`: `externalVersion` (BCD uint16 LE; `0xFFFF` = none)

---

## 4. TFT Screen Upload (`SET_TFT_USER_ANIMATION`, `0x50`)

- **No pixel readback** — **[From web driver behaviour]**:
  - There is no command to read stored TFT images or animations back from the keyboard. Only metadata (`tftMaxFrames`, `tftDirection`, `tftColorByteOrder`, `tftDisplayTime`, Fn screen bindings) can be read.
- **Pixel format & orientation** — **[Verified on real keyboard]**:
  - Uncompressed 16-bit RGB565 (`R:5`, `G:6`, `B:5`), row-major left-to-right, top-to-bottom.
  - On MK87 Pro (`0c45:8047`), `240 x 135` pixels = `64,800` bytes per frame, little-endian `[lo, hi]`.
- **256-byte frame table** — **[Verified on real keyboard / From web driver behaviour]**:
  - Initialized to `255` (`0xFF`) for all 256 bytes.
  - `table[0] = frame_count` (`1..tftMaxFrames`, hard architectural cap `255`).
  - For `i` in `0 .. frame_count - 2`: `table[i + 1] = min(delay_cs * 5, 255)`, where `delay_cs` is the GIF frame delay in centiseconds (`10 ms` units), encoded in `2 ms` ticks (clamped at `255` = `510 ms`).
  - `table[frame_count] = 0x00` terminator.
  - For a 1-frame static image: `table[0] = 0x01`, `table[1] = 0x00`, `table[2..255] = 0xFF`.
- **Data stream** — **[Verified on real keyboard]**:
  - `stream = frame_table_256B + frame_0_rgb565 + ... + frame_(n-1)_rgb565`.
  - For 1 frame (`240x135`): `256 + 64,800 = 65,056` bytes (`16` chunks of `4096` bytes; final chunk zero-padded).
- **Bulk packet format (`0xFF67`, 4104 bytes)** — **[Verified on real keyboard]**:
  - `byte[0]`: `0xAA`
  - `byte[1]`: `0x50` (`SET_TFT_USER_ANIMATION`)
  - `byte[2..3]`: `chunk_index` (`0 .. total_chunks - 1`, uint16 LE)
  - `byte[4..5]`: `total_chunks` (uint16 LE)
  - `byte[6]`: `0x50`
  - `byte[7]`: `0x06`
  - `byte[8..4103]`: `4096`-byte slice of `stream`, zero-padded.
- **Acknowledgement & commit** — **[Verified on real keyboard]**:
  - Each packet must receive a reply starting with `55 41` (timeout `2000 ms`, up to `3` retries per packet).
  - No separate start or finish command is sent; the screen updates when the final chunk is acknowledged.

---

## 5. Other Configuration Commands

- **`GET_GAME_MODE` (`0x11`, 56B) / `SET_GAME_MODE` (`0x21`, 56B)** — `0x11` **[Verified on real keyboard]**, `0x21` **[From web driver behaviour]**.
- **`GET_KEY` (`0x12`, 512B) / `SET_KEY` (`0x22`, 512B)** — `0x12` **[Verified on real keyboard]**, `0x22` **[From web driver behaviour]**. 128 slots × 4 bytes `[pageType, param1, param2, param3]`.
- **`GET_FN_KEY` (`0x16`, 512B) / `SET_FN_KEY` (`0x26`, 512B) / `GET_DEFAULT_FN_KEY_MATRIX` (`0x1C`, 512B)** — reads **[Verified on real keyboard]**, writes **[From web driver behaviour]**.
- **`GET_LED_EFFECT` (`0x13`, 16B) / `SET_LED_EFFECT` (`0x23`, 16B)** — `0x13` **[Verified on real keyboard]**, `0x23` **[From web driver behaviour]**.
- **`GET_CUSTOM_LED_DATA` (`0x14`, 512B) / `SET_CUSTOM_LED_DATA` (`0x24`, 512B)** — `0x14` **[Verified on real keyboard]**, `0x24` **[From web driver behaviour]**.
- **`GET_MACRO` (`0x15`, 400B index + records) / `SET_MACRO` (`0x25`)** — `0x15` **[Verified on real keyboard]**, `0x25` **[From web driver behaviour]**.
- **2.4G async packets** — **[From web driver behaviour]**: `55 FC 04` (disconnect), `55 FC 05` (reset), `55 FC 06` (sleep), `A6 FF 01` (wake).

---

## 6. Forbidden Commands (Never Sent)

The following commands are permanently blocked in `src/guard.py` and never implemented or sent:

- `0x0F` (factory reset)
- `0x4F` (flash download)
- `>= 0x80` (OTA firmware update / restricted commands)
- Serial-number write commands
