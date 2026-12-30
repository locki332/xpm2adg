"""Draws the app icon: pads on the left, a rack of chains on the right. Writes XPM2ADG.icns, XPM2ADG.ico and icon.png."""
import subprocess, sys, tempfile
from pathlib import Path
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QGuiApplication, QImage, QLinearGradient, QPainter, QPainterPath, QPolygonF

HERE = Path(__file__).resolve().parent


def draw(size):
    image = QImage(size, size, QImage.Format_ARGB32_Premultiplied)
    image.fill(Qt.transparent)
    p = QPainter(image)
    p.setRenderHint(QPainter.Antialiasing)
    p.scale(size / 1024, size / 1024)
    p.setPen(Qt.NoPen)
    shade = QLinearGradient(0, 100, 0, 924)
    shade.setColorAt(0, QColor('#2b3142'))
    shade.setColorAt(1, QColor('#151824'))
    p.setBrush(shade)
    p.drawRoundedRect(QRectF(100, 100, 824, 824), 186, 186)
    # Pads: two columns, three rows.
    for row in range(3):
        for column in range(2):
            lit = (row, column) in ((0, 1), (1, 0), (2, 1))
            p.setBrush(QColor('#ff7a4d' if lit else '#7a4338'))
            p.drawRoundedRect(QRectF(196 + 134 * column, 318 + 134 * row, 116, 116), 26, 26)
    # The arrow between them.
    p.setBrush(QColor('#f4f1ea'))
    p.drawPolygon(QPolygonF([QPointF(484, 436), QPointF(566, 510), QPointF(484, 584)]))
    # The rack: chains of different length.
    for row, length in enumerate((236, 166, 204)):
        y = 318 + 134 * row
        p.setBrush(QColor('#24505a'))
        p.drawRoundedRect(QRectF(592, y, 236, 116), 26, 26)
        clip = QPainterPath()
        clip.addRoundedRect(QRectF(592, y, 236, 116), 26, 26)
        p.save()
        p.setClipPath(clip)
        p.setBrush(QColor('#4fd1c5'))
        p.drawRect(QRectF(592, y, length, 116))
        p.restore()
    p.end()
    return image


if __name__ == '__main__':
    app = QGuiApplication(sys.argv)
    draw(1024).save(str(HERE / 'icon.png'))
    draw(256).save(str(HERE / 'XPM2ADG.ico'))
    if sys.platform == 'darwin':
        with tempfile.TemporaryDirectory() as folder:
            icons = Path(folder) / 'XPM2ADG.iconset'
            icons.mkdir()
            for points in (16, 32, 128, 256, 512):
                draw(points).save(str(icons / f'icon_{points}x{points}.png'))
                draw(2 * points).save(str(icons / f'icon_{points}x{points}@2x.png'))
            subprocess.run(['iconutil', '-c', 'icns', str(icons), '-o', str(HERE / 'XPM2ADG.icns')], check=True)
