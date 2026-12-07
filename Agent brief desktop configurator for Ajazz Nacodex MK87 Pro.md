# Agent brief: desktop configurator for Ajazz / Nacodex MK87 Pro

## Goal

Build a normal Windows 10 desktop application that does what the official web driver (`ajazz.driveall.cn`) does for the user's keyboard: remap keys, control lighting, manage profiles and macros. The user does not want a battery widget or a browser tab. They want a real configurator.

The keyboard is an **Ajazz x Nacodex MK87 Pro**, connected through a **2.4 GHz dongle** (USB `0c45:fefe`). The web driver is the only official software, so the protocol has to be taken from the web driver's own code and traffic.

## Stack

- Python 3.13, `hidapi` (`import hid`) for USB HID, **PySide6** for the window.
- Package with PyInstaller into a single `.exe` at the end.
- Keep the protocol layer separate from the UI, so it can be tested without a keyboard (a fake device class that replays recorded packets).

## What is already known

### Dongle interfaces (from `hid.enumerate()`)

| Interface | Usage page / usage | Notes |
| --- | --- | --- |
| 4 | `0xff59` / `0x61` | vendor-specific |
| 3 | `0xff60` / `0x61` | vendor-specific |
| 2 | `0xffff` / `0x01` | vendor-specific (also several standard usages on iface 2) |
| 0, 1, 2 | `0x0001` keyboard/mouse, `0x000c` consumer | standard HID, Windows blocks these |

It is **not yet known** which vendor interface carries the configuration protocol. Test all three.

### Packet format (from the web driver's JS bundle)

- Output reports use **report ID 0**. With `hidapi`, prepend a `0x00` byte to every write.
- Default packet size is **32 bytes**. The driver takes the real size from the device's output report descriptor, so the dongle may use 64. Test both.
- **Request:** byte 0 = `0xAA`, byte 1 = command, byte 2 = data length, bytes 3-4 = address (little-endian), byte 5-7 = optional extra header bytes, byte 6 = a "last packet" flag when not otherwise set, data starts at byte 8.
- **Reply:** same layout, but byte 0 = `0x55` and byte 1 echoes the command. Match replies by command byte (and by address where the driver does).
- Long transfers are split into chunks of (packet size − 8) bytes, with the address advancing by the chunk size on each packet.
- On no reply the driver waits (500 ms default) and resends, up to 3 retries.
- Some commands (music/lighting streaming) use a different frame: `AA`, command, ..., and a **checksum** in the last byte (sum of the first 31 bytes, masked to 8 bits). Do not assume every command uses the same checksum rules. Check each one in the source.

### Commands (decimal in the source, hex here)

**Read (safe, use first):** `GET_DEVICE_INFO 0x10`, `GET_GAME_MODE 0x11`, `GET_KEY 0x12`, `GET_LED_EFFECT 0x13`, `GET_CUSTOM_LED_DATA 0x14`, `GET_MACRO 0x15`, `GET_FN_KEY 0x16`, `GET_MAGNETIC_AXIS_RT 0x17`, `GET_MAGNETIC_AXIS_DKS_DATA 0x18`, `GET_LIGHT_BOX 0x1B`, `GET_DEFAULT_FN_KEY_MATRIX 0x1C`, `GET_SIDE_LIGHT 0x1D`, `GET_TRIGGER_KEY 0x1E`, `GET_DEFAULT_KEY_MATRIX 0x1F`.

**Write (only after a verified backup):** `SET_GAME_MODE 0x21`, `SET_KEY 0x22`, `SET_LED_EFFECT 0x23`, `SET_CUSTOM_LED_DATA 0x24`, `SET_MACRO 0x25`, `SET_FN_KEY 0x26`, `SET_SIDE_LIGHT 0x2D`, `SET_LIGHT_BOX 0x2B`, `SET_PROFILE 0x90`.

**Never send, never implement:** `SET_FACTORY_RESET 0x0F`, every `OTA_*` command (`0x80` and above, firmware update), `SET_FLASH_DOWNLOAD 0x4F`, and anything that writes serial numbers. Also skip the TFT screen commands (`0x4D`, `0x50`, `0x51`) unless the keyboard turns out to have a screen.

The bundle also lists magnetic-switch commands (rapid trigger, DKS, calibration). It is **not confirmed** that the MK87 Pro has magnetic switches. Only implement those if the device info and the keyboard config say so.

### Device configs

The bundle contains many device config modules named `3141-65278-2.4G Dongle-1-N.ts` (N = 1, 2, 5, 17, 18, 22, 33, 35, 42, 44, 50, 51, 55, 56, 60, 62, 64 and more). Each probably describes one keyboard model: key list, layout, supported features, connection type. The driver most likely picks N from the `GET_DEVICE_INFO` reply. **Which N is the MK87 Pro is not yet known.**

