"""Cores, estilo e logo do Frame Sync (preto, roxo e laranja)."""

import os
import tempfile

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap

BG = "#0A0A0D"
PANEL = "#131318"
PANEL_2 = "#1B1B22"
BORDER = "#2A2A34"
PURPLE = "#8B3DFF"
PURPLE_DARK = "#6A22E0"
PURPLE_SOFT = "#B48CFF"
ORANGE = "#FF7A00"
ORANGE_DARK = "#E06400"
TEXT = "#F2F2F5"
MUTED = "#8C8C9A"
RED = "#FF4D5E"
GREEN = "#3DDC97"

STYLE = f"""
* {{ font-family: 'Segoe UI', 'Inter', sans-serif; font-size: 10pt; color: {TEXT}; }}
QMainWindow, QWidget#root {{ background: {BG}; }}
QLabel#title {{ font-size: 18pt; font-weight: 800; letter-spacing: 2px; }}
QLabel#subtitle {{ color: {MUTED}; font-size: 9.5pt; }}
QLabel#status {{ color: {MUTED}; }}
QLabel#footer {{ color: {MUTED}; font-size: 9pt; }}
QLabel#sectionTitle {{ color: {MUTED}; font-size: 8.5pt; font-weight: 700; letter-spacing: 1.5px; }}
QTreeWidget {{
    background: {PANEL}; border: 1px solid {BORDER}; border-radius: 10px; padding: 6px;
    alternate-background-color: {PANEL_2}; outline: 0;
}}
QTreeWidget::item {{ padding: 5px 2px; border: none; }}
QTreeWidget::item:selected {{ background: {PURPLE_DARK}; color: white; border-radius: 4px; }}
QTreeWidget::branch {{ background: transparent; }}
QHeaderView::section {{
    background: {PANEL}; color: {MUTED}; border: none; border-bottom: 1px solid {BORDER};
    padding: 6px 4px; font-weight: 600; font-size: 8.5pt;
}}
QPushButton {{
    background: {PANEL_2}; border: 1px solid {BORDER}; border-radius: 8px; padding: 9px 16px; font-weight: 600;
}}
QPushButton:hover {{ border-color: {PURPLE}; }}
QPushButton:disabled {{ color: #55555f; border-color: #22222a; background: #121216; }}
QPushButton#primary {{ background: {PURPLE}; border: none; color: white; font-size: 11pt; padding: 11px 26px; }}
QPushButton#primary:hover {{ background: #9C57FF; }}
QPushButton#primary:disabled {{ background: #2c2140; color: #77708a; }}
QPushButton#accent {{ background: {ORANGE}; border: none; color: #120800; font-size: 11pt; padding: 11px 26px; }}
QPushButton#accent:hover {{ background: #FF8E26; }}
QPushButton#accent:disabled {{ background: #3a2614; color: #7d6a58; }}
QProgressBar {{ background: {PANEL_2}; border: none; border-radius: 4px; height: 8px; text-align: center; }}
QProgressBar::chunk {{ border-radius: 4px; background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 {PURPLE}, stop:1 {ORANGE}); }}
QMenu {{ background: {PANEL_2}; border: 1px solid {BORDER}; padding: 4px; }}
QMenu::item {{ padding: 6px 18px; border-radius: 4px; }}
QMenu::item:selected {{ background: {PURPLE_DARK}; }}
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: {BORDER}; border-radius: 4px; min-height: 30px; }}
QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; width: 0; }}
QMessageBox {{ background: {PANEL}; }}
QPushButton#flat {{ background: transparent; border: none; color: {MUTED}; padding: 8px 10px; }}
QPushButton#flat:hover {{ color: {TEXT}; }}
QPushButton::menu-indicator {{ width: 0; image: none; }}
QScrollArea#tracksScroll {{ background: {BG}; border: 1px solid {BORDER}; border-radius: 10px; }}
QScrollArea#tracksScroll > QWidget > QWidget {{ background: {BG}; }}
QFrame#driftPanel {{ background: #1f1408; border: 1px solid {ORANGE_DARK}; border-radius: 10px; }}
QFrame#driftPanel QLabel, QFrame#driftPanel QCheckBox {{ background: transparent; }}
QCheckBox {{ spacing: 8px; font-weight: 600; }}
QCheckBox::indicator {{ width: 16px; height: 16px; border-radius: 4px; border: 1px solid {BORDER}; background: {PANEL_2}; }}
QCheckBox::indicator:checked {{ background: {ORANGE}; border-color: {ORANGE}; image: none; }}
QToolTip {{ background: {PANEL_2}; color: {TEXT}; border: 1px solid {BORDER}; padding: 4px; }}
"""


def paint_logo(p: QPainter, size: float) -> None:
    """Desenha o logo: duas ondas (roxa e laranja) alinhadas por uma linha de sync."""
    p.setRenderHint(QPainter.Antialiasing)
    r = QRectF(0, 0, size, size)
    path = QPainterPath()
    path.addRoundedRect(r, size * 0.22, size * 0.22)
    p.fillPath(path, QColor("#111116"))
    heights = [0.25, 0.55, 0.9, 0.45, 0.7, 1.0, 0.6, 0.35, 0.8, 0.4]
    n = len(heights)
    margin = size * 0.16
    w = (size - 2 * margin) / n
    bar_w = w * 0.58
    for row, (color, cy, scale) in enumerate(((PURPLE, 0.34, 0.26), (ORANGE, 0.68, 0.22))):
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(color))
        for i, h in enumerate(heights if row == 0 else heights[::-1]):
            bh = max(size * 0.03, h * size * scale)
            x = margin + i * w + (w - bar_w) / 2
            p.drawRoundedRect(QRectF(x, size * cy - bh / 2, bar_w, bh), bar_w / 2, bar_w / 2)
    pen = QPen(QColor(TEXT))
    pen.setWidthF(max(1.0, size * 0.025))
    p.setPen(pen)
    x = margin + 5 * w + w / 2
    p.drawLine(int(x), int(size * 0.14), int(x), int(size * 0.86))


def logo_pixmap(size: int = 256) -> QPixmap:
    pm = QPixmap(size, size)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    paint_logo(p, size)
    p.end()
    return pm


def app_icon() -> QIcon:
    icon = QIcon()
    for s in (16, 24, 32, 48, 64, 128, 256):
        icon.addPixmap(logo_pixmap(s))
    return icon


def checkbox_style() -> str:
    """Gera o ícone de "check" (o Qt só aceita imagem em arquivo no stylesheet)."""
    path = os.path.join(tempfile.gettempdir(), "framesync_check.png")
    pm = QPixmap(32, 32)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    pen = QPen(QColor("#120800"))
    pen.setWidthF(4.5)
    pen.setCapStyle(Qt.RoundCap)
    pen.setJoinStyle(Qt.RoundJoin)
    p.setPen(pen)
    p.drawPolyline([QPointF(7, 17), QPointF(13, 23), QPointF(25, 9)])
    p.end()
    pm.save(path)
    url = path.replace("\\", "/")
    return f"QCheckBox::indicator:checked {{ image: url('{url}'); }}"
