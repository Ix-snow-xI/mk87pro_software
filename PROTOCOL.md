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

## 4. TFT Screen Protocol (`layout-classic-7emdNSzZ.js`)

All TFT code for the `"default"` keyboard protocol (`oX`) and `"classic"` UI (`Z9` / `pSe`) is bundled directly inside `layout-classic-7emdNSzZ.js`. None of the TFT operations use `SET_FLASH_DOWNLOAD (0x4F)`, `SET_FACTORY_RESET (0x0F)`, or any `OTA_*` command (`SET_FLASH_DOWNLOAD:79` appears once in `lX` at line 4030 col 18363 / offset `1931084` and is never referenced elsewhere).

### 4.1 Screen Resolution, Orientation, Pixel Format, and Byte Order

- **Matched MK87 Pro `tftConfig`**:
  - USB config `jH` (`3141-32839-AJAZZ KEYBOARD.ts`, line 3965 col 222432 / offset `1195219`):
    `routesName:["customKeys","lighting","macro","tft","settings"]`, `tftConfig:{name:"AK980_PRO",localforageKey:"w240h135",width:240,height:135}`.
  - 2.4G config `CG` (`3141-65278-2.4G Dongle-1-18.ts`, line 3977 col 78022 / offset `1665880`):
    `routesName:["customKeys","lighting","macro","settings"]` (note: **none** of the 2.4G configs in the bundle expose `"tft"` in `routesName`), `tftConfig:{name:"AK980_PRO",localforageKey:"w240h135",width:240,height:135}`.
- **Orientation (`tftDirection`, `GET_DEVICE_INFO` payload byte `28`)**:
  - `dX` (line 4030 col 20009): `if(n.tftDirection===255&&t.routesName.includes("tft")&&(t.routesName=t.routesName.filter(e=>e!=="tft")))` — `255` (`0xFF`) means no TFT screen.
  - `Z9` (line 5257, offset `3368916`): `if(e===1){let e=s?.width,t=s?.height;l.value={...s,name:(s?.name||"")+"_h",width:t,height:e,...}}` — `0` = landscape **`240 × 135`** (`32,400` px, **`64,800` bytes/frame**); `1` = portrait **`135 × 240`**.
  - Live MK87 Pro capture (`0c45:8047`, FW `1.19`): `tftDirection = 0` -> **`240 × 135`**, row-major left-to-right (`x = 0..239`), top-to-bottom (`y = 0..134`). `tftConfig.dataTransform` is undefined on MK87 Pro, so `zB(e, width, height, dataTransform)` (line 3965 col 38530) performs no rotation or flip.
- **Pixel format — uncompressed 16-bit RGB565**:
  - Source `IB` and `LB` (line 3965 col 38389 / offset `1011176`):
    ```js
    IB=e=>(e.r&248)<<8|(e.g&252)<<3|(e.b&248)>>3,
    LB=e=>[e>>8&255,e&255]
    ```
  - Bit layout of `val = IB({r, g, b})`: bits `15..11` = `R >> 3` (5 bits), bits `10..5` = `G >> 2` (6 bits), bits `4..0` = `B >> 3` (5 bits). `LB(val)` returns `[hi, lo]`.
- **Byte order (`tftColorByteOrder`, `GET_DEVICE_INFO` payload byte `35`)**:
  - Source `de()` in `Z9` (line 5257, offset `3377127`) and `BB` (line 3965 col 38922):
    ```js
    let [o,s]=LB(IB({r:n,g:r,b:i}));
    c.value.tftColorByteOrder===1?e.push(o,s):e.push(s,o)
    ```
  - `tftColorByteOrder === 1`: **big-endian** `[hi, lo]`.
  - `tftColorByteOrder === 0`: **little-endian** `[lo, hi]` (uint16 LE).
  - Live MK87 Pro capture (`0c45:8047`, FW `1.19`): `tftColorByteOrder = 0` -> **little-endian `[lo, hi]`**.

