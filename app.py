"""Entry point for the Ajazz / Nacodex MK87 Pro desktop configurator."""

from __future__ import annotations

import argparse
import sys

from PySide6.QtWidgets import QApplication

from mk87pro.ui.main_window import MainWindow


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Ajazz / Nacodex MK87 Pro Desktop Configurator")
    parser.add_argument("--demo", action="store_true", help="Launch in offline Demo Mode (no hardware needed)")
    parser.add_argument("--no-autoconnect", action="store_true", help="Do not connect automatically on startup")
    args = parser.parse_args(argv)

    app = QApplication(sys.argv)
    app.setApplicationName("MK87 Pro Configurator")
    win = MainWindow(demo_mode=args.demo, auto_connect=not args.no_autoconnect)
    win.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
