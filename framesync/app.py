"""Janela principal do Frame Sync."""

from __future__ import annotations

import os
import re
import sys
import time
import traceback
from datetime import datetime

from PySide6.QtCore import QObject, QRunnable, Qt, QThread, QThreadPool, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QPainter
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QFileDialog, QFrame, QHBoxLayout, QInputDialog, QLabel, QMainWindow, QMenu,
    QMessageBox, QPushButton, QScrollArea, QVBoxLayout, QWidget,
)

from . import APP_NAME, APP_VERSION, AUTHOR_HANDLE, AUTHOR_URL
from . import theme as T
from .media import MEDIA_EXT, is_media_file, probe
from .sync import Clip, SyncResult, analyse, synchronize
from .timeline import Item, StatusBar, Track, TrackView, fmt_ms
from .xmlexport import export_xml


def collect_files(paths: list[str]) -> list[str]:
    out = []
    for p in paths:
        if os.path.isdir(p):
            for root, _dirs, files in os.walk(p):
                for f in sorted(files):
                    if is_media_file(f) and not f.startswith("."):
                        out.append(os.path.join(root, f))
        elif is_media_file(p):
            out.append(p)
    return out


def group_key(path: str, kind: str) -> tuple:
    """Agrupa arquivos em faixas sem precisar abri-los: pasta + tipo + prefixo do nome."""
    folder = os.path.basename(os.path.dirname(path))
    stem = os.path.splitext(os.path.basename(path))[0]
    m = re.match(r"[A-Za-z_\-]+", stem)
    prefix = (m.group(0) if m else "").strip("_-").upper()
    return (folder, kind, prefix)


# ----------------------------------------------------------------------------
# Carregamento em segundo plano (uma tarefa por mídia)
# ----------------------------------------------------------------------------

class LoaderSignals(QObject):
    probed = Signal(object)
    progress = Signal(object)
    finished = Signal(object)
    failed = Signal(object, str)


class LoadJob(QRunnable):
    def __init__(self, item: Item, signals: LoaderSignals):
        super().__init__()
        self.item = item
        self.signals = signals
        self.setAutoDelete(True)

    def run(self):
        it = self.item
        if it.cancelled:
            return
        try:
            it.state = "loading"
            if it.info is None:
                it.info = probe(it.path)
                self.signals.probed.emit(it)
            if not it.info.has_audio:
                it.progress = 1.0
                self.signals.finished.emit(it)
                return
            last = [0.0]

            def prog(f):
                it.progress = f
                now = time.monotonic()
                if now - last[0] > 0.05:
                    last[0] = now
                    self.signals.progress.emit(it)

            it.analysis = analyse(it.path, it.info.duration, prog, lambda: it.cancelled)
            it.progress = 1.0
            self.signals.finished.emit(it)
        except InterruptedError:
            pass
        except Exception as exc:  # noqa: BLE001
            if not it.cancelled:
                self.signals.failed.emit(it, str(exc) or exc.__class__.__name__)


# ----------------------------------------------------------------------------
# Threads de sincronização e exportação
# ----------------------------------------------------------------------------

class SyncWorker(QThread):
    progress = Signal(float, str)
    done = Signal(object)
    failed = Signal(str)

    def __init__(self, devices, analyses):
        super().__init__()
        self.devices = devices
        self.analyses = analyses
        self._cancel = False

    def cancel(self):
        self._cancel = True

    def run(self):
        try:
            res = synchronize(self.devices, lambda p, m: self.progress.emit(p, m), lambda: self._cancel,
                              analyses=self.analyses)
            self.done.emit(res)
        except InterruptedError:
            self.failed.emit("Sincronização cancelada.")
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            self.failed.emit(f"Erro na sincronização: {exc}")


class ExportWorker(QThread):
    progress = Signal(float, str)
    done = Signal(list)
    failed = Signal(str)

    def __init__(self, result, path, name, correct, at_end=False):
        super().__init__()
        self.args = (result, path, name, correct, at_end)
        self._cancel = False

    def cancel(self):
        self._cancel = True

    def run(self):
        result, path, name, correct, at_end = self.args
        try:
            created = export_xml(result, path, name, correct_drift=correct, unsynced_at_end=at_end,
                                 progress=lambda p, m: self.progress.emit(p, m), cancelled=lambda: self._cancel)
            self.done.emit(created)
        except InterruptedError:
            self.failed.emit("Exportação cancelada.")
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            self.failed.emit(f"Não consegui exportar:\n{exc}")


