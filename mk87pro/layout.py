"""MK87 Pro 87-key TKL physical layout and HID/Consumer/Mouse/Fn keycode tables.

Layout matrix slot indices (`slot`) match `jH` (USB `3141-32839-AJAZZ KEYBOARD.ts`)
and `CG` (2.4G `3141-65278-2.4G Dongle-1-18.ts`) in `layout-classic-7emdNSzZ.js`.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class KeyDef:
    slot: int
    label: str
    default_hid: int
    width_u: float = 1.0
    gap_left_u: float = 0.0
    fn_disabled: bool = False


# Exact 6-row, 87-key ANSI TKL layout for Ajazz / Nacodex MK87 Pro.
MK87_PRO_ROWS: tuple[tuple[KeyDef, ...], ...] = (
    # Row 0: Function row (16 keys)
    (
        KeyDef(0, "Esc", 41),
        KeyDef(1, "F1", 58, gap_left_u=1.0, fn_disabled=True),
        KeyDef(2, "F2", 59, fn_disabled=True),
        KeyDef(3, "F3", 60, fn_disabled=True),
        KeyDef(4, "F4", 61, fn_disabled=True),
        KeyDef(5, "F5", 62, gap_left_u=0.5, fn_disabled=True),
        KeyDef(6, "F6", 63, fn_disabled=True),
        KeyDef(7, "F7", 64, fn_disabled=True),
        KeyDef(8, "F8", 65, fn_disabled=True),
        KeyDef(9, "F9", 66, gap_left_u=0.5, fn_disabled=True),
        KeyDef(10, "F10", 67, fn_disabled=True),
        KeyDef(11, "F11", 68, fn_disabled=True),
        KeyDef(12, "F12", 69, fn_disabled=True),
        KeyDef(99, "PrtSc", 70, gap_left_u=0.25),
        KeyDef(100, "ScrLk", 71),
        KeyDef(102, "Pause", 72),
    ),
    # Row 1: Number row (17 keys)
    (
        KeyDef(16, "`", 53),
        KeyDef(17, "1", 30),
        KeyDef(18, "2", 31),
        KeyDef(19, "3", 32),
        KeyDef(20, "4", 33),
        KeyDef(21, "5", 34),
        KeyDef(22, "6", 35),
        KeyDef(23, "7", 36),
        KeyDef(24, "8", 37),
        KeyDef(25, "9", 38),
        KeyDef(26, "0", 39),
        KeyDef(27, "-", 45),
        KeyDef(28, "=", 46),
        KeyDef(92, "Back", 42, width_u=2.0),
        KeyDef(103, "Ins", 73, gap_left_u=0.25),
        KeyDef(104, "Home", 74),
        KeyDef(105, "PgUp", 75),
    ),
    # Row 2: Top alpha row (17 keys)
    (
        KeyDef(32, "Tab", 43, width_u=1.5),
        KeyDef(33, "Q", 20),
        KeyDef(34, "W", 26),
        KeyDef(35, "E", 8),
        KeyDef(36, "R", 21),
        KeyDef(37, "T", 23),
        KeyDef(38, "Y", 28),
        KeyDef(39, "U", 24),
        KeyDef(40, "I", 12),
        KeyDef(41, "O", 18),
        KeyDef(42, "P", 19),
        KeyDef(43, "[", 47),
        KeyDef(44, "]", 48),
        KeyDef(60, "\\", 49, width_u=1.5),
        KeyDef(106, "Del", 76, gap_left_u=0.25),
        KeyDef(107, "End", 77),
        KeyDef(108, "PgDn", 78),
    ),
    # Row 3: Home row (13 keys)
    (
        KeyDef(48, "Caps", 57, width_u=1.75),
        KeyDef(49, "A", 4),
        KeyDef(50, "S", 22),
        KeyDef(51, "D", 7),
        KeyDef(52, "F", 9),
        KeyDef(53, "G", 10),
        KeyDef(54, "H", 11),
        KeyDef(55, "J", 13),
        KeyDef(56, "K", 14),
        KeyDef(57, "L", 15),
        KeyDef(58, ";", 51),
        KeyDef(59, "'", 52),
        KeyDef(76, "Enter", 40, width_u=2.25),
    ),
    # Row 4: Bottom alpha row (13 keys)
    (
        KeyDef(64, "LShift", 225, width_u=2.25),
        KeyDef(65, "Z", 29),
        KeyDef(66, "X", 27),
        KeyDef(67, "C", 6),
        KeyDef(68, "V", 25),
        KeyDef(69, "B", 5),
        KeyDef(70, "N", 17),
        KeyDef(71, "M", 16),
        KeyDef(72, ",", 54),
        KeyDef(73, ".", 55),
        KeyDef(74, "/", 56),
        KeyDef(75, "RShift", 229, width_u=2.75),
        KeyDef(90, "Up", 82, gap_left_u=1.25),
    ),
    # Row 5: Modifier + arrow row (11 keys)
    (
        KeyDef(80, "LCtrl", 224, width_u=1.25),
        KeyDef(81, "LWin", 227, width_u=1.25),
        KeyDef(82, "LAlt", 226, width_u=1.25),
        KeyDef(83, "Space", 44, width_u=6.25),
        KeyDef(84, "RAlt", 230, width_u=1.25),
        KeyDef(85, "Fn", 175, width_u=1.25),
        KeyDef(86, "Menu", 101, width_u=1.25),
        KeyDef(87, "RCtrl", 228, width_u=1.25),
        KeyDef(88, "Left", 80, gap_left_u=0.25),
        KeyDef(89, "Down", 81),
        KeyDef(91, "Right", 79),
    ),
)

SLOT_TO_KEYDEF: dict[int, KeyDef] = {
    kd.slot: kd for row in MK87_PRO_ROWS for kd in row
}

# Standard USB HID Keyboard Usage Page (0x07) + vendor Fn code (0xAF = 175)
HID_KEY_NAMES: dict[int, str] = {
    4: "A", 5: "B", 6: "C", 7: "D", 8: "E", 9: "F", 10: "G", 11: "H",
    12: "I", 13: "J", 14: "K", 15: "L", 16: "M", 17: "N", 18: "O", 19: "P",
    20: "Q", 21: "R", 22: "S", 23: "T", 24: "U", 25: "V", 26: "W", 27: "X",
    28: "Y", 29: "Z",
    30: "1", 31: "2", 32: "3", 33: "4", 34: "5", 35: "6", 36: "7", 37: "8",
    38: "9", 39: "0",
    40: "Enter", 41: "Esc", 42: "Back", 43: "Tab", 44: "Space",
    45: "-", 46: "=", 47: "[", 48: "]", 49: "\\", 50: "NonUS#",
    51: ";", 52: "'", 53: "`", 54: ",", 55: ".", 56: "/", 57: "Caps",
    58: "F1", 59: "F2", 60: "F3", 61: "F4", 62: "F5", 63: "F6",
    64: "F7", 65: "F8", 66: "F9", 67: "F10", 68: "F11", 69: "F12",
    70: "PrtSc", 71: "ScrLk", 72: "Pause", 73: "Ins", 74: "Home", 75: "PgUp",
    76: "Del", 77: "End", 78: "PgDn", 79: "Right", 80: "Left", 81: "Down", 82: "Up",
    83: "NumLk", 84: "Num/", 85: "Num*", 86: "Num-", 87: "Num+", 88: "NumEnt",
    89: "Num1", 90: "Num2", 91: "Num3", 92: "Num4", 93: "Num5",
    94: "Num6", 95: "Num7", 96: "Num8", 97: "Num9", 98: "Num0", 99: "Num.",
    100: "NonUS\\", 101: "Menu",
    104: "F13", 105: "F14", 106: "F15", 107: "F16", 108: "F17", 109: "F18",
    110: "F19", 111: "F20", 112: "F21", 113: "F22", 114: "F23", 115: "F24",
    152: "Mute",  # observed in MK87 Pro knob slot 15 (`02 00 98 00`)
    175: "Fn",
    224: "LCtrl", 225: "LShift", 226: "LAlt", 227: "LWin",
    228: "RCtrl", 229: "RShift", 230: "RAlt", 231: "RWin",
}

MODIFIER_BIT_NAMES: dict[int, str] = {
    0x01: "LCtrl",
    0x02: "LShift",
    0x04: "LAlt",
    0x08: "LWin",
    0x10: "RCtrl",
    0x20: "RShift",
    0x40: "RAlt",
    0x80: "RWin",
}

CONSUMER_NAMES: dict[int, str] = {
    0x00B5: "NextTrack",
    0x00B6: "PrevTrack",
    0x00B7: "Stop",
    0x00CD: "PlayPause",
    0x00E2: "Mute",
    0x00E9: "Vol+",
    0x00EA: "Vol-",
    0x0183: "MediaPlayer",
    0x018A: "Mail",
    0x0192: "Calculator",
    0x0194: "MyComputer",
    0x0221: "Search",
    0x0223: "BrowserHome",
    0x0224: "BrowserBack",
    0x0225: "BrowserFwd",
    0x0226: "BrowserStop",
    0x0227: "BrowserRefresh",
    0x022A: "Favorites",
}

MOUSE_NAMES: dict[tuple[int, int], str] = {
    (1, 1): "MouseLeft",
    (1, 2): "MouseRight",
    (1, 4): "MouseMiddle",
    (1, 8): "MouseBack",
    (1, 16): "MouseForward",
    (3, 1): "WheelUp",
    (3, 255): "WheelDown",
}

FUNC_NAMES: dict[int, str] = {
    1: "FactoryReset",
    2: "BT1",
    3: "BT2",
    4: "BT3",
    5: "Wireless2.4G",
    6: "F-RowToggle",
    7: "BatteryCheck",
    8: "WinMode",
    9: "MacMode",
    10: "AndroidMode",
    11: "LEDModeNext",
    12: "LEDSpeed+",
    13: "LEDBright+",
    14: "LEDBright-",
    15: "LEDColor+",
    16: "LEDColor-",
    17: "LEDOff",
    22: "WinLock",
    23: "LEDDir",
    24: "LEDSideMode",
    39: "LEDMode",
    46: "FnFunc46",
    63: "FnFunc63",
    71: "Profile1",
    72: "Profile2",
    78: "LEDSpeed-",
    84: "TFTPrev",
    85: "TFTNext",
    89: "TFTToggle",
    98: "Profile3",
    99: "FnFunc99",
    138: "FnFunc138",
}


def describe_key_slot(page_type: int, param1: int, param2: int, param3: int) -> str:
    """Format a 4-byte hardware key slot into a compact human-readable label."""
    if page_type == 0:
        return "---"
    if page_type == 1:
        return MOUSE_NAMES.get((param1, param2), f"Mouse({param1},{param2})")
    if page_type == 2:
        mods = [name for bit, name in MODIFIER_BIT_NAMES.items() if param1 & bit]
        key = HID_KEY_NAMES.get(param2, f"HID_0x{param2:02X}") if param2 else ""
        if mods and key:
            return "+".join(mods + [key])
        if mods:
            return "+".join(mods)
        return key or "None"
    if page_type == 3:
        usage = param1 | (param2 << 8)
        return CONSUMER_NAMES.get(usage, f"Media_0x{usage:04X}")
    if page_type == 6:
        return f"M{param1 + 1}"
    if page_type == 7:
        return f"Combo({param1},{param2},{param3})"
    if page_type == 13:
        fid = (param1 << 16) | (param2 << 8) | param3
        return FUNC_NAMES.get(fid, f"Fn_{fid}")
    if page_type >= 128:
        v1 = ((page_type & 0x7F) << 8) | param1
        v2 = (param2 << 8) | param3
        return f"FnV2({v1},{v2})"
    return f"P{page_type}({param1:02X},{param2:02X},{param3:02X})"


def format_layout_table(slots: list[tuple[int, int, int, int]], show_only_nondefault: bool = False) -> str:
    """Render the 87-key MK87 Pro layout with active slot assignments."""
    lines: list[str] = []
    for row_idx, row in enumerate(MK87_PRO_ROWS):
        parts: list[str] = []
        for kd in row:
            raw = slots[kd.slot] if kd.slot < len(slots) else (0, 0, 0, 0)
            label = describe_key_slot(*raw)
            if show_only_nondefault and raw == (2, 0, kd.default_hid, 0):
                parts.append(f"[{kd.label}]")
            elif label != kd.label:
                parts.append(f"[{kd.label}->{label}]")
            else:
                parts.append(f"[{label}]")
        lines.append(f"Row {row_idx}: " + " ".join(parts))

    # Also show extra non-zero slots outside the 87-key grid (e.g., volume knob slots 13, 14, 15!)
    extra: list[str] = []
    for idx, raw in enumerate(slots):
        if idx not in SLOT_TO_KEYDEF and any(raw):
            extra.append(f"slot {idx}={describe_key_slot(*raw)} ({bytes(raw).hex()})")
    if extra:
        lines.append("Extra slots (knob/aux): " + ", ".join(extra))
    return "\n".join(lines)


def hid_code_from_name(name: str) -> Optional[int]:
    """Case-insensitive lookup from key name (e.g. 'F13', 'Space', 'A') to HID usage code."""
    target = name.strip().lower()
    for code, label in HID_KEY_NAMES.items():
        if label.lower() == target:
            return code
    return None
