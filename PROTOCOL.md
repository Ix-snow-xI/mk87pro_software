# Ajazz / Nacodex MK87 Pro HID Protocol

All packet layouts below are verified from `layout-classic-7emdNSzZ.js` (`$Y`, `eX`, `tX`, `fX`, `pX`, `mX`, `jX`, `NX`, `FX`, `LX`, `PX`, `RX`, `zX`, `BX`, `VX`, `eZ`, `tZ`, `DZ`) and cross-checked against the live WebHID capture on `0c45:8047` (`2026-12-07 08:23:57 UTC`).

## 1. USB / 2.4G Interfaces

| Mode | VID:PID | Product Name | Interface | Usage Page / Usage | Report Size | Matched Bundle Config |
| --- | --- | --- | --- | --- | --- | --- |
| USB cable | `0c45:8047` | `AJAZZ KEYBOARD` | `iface=2` | `0xff68` / `0x61` | 64B in / 64B out (Report ID 0) | `3141-32839-AJAZZ KEYBOARD.ts` (`jH`) |
| 2.4G dongle | `0c45:fefe` | `2.4G Dongle` | `iface=3` | `0xff60` / `0x61` | 32B in / 32B out (Report ID 0) | `3141-65278-2.4G Dongle-1-18.ts` (`CG`) |

Notes:
- Output reports use **Report ID 0** (`hidapi` requires prepending `0x00` to every write).
- In `0c45:8047`, `iface=3` (`0xff67`) is TFT bulk transfer (out=4104B) and `iface=1` (`0xffff`) is input-only (3B).
- In `0c45:fefe`, `iface=4` (`0xff59`, 64B) is **not** in the web driver's `ue()` usage-page list (`0xff68, 0xff80, 0xff60, 0xff00, 0xff01, 0xff1b`). When the keyboard is connected over USB cable (`0c45:8047`), the 2.4G dongle `0c45:fefe` has no wireless link to the keyboard so `iface=3` times out.
- Both `jH` (USB) and `CG` (2.4G `1-18`) share the identical 87-key TKL matrix, lighting bounds (`brightness 1..6`, `speed 1..6`), macro support, Fn layer (`fnDisabledKeyIds: [1..12]`), and non-magnetic switch status (`sensor=0xFFFF`).

## 2. Framing and Chunking (`$Y`, `eX`, `tX`)

- **Packet size (`P`)**: `64` on USB (`0xff68`), `32` on 2.4G (`0xff60`).
- **Chunk payload capacity**: `P - 8` (`56` bytes on USB, `24` bytes on 2.4G).
- **Request header (bytes 0..7)**:
  - `0`: `0xAA`
  - `1`: `cmd`
  - `2`: `length` (bytes in this chunk, `<= P - 8`)
  - `3..4`: `addr` (uint16 little-endian, advances by `P - 8` per chunk)
  - `5`: optional `otherHeader[0]` (default `0x00`)
  - `6`: `is_last_packet` (`0x01` on final chunk, `0x00` otherwise; overridden if `otherHeader[1]` is set)
  - `7`: optional `otherHeader[2]` (default `0x00`)
  - `8..P-1`: payload (zero-padded)
- **Reply header (bytes 0..7)**:
  - `0`: `0x55`
  - `1`: echoed `cmd`
  - `2`: echoed `length` (or status)
  - `3..4`: echoed `addr` (uint16 LE)
  - `8..P-1`: reply payload
- **Retry**: Wait 500 ms default (up to 2000 ms on `frameVersion === 1`), retry up to 3 times.

## 3. Verified Commands

### 3.1 `GET_DEVICE_INFO` (`0x10`, 48 bytes)

- **Source**: `fX` in `layout-classic-7emdNSzZ.js`.
- **Live USB capture**:
  - TX: `aa 10 30 00 00 00 01 00 ...`
  - RX: `55 10 30 00 00 00 01 00 40 00 00 0c 45 0c 47 80 19 01 ff ff 01 00 12 00 00 64 02 00 00 00 8c 00 ...`
