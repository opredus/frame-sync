"""Visualização em faixas (estilo "linha do tempo"): cada câmera/gravador é uma faixa,
cada mídia é um bloco com barra de carregamento, forma de onda e status.
"""

from __future__ import annotations

import os
import time

import numpy as np
from PySide6.QtCore import QEasingCurve, QEvent, QLineF, QPointF, QRectF, Qt, QVariantAnimation, Signal
from PySide6.QtGui import QColor, QFont, QLinearGradient, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QSizePolicy, QToolTip, QWidget

from . import theme as T
from .media import AUDIO_EXT, MediaInfo

HEADER_W = 240
RULER_H = 34
LANE_H = 82
PLACEHOLDER_DUR = 30.0


def fmt_clock(seconds: float) -> str:
    s = max(0, int(round(seconds)))
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    return f"{h:d}:{m:02d}:{sec:02d}" if h else f"{m:02d}:{sec:02d}"


def fmt_ms(seconds: float) -> str:
    ms = seconds * 1000
    if abs(ms) >= 1000:
        return f"{seconds:+.2f} s".replace(".", ",")
    return f"{ms:+.0f} ms"


class Item:
    """Uma mídia na interface."""

    def __init__(self, path: str):
        self.path = os.path.abspath(path)
        self.name = os.path.basename(path)
        self.kind = "audio" if os.path.splitext(path)[1].lower() in AUDIO_EXT else "video"
        self.info: MediaInfo | None = None
        self.state = "queued"  # queued | loading | ready | error
        self.progress = 0.0
        self.analysis = None
        self.error = ""
        self.cancelled = False
        self._wave_cache: tuple[int, np.ndarray] | None = None

    @property
    def duration(self) -> float:
        return self.info.duration if self.info else PLACEHOLDER_DUR

    @property
    def has_video(self) -> bool:
        return self.info.has_video if self.info else self.kind == "video"

    def wave_columns(self, width: int) -> np.ndarray | None:
        peaks = self.analysis.peaks if self.analysis is not None else None
        if peaks is None or len(peaks) == 0 or width < 2:
            return None
        if self._wave_cache and self._wave_cache[0] == width:
            return self._wave_cache[1]
        idx = np.linspace(0, len(peaks), width + 1).astype(np.int64)
        idx = np.minimum(idx[:-1], len(peaks) - 1)
        cols = np.maximum.reduceat(peaks, idx)
        self._wave_cache = (width, cols)
        return cols


class Track:
    def __init__(self, name: str):
        self.name = name
        self.items: list[Item] = []

    @property
    def is_video(self) -> bool:
        return any(i.has_video for i in self.items)

    def subtitle(self) -> str:
        n = len(self.items)
        parts = [f"{n} clipe{'s' if n != 1 else ''}"]
        infos = [i.info for i in self.items if i.info]
        if any(i.state in ("queued", "loading") for i in self.items):
            done = sum(1 for i in self.items if i.state in ("ready", "error"))
            parts.append(f"carregando {done}/{n}")
        elif infos:
            v = [i for i in infos if i.has_video and i.fps]
            if v:
                fps = max({float(i.fps) for i in v}, key=lambda f: sum(1 for i in v if float(i.fps) == f))
                parts.append(f"{fps:.2f}".rstrip("0").rstrip(".") + " fps")
            else:
                sr = infos[0].sample_rate
                parts.append(f"{sr / 1000:g} kHz")
            ch = max(i.channels for i in infos)
            if ch:
                parts.append({1: "mono", 2: "estéreo"}.get(ch, f"{ch} canais"))
        return "  |  ".join(parts)


def _draw_camera(p: QPainter, r: QRectF, color: QColor):
    p.setPen(Qt.NoPen)
    p.setBrush(color)
    body = QRectF(r.left(), r.top() + r.height() * 0.28, r.width(), r.height() * 0.62)
    path = QPainterPath()
    path.addRoundedRect(body, 4, 4)
    path.addRoundedRect(QRectF(r.left() + r.width() * 0.3, r.top() + r.height() * 0.12, r.width() * 0.4,
                               r.height() * 0.24), 2, 2)
    lens = QPainterPath()
    c = body.center()
    lens.addEllipse(c, r.width() * 0.2, r.width() * 0.2)
    p.drawPath(path.subtracted(lens))
    p.drawEllipse(c, r.width() * 0.11, r.width() * 0.11)


