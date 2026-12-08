"""Exporta a linha do tempo sincronizada como XML (Final Cut Pro 7 / xmeml v4).

É o formato de intercâmbio aceito pelo Adobe Premiere Pro (Arquivo > Importar)
e pelo DaVinci Resolve (File > Import > Timeline).
"""

from __future__ import annotations

import math
import os
import uuid
from collections import Counter
from fractions import Fraction
from typing import Callable
from urllib.parse import quote
from xml.sax.saxutils import escape

from . import APP_NAME, APP_VERSION, SIGNATURE
from .drift import render_corrected
from .sync import Clip, SyncResult, lanes_for_device

MAX_AUDIO_CHANNELS = 8


def _timebase(fps: Fraction) -> tuple[int, bool]:
    f = float(fps)
    rounded = round(f)
    ntsc = abs(f - rounded) > 0.001 and abs(f - rounded * 1000 / 1001) < 0.01
    return rounded, ntsc


def _rate_xml(fps: Fraction, indent: str) -> str:
    tb, ntsc = _timebase(fps)
    return (f"{indent}<rate>\n{indent}\t<timebase>{tb}</timebase>\n"
            f"{indent}\t<ntsc>{'TRUE' if ntsc else 'FALSE'}</ntsc>\n{indent}</rate>\n")


def _pathurl(path: str) -> str:
    p = path.replace("\\", "/")
    if not p.startswith("/"):
        p = "/" + p  # C:/... -> /C:/...
    return "file://localhost" + quote(p, safe="/:")


def _sequence_format(clips: list[Clip]) -> tuple[Fraction, int, int]:
    videos = [c.info for c in clips if c.info.has_video and c.info.fps]
    if not videos:
        return Fraction(30), 1920, 1080
    # dispositivo com mais tempo de vídeo define o formato
    weight: Counter = Counter()
    for v in videos:
        tb, ntsc = _timebase(v.fps)
        weight[(tb, ntsc, v.width, v.height)] += v.duration
    (tb, ntsc, w, h), _ = weight.most_common(1)[0]
    fps = Fraction(tb * 1000, 1001) if ntsc else Fraction(tb)
    return fps, w, h