### 4.2 Frame Storage, Multi-Frame GIF Delays, and Stream Layout (`RB`, `Wre`, `Gre`, `de`)

Both single-frame static images and multi-frame GIF animations use the same user-animation upload path (`saveGif` -> `de()` -> `setTftUserAnimation` / `fZ`, command `0x50`):

1. **Frame delay units (`Wre` / `Gre`, line 4594 / offset `2186422`)**:
   - GIF import (`Wre`) uses `p8.GifReader` (omggif), storing each frame's GIF Graphic Control Extension delay in **centiseconds (`10 ms` units)** clamped to `>= 1`: `delay: Math.max(i.delay || 10, 1)` (default `10` = `100 ms`).
   - Static image import (`Gre`) produces 1 frame with `delay: 100` (`1000 ms`).
2. **256-byte animation header (`RB`, line 3965 col 38451 / offset `1011244`)**:
   ```js
   RB=e=>{let t=e.length,n=new Uint8Array(256).fill(255);n[0]=t;for(let r=0;r<t-1;r++)n[r+1]=Math.min(e[r]*5,255);return n[t]=0,n}
   ```
   - Fixed **256 bytes**, initialized to `0xFF` (`255`).
   - `header[0] = frame_count` (`t`, `uint8`, `1..140` on MK87 Pro).
   - For `r` in `0 .. t - 2`: `header[r + 1] = min(delay_cs[r] * 5, 255)` (delay encoded in **`2 ms` ticks**, `5..255` = `10 ms .. 510 ms`).
   - `header[t] = 0x00` (note the driver loop bound `r < t - 1` followed by `n[t] = 0`: for a 1-frame static image `t = 1`, `header[0] = 0x01`, `header[1] = 0x00`, `header[2..255] = 0xFF`; for `t` frames, `header[t]` is overwritten with `0x00` terminator while `header[t+1..255]` remain `0xFF`).
3. **Concatenated payload stream (`fZ`, line 4030 col 50229 / offset `1962000`)**:
   - `stream = header_256B || frame_0_rgb565 || frame_1_rgb565 || ... || frame_(t-1)_rgb565`.
   - Total byte length for `t` frames at `240 × 135`: `256 + t * 64800` bytes (for 1 frame: **`65,056` bytes**).

### 4.3 Packet Splitting, Bulk Interface, Headers, and Upload Lifecycle (`rX`, `fZ`, `pZ`, `mZ`, `$Y`, `eX`)

- **Target HID interface (`rX`, line 4030 col 16207 / offset `1927978`)**:
  ```js
  rX=async(e,t=65383)=>{let n=(await navigator.hid.getDevices()).find(n=>n.collections.some(r=>r.usagePage===t&&n.productId===e));return n?(n.opened||await n.open(),n):(!1)}
  ```
  - When `connectType === "USB"` (`0c45:8047`), `fZ`, `pZ`, and `mZ` open the separate bulk HID collection with **`usagePage = 0xFF67` (`65383`)** (`iface=3` on `0c45:8047`), whose Output Report size is **`4104` bytes** (Report ID `0`; `hidapi` writes `0x00` + `4104` bytes).
  - Payload bytes per packet: `c = reportCount - 8 = 4104 - 8 = 4096` bytes (`0x1000`).
  - Total chunks: `total_chunks = ceil(stream.length / 4096)` (for 1 frame of `65,056` bytes: **`16` chunks** — chunks `0..14` carry `4096` data bytes each; chunk `15` carries the remaining `3616` bytes followed by `480` `0x00` padding bytes so the report is still `4104` bytes).
  - On 2.4G (`0c45:fefe`), no `0xFF67` interface exists and the official web driver disables the `"tft"` route (`CG.routesName` omits `"tft"`). Do **not** send `0x50` over `0c45:fefe` unless verified from real traffic.