def _draw_headphones(p: QPainter, r: QRectF, color: QColor):
    pen = QPen(color)
    pen.setWidthF(r.width() * 0.11)
    pen.setCapStyle(Qt.RoundCap)
    p.setPen(pen)
    p.setBrush(Qt.NoBrush)
    arc = QRectF(r.left() + r.width() * 0.08, r.top() + r.height() * 0.08, r.width() * 0.84, r.height() * 0.9)
    p.drawArc(arc, 0, 180 * 16)
    p.setPen(Qt.NoPen)
    p.setBrush(color)
    for x in (r.left() + r.width() * 0.02, r.right() - r.width() * 0.26):
        p.drawRoundedRect(QRectF(x, r.top() + r.height() * 0.5, r.width() * 0.24, r.height() * 0.45), 3, 3)


class TrackView(QWidget):
    """Desenha as faixas. Os dados (faixas/itens) pertencem à janela principal."""

    files_dropped = Signal(list, object)  # caminhos, faixa (ou None)
    item_moved = Signal(object, object)  # item, faixa destino (None = nova faixa)
    context_requested = Signal(object, object, object)  # QPoint global, faixa, item
    rename_requested = Signal(object)
    delete_requested = Signal()

    def __init__(self, window):
        super().__init__()
        self.win = window
        self.setAcceptDrops(True)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.selected: set[Item] = set()
        self._from: dict[Item, float] = {}
        self._to: dict[Item, float] = {}
        self._dur_from: dict[Item, float] = {}
        self._dur_to: dict[Item, float] = {}
        self._total_from = self._total_to = 60.0
        self._t = 1.0
        self._anim = QVariantAnimation(self)
        self._anim.setStartValue(0.0)
        self._anim.setEndValue(1.0)
        self._anim.valueChanged.connect(self._on_anim)
        self._press: tuple[QPointF, Item] | None = None
        self._drag_pos: QPointF | None = None
        self._drop_row: int | None = None
        self._last_paint = 0.0

    # -- geometria -----------------------------------------------------------
    @property
    def tracks(self) -> list[Track]:
        return self.win.tracks

    def content_height(self) -> int:
        return RULER_H + (len(self.tracks) + 1) * LANE_H + 8

    def sizeHint(self):
        from PySide6.QtCore import QSize
        return QSize(900, self.content_height())

    def _scale(self) -> tuple[float, float]:
        x0 = HEADER_W + 14
        total = self._total_from + (self._total_to - self._total_from) * self._ease()
        return x0, (self.width() - x0 - 18) / max(total, 1.0)

    def _ease(self) -> float:
        return QEasingCurve(QEasingCurve.InOutCubic).valueForProgress(self._t)

    def item_start(self, it: Item) -> float:
        to = self._to.get(it, 0.0)
        fr = self._from.get(it, to)
        return fr + (to - fr) * self._ease()

    def item_dur(self, it: Item) -> float:
        to = self._dur_to.get(it, it.duration)
        fr = self._dur_from.get(it, to)
        return fr + (to - fr) * self._ease()

    def clip_rect(self, row: int, it: Item) -> QRectF:
        x0, sc = self._scale()
        y = RULER_H + row * LANE_H
        return QRectF(x0 + self.item_start(it) * sc, y + 6, max(6.0, self.item_dur(it) * sc), LANE_H - 13)

    def row_at(self, y: float) -> int:
        return int((y - RULER_H) // LANE_H)

    def hit(self, pos: QPointF) -> tuple[Track | None, Item | None]:
        row = self.row_at(pos.y())
        if pos.y() < RULER_H or row < 0 or row >= len(self.tracks):
            return None, None
        tr = self.tracks[row]
        if pos.x() < HEADER_W:
            return tr, None
        for it in reversed(tr.items):
            if self.clip_rect(row, it).contains(pos):
                return tr, it
        return tr, None

    # -- layout / animação -----------------------------------------------------
    def relayout(self, targets: dict[Item, tuple[float, float]], total: float, animate: bool, ms: int = 1100):
        """``targets``: item -> (início, duração) em segundos."""
        cur_start = {it: self.item_start(it) for it in self._to}
        cur_dur = {it: self.item_dur(it) for it in self._to}
        cur_total = self._total_from + (self._total_to - self._total_from) * self._ease()
        self._to = {it: s for it, (s, d) in targets.items()}
        self._dur_to = {it: d for it, (s, d) in targets.items()}
        if animate:
            self._from = {it: cur_start.get(it, s) for it, s in self._to.items()}
            self._dur_from = {it: cur_dur.get(it, d) for it, d in self._dur_to.items()}
            self._total_from, self._total_to = cur_total, max(total, 1.0)
            self._t = 0.0
            self._anim.stop()
            self._anim.setDuration(ms)
            self._anim.start()
        else:
            self._anim.stop()
            self._from, self._dur_from = dict(self._to), dict(self._dur_to)
            self._total_from = self._total_to = max(total, 1.0)
            self._t = 1.0
        self.selected &= set(self._to)
        self.setMinimumHeight(self.content_height())
        self.update()

    def _on_anim(self, v):
        self._t = float(v)
        self.update()

    def request_repaint(self):
        """Repinta no máximo ~30 vezes por segundo (progresso de carregamento)."""
        now = time.monotonic()
        if now - self._last_paint > 0.033:
            self._last_paint = now
            self.update()

    # -- desenho ---------------------------------------------------------------
    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        self._last_paint = time.monotonic()
        W, H = self.width(), self.height()
        p.fillRect(self.rect(), QColor(T.BG))
        if not self.tracks:
            self._paint_empty(p)
            return
        x0, sc = self._scale()
        total = self._total_from + (self._total_to - self._total_from) * self._ease()

        # régua
        p.fillRect(QRectF(0, 0, W, RULER_H), QColor(T.PANEL))
        f = QFont(self.font())
        f.setPointSizeF(8.5)
        f.setBold(True)
        p.setFont(f)
        p.setPen(QColor(T.MUTED))
        p.drawText(QRectF(16, 0, HEADER_W, RULER_H), Qt.AlignVCenter, "MÍDIAS")
        f.setBold(False)
        p.setFont(f)
        step = next(s for s in (5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600, 7200, 14400)
                    if total / s <= 9)
        minor = step / 5
        t = 0.0
        while t <= total + 1e-6:
            x = x0 + t * sc
            major = abs((t / step) - round(t / step)) < 1e-6
            p.setPen(QColor(T.MUTED if major else T.BORDER))
            p.drawLine(QLineF(x, RULER_H - (12 if major else 6), x, RULER_H - 1))
            if major:
                p.drawText(QPointF(x + 4, 15), fmt_clock(t))
            t += minor
        p.setPen(QColor(T.BORDER))
        p.drawLine(QLineF(0, RULER_H - 0.5, W, RULER_H - 0.5))

        for row, tr in enumerate(self.tracks):
            self._paint_track(p, row, tr)

        # linha de "soltar aqui" para nova faixa
        y = RULER_H + len(self.tracks) * LANE_H
        drop_new = self._drop_row is not None and self._drop_row >= len(self.tracks)
        pen = QPen(QColor(T.PURPLE if drop_new else T.BORDER))
        pen.setStyle(Qt.DashLine)
        p.setPen(pen)
        p.setBrush(QColor(T.PANEL) if drop_new else Qt.NoBrush)
        p.drawRoundedRect(QRectF(10, y + 8, W - 20, LANE_H - 18), 10, 10)
        p.setPen(QColor(T.MUTED))
        p.drawText(QRectF(10, y + 8, W - 20, LANE_H - 18), Qt.AlignCenter,
                   "+  Solte mídias aqui para criar uma nova faixa")

        # bloco sendo arrastado
        if self._drag_pos is not None and self._press is not None:
            it = self._press[1]
            r = QRectF(self._drag_pos.x() - 60, self._drag_pos.y() - (LANE_H - 13) / 2, 180, LANE_H - 13)
            p.setOpacity(0.75)
            p.setPen(QPen(QColor("white"), 1.5))
            p.setBrush(QColor(T.PURPLE if it.has_video else T.ORANGE))
            p.drawRoundedRect(r, 6, 6)
            p.setPen(QColor("white"))
            p.drawText(r.adjusted(8, 0, -6, 0), Qt.AlignVCenter, it.name)
            p.setOpacity(1.0)
        p.end()

    def _paint_empty(self, p: QPainter):
        r = QRectF(self.rect()).adjusted(16, 16, -16, -16)
        active = self._drop_row is not None
        pen = QPen(QColor(T.PURPLE if active else T.BORDER))
        pen.setStyle(Qt.DashLine)
        pen.setWidth(2)
        p.setPen(pen)
        p.setBrush(QColor(T.PANEL))
        p.drawRoundedRect(r, 16, 16)
        cx, cy = r.center().x(), r.center().y()
        _draw_camera(p, QRectF(cx - 70, cy - 70, 48, 40), QColor(T.PURPLE))
        _draw_headphones(p, QRectF(cx + 22, cy - 72, 46, 44), QColor(T.ORANGE))
        f = QFont(self.font())
        f.setPointSize(14)
        f.setBold(True)
        p.setFont(f)
        p.setPen(QColor(T.TEXT))
        p.drawText(QRectF(r.left(), cy - 14, r.width(), 30), Qt.AlignCenter, "Arraste aqui suas câmeras e áudios")
        f.setPointSize(10)
        f.setBold(False)
        p.setFont(f)
        p.setPen(QColor(T.MUTED))
        p.drawText(QRectF(r.left(), cy + 18, r.width(), 24), Qt.AlignCenter,
                   "Arquivos ou pastas — cada pasta vira uma faixa (uma por câmera ou gravador)")

    def _paint_track(self, p: QPainter, row: int, tr: Track):
        W = self.width()
        y = RULER_H + row * LANE_H
        hover_drop = self._drop_row == row
        # cabeçalho
        p.fillRect(QRectF(0, y, HEADER_W, LANE_H - 2), QColor("#17171e" if not hover_drop else "#221a33"))
        accent = QColor(T.PURPLE if tr.is_video else T.ORANGE)
        p.fillRect(QRectF(0, y, 3, LANE_H - 2), accent)
        icon_r = QRectF(18, y + LANE_H / 2 - 16, 34, 30)
        if tr.is_video:
            _draw_camera(p, icon_r, QColor("#d9d9e3"))
        else:
            _draw_headphones(p, icon_r, QColor("#d9d9e3"))
        f = QFont(self.font())
        f.setPointSizeF(11)
        f.setBold(True)
        p.setFont(f)
        p.setPen(QColor(T.TEXT))
        fm = p.fontMetrics()
        p.drawText(QRectF(66, y + 16, HEADER_W - 76, 22), Qt.AlignVCenter,
                   fm.elidedText(tr.name, Qt.ElideRight, HEADER_W - 76))
        f.setPointSizeF(8.5)
        f.setBold(False)
        p.setFont(f)
        p.setPen(QColor(T.MUTED))
        fm = p.fontMetrics()
        p.drawText(QRectF(66, y + 40, HEADER_W - 76, 20), Qt.AlignVCenter,
                   fm.elidedText(tr.subtitle(), Qt.ElideRight, HEADER_W - 76))
        # faixa
        p.fillRect(QRectF(HEADER_W, y, W - HEADER_W, LANE_H - 2), QColor("#121217" if not hover_drop else "#1a1526"))
        p.fillRect(QRectF(0, y + LANE_H - 2, W, 2), QColor(T.BG))
        p.save()
        p.setClipRect(QRectF(HEADER_W, y, W - HEADER_W, LANE_H))
        for it in tr.items:
            self._paint_clip(p, row, it)
        p.restore()

    def _paint_clip(self, p: QPainter, row: int, it: Item):
        r = self.clip_rect(row, it)
        clip = self.win.clip_for(it)  # resultado da sincronização (ou None)
        video = it.has_video
        loading = it.state in ("queued", "loading")
        if it.state == "error":
            fill, border, wave, text = QColor("#2a1518"), QColor(T.RED), None, QColor(T.TEXT)
        elif loading:
            fill, border, wave, text = QColor("#202029"), QColor("#30303b"), None, QColor(T.MUTED)
        elif clip is None:
            fill = QColor("#2a2242" if video else "#36230f")
            border = QColor("#3b2f5e" if video else "#5a3a15")
            wave = QColor(T.PURPLE_SOFT if video else "#FFA552")
            wave.setAlpha(190)
            text = QColor(T.TEXT)
        elif clip.synced:
            fill = QColor(T.PURPLE if video else T.ORANGE)
            border = fill.lighter(125)
            wave = QColor(0, 0, 0, 105)
            text = QColor("white" if video else "#1a0d00")
        else:
            fill, border, wave, text = QColor("#30303a"), QColor(T.RED), QColor(150, 150, 165, 140), QColor(T.TEXT)

        p.setPen(QPen(border, 1))
        p.setBrush(fill)
        p.drawRoundedRect(r, 6, 6)

        # forma de onda
        if wave is not None and r.width() > 6:
            cols = it.wave_columns(int(r.width()) - 4)
            if cols is not None:
                top, bottom = r.top() + 22, r.bottom() - 5
                h = bottom - top
                pen = QPen(wave, 1)
                p.setPen(pen)
                lines = [QLineF(r.left() + 2 + i + 0.5, bottom, r.left() + 2 + i + 0.5, bottom - max(0.8, v * h))
                         for i, v in enumerate(cols)]
                p.drawLines(lines)

        # texto
        if r.width() > 34:
            f = QFont(self.font())
            f.setPointSizeF(8.5)
            p.setFont(f)
            p.setPen(text)
            if it.state == "error":
                status = "erro: " + it.error
            elif it.state == "queued":
                status = "na fila"
            elif it.state == "loading":
                status = f"carregando {int(it.progress * 100)}%"
            elif clip is None:
                status = "pronto"
            elif clip.synced:
                status = "sincronizado"
            else:
                status = "sem correspondência"
            dur = fmt_clock(it.duration) if it.info else "--:--"
            label = f"{it.name}  |  {dur}  |  {status}"
            fm = p.fontMetrics()
            p.drawText(r.adjusted(8, 4, -6, 0), Qt.AlignLeft | Qt.AlignTop,
                       fm.elidedText(label, Qt.ElideRight, int(r.width() - 14)))

        # barra de carregamento
        if loading:
            bar = QRectF(r.left() + 3, r.bottom() - 8, r.width() - 6, 5)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor("#34343f"))
            p.drawRoundedRect(bar, 2.5, 2.5)
            if it.progress > 0:
                fillr = QRectF(bar.left(), bar.top(), max(5.0, bar.width() * it.progress), bar.height())
                g = QLinearGradient(bar.left(), 0, bar.right(), 0)
                g.setColorAt(0, QColor(T.PURPLE))
                g.setColorAt(1, QColor(T.ORANGE))
                p.setBrush(g)
                p.drawRoundedRect(fillr, 2.5, 2.5)

        # selo de drift
        if clip is not None and clip.synced and self.win.drift_for(it) is not None and r.width() > 120:
            d = self.win.drift_for(it)
            tag = f"drift {fmt_ms(d)}"
            f = QFont(self.font())
            f.setPointSizeF(7.5)
            f.setBold(True)
            p.setFont(f)
            tw = p.fontMetrics().horizontalAdvance(tag) + 12
            pill = QRectF(r.right() - tw - 6, r.top() + 22, tw, 16)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor("#120800") if not video else QColor(T.ORANGE))
            p.drawRoundedRect(pill, 8, 8)
            p.setPen(QColor(T.ORANGE) if not video else QColor("#120800"))
            p.drawText(pill, Qt.AlignCenter, tag)

        if it in self.selected:
            p.setPen(QPen(QColor("white"), 2))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(r.adjusted(1, 1, -1, -1), 6, 6)

    # -- mouse / teclado -------------------------------------------------------
    def mousePressEvent(self, e):
        self.setFocus()
        pos = e.position()
        tr, it = self.hit(pos)
        if e.button() == Qt.LeftButton:
            if it is not None:
                if e.modifiers() & (Qt.ControlModifier | Qt.ShiftModifier):
                    self.selected ^= {it}
                elif it not in self.selected:
                    self.selected = {it}
                self._press = (pos, it)
            else:
                self.selected = set()
            self.update()
        elif e.button() == Qt.RightButton:
            if it is not None and it not in self.selected:
                self.selected = {it}
                self.update()
            self.context_requested.emit(e.globalPosition().toPoint(), tr, it)

    def mouseMoveEvent(self, e):
        if self._press is not None and e.buttons() & Qt.LeftButton:
            if self._drag_pos is not None or (e.position() - self._press[0]).manhattanLength() > 8:
                self._drag_pos = e.position()
                self._drop_row = max(0, self.row_at(e.position().y()))
                self.setCursor(Qt.ClosedHandCursor)
                self.update()
        else:
            _tr, it = self.hit(e.position())
            self.setCursor(Qt.OpenHandCursor if it is not None else Qt.ArrowCursor)

    def mouseReleaseEvent(self, e):
        if self._press is not None and self._drag_pos is not None:
            row = self.row_at(e.position().y())
            target = self.tracks[row] if 0 <= row < len(self.tracks) else None
            it = self._press[1]
            moving = self.selected if it in self.selected else {it}
            for m in list(moving):
                self.item_moved.emit(m, target)
        self._press = None
        self._drag_pos = None
        self._drop_row = None
        self.setCursor(Qt.ArrowCursor)
        self.update()

    def mouseDoubleClickEvent(self, e):
        tr, it = self.hit(e.position())
        if tr is not None and it is None and e.position().x() < HEADER_W:
            self.rename_requested.emit(tr)

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key_Delete, Qt.Key_Backspace) and self.selected:
            self.delete_requested.emit()
        elif e.key() == Qt.Key_A and e.modifiers() & Qt.ControlModifier:
            self.selected = {it for tr in self.tracks for it in tr.items}
            self.update()
        else:
            super().keyPressEvent(e)

    def event(self, e):
        if e.type() == QEvent.ToolTip:
            _tr, it = self.hit(QPointF(e.pos()))
            if it is not None:
                lines = [it.path]
                if it.info:
                    lines.append(it.info.describe())
                clip = self.win.clip_for(it)
                if clip is not None and clip.synced:
                    lines.append(f"posição na sequência: {fmt_clock(clip.start)}")
                    d = self.win.drift_for(it)
                    if d is not None:
                        lines.append(f"drift: {fmt_ms(d)} do início ao fim")
                elif clip is not None:
                    lines.append(clip.note)
                QToolTip.showText(e.globalPos(), "\n".join(lines), self)
            else:
                QToolTip.hideText()
            return True
        return super().event(e)

    # -- arrastar arquivos do Windows ----------------------------------------
    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dragMoveEvent(self, e):
        if e.mimeData().hasUrls():
            row = self.row_at(e.position().y())
            self._drop_row = row if self.tracks else 0
            e.acceptProposedAction()
            self.update()

    def dragLeaveEvent(self, e):
        self._drop_row = None
        self.update()

    def dropEvent(self, e):
        row = self.row_at(e.position().y())
        target = self.tracks[row] if 0 <= row < len(self.tracks) and e.position().y() >= RULER_H else None
        paths = [u.toLocalFile() for u in e.mimeData().urls() if u.isLocalFile()]
        self._drop_row = None
        e.acceptProposedAction()
        self.update()
        self.files_dropped.emit(paths, target)


