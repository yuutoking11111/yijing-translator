from pathlib import Path

from PySide6.QtGui import QIcon

APP_NAME = "译境"
LOGO_PATH = Path(__file__).resolve().parents[1] / "web/logo.png"


def load_app_icon() -> QIcon:
    icon = QIcon(str(Path(__file__).with_name("app_icon.ico")))
    return icon if icon.availableSizes() else QIcon(str(LOGO_PATH))