- **`SET_TFT_USER_ANIMATION` (`0x50`, `fZ`, line 4030 col 50229 / offset `1962000`)**:
  ```js
  let i=new Uint8Array(8).fill(0);
  i[0]=170,i[1]=lX.SET_TFT_USER_ANIMATION,i[2]=e&255,i[3]=e>>8&255,i[4]=l&255,i[5]=l>>8&255,i[6]=80,i[7]=6,
  await $Y(s,{cmd:lX.SET_TFT_USER_ANIMATION,contentSize:c,data:t,headerCount:i.length,customHeader:i,timeout:2e3,responseCmd:lX.SET_LED_USER_ANIMATION})
  ```
  - Because `customHeader` (`o` in `eX`) is supplied, `eX` (`if(o)return c.set(o,0),r&&c.set(r,o.length),c`) **replaces** the standard `[0xAA, cmd, len, addr_lo, addr_hi, 0, is_last, 0]` header with:
    - `byte[0]`: `0xAA`
    - `byte[1]`: `0x50` (`SET_TFT_USER_ANIMATION`)
    - `byte[2..3]`: `chunk_index` (`0 .. total_chunks - 1`, **uint16 LE**)
    - `byte[4..5]`: `total_chunks` (`1 ..`, **uint16 LE**)
    - `byte[6]`: `0x50` (constant `80`)
    - `byte[7]`: `0x06` (constant `6`)
    - `byte[8..4103]`: `4096` bytes of stream slice `stream[chunk_index*4096 : (chunk_index+1)*4096]`, zero-padded to `4096` bytes.
  - **Reply / ACK**: Waits up to `2000 ms` (with up to `3` retries per chunk) on the **`0xFF67` device** for a reply whose `byte[0] == 0x55` and **`byte[1] == 0x41`** (`responseCmd: lX.SET_LED_USER_ANIMATION = 65 = 0x41`, **not** `0x50`!).
  - **Start / Send / Finish / Apply**: There is **no** separate start or finish command. Sending chunks `0` through `total_chunks - 1` starts on chunk `0` and commits/applies automatically when the final chunk (`chunk_index == total_chunks - 1`) is acknowledged.
- **Other TFT commands in `oX`**:
  - `SET_TFT_MATERIAL` (`0x4D`, `pZ`, line 4030 col 51262): Same `0xFF67` bulk interface (`4104B`), `customHeader = [0xAA, 0x4D, idx_lo, idx_hi, total_lo, total_hi, materialId_lo, materialId_hi]`, raw 1-frame RGB565 payload (`64,800` bytes via `UB("image", ...)` with **no** 256B `RB` header), expects `55 4D` (`timeout = 2000 ms`, `maxRetries = 3`). Only enabled if `tftConfig.materialIds?.includes(0)` (**not** set on MK87 Pro).
  - `SET_TFT_BUILT_IN_INDEX` (`0x51`, `mZ`, line 4030 col 52183): Sent before `0x50` only if `tftConfig.builtInCount > 1` (**not** set on MK87 Pro, where `builtInCount` defaults to `1`). Uses `0xFF67` on USB with standard `eX` header `[0xAA, 0x51, 0x01, 0x00, 0x00, 0x00, 0x01, 0x00, index & 0xFF, 0...]`, `maxRetries = 0`, `timeout = 50 ms` (`2000 ms` if `frameVersion === 1`).
  - **TFT Clock Sync** — `setTftDateTime` (`hZ`, line 4030 col 52629 / offset `1964400`):
    Sent on the **main configuration interface** (`0xFF68` 64B on USB, `0xFF60` 32B on 2.4G!) using `SET_TEMPORARY_COMMAND_DATA` (`0x34`, default `contentSize = 24`):
    - Request header: `AA 34 18 00 00 00 01 00`
    - Request payload (`bytes 8..17`, remaining bytes `0x00`):
      `[0x5A, 0x01, 0x5A, year % 100, month (1..12), day (1..31), hour (0..23), minute (0..59), second (0..59), weekday (0=Sun..6=Sat)]`
    - Reply: `55 34 ...` (`timeout = 500 ms`, `maxRetries = 3`).
  - **TFT System/Weather Info** — `setTftScreenInfo` (`gZ`, line 4030 col 53173): Uses `SET_TEMPORARY_COMMAND_DATA` (`0x34`) on main config interface with 24-byte payload (`payload[6]=0x5A`, `payload[12..20]` = CPU/GPU usage & temp, weather, humidity; `maxRetries = 0`). Only polled when `tftConfig.isShowTftInfo` is true (**false/absent** on MK87 Pro).