## Files the user has provided or can provide

- `layout-classic-7emdNSzZ.js` (3.4 MB): already read. Holds the WebHID store, the packet builder, the retry logic and the command table.
- Still needed from the site's Sources tab (all under `ajazz.driveall.cn/assets/`): `classic-DEyr_4uo.js` (the "classic" protocol), `lighting-DzPku7KQ.js`, `main-C2Wct4ps.js`, `useProfiles-D5E_J9KE.js`. The layout bundle also references more chunks (for example `keyboard-*.js`, `customKeys-*.js`, `macro-*.js`, `lightingPane-*.js`, `profiles-*.js`, `settings-*.js`). Ask for the ones needed for each feature.
- A console log of the web driver connecting and doing single actions (see Phase 1).

## Rules for the agent

1. **Read before write.** Build and test every read command first. Nothing writes to the keyboard until a backup exists.
2. **Backup first.** Before the first write, dump every readable block (keymap, lighting, macros, profiles) to a timestamped file the user can restore from. Also ask the user to use the web driver's own export, if it has one.
3. **One harmless write at a time.** Start with something reversible, such as one key's mapping or lighting brightness. Read it back to verify. Then do the next.
4. **Dry-run mode.** Every write path has a `--dry-run` flag that prints the packets without sending them. The UI should have the same switch.
5. **Log everything.** Write each sent and received packet (hex, timestamp, command name) to a log file. Show it in a debug panel.
6. **Never send guessed commands.** Only send commands whose exact format was seen in the source code or in a recorded log. If a format is unclear, ask the user for a capture of that action from the web driver.
7. **Do not copy the official site's branding or assets.** Write original code and UI.
8. **Stay inside the forbidden list above.** No factory reset, no OTA, no flash commands, no serial-number writes, even if a button in the official UI seems to do them.

## Phases

### Phase 0: connect and identify (read-only)

1. Enumerate `0c45:fefe` and list the vendor interfaces.
2. For each vendor interface, send `GET_DEVICE_INFO` (`AA 10 <len> 00 00 ...`, length 24 is the driver's default) with report ID 0, at sizes 32 and 64, and wait up to 1 s for a reply starting `55 10`.
3. Decode the reply: find the model ID, firmware version, connection type (2.4G), and anything that selects the config N. Compare with the `Dongle-1-N` configs in the bundle.
4. Deliverable: a small CLI that prints the device info and the matched config.

### Phase 1: learn the protocol from real traffic

1. Give the user this console snippet to run in the web driver (Chrome/Edge DevTools) before clicking Connect, so every `sendReport`, `sendFeatureReport` and `inputreport` is logged as hex.
2. Ask for one log per action, each separate: connect only; remap one key; change the lighting effect; change brightness; (later) create a macro; switch profile.
3. Diff the logs against the source code. Write the packet formats into a `PROTOCOL.md` in the repo, with the evidence for each (source line or log excerpt).

### Phase 2: read the whole configuration

- Implement `GET_KEY` (keymap), `GET_LED_EFFECT`, `GET_MACRO`, `GET_SIDE_LIGHT` and the profile query, with chunking and retry.
- Show the keyboard layout (from the matched config) with the real keymap.
- Implement the backup/restore file format (JSON). Verify a round trip: read, save, read again, the data matches.

### Phase 3: write, one feature at a time

1. Single key remap (`SET_KEY`), read back to verify.
2. Lighting effect, brightness, speed and colour (`SET_LED_EFFECT`, and the custom per-key lighting commands once understood).
3. Profiles (`SET_PROFILE` and the stored profile list).
4. Macros (`SET_MACRO`).
5. Fn layer (`SET_FN_KEY`).
6. Optional features (game mode, side light, magnetic settings) only if the keyboard supports them.

### Phase 4: desktop app

- PySide6 main window: device status, keyboard view, key assignment panel, lighting panel, profile and backup panel, packet log panel.
- Reconnect handling: the 2.4G dongle can sleep. The official driver has special handling for "2.4G sleeping" and reconnects after a wake-up. Do the same, and never crash on a disconnect.
- PyInstaller build. Test the `.exe` on a machine without Python.

## Things to ask the user

- The output of the Phase 0 probe script, if it has not been run yet.
- The web driver console logs described in Phase 1.
- Which features they actually use, so those are built first.
- Whether the keyboard is also used over USB cable or Bluetooth (this can change the interface and the packet size).

## Out of scope for now

- The Ardor Gaming Edge Wireless headphones (dongle `3206:0871` exposes only a consumer-control interface, so there is nothing to build on yet).
- Firmware updates.
- Cloud features of the official site (community uploads, account login).