- **Payload offsets**:
  - `0`: `romSize` (`0x40` = 64)
  - `1`: `macroSpaceFlag` (`0`)
  - `2..3`: `macroSpaceRaw` uint16 LE (`0x0C00` = 3072; `macroSpaceSize = raw if byte[1] == 1 else 512`)
  - `4..5`: `vid` uint16 LE (`0x0C45`)
  - `6..7`: `pid` uint16 LE (`0x8047`)
  - `8..9`: `version` BCD uint16 LE (`0x0119` -> `"1.19"`)
  - `10..11`: `sensor` uint16 LE (`0xFFFF` -> non-magnetic)
  - `12..13`: `manufacturer` uint16 LE (`1`)
  - `14..15`: `product` uint16 LE (`18` / `0x0012` -> matches `Dongle-1-18`)
  - `16`: `workMode` (`0`=USB, `1`=BT, `2`=2.4G)
  - `17`: `batteryLevel` (`0x64` = 100%)
  - `18`: `chargeStatus` (`2`)
  - `19`: `currentProfile` (`0`)
  - `20..21`: `axisInfo` (`0`)
  - `22..23`: `tftMaxFrames` (`0x008C` = 140)
  - `24..25`: `gifMaxFrames`, `26..27`: `ledMaxFrames`, `28`: `tftDirection`, `29`: `rtPrecision`
  - `30`: `frameVersion` (`0`), `31`: `lightingVersion` (`0`), `32`: `firmwareStatus` (`0`), `33`: `maxProfile` (`0`)
  - `35`: `tftColorByteOrder`, `36..37`: `externalVersion` BCD (`0xFFFF` = none)

### 3.2 `GET_GAME_MODE` (`0x11`, 56B) / `SET_GAME_MODE` (`0x21`, 56B)

- **Source**: `pX` / `mX`.
- **Live USB capture**:
  - TX: `aa 11 38 00 00 00 01 00 ...`
  - RX: `55 11 38 00 00 00 01 00 00 00 00 05 02 00 ...`
- **Payload offsets**:
  - `1`: bit0 `isDisableWinKey`, bit1 `isDisableAltTab`, bit2 `isDisableAltF4`
  - `2`: `fnSwitch`, `3`: `sleepTime` (`5`), `4`: `keyDelay` (`2`), `5`: `reportRate`, `6`: `systemMode`, `7`: `tftDisplayTime`
  - `8`: `topDeadZone * 100`, `9`: `bottomDeadZone * 100`, `11`: `stabilityMode`, `14`: `autoCalibration`, `15`: `singleKeyWakeup`, `16`: `pushButtonMode`, `17`: `nkroSwitch`
  - `18..19`: `wirelessReportRate` uint16 LE, `20`: `powerMode`, `21`: `gamepadSwitch`, `22`: `gamepadType`, `23`: `officeMode`, `24`: `lightPositionControl`

### 3.3 Keymap & Fn Layer: `GET_KEY` (`0x12`), `SET_KEY` (`0x22`), `GET_FN_KEY` (`0x16`), `SET_FN_KEY` (`0x26`), `GET_DEFAULT_FN_KEY_MATRIX` (`0x1C`)

- **Source**: `jX`, `NX`, `FX`, `LX`, `PX`, `MY`, `NY`.
- **Size**: **512 bytes** (128 slots × 4 bytes). On USB 64B packets: 9 chunks (`8 × 56B + 8B`, addresses `0x0000` .. `0x01F8`).
- **Live USB capture**:
  - `aa 12 38 00 00 ...` -> `55 12 38 00 00 ... 02 00 29 00 02 00 3a 00 ...` (slot 0 = Esc `0x29`, slot 1 = F1 `0x3A`).
  - `aa 16 38 ...` and `aa 1c 38 ...` returned 512 bytes each; Fn slots contain `0d 00 00 <func>` entries (e.g. slot 33 `Q` = `0d 00 00 02` BT1, slot 83 `Space` = `0d 00 00 01`).