### 4.4 Reading Back Current Screen State (What Can and Cannot Be Read)

- **No pixel/animation read-back exists in firmware protocol**:
  - Searching the entire 3.4 MB bundle (`lX` enum `1..252` and `oX` exports) yields **zero** `GET_TFT_*` / `getTft*` commands.
  - The web driver (`ne()` in `Z9`, line 5257 offset `3370250`) never reads screen frames from the keyboard; it stores uploaded items in browser IndexedDB (`gif_files_w240h135`) or loads `https://config.driveall.cn/gif/AK980_PRO/defaultGif.json`.
  - Therefore, **pixels/animations already stored in keyboard flash prior to the desktop app's first upload cannot be read back over HID**.
- **Read-only TFT metadata that CAN be read from the keyboard**:
  1. `GET_DEVICE_INFO` (`0x10`, 48B on `0xFF68` / `0xFF60`):
     - `tftMaxFrames` (`bytes 22..23` uint16 LE = `140`)
     - `tftDirection` (`byte 28` = `0` -> `240×135` landscape; `255` = no screen)
     - `tftColorByteOrder` (`byte 35` = `0` -> RGB565 little-endian `[lo, hi]`)
     - `externalVersion` (`bytes 36..37` BCD = `"0.00"`)
  2. `GET_GAME_MODE` (`0x11`, 56B on `0xFF68` / `0xFF60`):
     - `tftDisplayTime` (`byte 7` = `0`)
  3. `GET_FN_KEY` (`0x16`, 512B on `0xFF68` / `0xFF60`):
     - Screen control bindings verified on real MK87 Pro: `Fn+Ins` (slot `103` = `0d 00 00 27`, `FUNC 39` screen off/on), `Fn+Home` (slot `104` = `0d 00 00 3f`, `FUNC 63` GIF/clock mode toggle), `Fn+C` (slot `67` = `0d 00 00 54`, `FUNC 84` Chinese UI), `Fn+V` (slot `68` = `0d 00 00 55`, `FUNC 85` English UI), `Fn+End` (slot `107` = `0d 00 00 8a`, `FUNC 138` under-screen LED).
  4. Read-only USB HID report descriptor inspection on `0c45:8047` `iface=3` (`usage_page = 0xFF67`, `usage = 0x61`): live-verified `in = 64B`, `out = 4104B` (`4096B` payload/packet) without sending any packets (`logs/tft-info-20261207-140306.log`).

### 4.5 Limits and Compression

- **Compression**: **None** — raw 16-bit RGB565 (`2` bytes/pixel, `64,800` bytes/frame at `240 × 135`).
- **Max frames**: `deviceInfo.tftMaxFrames` = **`140` frames** on MK87 Pro (`0x008C` in `GET_DEVICE_INFO`; `RB` 256-byte header architectural ceiling is `255` frames).
- **Max transfer payload size**: `256 + 140 × 64,800 = 9,072,256` bytes (`~8.65 MiB` across `2,215` × `4104`-byte reports; 1-frame image is `65,056` bytes across `16` reports).
- **Per-frame delay**: `1..51` centiseconds (`10 ms .. 510 ms`) mapped linearly to `5..255` (`2 ms` ticks) in `RB`; delays `> 510 ms` clamp to `510 ms` (`0xFF`).
- **Web UI input dimension guard (`oe`, offset `3375309`)**: rejects source images/videos wider or taller than `2000 × 2000` px before canvas downscaling to `240 × 135`.