class StatusBar(QWidget):
    """Barra de status larga com progresso (como no rodapé do PluralEyes)."""

    def __init__(self):
        super().__init__()
        self.setFixedHeight(36)
        self.text = ""
        self.value: float | None = None
        self.mode = "idle"  # idle | work | done | warn

    def set(self, text: str, value: float | None = None, mode: str = "idle"):
        self.text, self.value, self.mode = text, value, mode
        self.update()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect())
        p.setPen(Qt.NoPen)
        base = {"done": "#2a1d47", "warn": "#3a240c"}.get(self.mode, T.PANEL)
        p.setBrush(QColor(base))
        p.drawRoundedRect(r, 8, 8)
        if self.value is not None and self.mode == "work":
            g = QLinearGradient(0, 0, r.width(), 0)
            g.setColorAt(0, QColor(T.PURPLE))
            g.setColorAt(1, QColor(T.ORANGE))
            p.setBrush(g)
            p.drawRoundedRect(QRectF(0, 0, max(16.0, r.width() * min(1.0, self.value)), r.height()), 8, 8)
        elif self.mode == "done":
            p.setBrush(QColor(T.PURPLE))
            p.drawRoundedRect(QRectF(0, 0, 6, r.height()), 3, 3)
        f = QFont(self.font())
        f.setPointSizeF(10)
        f.setBold(True)
        p.setFont(f)
        p.setPen(QColor(T.TEXT if self.mode != "idle" else T.MUTED))
        p.drawText(r, Qt.AlignCenter, self.text)
        p.end()
