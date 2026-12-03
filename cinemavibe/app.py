"""起動の入口。"""
from __future__ import annotations

import os
import sys


def main():
    from PySide6.QtWidgets import QApplication

    from . import TITLE
    from .ui.errors import install_excepthook, show_exception

    app = QApplication(sys.argv)
    app.setApplicationName("CinemaVibe")
    app.setApplicationDisplayName(TITLE)
    install_excepthook()
    try:
        from . import datastore
        from .ui.main_window import MainWindow

        datastore.ensure_data_dir()
        w = MainWindow()
        w.show()
        if len(sys.argv) > 1 and os.path.exists(sys.argv[1]):
            w.load_movie(sys.argv[1])
    except Exception as ex:  # 起動時のエラーも全文の窓で出す
        show_exception("シネマバイブを起動できませんでした", ex)
        sys.exit(1)
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