- **4-byte slot encoding (`[pageType, param1, param2, param3]`)**:
  - `pageType = 0` (`DEFAULT`): `[0x00, 0, 0, 0]` (unmapped / default)
  - `pageType = 1` (`MOUSE`): `[0x01, subtype (1=button, 3=wheel), value, 0]`
  - `pageType = 2` (`KEYBOARD`): `[0x02, modifier_mask (0 for normal key), hid_usage, 0]`
  - `pageType = 3` (`CONSUMER_KEY`): `[0x03, usage_lo, usage_hi, 0]` (e.g. `03 e9 00 00` = Vol+, `03 ea 00 00` = Vol-)
  - `pageType = 6` (`MACRO`): `[0x06, macro_id (0..99), mode, count]`
  - `pageType = 7` (`CB` combo): `[0x07, param1, param2, param3]`
  - `pageType = 13` (`FUNC`): `[0x0D, (id>>16)&0xFF, (id>>8)&0xFF, id&0xFF]`

### 3.4 Lighting Effect: `GET_LED_EFFECT` (`0x13`, 16B) / `SET_LED_EFFECT` (`0x23`, 16B)

- **Source**: `RX` / `zX`.
- **Live USB capture**:
  - TX: `aa 13 10 00 00 00 01 00 ...`
  - RX: `55 13 10 00 00 00 01 00 03 00 ff ff 00 00 00 00 00 06 03 00 00 00 00 00`
  - Decoded: `mode=3`, RGB=`(0, 255, 255)`, `colorMode=0`, `brightness=6`, `speed=3`, `direction=0`.
- **Payload offsets (16 bytes)**:
  - `0`: `mode` (`128` = custom per-key RGB)
  - `1..3`: primary `red`, `green`, `blue`
  - `4`: `driverSetting` (`SET_LED_EFFECT` always writes `0xFF`)
  - `5..7`: secondary `red`, `green`, `blue`
  - `8`: `colorMode` (`0`=fixed RGB, `1`=rainbow/cycle depending on mode)
  - `9`: `brightness` (`1..6` on MK87 Pro, `0` = off)
  - `10`: `speed` (`1..6` on MK87 Pro)
  - `11`: `direction`
  - `12`: `effectModeType`
  - `14`: `checkCodeL` (`SET_LED_EFFECT` always writes `0xAA`)
  - `15`: `checkCodeH` (`SET_LED_EFFECT` always writes `0x55`)

### 3.5 Per-Key Custom RGB: `GET_CUSTOM_LED_DATA` (`0x14`, 512B) / `SET_CUSTOM_LED_DATA` (`0x24`, 512B)

- **Source**: `BX` / `VX`.
- **Live USB capture**: `aa 14 38 ...` × 9 chunks (`512B`).
- **Format**: 128 slots × 4 bytes `[ledId, red, green, blue]`. On write, `ledId = slot_index (0..127)`.

### 3.6 Macros: `GET_MACRO` (`0x15`) / `SET_MACRO` (`0x25`)

- **Source**: `eZ` / `tZ`.
- **Live USB capture**: `aa 15 38 ...` × 8 chunks (`400B` = `0x0190`, addresses `0x0000..0x0188`).
- **Index table (`addr 0..399`, 400 bytes)**: 100 entries × uint32 LE byte offset (`0` = empty macro slot).
- **Macro record at `offset` (`>= 400`)**:
  - Header (4 bytes at `offset`): uint16 LE `word_count = action_count * 2`, followed by `0x00 0x00`.
  - Body (`action_count × 4` bytes at `offset + 4`):
    - `0..1`: `delay` ms (uint16 LE)
    - `2`: `keyCode` (HID key or mouse button)
    - `3`: flags — bit 7 (`0x80`) = `isPress`, bits 6..4 = `actionType` (`0x90`/`0x10` for mouse/type 1-2 press/release; `0xB0`/`0x30` for keyboard press/release).
- **Write (`SET_MACRO`)**: First sends 400B index table with `isNeedLastPacketFlag=False` (`addrStart=0`), then sends concatenated macro records at `addrStart=400` with `isNeedLastPacketFlag=True`.

### 3.7 2.4G Async Notifications (`_X`, `yX`, `bX`, `vX`)

- `55 FC 04 ...`: 2.4G disconnected
- `55 FC 05 ...`: Keyboard reset
- `55 FC 06 ...`: 2.4G entered sleep
- `A6 FF 01 ...`: 2.4G woke up

### 3.8 Forbidden Commands (Never Implemented)

`SET_FACTORY_RESET (0x0F)`, `SET_FLASH_DOWNLOAD (0x4F)`, all `OTA_*` (`>= 0x80` except `SET_PROFILE 0x90`), serial-number writes.
