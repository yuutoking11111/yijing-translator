from __future__ import annotations

import ctypes
import os
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFont, QFontDatabase, QGuiApplication, QPalette
from PySide6.QtWidgets import QApplication

from .branding import APP_NAME, load_app_icon
from .main_window import MainWindow
from .server_runner import ServerRunner
from .web_window import WebMainWindow

_STYLE = """
QWidget { color: #e9eef7; }
QLabel[role="title"] { color: #f3f7ff; font-size: 25px; font-weight: 700; }
QLabel[role="service"] {
    color: #91ead2; background: #172b2e; border: 1px solid #2b4b4b;
    border-radius: 7px; padding: 8px 12px;
}
QLabel[role="muted"] { color: #aab8ce; }
QLabel[role="notice"] { color: #f0cc88; }
QLabel[role="drop"] {
    color: #b9dcff; background: #1b2b41; border: 1px dashed #6587b2;
    border-radius: 9px; padding: 22px 12px; font-weight: 600;
}
QGroupBox {
    background: #182334; border: 1px solid #2b3c54; border-radius: 8px;
    margin-top: 11px; padding: 12px 13px 9px;
}
QGroupBox::title { subcontrol-origin: margin; left: 12px; padding: 0 5px; color: #b6c9e5; }
QGroupBox[role="engine"] { border-color: #476d9a; }
QGroupBox[role="engine"]::title { color: #a5d4ff; }
QTabWidget::pane { border: 1px solid #2b3c54; border-radius: 7px; top: -1px; }
QTabBar::tab {
    color: #aab8ce; background: #182334; min-height: 22px; padding: 7px 19px;
    border: 1px solid #2b3c54; margin-right: 4px; border-top-left-radius: 7px; border-top-right-radius: 7px;
}
QTabBar::tab:selected { color: #eaf4ff; background: #253c5c; border-bottom-color: #75b6ff; }
QLineEdit {
    background: #111c2b; border: 1px solid #405572; border-radius: 6px; min-height: 23px; padding: 4px 8px;
}
QComboBox, QSpinBox { min-height: 30px; }
QComboBox QLineEdit, QSpinBox QLineEdit { border: 0; padding: 0 7px; background: transparent; }
QComboBox QAbstractItemView { background: #19283c; border: 1px solid #405572; outline: 0; }
QPushButton {
    color: #e1ebfa; background: #253750; border: 1px solid #3b5372; border-radius: 6px;
    padding: 6px 12px; min-height: 21px;
}
QPushButton:hover { background: #304867; }
QPushButton:pressed { background: #1c2c43; }
QPushButton[role="primary"] { color: #112238; background: #89c9ff; border-color: #89c9ff; font-weight: 650; }
QPushButton[role="primary"]:hover { background: #b0dfff; }
QLineEdit:focus, QPushButton:focus { border-color: #92caff; }
QPushButton:disabled, QLineEdit:disabled {
    color: #8894a7; background: #1b2637; border-color: #304159;
}
QTableWidget { background: #141f30; alternate-background-color: #18263a; gridline-color: #293950; }
QTableWidget::item { padding: 4px 6px; }
QHeaderView::section { color: #c0d1e9; background: #22324a; padding: 7px; border: 0; }
QToolTip { color: #e9eef7; background: #22324a; border: 1px solid #405572; padding: 4px; }
"""


def create_application(*, classic: bool = True) -> QApplication:
    if os.name == "nt":
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(ctypes.c_wchar_p("com.llgt.yijing"))
        except (AttributeError, OSError):
            pass
    QApplication.setAttribute(Qt.ApplicationAttribute.AA_ShareOpenGLContexts)
    QGuiApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    app = QApplication([])
    app.setApplicationName(APP_NAME)
    app.setApplicationDisplayName(APP_NAME)
    app.setWindowIcon(load_app_icon())
    app.setStyle("Fusion")
    if os.name == "nt" and app.platformName() == "offscreen":
        windows = Path(os.environ.get("WINDIR", "C:/Windows"))
        QFontDatabase.addApplicationFont(str(windows / "Fonts/msyh.ttc"))
    app.setFont(QFont("Microsoft YaHei UI", 10))
    if not classic:
        return app
    palette = QPalette()
    for role, color in (
        (QPalette.ColorRole.Window, "#111b29"), (QPalette.ColorRole.WindowText, "#e9eef7"),
        (QPalette.ColorRole.Base, "#141f30"), (QPalette.ColorRole.AlternateBase, "#18263a"),
        (QPalette.ColorRole.Text, "#e9eef7"), (QPalette.ColorRole.Button, "#253750"),
        (QPalette.ColorRole.ButtonText, "#e9eef7"), (QPalette.ColorRole.Highlight, "#30547d"),
        (QPalette.ColorRole.HighlightedText, "#ffffff"), (QPalette.ColorRole.PlaceholderText, "#9aacbf"),
    ):
        palette.setColor(role, QColor(color))
    app.setPalette(palette)
    app.setStyleSheet(_STYLE)
    return app


def run(
    data_dir: str | Path | None = None, *, host: str | None = None, port: int | None = None, classic: bool = False,
) -> int:
    app = create_application(classic=classic)
    runner = ServerRunner(data_dir, host=host, port=port, graceful_shutdown=5 if classic else None)
    window = MainWindow(runner) if classic else WebMainWindow(runner)
    window.show()
    try:
        return app.exec()
    finally:
        runner.stop()
        if isinstance(window, MainWindow):
            window.jobs.wait()
