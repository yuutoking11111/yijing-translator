from __future__ import annotations

import struct
from pathlib import Path
from statistics import median

from PySide6.QtCore import QByteArray, QBuffer, QIODevice, QRect, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath, qBlue, qGreen, qRed

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "launcher/yijing_icon_source.jpg"
PACKAGE = ROOT / "src/local_llm_translator"
SIZES = (16, 24, 32, 48, 64, 128, 256)


def crop_tile(source: QImage) -> QImage:
    width, height = source.width(), source.height()
    corners = [source.pixelColor(x, y).getRgb()[:3] for x in (0, width - 1) for y in (0, height - 1)]
    red, green, blue = (median(channel) for channel in zip(*corners))
    left, top = width, height
    right, bottom = -1, -1
    for y in range(height):
        for x in range(width):
            pixel = source.pixel(x, y)
            if max(abs(qRed(pixel) - red), abs(qGreen(pixel) - green), abs(qBlue(pixel) - blue)) >= 40:
                left, right = min(left, x), max(right, x)
                top, bottom = min(top, y), max(bottom, y)
    # Cut into the tile before masking so JPEG pixels blended with the matte are discarded.
    inset = 4
    size = min(right - left + 1, bottom - top + 1) - 2 * inset
    if size <= 0:
        raise ValueError("No icon tile found against the sampled corner background")
    return source.copy(QRect((left + right + 1 - size) // 2, (top + bottom + 1 - size) // 2, size, size))


def mask_tile(tile: QImage) -> QImage:
    size = tile.width()
    # Cubic corners meet the sides tangentially and follow the tile's flatter shoulders.
    extent, control = size * 0.26, size * 0.088
    path = QPainterPath()
    path.moveTo(extent, 0)
    path.lineTo(size - extent, 0)
    path.cubicTo(size - control, 0, size, control, size, extent)
    path.lineTo(size, size - extent)
    path.cubicTo(size, size - control, size - control, size, size - extent, size)
    path.lineTo(extent, size)
    path.cubicTo(control, size, 0, size - control, 0, size - extent)
    path.lineTo(0, extent)
    path.cubicTo(0, control, control, 0, extent, 0)
    path.closeSubpath()

    masked = QImage(tile.size(), QImage.Format.Format_ARGB32_Premultiplied)
    masked.fill(Qt.GlobalColor.transparent)
    with QPainter(masked) as painter:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillPath(path, QColor("white"))
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)
        painter.drawImage(0, 0, tile)
    return masked


def png_bytes(image: QImage) -> bytes:
    data = QByteArray()
    buffer = QBuffer(data)
    if not buffer.open(QIODevice.OpenModeFlag.WriteOnly) or not image.save(buffer, "PNG"):
        raise OSError("Could not encode icon PNG")
    buffer.close()
    return bytes(data)


def dib_bytes(image: QImage) -> bytes:
    size = image.width()
    # ICO DIB rows are bottom-up, with straight-alpha BGRA followed by a 1-bit AND mask.
    header = struct.pack("<IiiHHIIiiII", 40, size, size * 2, 1, 32, 0, 0, 0, 0, 0, 0)
    pixels = bytearray()
    stride = (size + 31) // 32 * 4
    mask = bytearray(stride * size)
    for row, y in enumerate(range(size - 1, -1, -1)):
        for x in range(size):
            color = image.pixelColor(x, y)
            pixels.extend((color.blue(), color.green(), color.red(), color.alpha()))
            if color.alpha() == 0:
                mask[row * stride + x // 8] |= 0x80 >> (x % 8)
    return header + pixels + mask


def ico_bytes(frames: dict[int, bytes]) -> bytes:
    directory = bytearray(struct.pack("<HHH", 0, 1, len(frames)))
    offset = len(directory) + 16 * len(frames)
    for size, payload in frames.items():
        dimension = size % 256
        directory.extend(struct.pack("<BBBBHHII", dimension, dimension, 0, 0, 1, 32, len(payload), offset))
        offset += len(payload)
    return directory + b"".join(frames.values())


def main() -> None:
    source = QImage(str(SOURCE))
    if source.isNull():
        raise OSError(f"Could not read {SOURCE}")
    tile = mask_tile(crop_tile(source))
    frames = {}
    for size in SIZES:
        frame = tile.scaled(size, size, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation)
        frames[size] = dib_bytes(frame) if size <= 48 else png_bytes(frame)
    (PACKAGE / "web/logo.png").write_bytes(frames[256])
    (PACKAGE / "desktop/app_icon.ico").write_bytes(ico_bytes(frames))


if __name__ == "__main__":
    main()