def build_xml(result: SyncResult, sequence_name: str = "Frame Sync") -> str:
    """``result`` deve estar "achatado" (SyncResult.placed)."""
    clips = result.clips
    fps, width, height = _sequence_format(clips)
    seq_rate = float(fps)
    rate_seq = lambda ind: _rate_xml(fps, ind)  # noqa: E731

    def frames(seconds: float) -> int:
        return int(round(seconds * seq_rate))

    # ---- monta as faixas -------------------------------------------------
    video_tracks: list[list[Clip]] = []
    audio_tracks: list[list[tuple[Clip, int]]] = []  # (clip, canal de origem)
    for dev in result.devices:
        dev_clips = [c for c in clips if c.device == dev]
        for lane in lanes_for_device(dev_clips):
            if any(c.info.has_video for c in lane):
                video_tracks.append([c for c in lane if c.info.has_video])
            n_ch = max((min(c.info.channels, MAX_AUDIO_CHANNELS) for c in lane if c.info.has_audio), default=0)
            for ch in range(1, n_ch + 1):
                audio_tracks.append([(c, ch) for c in lane if c.info.has_audio and c.info.channels >= ch])

    # ids
    file_ids: dict[str, str] = {}
    clip_ids: dict[tuple[int, str, int], str] = {}  # (id(clip), tipo, canal) -> clipitem id
    counter = 0
    for t in video_tracks:
        for c in t:
            counter += 1
            clip_ids[(id(c), "video", 0)] = f"clipitem-{counter}"
    for t in audio_tracks:
        for c, ch in t:
            counter += 1
            clip_ids[(id(c), "audio", ch)] = f"clipitem-{counter}"
    for i, c in enumerate(clips, 1):
        file_ids.setdefault(c.info.path, f"file-{i}")

    # posição de cada clipitem (faixa, índice) para os <link>
    where: dict[str, tuple[str, int, int]] = {}
    for ti, t in enumerate(video_tracks, 1):
        for ci, c in enumerate(sorted(t, key=lambda c: c.start), 1):
            where[clip_ids[(id(c), "video", 0)]] = ("video", ti, ci)
    for ti, t in enumerate(audio_tracks, 1):
        for ci, (c, ch) in enumerate(sorted(t, key=lambda x: x[0].start), 1):
            where[clip_ids[(id(c), "audio", ch)]] = ("audio", ti, ci)

    written_files: set[str] = set()

    def file_xml(c: Clip, ind: str) -> str:
        fid = file_ids[c.info.path]
        if fid in written_files:
            return f'{ind}<file id="{fid}"/>\n'
        written_files.add(fid)
        info = c.info
        ffps = info.fps if info.has_video and info.fps else fps
        fdur = int(math.floor(info.duration * float(ffps)))
        s = f'{ind}<file id="{fid}">\n'
        s += f"{ind}\t<name>{escape(info.name)}</name>\n"
        s += f"{ind}\t<pathurl>{escape(_pathurl(info.path))}</pathurl>\n"
        s += _rate_xml(ffps, ind + "\t")
        s += f"{ind}\t<duration>{fdur}</duration>\n"
        s += f"{ind}\t<media>\n"
        if info.has_video:
            s += (f"{ind}\t\t<video>\n{ind}\t\t\t<samplecharacteristics>\n"
                  + _rate_xml(ffps, ind + "\t\t\t\t")
                  + f"{ind}\t\t\t\t<width>{info.width}</width>\n{ind}\t\t\t\t<height>{info.height}</height>\n"
                  f"{ind}\t\t\t\t<anamorphic>FALSE</anamorphic>\n{ind}\t\t\t\t<pixelaspectratio>square</pixelaspectratio>\n"
                  f"{ind}\t\t\t\t<fielddominance>none</fielddominance>\n"
                  f"{ind}\t\t\t</samplecharacteristics>\n{ind}\t\t</video>\n")
        if info.has_audio:
            s += (f"{ind}\t\t<audio>\n{ind}\t\t\t<samplecharacteristics>\n"
                  f"{ind}\t\t\t\t<depth>16</depth>\n{ind}\t\t\t\t<samplerate>{info.sample_rate}</samplerate>\n"
                  f"{ind}\t\t\t</samplecharacteristics>\n"
                  f"{ind}\t\t\t<channelcount>{min(info.channels, MAX_AUDIO_CHANNELS)}</channelcount>\n"
                  f"{ind}\t\t</audio>\n")
        s += f"{ind}\t</media>\n{ind}</file>\n"
        return s

    def links_xml(c: Clip, ind: str) -> str:
        ids = []
        if c.info.has_video:
            ids.append(clip_ids[(id(c), "video", 0)])
        for ch in range(1, min(c.info.channels, MAX_AUDIO_CHANNELS) + 1):
            key = (id(c), "audio", ch)
            if key in clip_ids:
                ids.append(clip_ids[key])
        if len(ids) < 2:
            return ""
        s = ""
        for cid in ids:
            mtype, ti, ci = where[cid]
            s += (f"{ind}<link>\n{ind}\t<linkclipref>{cid}</linkclipref>\n{ind}\t<mediatype>{mtype}</mediatype>\n"
                  f"{ind}\t<trackindex>{ti}</trackindex>\n{ind}\t<clipindex>{ci}</clipindex>\n")
            if mtype == "audio":
                s += f"{ind}\t<groupindex>1</groupindex>\n"
            s += f"{ind}</link>\n"
        return s

    def clipitem_xml(c: Clip, mtype: str, ch: int, ind: str) -> str:
        cid = clip_ids[(id(c), mtype, ch)]
        start = frames(c.start)
        length = max(1, int(math.floor(c.info.duration * seq_rate)))
        s = f'{ind}<clipitem id="{cid}">\n'
        s += f"{ind}\t<masterclipid>masterclip-{file_ids[c.info.path].split('-')[1]}</masterclipid>\n"
        s += f"{ind}\t<name>{escape(c.info.name)}</name>\n"
        s += f"{ind}\t<enabled>TRUE</enabled>\n"
        s += f"{ind}\t<duration>{length}</duration>\n"
        s += rate_seq(ind + "\t")
        s += f"{ind}\t<start>{start}</start>\n{ind}\t<end>{start + length}</end>\n"
        s += f"{ind}\t<in>0</in>\n{ind}\t<out>{length}</out>\n"
        s += file_xml(c, ind + "\t")
        if mtype == "audio":
            s += (f"{ind}\t<sourcetrack>\n{ind}\t\t<mediatype>audio</mediatype>\n"
                  f"{ind}\t\t<trackindex>{ch}</trackindex>\n{ind}\t</sourcetrack>\n")
        s += links_xml(c, ind + "\t")
        if not c.synced:
            s += (f"{ind}\t<labels>\n{ind}\t\t<label2>Rose</label2>\n{ind}\t</labels>\n")
        s += f"{ind}</clipitem>\n"
        return s

    total = max((frames(c.start) + int(math.floor(c.info.duration * seq_rate)) for c in clips), default=1)

    out = ['<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE xmeml>\n']
    out.append(f"<!-- {APP_NAME} {APP_VERSION} · {SIGNATURE} -->\n")
    out.append('<xmeml version="4">\n\t<sequence id="sequence-1">\n')
    out.append(f"\t\t<uuid>{uuid.uuid4()}</uuid>\n")
    out.append(f"\t\t<name>{escape(sequence_name)}</name>\n")
    out.append(f"\t\t<duration>{total}</duration>\n")
    out.append(rate_seq("\t\t"))
    tb, ntsc = _timebase(fps)
    out.append("\t\t<timecode>\n" + rate_seq("\t\t\t") +
               "\t\t\t<string>00:00:00:00</string>\n\t\t\t<frame>0</frame>\n"
               "\t\t\t<displayformat>NDF</displayformat>\n\t\t</timecode>\n")
    out.append("\t\t<media>\n\t\t\t<video>\n\t\t\t\t<format>\n\t\t\t\t\t<samplecharacteristics>\n")
    out.append(rate_seq("\t\t\t\t\t\t"))
    out.append(f"\t\t\t\t\t\t<width>{width}</width>\n\t\t\t\t\t\t<height>{height}</height>\n"
               "\t\t\t\t\t\t<anamorphic>FALSE</anamorphic>\n\t\t\t\t\t\t<pixelaspectratio>square</pixelaspectratio>\n"
               "\t\t\t\t\t\t<fielddominance>none</fielddominance>\n"
               "\t\t\t\t\t</samplecharacteristics>\n\t\t\t\t</format>\n")
    for t in video_tracks:
        out.append("\t\t\t\t<track>\n")
        for c in sorted(t, key=lambda c: c.start):
            out.append(clipitem_xml(c, "video", 0, "\t\t\t\t\t"))
        out.append("\t\t\t\t\t<enabled>TRUE</enabled>\n\t\t\t\t\t<locked>FALSE</locked>\n\t\t\t\t</track>\n")
    out.append("\t\t\t</video>\n\t\t\t<audio>\n\t\t\t\t<numOutputChannels>2</numOutputChannels>\n"
               "\t\t\t\t<format>\n\t\t\t\t\t<samplecharacteristics>\n\t\t\t\t\t\t<depth>16</depth>\n"
               "\t\t\t\t\t\t<samplerate>48000</samplerate>\n\t\t\t\t\t</samplecharacteristics>\n\t\t\t\t</format>\n")
    for t in audio_tracks:
        out.append("\t\t\t\t<track>\n")
        for c, ch in sorted(t, key=lambda x: x[0].start):
            out.append(clipitem_xml(c, "audio", ch, "\t\t\t\t\t"))
        out.append("\t\t\t\t\t<enabled>TRUE</enabled>\n\t\t\t\t\t<locked>FALSE</locked>\n\t\t\t\t</track>\n")
    out.append("\t\t\t</audio>\n\t\t</media>\n\t</sequence>\n</xmeml>\n")
    return "".join(out)