# ----------------------------------------------------------------------------
# Janela principal
# ----------------------------------------------------------------------------

class LogoWidget(QWidget):
    def __init__(self, size=42):
        super().__init__()
        self.setFixedSize(size, size)

    def paintEvent(self, e):
        p = QPainter(self)
        T.paint_logo(p, self.width())
        p.end()


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(f"{APP_NAME} — Made by {AUTHOR_HANDLE}")
        self.setWindowIcon(T.app_icon())
        self.resize(1280, 780)
        self.setMinimumSize(960, 600)
        self.tracks: list[Track] = []
        self.result: SyncResult | None = None
        self.unsynced_at_end = False  # clipes sem sync: na ordem da faixa (padrão) ou no fim
        self._clips: dict[str, Clip] = {}
        self.worker: QThread | None = None
        self.pending_sync = False
        self.export_path = ""

        self.pool = QThreadPool(self)
        self.pool.setMaxThreadCount(max(2, min(4, (os.cpu_count() or 4) // 2)))
        self.loader = LoaderSignals()
        self.loader.probed.connect(self.on_probed)
        self.loader.progress.connect(self.on_item_progress)
        self.loader.finished.connect(self.on_item_finished)
        self.loader.failed.connect(self.on_item_failed)

        root = QWidget(objectName="root")
        self.setCentralWidget(root)
        lay = QVBoxLayout(root)
        lay.setContentsMargins(18, 14, 18, 10)
        lay.setSpacing(10)

        # barra superior
        top = QHBoxLayout()
        top.setSpacing(10)
        top.addWidget(LogoWidget())
        titles = QVBoxLayout()
        titles.setSpacing(0)
        t = QLabel(f"FRAME <span style='color:{T.PURPLE}'>SYNC</span>", objectName="title")
        t.setTextFormat(Qt.RichText)
        titles.addWidget(t)
        titles.addWidget(QLabel("Sincronização de câmeras e áudio", objectName="subtitle"))
        top.addLayout(titles)
        top.addStretch(1)
        self.btn_add = QPushButton("+  Adicionar mídias")
        add_menu = QMenu(self)
        add_menu.addAction("Arquivos…", self.add_files_dialog)
        add_menu.addAction("Pasta inteira…", self.add_folder_dialog)
        self.btn_add.setMenu(add_menu)
        self.btn_sync = QPushButton("Sincronizar", objectName="primary")
        self.btn_export = QPushButton("Exportar XML", objectName="accent")
        for b in (self.btn_add, self.btn_sync, self.btn_export):
            b.setMinimumWidth(170)
            top.addWidget(b)
        top.addStretch(1)
        self.btn_clear = QPushButton("Limpar tudo", objectName="flat")
        top.addWidget(self.btn_clear)
        lay.addLayout(top)

        # faixas
        self.view = TrackView(self)
        self.scroll = QScrollArea(objectName="tracksScroll")
        self.scroll.setWidget(self.view)
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scroll.setFrameShape(QFrame.NoFrame)
        lay.addWidget(self.scroll, 1)

        # aviso de drift (só aparece quando há drift)
        self.drift_panel = QFrame(objectName="driftPanel")
        dp = QHBoxLayout(self.drift_panel)
        dp.setContentsMargins(14, 10, 14, 10)
        dp.setSpacing(12)
        icon = QLabel("⚠")
        icon.setStyleSheet(f"color: {T.ORANGE}; font-size: 18pt; background: transparent;")
        dp.addWidget(icon)
        texts = QVBoxLayout()
        texts.setSpacing(4)
        self.drift_text = QLabel()
        self.drift_text.setWordWrap(True)
        self.drift_text.setTextFormat(Qt.RichText)
        texts.addWidget(self.drift_text)
        self.chk_drift = QCheckBox("Corrigir drift — cria cópias ajustadas do áudio ao exportar "
                                   "(os originais não são alterados)")
        self.chk_drift.setChecked(True)
        texts.addWidget(self.chk_drift)
        dp.addLayout(texts, 1)
        self.drift_panel.setVisible(False)
        lay.addWidget(self.drift_panel)

        self.status = StatusBar()
        lay.addWidget(self.status)

        footer = QLabel(
            f"Made by <a style='color:{T.ORANGE}; text-decoration:none; font-weight:700' href='{AUTHOR_URL}'>"
            f"{AUTHOR_HANDLE}</a> &nbsp;·&nbsp; Frame Club &nbsp;·&nbsp; v{APP_VERSION} &nbsp;·&nbsp; "
            f"gratuito e de código aberto", objectName="footer")
        footer.setTextFormat(Qt.RichText)
        footer.setOpenExternalLinks(True)
        footer.setAlignment(Qt.AlignCenter)
        lay.addWidget(footer)

        # sinais
        self.btn_sync.clicked.connect(self.start_sync)
        self.btn_export.clicked.connect(self.export)
        self.btn_clear.clicked.connect(self.clear_all)
        self.chk_drift.toggled.connect(lambda _on: self.relayout(animate=True, ms=500))
        self.view.files_dropped.connect(self.add_paths)
        self.view.item_moved.connect(self.move_item)
        self.view.context_requested.connect(self.context_menu)
        self.view.rename_requested.connect(self.rename_track)
        self.view.delete_requested.connect(self.remove_selected)

        self.update_status()
        self.update_buttons()

    # -- dados para a visualização --------------------------------------------
    def clip_for(self, it: Item) -> Clip | None:
        return self._clips.get(it.path)

    def drift_for(self, it: Item) -> float | None:
        c = self.clip_for(it)
        return c.drift if c is not None and c.has_drift else None

    def all_items(self) -> list[Item]:
        return [it for tr in self.tracks for it in tr.items]

    def relayout(self, animate: bool = False, ms: int = 1100):
        targets: dict[Item, tuple[float, float]] = {}
        total = 1.0
        if self.result is not None:
            # posições finais (com ou sem correção de drift), na ordem dos clipes do resultado
            placed = self.result.placed(self.drift_enabled(), unsynced_at_end=self.unsynced_at_end).clips
            by_path = {orig.info.path: pc for orig, pc in zip(self.result.clips, placed)}
            for it in self.all_items():
                c = by_path.get(it.path)
                if c is not None:
                    targets[it] = (c.start, c.info.duration)
                    total = max(total, c.start + c.info.duration)
        else:
            for tr in self.tracks:
                t = 0.0
                for it in tr.items:
                    targets[it] = (t, it.duration)
                    t += it.duration
                total = max(total, t)
        for it in self.all_items():
            if it not in targets:
                targets[it] = (0.0, it.duration)
        self.view.relayout(targets, total * 1.02, animate, ms)

    def invalidate(self):
        """Algo mudou nas faixas: descarta o resultado (os clipes voltam a ficar lado a lado)."""
        had = self.result is not None
        self.result = None
        self._clips = {}
        self.drift_panel.setVisible(False)
        self.tracks = [tr for tr in self.tracks if tr.items]
        self.relayout(animate=had, ms=600)
        self.update_status()
        self.update_buttons()

    # -- adicionar / organizar ------------------------------------------------
    def add_files_dialog(self):
        exts = " ".join(f"*{e}" for e in sorted(MEDIA_EXT))
        files, _ = QFileDialog.getOpenFileNames(self, "Escolha as mídias", "", f"Mídias ({exts});;Todos (*.*)")
        if files:
            self.add_paths(files, None)

    def add_folder_dialog(self):
        folder = QFileDialog.getExistingDirectory(self, "Escolha a pasta (subpastas viram faixas)")
        if folder:
            self.add_paths([folder], None)

    def new_track(self, name: str) -> Track:
        names = {t.name for t in self.tracks}
        base, n = name, 2
        while name in names:
            name = f"{base} {n}"
            n += 1
        tr = Track(name)
        self.tracks.append(tr)
        return tr

    def add_paths(self, paths: list[str], target: Track | None):
        if self.worker is not None:
            return
        files = collect_files(paths)
        existing = {it.path for it in self.all_items()}
        items = []
        for f in files:
            it = Item(f)
            if it.path not in existing:
                existing.add(it.path)
                items.append(it)
        if not items:
            self.status.set("Nenhuma mídia nova encontrada.", None, "warn")
            return
        if target is not None:
            target.items.extend(items)
        else:
            groups: dict[tuple, list[Item]] = {}
            for it in items:
                groups.setdefault(group_key(it.path, it.kind), []).append(it)
            folders = [k[0] for k in groups]
            for (folder, kind, prefix), its in groups.items():
                name = folder or ("Câmera" if kind == "video" else "Áudio")
                if folders.count(folder) > 1:
                    name = f"{folder} · {prefix}" if prefix else f"{folder} · {'câmera' if kind == 'video' else 'áudio'}"
                tr = self.new_track(name)
                tr.items.extend(sorted(its, key=lambda i: i.name.lower()))
        for it in items:
            self.pool.start(LoadJob(it, self.loader))
        self.invalidate()

    def move_item(self, it: Item, target: Track | None):
        src = next((tr for tr in self.tracks if it in tr.items), None)
        if src is None or src is target:
            return
        if target is None:
            target = self.new_track("Nova faixa")
        src.items.remove(it)
        target.items.append(it)
        self.invalidate()

    def remove_items(self, items):
        for it in items:
            it.cancelled = True
            it.analysis = None
            for tr in self.tracks:
                if it in tr.items:
                    tr.items.remove(it)
        self.view.selected -= set(items)
        self.invalidate()

    def remove_selected(self):
        if self.worker is None and self.view.selected:
            self.remove_items(list(self.view.selected))

    def clear_all(self):
        if self.worker is not None:
            return
        self.pending_sync = False
        self.remove_items(self.all_items())

    def rename_track(self, tr: Track):
        name, ok = QInputDialog.getText(self, "Renomear faixa", "Nome da faixa:", text=tr.name)
        if ok and name.strip():
            tr.name = name.strip()
            self.view.update()

    def context_menu(self, gpos, tr: Track | None, it: Item | None):
        if self.worker is not None:
            return
        menu = QMenu(self)
        if it is not None:
            sel = list(self.view.selected) or [it]
            menu.addAction("Mover para nova faixa", lambda: self._move_many(sel, None))
            others = [t for t in self.tracks if t is not tr]
            if others:
                sub = menu.addMenu("Mover para a faixa")
                for t in others:
                    sub.addAction(t.name, lambda t=t: self._move_many(sel, t))
            menu.addAction("Mostrar na pasta",
                           lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(os.path.dirname(it.path))))
            menu.addSeparator()
            menu.addAction("Remover" + (f" ({len(sel)})" if len(sel) > 1 else ""), lambda: self.remove_items(sel))
        elif tr is not None:
            menu.addAction("Renomear faixa", lambda: self.rename_track(tr))
            menu.addAction("Adicionar mídias nesta faixa…", lambda: self._add_to_track(tr))
            menu.addSeparator()
            menu.addAction("Remover faixa", lambda: self.remove_items(list(tr.items)))
        else:
            menu.addAction("Adicionar arquivos…", self.add_files_dialog)
            menu.addAction("Adicionar pasta…", self.add_folder_dialog)
        menu.exec(gpos)

    def _move_many(self, items, target: Track | None):
        if target is None:
            target = self.new_track("Nova faixa")
        for i in items:
            self.move_item(i, target)

    def _add_to_track(self, tr: Track):
        exts = " ".join(f"*{e}" for e in sorted(MEDIA_EXT))
        files, _ = QFileDialog.getOpenFileNames(self, f"Mídias para {tr.name}", "", f"Mídias ({exts})")
        if files:
            self.add_paths(files, tr)

    # -- carregamento ---------------------------------------------------------
    def loading_items(self) -> list[Item]:
        return [it for it in self.all_items() if it.state in ("queued", "loading")]

    def on_probed(self, it: Item):
        if not it.cancelled and self.result is None:
            self.relayout(animate=False)

    def on_item_progress(self, it: Item):
        self.view.request_repaint()
        self.update_status()

    def on_item_finished(self, it: Item):
        if it.cancelled:
            return
        it.state = "ready"
        self.view.update()
        self.after_item_done()

    def on_item_failed(self, it: Item, msg: str):
        it.state = "error"
        it.error = msg
        self.view.update()
        self.after_item_done()

    def after_item_done(self):
        self.update_status()
        self.update_buttons()
        if not self.loading_items() and self.pending_sync:
            self.pending_sync = False
            self.start_sync()

    def update_status(self):
        if self.worker is not None:
            return
        items = self.all_items()
        loading = self.loading_items()
        if not items:
            self.status.set("Adicione as mídias para começar", None, "idle")
        elif loading:
            total = sum(i.progress if i.state in ("queued", "loading") else 1.0 for i in items)
            pct = total / len(items)
            label = "Preparando mídias" + (" para sincronizar" if self.pending_sync else "")
            self.status.set(f"{label} — {int(pct * 100)}%  ({len(items) - len(loading)}/{len(items)})", pct, "work")
        elif self.result is not None:
            ok = self.result.synced_count
            n = len(self.result.clips)
            if ok == 0:
                self.status.set("Nenhuma correspondência encontrada — confira se as mídias gravaram o mesmo som",
                                None, "warn")
            elif ok < n:
                self.status.set(f"{ok}/{n} clipes sincronizados — os demais ficaram na ordem da faixa, contornados em vermelho",
                                None, "warn")
            else:
                self.status.set(f"{ok}/{n} clipes sincronizados", None, "done")
        else:
            errors = sum(1 for i in items if i.state == "error")
            msg = f"{len(items)} mídia(s) prontas em {len(self.tracks)} faixa(s) — clique em Sincronizar"
            if errors:
                msg += f"  ·  {errors} com erro"
            self.status.set(msg, None, "idle")

    def update_buttons(self):
        busy = self.worker is not None
        usable = [i for i in self.all_items() if i.state != "error"]
        n_tracks = sum(1 for tr in self.tracks if any(i.state != "error" for i in tr.items))
        self.btn_sync.setEnabled(not busy and not self.pending_sync and len(usable) >= 2 and n_tracks >= 2)
        self.btn_sync.setText("Aguardando…" if self.pending_sync else "Sincronizar")
        self.btn_export.setEnabled(not busy and self.result is not None and self.result.synced_count > 0)
        self.btn_add.setEnabled(not busy)
        self.btn_clear.setEnabled(not busy and bool(self.tracks))
        self.chk_drift.setEnabled(not busy)
        self.view.setEnabled(not busy)

    # -- sincronização --------------------------------------------------------
    def drift_enabled(self) -> bool:
        return bool(self.result and self.result.has_drift and self.chk_drift.isChecked())

    def start_sync(self):
        if self.worker is not None:
            return
        if self.loading_items():
            self.pending_sync = True
            self.update_status()
            self.update_buttons()
            return
        devices, analyses, used = [], {}, set()
        for tr in self.tracks:
            ready = [it for it in tr.items if it.state == "ready" and it.info]
            for it in ready:
                analyses[it.path] = it.analysis
            if ready:
                name, n = tr.name, 2
                while name in used:
                    name = f"{tr.name} ({n})"
                    n += 1
                used.add(name)
                devices.append((name, [it.info for it in ready]))
        if len(devices) < 2:
            QMessageBox.information(
                self, APP_NAME,
                "Preciso de pelo menos duas faixas (por exemplo: uma câmera e um gravador de áudio).\n\n"
                "Dica: clique com o botão direito numa mídia › Mover para nova faixa.")
            self.update_status()
            return
        self.worker = SyncWorker(devices, analyses)
        self.worker.progress.connect(lambda p, m: self.status.set(m, p, "work"))
        self.worker.done.connect(self.on_synced)
        self.worker.failed.connect(self.on_failed)
        self.status.set("Sincronizando…", 0.0, "work")
        self.update_buttons()
        self.worker.start()

    def _finish_worker(self):
        if self.worker:
            self.worker.wait()
        self.worker = None
        self.update_buttons()

    def on_failed(self, msg: str):
        self._finish_worker()
        self.update_status()
        self.status.set(msg, None, "warn")
        QMessageBox.warning(self, APP_NAME, msg)

    def on_synced(self, result: SyncResult):
        self._finish_worker()
        self.result = result
        self.unsynced_at_end = False
        self._clips = {c.info.path: c for c in result.clips}
        self.chk_drift.blockSignals(True)
        self.chk_drift.setChecked(True)
        self.chk_drift.blockSignals(False)
        self.show_drift(result)
        self.relayout(animate=True, ms=1300)
        self.update_status()
        self.update_buttons()

    def show_drift(self, result: SyncResult):
        clips = result.drift_clips
        if not clips:
            self.drift_panel.setVisible(False)
            return
        fixable = [c for c in clips if c.correctable]
        video = [c for c in clips if not c.correctable]
        names = ", ".join(f"<b>{c.info.name}</b> ({fmt_ms(c.drift)})" for c in clips[:4])
        if len(clips) > 4:
            names += f" e mais {len(clips) - 4}"
        verb = "se afastam" if len(clips) > 1 else "se afasta"
        html = (f"<b style='color:{T.ORANGE}'>Drift detectado.</b> O relógio de alguns aparelhos não bate com o da "
                f"<b>{result.master_device}</b>: {names} {verb} do início ao fim do clipe.")
        if video:
            html += ("<br><span style='color:%s'>Câmeras com drift não dá para corrigir (é vídeo); elas foram "
                     "alinhadas pelo meio do clipe.</span>" % T.MUTED)
        self.drift_text.setText(html)
        self.chk_drift.setVisible(bool(fixable))
        self.drift_panel.setVisible(True)

    # -- exportação -----------------------------------------------------------
    def export(self):
        if not self.result or self.worker is not None:
            return
        first = self.result.clips[0].info.path
        stamp = datetime.now().strftime("%Y-%m-%d_%H%M")
        default = os.path.join(os.path.dirname(first), f"FrameSync_{stamp}.xml")
        path, _ = QFileDialog.getSaveFileName(self, "Salvar XML", default, "XML (Premiere / DaVinci) (*.xml)")
        if not path:
            return
        if not path.lower().endswith(".xml"):
            path += ".xml"
        at_end = False
        missing = len(self.result.clips) - self.result.synced_count
        if missing:
            ask = QMessageBox(self)
            ask.setWindowTitle(APP_NAME)
            ask.setIcon(QMessageBox.Question)
            ask.setText(f"{missing} clipe(s) não sincronizaram.")
            ask.setInformativeText("Onde eles devem ficar na sequência?<br><br>"
                                   "<b>Manter na ordem:</b> cada um fica na sua faixa, logo depois do clipe anterior.<br>"
                                   "<b>Mover para o fim:</b> vão todos para depois do material sincronizado.")
            keep_btn = ask.addButton("Manter na ordem", QMessageBox.AcceptRole)
            end_btn = ask.addButton("Mover para o fim", QMessageBox.AcceptRole)
            ask.addButton("Cancelar", QMessageBox.RejectRole)
            ask.setDefaultButton(keep_btn)
            ask.exec()
            clicked = ask.clickedButton()
            if clicked not in (keep_btn, end_btn):
                return
            at_end = clicked is end_btn
            if at_end != self.unsynced_at_end:
                self.unsynced_at_end = at_end
                self.relayout(animate=True, ms=900)
        self.export_path = path
        self.worker = ExportWorker(self.result, path, f"Frame Sync {stamp}", self.drift_enabled(), at_end)
        self.worker.progress.connect(lambda p, m: self.status.set(m, p, "work"))
        self.worker.done.connect(self.on_exported)
        self.worker.failed.connect(self.on_failed)
        self.status.set("Exportando…", 0.0, "work")
        self.update_buttons()
        self.worker.start()

    def on_exported(self, created: list):
        self._finish_worker()
        path = self.export_path
        self.status.set(f"XML salvo: {os.path.basename(path)}", None, "done")
        extra = ""
        if created:
            extra = (f"<br><br>Áudio com drift corrigido salvo em:<br><i>{os.path.dirname(created[0])}</i><br>"
                     "Mantenha essa pasta junto com o XML.")
        box = QMessageBox(self)
        box.setWindowTitle(APP_NAME)
        box.setIcon(QMessageBox.Information)
        box.setText("XML exportado!")
        box.setInformativeText(
            "<b>Premiere Pro:</b> Arquivo › Importar… e escolha o XML.<br>"
            "<b>DaVinci Resolve:</b> File › Import › Timeline… e escolha o XML.<br><br>"
            "Não mova as mídias de lugar antes de importar." + extra)
        open_btn = box.addButton("Abrir pasta", QMessageBox.ActionRole)
        box.addButton("OK", QMessageBox.AcceptRole)
        box.exec()
        if box.clickedButton() is open_btn:
            QDesktopServices.openUrl(QUrl.fromLocalFile(os.path.dirname(path)))

    def closeEvent(self, e):
        for it in self.all_items():
            it.cancelled = True
        self.pool.clear()
        if self.worker:
            self.worker.cancel()
            self.worker.wait(5000)
        self.pool.waitForDone(3000)
        super().closeEvent(e)


def main():
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("FrameClub.FrameSync")
        except Exception:  # noqa: BLE001
            pass
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setStyle("Fusion")
    app.setStyleSheet(T.STYLE + T.checkbox_style())
    app.setWindowIcon(T.app_icon())
    w = MainWindow()
    w.show()
    sys.exit(app.exec())
