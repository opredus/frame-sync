"""Gera assets/icon.ico e assets/icon.png a partir do logo desenhado em código."""

import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from PIL import Image  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from framesync.theme import logo_pixmap  # noqa: E402

app = QApplication([])
assets = os.path.join(ROOT, "assets")
os.makedirs(assets, exist_ok=True)
png = os.path.join(assets, "icon.png")
logo_pixmap(256).save(png)
img = Image.open(png)
img.save(os.path.join(assets, "icon.ico"), sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
print("ícone gerado em", assets)