def drift_output_path(xml_path: str, clip: Clip) -> str:
    folder = os.path.splitext(xml_path)[0] + "_audio_corrigido"
    stem = os.path.splitext(clip.info.name)[0]
    return os.path.join(folder, f"{stem}_drift.wav")


def export_xml(result: SyncResult, path: str, sequence_name: str = "Frame Sync", correct_drift: bool = False,
               unsynced_at_end: bool = False,
               progress: Callable[[float, str], None] | None = None,
               cancelled: Callable[[], bool] | None = None) -> list[str]:
    """Salva o XML. Com ``correct_drift``, antes gera as cópias corrigidas do áudio.

    Retorna a lista de arquivos de áudio corrigidos criados.
    """
    progress = progress or (lambda p, m: None)
    replacements: dict[str, str] = {}
    created: list[str] = []
    if correct_drift:
        todo = [c for c in result.clips if c.correctable]
        for n, c in enumerate(todo):
            dst = drift_output_path(path, c)
            msg = f"Corrigindo drift ({n + 1}/{len(todo)}): {c.info.name}"
            render_corrected(c.info.path, dst, c.rate, c.info.duration,
                             lambda p, n=n, msg=msg: progress((n + p) / len(todo), msg), cancelled)
            replacements[c.info.path] = dst
            created.append(dst)
    xml = build_xml(result.placed(correct_drift, replacements, unsynced_at_end), sequence_name)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(xml)
    progress(1.0, "XML salvo.")
    return created
