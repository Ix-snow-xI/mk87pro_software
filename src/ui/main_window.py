"""Main PySide6 window for the Ajazz / Nacodex MK87 Pro desktop configurator."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Optional

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import (
    QCheckBox,
    QColorDialog,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QRadioButton,
    QSlider,
    QSpinBox,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from src.backup import diff_configs, load_backup, save_backup
from src.device_manager import CallbackPacketLogger, DeviceManager
from src.devices import UntestedDeviceError
from src.layout import (
    CONSUMER_NAMES,
    FUNC_NAMES,
    HID_KEY_NAMES,
    MODIFIER_BIT_NAMES,
    MOUSE_NAMES,
    SLOT_TO_KEYDEF,
    describe_key_slot,
)
from src.profiles import ProfileStore
from src.protocol import (
    Cmd,
    CustomLedEntry,
    FakeHidTransport,
    FullConfigDump,
    KeySlot,
    MacroAction,
    MacroEntry,
    PacketLogEntry,
    encode_macros,
)
from src.ui.keyboard_widget import KNOB_KEYS, KeyboardWidget
from src.ui.tft_widget import TftEditorWidget

APP_STYLESHEET = """
QMainWindow, QWidget {
    background-color: #12151b;
    color: #e5e7eb;
    font-family: "Segoe UI", sans-serif;
    font-size: 13px;
}
QGroupBox {
    border: 1px solid #2a303c;
    border-radius: 6px;
    margin-top: 10px;
    padding-top: 10px;
    font-weight: 600;
}
QGroupBox::title {
    subcontrol-origin: margin;
    left: 10px;
    padding: 0 4px;
    color: #93c5fd;
}
QPushButton {
    background-color: #232a36;
    border: 1px solid #384152;
    border-radius: 5px;
    padding: 5px 12px;
    color: #f3f4f6;
}
QPushButton:hover { background-color: #2f3848; }
QPushButton:pressed { background-color: #1c222d; }
QPushButton:disabled { color: #6b7280; background-color: #181c24; }
QPushButton[primary="true"] {
    background-color: #0284c7;
    border-color: #0ea5e9;
    font-weight: 600;
}
QPushButton[primary="true"]:hover { background-color: #0369a1; }
QComboBox, QSpinBox, QLineEdit, QListWidget, QTableWidget, QPlainTextEdit {
    background-color: #1a1f28;
    border: 1px solid #303746;
    border-radius: 4px;
    padding: 3px 6px;
    color: #e5e7eb;
}
QTabWidget::pane {
    border: 1px solid #2a303c;
    border-radius: 6px;
}
QTabBar::tab {
    background: #1a1f28;
    border: 1px solid #2a303c;
    padding: 6px 14px;
    margin-right: 2px;
    border-top-left-radius: 5px;
    border-top-right-radius: 5px;
}
QTabBar::tab:selected {
    background: #253142;
    color: #7dd3fc;
    font-weight: 600;
}
QHeaderView::section {
    background-color: #1f2530;
    color: #cbd5e1;
    border: 1px solid #2a303c;
    padding: 4px;
}
"""

ALL_SLOT_DEFS = {**SLOT_TO_KEYDEF, **{k.slot: k for k in KNOB_KEYS}}


def _build_demo_transport() -> FakeHidTransport:
    """In-memory MK87 Pro simulator so the desktop UI can be tested offline."""
    dev_info = bytearray.fromhex(
        "40 00 00 0c 45 0c 47 80 19 01 ff ff 01 00 12 00 "
        "00 64 02 00 00 00 8c 00 00 00 00 00 00 00 00 00 "
        "00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00"
    )
    game_mode = bytearray.fromhex("00 00 00 05 02") + bytearray(51)
    led_effect = bytearray.fromhex("03 00 ff ff 00 00 00 00 00 06 03 00 00 00 00 00")
    key_buf = bytearray(512)
    for kd in SLOT_TO_KEYDEF.values():
        key_buf[kd.slot * 4 : kd.slot * 4 + 4] = bytes((2, 0, kd.default_hid, 0))
    key_buf[13 * 4 : 13 * 4 + 4] = bytes((3, 0xE9, 0, 0))
    key_buf[14 * 4 : 14 * 4 + 4] = bytes((3, 0xEA, 0, 0))
    key_buf[15 * 4 : 15 * 4 + 4] = bytes((2, 0, 152, 0))
    fn_buf = bytearray(key_buf)
    fn_buf[33 * 4 : 33 * 4 + 4] = bytes((13, 0, 0, 2))
    fn_buf[34 * 4 : 34 * 4 + 4] = bytes((13, 0, 0, 3))
    fn_buf[35 * 4 : 35 * 4 + 4] = bytes((13, 0, 0, 4))
    fn_buf[36 * 4 : 36 * 4 + 4] = bytes((13, 0, 0, 5))
    custom_led = bytearray(512)
    macro_mem = bytearray(1024)

    blocks = {
        Cmd.GET_DEVICE_INFO: dev_info,
        Cmd.GET_GAME_MODE: game_mode,
        Cmd.GET_KEY: key_buf,
        Cmd.GET_FN_KEY: fn_buf,
        Cmd.GET_DEFAULT_FN_KEY_MATRIX: fn_buf,
        Cmd.GET_LED_EFFECT: led_effect,
        Cmd.GET_CUSTOM_LED_DATA: custom_led,
        Cmd.GET_MACRO: macro_mem,
    }
    write_map = {
        Cmd.SET_GAME_MODE: Cmd.GET_GAME_MODE,
        Cmd.SET_KEY: Cmd.GET_KEY,
        Cmd.SET_FN_KEY: Cmd.GET_FN_KEY,
        Cmd.SET_LED_EFFECT: Cmd.GET_LED_EFFECT,
        Cmd.SET_CUSTOM_LED_DATA: Cmd.GET_CUSTOM_LED_DATA,
        Cmd.SET_MACRO: Cmd.GET_MACRO,
    }

    def responder(req: bytes) -> bytes:
        cmd = Cmd(req[1])
        length = req[2]
        addr = req[3] | (req[4] << 8)
        if cmd == Cmd.SET_TEMPORARY_COMMAND_DATA:
            return bytes((0x55, cmd, length, req[3], req[4], req[5], req[6], req[7])) + bytes(56)
        if cmd in write_map:
            dst = blocks[write_map[cmd]]
            if addr + length > len(dst):
                dst.extend(bytes(addr + length - len(dst)))
            dst[addr : addr + length] = req[8 : 8 + length]
            return bytes((0x55, cmd, length, req[3], req[4], req[5], req[6], req[7])) + bytes(56)
        src = blocks[cmd]
        chunk = bytes(src[addr : addr + length]).ljust(56, b"\x00")
        return bytes((0x55, cmd, length, req[3], req[4], req[5], req[6], req[7])) + chunk

    return FakeHidTransport(packet_size=64, responder=responder)


class MainWindow(QMainWindow):
    _packet_log_line = Signal(str)

    def __init__(self, demo_mode: bool = False, auto_connect: bool = True) -> None:
        super().__init__()
        self._packet_log_line.connect(self._append_log_line)
        self.setWindowTitle("MK87 Pro Configurator")
        self.resize(1120, 780)
        self.setStyleSheet(APP_STYLESHEET)

        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        self._log_path = Path("logs") / f"gui-{stamp}.log"
        self._logger = CallbackPacketLogger(log_path=self._log_path, on_entry=self._on_packet_logged)
        self._manager = DeviceManager(self._logger)
        self._profile_store = ProfileStore()
        self._dump: Optional[FullConfigDump] = None

        self._primary_color = QColor(0, 255, 255)
        self._secondary_color = QColor(0, 0, 0)
        self._paint_color = QColor(0, 255, 255)
        self._custom_led_draft: list[CustomLedEntry] = [CustomLedEntry(i, 0, 0, 0) for i in range(128)]
        self._macro_draft: dict[int, list[MacroAction]] = {}

        self._build_ui()
        self._refresh_profile_list()

        # Background poll for 2.4G sleep/wake & disconnect auto-recovery
        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(400)
        self._poll_timer.timeout.connect(self._on_poll_tick)
        self._poll_timer.start()

        self._reconnect_timer = QTimer(self)
        self._reconnect_timer.setInterval(2500)
        self._reconnect_timer.timeout.connect(self._on_auto_reconnect_tick)

        if demo_mode:
            self.connect_demo()
        elif auto_connect:
            QTimer.singleShot(150, self.try_connect_hardware)

    # ------------------------------------------------------------------ UI setup

    def _build_ui(self) -> None:
        root = QWidget()
        self.setCentralWidget(root)
        main_layout = QVBoxLayout(root)
        main_layout.setContentsMargins(10, 8, 10, 8)
        main_layout.setSpacing(8)

        # Top device status toolbar
        bar = QHBoxLayout()
        self.status_badge = QLabel("Disconnected")
        self.status_badge.setStyleSheet(
            "padding: 4px 10px; border-radius: 4px; background: #451a1a; color: #fca5a5; font-weight: 600;"
        )
        self.info_label = QLabel("No keyboard connected")
        self.info_label.setStyleSheet("color: #9ca3af;")

        self.dry_run_cb = QCheckBox("Dry-Run Mode (log packets, no writes)")
        self.dry_run_cb.toggled.connect(self._on_dry_run_toggled)

        self.btn_connect = QPushButton("Connect")
        self.btn_connect.setProperty("primary", True)
        self.btn_connect.clicked.connect(self.try_connect_hardware)

        self.btn_reload = QPushButton("Reload")
        self.btn_reload.clicked.connect(self.reload_from_device)
        self.btn_reload.setEnabled(False)

        self.btn_backup = QPushButton("Backup Now")
        self.btn_backup.clicked.connect(self.save_timestamped_backup)
        self.btn_backup.setEnabled(False)

        self.btn_demo = QPushButton("Demo Mode")
        self.btn_demo.clicked.connect(self.connect_demo)

        bar.addWidget(self.status_badge)
        bar.addWidget(self.info_label, 1)
        bar.addWidget(self.dry_run_cb)
        bar.addWidget(self.btn_backup)
        bar.addWidget(self.btn_reload)
        bar.addWidget(self.btn_connect)
        bar.addWidget(self.btn_demo)
        main_layout.addLayout(bar)

        # Layer toggle + Keyboard view
        layer_bar = QHBoxLayout()
        layer_bar.addWidget(QLabel("Active Layer:"))
        self.rb_base = QRadioButton("Base Layer")
        self.rb_fn = QRadioButton("Fn Layer")
        self.rb_base.setChecked(True)
        self.rb_base.toggled.connect(self._on_layer_changed)
        layer_bar.addWidget(self.rb_base)
        layer_bar.addWidget(self.rb_fn)
        layer_bar.addSpacing(20)
        self.paint_mode_cb = QCheckBox("Paint Per-Key LED on Click")
        self.paint_mode_cb.toggled.connect(self._on_paint_mode_toggled)
        layer_bar.addWidget(self.paint_mode_cb)
        layer_bar.addStretch(1)
        main_layout.addLayout(layer_bar)

        splitter = QSplitter(Qt.Orientation.Vertical)
        self.keyboard_widget = KeyboardWidget()
        self.keyboard_widget.slot_selected.connect(self._on_slot_selected)
        splitter.addWidget(self.keyboard_widget)

        # Bottom tabs
        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_keys_tab(), "Key Assignment")
        self.tabs.addTab(self._build_lighting_tab(), "Lighting")
        self.tabs.addTab(self._build_macros_tab(), "Macros")
        self.tft_editor = TftEditorWidget(self._manager, on_error=self._handle_hid_error)
        self.tabs.addTab(self.tft_editor, "TFT Screen")
        self.tabs.addTab(self._build_profiles_tab(), "Profiles, Backup & Settings")
        self.tabs.addTab(self._build_log_tab(), "Packet Log")
        splitter.addWidget(self.tabs)
        splitter.setSizes([310, 410])
        main_layout.addWidget(splitter, 1)

    def _build_keys_tab(self) -> QWidget:
        w = QWidget()
        lay = QHBoxLayout(w)

        info_box = QGroupBox("Selected Key")
        form = QFormLayout(info_box)
        self.lbl_slot_name = QLabel("-")
        self.lbl_slot_idx = QLabel("-")
        self.lbl_slot_cur = QLabel("-")
        self.lbl_slot_raw = QLabel("-")
        form.addRow("Physical Key:", self.lbl_slot_name)
        form.addRow("Matrix Slot:", self.lbl_slot_idx)
        form.addRow("Current Mapping:", self.lbl_slot_cur)
        form.addRow("Raw 4 Bytes:", self.lbl_slot_raw)
        lay.addWidget(info_box, 1)

        assign_box = QGroupBox("Assign Action")
        grid = QGridLayout(assign_box)

        self.key_cat_combo = QComboBox()
        self.key_cat_combo.addItems(["Keyboard", "Media / Consumer", "Mouse", "Macro", "Fn Function", "Raw Hex (4B)"])
        self.key_cat_combo.currentTextChanged.connect(self._populate_key_targets)

        self.key_target_combo = QComboBox()
        self.key_raw_edit = QLineEdit()
        self.key_raw_edit.setPlaceholderText("e.g. 02006800")
        self.key_raw_edit.setVisible(False)

        mod_row = QHBoxLayout()
        self.mod_cbs: dict[int, QCheckBox] = {}
        for bit, name in ((0x01, "LCtrl"), (0x02, "LShift"), (0x04, "LAlt"), (0x08, "LWin")):
            cb = QCheckBox(name)
            self.mod_cbs[bit] = cb
            mod_row.addWidget(cb)
        mod_row.addStretch(1)

        self.btn_apply_key = QPushButton("Apply Key")
        self.btn_apply_key.setProperty("primary", True)
        self.btn_apply_key.clicked.connect(self._apply_selected_key)

        self.btn_reset_key = QPushButton("Reset Key to Default")
        self.btn_reset_key.clicked.connect(self._reset_selected_key)

        grid.addWidget(QLabel("Category:"), 0, 0)
        grid.addWidget(self.key_cat_combo, 0, 1)
        grid.addWidget(QLabel("Target:"), 1, 0)
        grid.addWidget(self.key_target_combo, 1, 1)
        grid.addWidget(self.key_raw_edit, 2, 1)
        grid.addWidget(QLabel("Modifiers:"), 3, 0)
        grid.addLayout(mod_row, 3, 1)

        btn_row = QHBoxLayout()
        btn_row.addWidget(self.btn_apply_key)
        btn_row.addWidget(self.btn_reset_key)
        btn_row.addStretch(1)
        grid.addLayout(btn_row, 4, 0, 1, 2)
        grid.setRowStretch(5, 1)

        lay.addWidget(assign_box, 2)
        self._populate_key_targets(self.key_cat_combo.currentText())
        return w

    def _build_lighting_tab(self) -> QWidget:
        w = QWidget()
        lay = QHBoxLayout(w)

        eff_box = QGroupBox("Lighting Effect (SET_LED_EFFECT 0x23)")
        form = QFormLayout(eff_box)

        self.led_mode_combo = QComboBox()
        self.led_mode_combo.addItem("0 - Off", 0)
        for m in range(1, 21):
            self.led_mode_combo.addItem(f"Mode {m}", m)
        self.led_mode_combo.addItem("128 - Custom Per-Key RGB", 128)

        self.led_color_mode_combo = QComboBox()
        self.led_color_mode_combo.addItem("0 - Fixed RGB", 0)
        self.led_color_mode_combo.addItem("1 - Rainbow / Cycle", 1)

        self.btn_primary_color = QPushButton("Pick Primary Color")
        self.btn_primary_color.clicked.connect(lambda: self._pick_color("primary"))
        self.btn_secondary_color = QPushButton("Pick Secondary Color")
        self.btn_secondary_color.clicked.connect(lambda: self._pick_color("secondary"))

        self.slider_bright = QSlider(Qt.Orientation.Horizontal)
        self.slider_bright.setRange(0, 6)
        self.slider_bright.setValue(6)
        self.lbl_bright = QLabel("6 / 6")
        self.slider_bright.valueChanged.connect(lambda v: self.lbl_bright.setText(f"{v} / 6"))
        b_row = QHBoxLayout()
        b_row.addWidget(self.slider_bright, 1)
        b_row.addWidget(self.lbl_bright)

        self.slider_speed = QSlider(Qt.Orientation.Horizontal)
        self.slider_speed.setRange(1, 6)
        self.slider_speed.setValue(3)
        self.lbl_speed = QLabel("3 / 6")
        self.slider_speed.valueChanged.connect(lambda v: self.lbl_speed.setText(f"{v} / 6"))
        s_row = QHBoxLayout()
        s_row.addWidget(self.slider_speed, 1)
        s_row.addWidget(self.lbl_speed)

        self.spin_dir = QSpinBox()
        self.spin_dir.setRange(0, 3)

        self.btn_apply_led = QPushButton("Apply Lighting Effect")
        self.btn_apply_led.setProperty("primary", True)
        self.btn_apply_led.clicked.connect(self._apply_led_effect)

        form.addRow("Mode:", self.led_mode_combo)
        form.addRow("Color Mode:", self.led_color_mode_combo)
        form.addRow("Primary RGB:", self.btn_primary_color)
        form.addRow("Secondary RGB:", self.btn_secondary_color)
        form.addRow("Brightness:", b_row)
        form.addRow("Speed:", s_row)
        form.addRow("Direction:", self.spin_dir)
        form.addRow(self.btn_apply_led)
        lay.addWidget(eff_box, 1)

        custom_box = QGroupBox("Per-Key Custom RGB (SET_CUSTOM_LED_DATA 0x24)")
        c_lay = QVBoxLayout(custom_box)
        c_lay.addWidget(QLabel("Enable 'Paint Per-Key LED on Click' above, then click keys to paint."))
        self.btn_paint_color = QPushButton("Pick Paint Brush Color")
        self.btn_paint_color.clicked.connect(lambda: self._pick_color("paint"))
        c_lay.addWidget(self.btn_paint_color)

        c_btns = QHBoxLayout()
        btn_fill = QPushButton("Fill All 87 Keys")
        btn_fill.clicked.connect(self._fill_custom_leds)
        btn_clear = QPushButton("Clear All LEDs")
        btn_clear.clicked.connect(self._clear_custom_leds)
        c_btns.addWidget(btn_fill)
        c_btns.addWidget(btn_clear)
        c_lay.addLayout(c_btns)

        self.btn_apply_custom_led = QPushButton("Apply Per-Key RGB (switches to Mode 128)")
        self.btn_apply_custom_led.setProperty("primary", True)
        self.btn_apply_custom_led.clicked.connect(self._apply_custom_leds)
        c_lay.addWidget(self.btn_apply_custom_led)
        c_lay.addStretch(1)
        lay.addWidget(custom_box, 1)

        self._update_color_buttons()
        return w

    def _build_macros_tab(self) -> QWidget:
        w = QWidget()
        lay = QHBoxLayout(w)

        left = QVBoxLayout()
        left.addWidget(QLabel("Macro Slots (M1..M100)"))
        self.macro_list = QListWidget()
        for i in range(100):
            self.macro_list.addItem(f"M{i + 1} (empty)")
        self.macro_list.setCurrentRow(0)
        self.macro_list.currentRowChanged.connect(self._refresh_macro_table)
        left.addWidget(self.macro_list, 1)
        self.lbl_macro_space = QLabel("Space: 0 / 512 B")
        left.addWidget(self.lbl_macro_space)
        lay.addLayout(left, 1)

        right = QVBoxLayout()
        self.macro_table = QTableWidget(0, 4)
        self.macro_table.setHorizontalHeaderLabels(["Event", "Type", "Key / Button", "Delay (ms)"])
        self.macro_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        right.addWidget(self.macro_table, 1)

        add_row = QHBoxLayout()
        self.macro_key_combo = QComboBox()
        for code, name in sorted(HID_KEY_NAMES.items()):
            self.macro_key_combo.addItem(f"{name} (0x{code:02X})", code)
        self.macro_delay_spin = QSpinBox()
        self.macro_delay_spin.setRange(1, 10000)
        self.macro_delay_spin.setValue(20)
        self.macro_delay_spin.setSuffix(" ms")

        btn_tap = QPushButton("Add Key Tap (Down+Up)")
        btn_tap.clicked.connect(self._macro_add_tap)
        btn_del = QPushButton("Delete Step")
        btn_del.clicked.connect(self._macro_delete_step)
        btn_clr = QPushButton("Clear Macro")
        btn_clr.clicked.connect(self._macro_clear_selected)

        add_row.addWidget(QLabel("Key:"))
        add_row.addWidget(self.macro_key_combo, 1)
        add_row.addWidget(self.macro_delay_spin)
        add_row.addWidget(btn_tap)
        add_row.addWidget(btn_del)
        add_row.addWidget(btn_clr)
        right.addLayout(add_row)

        self.btn_write_macros = QPushButton("Write All Macros to Keyboard (SET_MACRO 0x25)")
        self.btn_write_macros.setProperty("primary", True)
        self.btn_write_macros.clicked.connect(self._write_macros)
        right.addWidget(self.btn_write_macros)
        lay.addLayout(right, 3)
        return w

    def _build_profiles_tab(self) -> QWidget:
        w = QWidget()
        lay = QHBoxLayout(w)

        prof_box = QGroupBox("Software Profiles (profiles/)")
        p_lay = QVBoxLayout(prof_box)
        self.profile_list = QListWidget()
        p_lay.addWidget(self.profile_list, 1)
        p_btns = QHBoxLayout()
        btn_psave = QPushButton("Save Current")
        btn_psave.clicked.connect(self._save_profile_dialog)
        btn_papply = QPushButton("Apply Selected")
        btn_papply.setProperty("primary", True)
        btn_papply.clicked.connect(self._apply_selected_profile)
        btn_pdel = QPushButton("Delete")
        btn_pdel.clicked.connect(self._delete_selected_profile)
        p_btns.addWidget(btn_psave)
        p_btns.addWidget(btn_papply)
        p_btns.addWidget(btn_pdel)
        p_lay.addLayout(p_btns)
        lay.addWidget(prof_box, 1)

        bak_box = QGroupBox("Backup & Restore")
        b_lay = QVBoxLayout(bak_box)
        b_lay.addWidget(QLabel("Backups store all readable blocks (keymap, Fn, lighting, custom LEDs, macros, settings)."))
        btn_bak = QPushButton("Save Verified Timestamped Backup")
        btn_bak.setProperty("primary", True)
        btn_bak.clicked.connect(self.save_timestamped_backup)
        btn_res = QPushButton("Restore from Backup JSON...")
        btn_res.clicked.connect(self._restore_backup_dialog)
        b_lay.addWidget(btn_bak)
        b_lay.addWidget(btn_res)
        b_lay.addStretch(1)
        lay.addWidget(bak_box, 1)

        gm_box = QGroupBox("Game Mode & Settings (SET_GAME_MODE 0x21)")
        gm_form = QFormLayout(gm_box)
        self.cb_dis_win = QCheckBox("Disable Win Key")
        self.cb_dis_alttab = QCheckBox("Disable Alt+Tab")
        self.cb_dis_altf4 = QCheckBox("Disable Alt+F4")
        self.spin_sleep = QSpinBox()
        self.spin_sleep.setRange(0, 60)
        self.spin_delay = QSpinBox()
        self.spin_delay.setRange(0, 30)
        self.combo_sys = QComboBox()
        self.combo_sys.addItem("Windows (0)", 0)
        self.combo_sys.addItem("macOS (1)", 1)
        self.cb_nkro = QCheckBox("NKRO Enabled")
        btn_gm = QPushButton("Apply Settings")
        btn_gm.setProperty("primary", True)
        btn_gm.clicked.connect(self._apply_game_mode)

        gm_form.addRow(self.cb_dis_win)
        gm_form.addRow(self.cb_dis_alttab)
        gm_form.addRow(self.cb_dis_altf4)
        gm_form.addRow("Sleep Time:", self.spin_sleep)
        gm_form.addRow("Key Delay:", self.spin_delay)
        gm_form.addRow("System Mode:", self.combo_sys)
        gm_form.addRow(self.cb_nkro)
        gm_form.addRow(btn_gm)
        lay.addWidget(gm_box, 1)
        return w

    def _build_log_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        top = QHBoxLayout()
        top.addWidget(QLabel(f"Log file: {self._log_path}"))
        top.addStretch(1)
        btn_clear = QPushButton("Clear View")
        btn_clear.clicked.connect(lambda: self.log_text.clear())
        top.addWidget(btn_clear)
        lay.addLayout(top)

        self.log_text = QPlainTextEdit()
        self.log_text.setReadOnly(True)
        self.log_text.setFont(QFont("Consolas", 9))
        lay.addWidget(self.log_text, 1)
        return w

    # ------------------------------------------------------------------ Connection & polling

    def _on_packet_logged(self, entry: PacketLogEntry) -> None:
        self._packet_log_line.emit(entry.format_line())

    def _append_log_line(self, line: str) -> None:
        if hasattr(self, "log_text"):
            self.log_text.appendPlainText(line)

    def _on_dry_run_toggled(self, checked: bool) -> None:
        self._manager.set_dry_run(checked)

    def _update_status_bar(self) -> None:
        st = self._manager.status
        if st.connected and st.demo_mode:
            self.status_badge.setText("Demo Mode")
            self.status_badge.setStyleSheet(
                "padding: 4px 10px; border-radius: 4px; background: #1e3a5f; color: #93c5fd; font-weight: 600;"
            )
        elif st.connected and st.sleeping_24g:
            self.status_badge.setText("2.4G Sleeping")
            self.status_badge.setStyleSheet(
                "padding: 4px 10px; border-radius: 4px; background: #453310; color: #fde047; font-weight: 600;"
            )
        elif st.connected:
            self.status_badge.setText("Connected")
            self.status_badge.setStyleSheet(
                "padding: 4px 10px; border-radius: 4px; background: #14532d; color: #86efac; font-weight: 600;"
            )
        else:
            self.status_badge.setText("Disconnected")
            self.status_badge.setStyleSheet(
                "padding: 4px 10px; border-radius: 4px; background: #451a1a; color: #fca5a5; font-weight: 600;"
            )

        if st.connected and st.device_info is not None:
            di = st.device_info
            self.info_label.setText(
                f"{st.transport_label}  |  FW {di.version}  |  Battery {di.battery_level}%  |  Model {di.config_key_suffix}"
            )
        else:
            self.info_label.setText(st.last_error or "Plug in USB or wake 2.4G keyboard, then click Connect.")

        self.btn_reload.setEnabled(st.connected)
        self.btn_backup.setEnabled(st.connected)

    def try_connect_hardware(self) -> None:
        try:
            _st, dump = self._manager.connect_hardware()
            self._reconnect_timer.stop()
            self._load_dump_into_ui(dump)
        except UntestedDeviceError as exc:
            self._reconnect_timer.stop()
            reply = QMessageBox.warning(
                self,
                "Untested Device Detected",
                f"{exc}\n\n"
                "Untested device, use at your own risk.\n"
                "Continue connecting in read/basic mode? (2.4G screen uploads remain blocked.)",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if reply == QMessageBox.StandardButton.Yes:
                try:
                    _st, dump = self._manager.connect_hardware(allow_untested=True)
                    self._load_dump_into_ui(dump)
                except Exception:
                    self._reconnect_timer.start()
        except Exception:
            self._reconnect_timer.start()
        self._update_status_bar()

    def connect_demo(self) -> None:
        self._reconnect_timer.stop()
        _st, dump = self._manager.connect_fake(_build_demo_transport())
        self._load_dump_into_ui(dump)
        self._update_status_bar()

    def reload_from_device(self) -> None:
        if not self._manager.client:
            return
        try:
            dump = self._manager.client.read_full_config()
            self._manager.status.device_info = dump.device_info
            self._load_dump_into_ui(dump)
        except Exception as exc:
            self._handle_hid_error("Reload failed", exc)
        self._update_status_bar()

    def _on_poll_tick(self) -> None:
        evt = self._manager.poll_async_events()
        if evt is None:
            return
        self._update_status_bar()
        if evt == "24g_wake":
            QTimer.singleShot(300, self.reload_from_device)
        elif evt in ("24g_disconnect", "disconnected"):
            self._reconnect_timer.start()

    def _on_auto_reconnect_tick(self) -> None:
        if self._manager.status.connected:
            self._reconnect_timer.stop()
            return
        try:
            _st, dump = self._manager.connect_hardware(timeout_ms=300, retries=0)
            self._reconnect_timer.stop()
            self._load_dump_into_ui(dump)
            self._update_status_bar()
        except Exception:
            pass

    def _handle_hid_error(self, title: str, exc: Exception) -> None:
        self._manager.disconnect(str(exc))
        self._update_status_bar()
        self._reconnect_timer.start()
        QMessageBox.warning(self, title, f"{exc}\n\nAuto-reconnect is running in the background.")

    # ------------------------------------------------------------------ Data <-> UI sync

    def _load_dump_into_ui(self, dump: FullConfigDump) -> None:
        self._dump = dump
        self._custom_led_draft = list(dump.custom_led)
        self._macro_draft = {m.macro_id: list(m.actions) for m in dump.macros}

        self._refresh_keyboard_layer()
        self._on_slot_selected(self.keyboard_widget.selected_slot)

        # Lighting
        led = dump.led_effect
        idx = self.led_mode_combo.findData(led.mode)
        if idx >= 0:
            self.led_mode_combo.setCurrentIndex(idx)
        cm_idx = self.led_color_mode_combo.findData(led.color_mode)
        if cm_idx >= 0:
            self.led_color_mode_combo.setCurrentIndex(cm_idx)
        self._primary_color = QColor(led.red, led.green, led.blue)
        self._secondary_color = QColor(led.secondary_red, led.secondary_green, led.secondary_blue)
        self._update_color_buttons()
        self.slider_bright.setValue(max(0, min(6, led.brightness)))
        self.slider_speed.setValue(max(1, min(6, led.speed)))
        self.spin_dir.setValue(max(0, min(3, led.direction)))

        # Macros
        self._refresh_macro_list()
        self._refresh_macro_table(self.macro_list.currentRow())

        # Game mode
        gm = dump.game_mode
        self.cb_dis_win.setChecked(gm.disable_win_key)
        self.cb_dis_alttab.setChecked(gm.disable_alt_tab)
        self.cb_dis_altf4.setChecked(gm.disable_alt_f4)
        self.spin_sleep.setValue(gm.sleep_time)
        self.spin_delay.setValue(gm.key_delay)
        sys_idx = self.combo_sys.findData(gm.system_mode)
        if sys_idx >= 0:
            self.combo_sys.setCurrentIndex(sys_idx)
        self.cb_nkro.setChecked(bool(gm.nkro_switch))

    def _refresh_keyboard_layer(self) -> None:
        if self._dump is None:
            return
        fn = self.rb_fn.isChecked()
        slots = self._dump.fn_key_matrix if fn else self._dump.key_matrix
        self.keyboard_widget.set_layer_data(slots, fn_layer=fn)
        self.keyboard_widget.set_custom_leds(self._custom_led_draft, show_colors=self.paint_mode_cb.isChecked())

    def _on_layer_changed(self) -> None:
        self._refresh_keyboard_layer()
        self._on_slot_selected(self.keyboard_widget.selected_slot)

    def _on_paint_mode_toggled(self, checked: bool) -> None:
        self.keyboard_widget.set_show_led_colors(checked)

    def _on_slot_selected(self, slot_idx: int) -> None:
        if self.paint_mode_cb.isChecked() and 0 <= slot_idx < 128:
            c = self._paint_color
            self._custom_led_draft[slot_idx] = CustomLedEntry(slot_idx, c.red(), c.green(), c.blue())
            self.keyboard_widget.set_custom_leds(self._custom_led_draft, show_colors=True)

        kd = ALL_SLOT_DEFS.get(slot_idx)
        self.lbl_slot_name.setText(kd.label if kd else f"Slot {slot_idx}")
        self.lbl_slot_idx.setText(str(slot_idx))
        if self._dump is None:
            return
        slots = self._dump.fn_key_matrix if self.rb_fn.isChecked() else self._dump.key_matrix
        s = slots[slot_idx]
        self.lbl_slot_cur.setText(describe_key_slot(*s.as_tuple()))
        self.lbl_slot_raw.setText(s.to_bytes().hex(" "))

        locked = self.rb_fn.isChecked() and kd is not None and kd.fn_disabled
        self.btn_apply_key.setEnabled(not locked)

    # ------------------------------------------------------------------ Key assignment

    def _populate_key_targets(self, category: str) -> None:
        self.key_target_combo.clear()
        is_raw = category == "Raw Hex (4B)"
        self.key_target_combo.setVisible(not is_raw)
        self.key_raw_edit.setVisible(is_raw)
        for cb in self.mod_cbs.values():
            cb.setEnabled(category == "Keyboard")

        if category == "Keyboard":
            for code, name in sorted(HID_KEY_NAMES.items()):
                self.key_target_combo.addItem(f"{name} (0x{code:02X})", KeySlot(2, 0, code, 0))
        elif category == "Media / Consumer":
            for usage, name in sorted(CONSUMER_NAMES.items()):
                self.key_target_combo.addItem(f"{name} (0x{usage:04X})", KeySlot(3, usage & 0xFF, (usage >> 8) & 0xFF, 0))
        elif category == "Mouse":
            for (sub, val), name in MOUSE_NAMES.items():
                self.key_target_combo.addItem(name, KeySlot(1, sub, val, 0))
        elif category == "Macro":
            for mid in range(100):
                self.key_target_combo.addItem(f"M{mid + 1}", KeySlot(6, mid, 1, 1))
        elif category == "Fn Function":
            for fid, name in sorted(FUNC_NAMES.items()):
                self.key_target_combo.addItem(
                    f"{name} ({fid})", KeySlot(13, (fid >> 16) & 0xFF, (fid >> 8) & 0xFF, fid & 0xFF)
                )

    def _build_selected_target_slot(self) -> KeySlot:
        cat = self.key_cat_combo.currentText()
        if cat == "Raw Hex (4B)":
            b = bytes.fromhex(self.key_raw_edit.text().replace(" ", ""))
            if len(b) != 4:
                raise ValueError("Raw hex must be exactly 4 bytes (8 hex chars).")
            return KeySlot(b[0], b[1], b[2], b[3])
        slot: KeySlot = self.key_target_combo.currentData()
        if cat == "Keyboard":
            mod_mask = 0
            for bit, cb in self.mod_cbs.items():
                if cb.isChecked():
                    mod_mask |= bit
            slot = KeySlot(2, mod_mask, slot.param2, 0)
        return slot

    def _apply_selected_key(self) -> None:
        if not self._manager.client or self._dump is None:
            return
        slot_idx = self.keyboard_widget.selected_slot
        try:
            new_slot = self._build_selected_target_slot()
            if self.rb_fn.isChecked():
                planned = self._manager.client.set_single_fn_key(slot_idx, new_slot, verify=True)
            else:
                planned = self._manager.client.set_single_key(slot_idx, new_slot, verify=True)
            if self._manager.dry_run:
                QMessageBox.information(self, "Dry-Run", f"Logged {len(planned)} packet(s). Nothing written.")
            else:
                self.reload_from_device()
        except Exception as exc:
            self._handle_hid_error("Key Write Failed", exc)

    def _reset_selected_key(self) -> None:
        if not self._manager.client or self._dump is None:
            return
        slot_idx = self.keyboard_widget.selected_slot
        kd = ALL_SLOT_DEFS.get(slot_idx)
        if self.rb_fn.isChecked() and self._dump.default_fn_key_matrix is not None:
            default_slot = self._dump.default_fn_key_matrix[slot_idx]
        elif kd and kd.default_hid:
            default_slot = KeySlot(2, 0, kd.default_hid, 0)
        else:
            default_slot = KeySlot(0, 0, 0, 0)
        try:
            if self.rb_fn.isChecked():
                planned = self._manager.client.set_single_fn_key(slot_idx, default_slot, verify=True)
            else:
                planned = self._manager.client.set_single_key(slot_idx, default_slot, verify=True)
            if self._manager.dry_run:
                QMessageBox.information(self, "Dry-Run", f"Logged {len(planned)} packet(s). Nothing written.")
            else:
                self.reload_from_device()
        except Exception as exc:
            self._handle_hid_error("Reset Key Failed", exc)

    # ------------------------------------------------------------------ Lighting

    def _pick_color(self, which: str) -> None:
        cur = {"primary": self._primary_color, "secondary": self._secondary_color, "paint": self._paint_color}[which]
        chosen = QColorDialog.getColor(cur, self, f"Pick {which} color")
        if not chosen.isValid():
            return
        if which == "primary":
            self._primary_color = chosen
        elif which == "secondary":
            self._secondary_color = chosen
        else:
            self._paint_color = chosen
        self._update_color_buttons()

    def _update_color_buttons(self) -> None:
        for btn, c in (
            (self.btn_primary_color, self._primary_color),
            (self.btn_secondary_color, self._secondary_color),
            (self.btn_paint_color, self._paint_color),
        ):
            lum = 0.299 * c.red() + 0.587 * c.green() + 0.114 * c.blue()
            fg = "#111" if lum > 150 else "#fff"
            btn.setText(f"RGB ({c.red()}, {c.green()}, {c.blue()})")
            btn.setStyleSheet(f"background-color: {c.name()}; color: {fg}; font-weight: 600;")

    def _apply_led_effect(self) -> None:
        if not self._manager.client or self._dump is None:
            return
        updated = replace(
            self._dump.led_effect,
            mode=self.led_mode_combo.currentData(),
            red=self._primary_color.red(),
            green=self._primary_color.green(),
            blue=self._primary_color.blue(),
            secondary_red=self._secondary_color.red(),
            secondary_green=self._secondary_color.green(),
            secondary_blue=self._secondary_color.blue(),
            color_mode=self.led_color_mode_combo.currentData(),
            brightness=self.slider_bright.value(),
            speed=self.slider_speed.value(),
            direction=self.spin_dir.value(),
        )
        try:
            planned = self._manager.client.set_led_effect(updated, verify=True)
            if self._manager.dry_run:
                QMessageBox.information(self, "Dry-Run", f"Logged {len(planned)} packet(s). Nothing written.")
            else:
                self.reload_from_device()
        except Exception as exc:
            self._handle_hid_error("Lighting Write Failed", exc)

    def _fill_custom_leds(self) -> None:
        c = self._paint_color
        for slot in SLOT_TO_KEYDEF:
            self._custom_led_draft[slot] = CustomLedEntry(slot, c.red(), c.green(), c.blue())
        self.keyboard_widget.set_custom_leds(self._custom_led_draft, show_colors=True)
        self.paint_mode_cb.setChecked(True)

    def _clear_custom_leds(self) -> None:
        self._custom_led_draft = [CustomLedEntry(i, 0, 0, 0) for i in range(128)]
        self.keyboard_widget.set_custom_leds(self._custom_led_draft, show_colors=self.paint_mode_cb.isChecked())

    def _apply_custom_leds(self) -> None:
        if not self._manager.client or self._dump is None:
            return
        try:
            planned = self._manager.client.set_custom_led_data(self._custom_led_draft)
            custom_effect = replace(self._dump.led_effect, mode=128)
            planned.extend(self._manager.client.set_led_effect(custom_effect, verify=False))
            if self._manager.dry_run:
                QMessageBox.information(self, "Dry-Run", f"Logged {len(planned)} packet(s). Nothing written.")
            else:
                self.reload_from_device()
        except Exception as exc:
            self._handle_hid_error("Per-Key RGB Write Failed", exc)

    # ------------------------------------------------------------------ Macros

    def _refresh_macro_list(self) -> None:
        cur = self.macro_list.currentRow()
        for i in range(100):
            acts = self._macro_draft.get(i, [])
            label = f"M{i + 1} ({len(acts)} steps)" if acts else f"M{i + 1} (empty)"
            self.macro_list.item(i).setText(label)
        if cur >= 0:
            self.macro_list.setCurrentRow(cur)
        entries = [MacroEntry(mid, 0, acts) for mid, acts in sorted(self._macro_draft.items()) if acts]
        _, body = encode_macros(entries)
        limit = self._dump.device_info.macro_space_size if self._dump else 512
        self.lbl_macro_space.setText(f"Body: {len(body)} / {limit} B")

    def _refresh_macro_table(self, row: int) -> None:
        if row < 0:
            return
        acts = self._macro_draft.get(row, [])
        self.macro_table.setRowCount(len(acts))
        for idx, act in enumerate(acts):
            self.macro_table.setItem(idx, 0, QTableWidgetItem("Down" if act.is_press else "Up"))
            self.macro_table.setItem(idx, 1, QTableWidgetItem("Mouse" if act.action_type in (1, 2) else "Keyboard"))
            kname = HID_KEY_NAMES.get(act.key_code, f"0x{act.key_code:02X}")
            self.macro_table.setItem(idx, 2, QTableWidgetItem(kname))
            self.macro_table.setItem(idx, 3, QTableWidgetItem(str(act.delay_ms)))

    def _macro_add_tap(self) -> None:
        mid = self.macro_list.currentRow()
        if mid < 0:
            return
        code = int(self.macro_key_combo.currentData())
        delay = int(self.macro_delay_spin.value())
        acts = self._macro_draft.setdefault(mid, [])
        acts.append(MacroAction(True, 3, code, delay))
        acts.append(MacroAction(False, 3, code, delay))
        self._refresh_macro_list()
        self._refresh_macro_table(mid)

    def _macro_delete_step(self) -> None:
        mid = self.macro_list.currentRow()
        step = self.macro_table.currentRow()
        acts = self._macro_draft.get(mid, [])
        if 0 <= step < len(acts):
            acts.pop(step)
            if not acts:
                self._macro_draft.pop(mid, None)
            self._refresh_macro_list()
            self._refresh_macro_table(mid)

    def _macro_clear_selected(self) -> None:
        mid = self.macro_list.currentRow()
        self._macro_draft.pop(mid, None)
        self._refresh_macro_list()
        self._refresh_macro_table(mid)

    def _write_macros(self) -> None:
        if not self._manager.client or self._dump is None:
            return
        entries = [MacroEntry(mid, 0, acts) for mid, acts in sorted(self._macro_draft.items()) if acts]
        _, body = encode_macros(entries)
        limit = self._dump.device_info.macro_space_size
        if len(body) > limit:
            QMessageBox.warning(self, "Macro Space Exceeded", f"Macro data ({len(body)}B) exceeds {limit}B limit.")
            return
        try:
            planned = self._manager.client.set_macros(entries)
            if self._manager.dry_run:
                QMessageBox.information(self, "Dry-Run", f"Logged {len(planned)} packet(s). Nothing written.")
            else:
                self.reload_from_device()
        except Exception as exc:
            self._handle_hid_error("Macro Write Failed", exc)

    # ------------------------------------------------------------------ Profiles, Backup & Settings

    def _refresh_profile_list(self) -> None:
        self.profile_list.clear()
        for p in self._profile_store.list_profiles():
            item = QListWidgetItem(f"{p.name}   ({p.saved_at})")
            item.setData(Qt.ItemDataRole.UserRole, p.name)
            self.profile_list.addItem(item)

    def _save_profile_dialog(self) -> None:
        if self._dump is None:
            return
        name, ok = QInputDialog.getText(self, "Save Profile", "Profile name:")
        if not ok or not name.strip():
            return
        try:
            self._profile_store.save_profile(name, self._dump)
            self._refresh_profile_list()
        except Exception as exc:
            QMessageBox.warning(self, "Save Profile Failed", str(exc))

    def _apply_selected_profile(self) -> None:
        item = self.profile_list.currentItem()
        if item is None or not self._manager.client:
            return
        name = item.data(Qt.ItemDataRole.UserRole)
        try:
            planned = self._profile_store.apply_profile(name, self._manager.client, dry_run=self._manager.dry_run)
            if self._manager.dry_run:
                QMessageBox.information(self, "Dry-Run", f"Logged {len(planned)} packet(s) for profile '{name}'.")
            else:
                self.reload_from_device()
                QMessageBox.information(self, "Profile Applied", f"Applied profile '{name}'.")
        except Exception as exc:
            self._handle_hid_error("Apply Profile Failed", exc)

    def _delete_selected_profile(self) -> None:
        item = self.profile_list.currentItem()
        if item is None:
            return
        name = item.data(Qt.ItemDataRole.UserRole)
        self._profile_store.delete_profile(name)
        self._refresh_profile_list()

    def save_timestamped_backup(self) -> None:
        if not self._manager.client:
            return
        try:
            dump = self._manager.client.read_full_config()
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            out = Path("backups") / f"mk87pro-backup-{stamp}.json"
            save_backup(dump, out)
            reloaded = load_backup(out)
            diffs = diff_configs(dump, reloaded)
            if diffs:
                QMessageBox.warning(self, "Backup Verification Warning", f"Diffs: {diffs}")
            else:
                QMessageBox.information(self, "Backup Saved", f"Verified backup written to:\n{out}")
        except Exception as exc:
            self._handle_hid_error("Backup Failed", exc)

    def _restore_backup_dialog(self) -> None:
        if not self._manager.client:
            return
        path_str, _ = QFileDialog.getOpenFileName(self, "Select Backup JSON", str(Path("backups")), "JSON (*.json)")
        if not path_str:
            return
        try:
            dump = load_backup(Path(path_str))
            if not self._manager.dry_run:
                ans = QMessageBox.question(
                    self,
                    "Confirm Restore",
                    f"Write keymap, Fn layer, lighting, macros, and settings from:\n{path_str}?",
                )
                if ans != QMessageBox.StandardButton.Yes:
                    return
            planned = self._manager.client.restore_config(dump)
            if self._manager.dry_run:
                QMessageBox.information(self, "Dry-Run", f"Logged {len(planned)} restore packet(s). Nothing written.")
            else:
                self.reload_from_device()
                QMessageBox.information(self, "Restore Complete", "Backup restored to keyboard.")
        except Exception as exc:
            self._handle_hid_error("Restore Failed", exc)

    def _apply_game_mode(self) -> None:
        if not self._manager.client or self._dump is None:
            return
        updated = replace(
            self._dump.game_mode,
            disable_win_key=self.cb_dis_win.isChecked(),
            disable_alt_tab=self.cb_dis_alttab.isChecked(),
            disable_alt_f4=self.cb_dis_altf4.isChecked(),
            sleep_time=self.spin_sleep.value(),
            key_delay=self.spin_delay.value(),
            system_mode=self.combo_sys.currentData(),
            nkro_switch=1 if self.cb_nkro.isChecked() else 0,
        )
        try:
            planned = self._manager.client.set_game_mode(updated)
            if self._manager.dry_run:
                QMessageBox.information(self, "Dry-Run", f"Logged {len(planned)} packet(s). Nothing written.")
            else:
                self.reload_from_device()
        except Exception as exc:
            self._handle_hid_error("Settings Write Failed", exc)

    def closeEvent(self, event) -> None:  # noqa: N802
        self.tft_editor.cancel_upload()
        if self.tft_editor._worker is not None and self.tft_editor._worker.isRunning():
            self.tft_editor._worker.wait(1000)
        self._poll_timer.stop()
        self._reconnect_timer.stop()
        self._manager.disconnect()
        super().closeEvent(event)
