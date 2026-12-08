"""Leitura de mídias: metadados e extração de áudio (via PyAV / FFmpeg embutido)."""

from __future__ import annotations

import os
from dataclasses import dataclass
from fractions import Fraction

import av
import numpy as np

ANALYSIS_SR = 8000  # taxa de amostragem usada na análise

VIDEO_EXT = {
    ".mp4", ".mov", ".mxf", ".mts", ".m2ts", ".avi", ".mkv", ".m4v", ".mpg",
    ".mpeg", ".3gp", ".wmv", ".webm", ".lrv", ".insv", ".braw", ".crm",
}
AUDIO_EXT = {".wav", ".mp3", ".aif", ".aiff", ".m4a", ".aac", ".flac", ".ogg", ".bwf", ".wma", ".opus"}
MEDIA_EXT = VIDEO_EXT | AUDIO_EXT


def is_media_file(path: str) -> bool:
    return os.path.splitext(path)[1].lower() in MEDIA_EXT


@dataclass
class MediaInfo:
    path: str
    name: str
    duration: float  # segundos
    has_video: bool
    has_audio: bool
    fps: Fraction | None = None
    width: int = 0
    height: int = 0
    sample_rate: int = 48000
    channels: int = 0
    timecode: str | None = None
    audio_offset: float = 0.0  # início do áudio em relação ao início da mídia (s)

    @property
    def kind(self) -> str:
        return "video" if self.has_video else "audio"

    def describe(self) -> str:
        parts = []
        if self.has_video:
            fps = f"{float(self.fps):.3f}".rstrip("0").rstrip(".") if self.fps else "?"
            parts.append(f"{self.width}x{self.height} · {fps} fps")
        if self.has_audio:
            ch = {1: "mono", 2: "estéreo"}.get(self.channels, f"{self.channels} canais")
            parts.append(f"{self.sample_rate / 1000:g} kHz {ch}")
        else:
            parts.append("sem áudio")
        return " · ".join(parts)


def _seconds(value, time_base) -> float | None:
    if value is None or time_base is None:
        return None
    return float(value * time_base)


def probe(path: str) -> MediaInfo:
    """Lê os metadados de um arquivo de mídia."""
    ext = os.path.splitext(path)[1].lower()
    with av.open(path) as c:
        vstream = None
        if ext not in AUDIO_EXT:
            for s in c.streams.video:
                # ignora capas/miniaturas embutidas
                if s.frames == 1 or (s.codec_context.name in ("mjpeg", "png") and not s.average_rate):
                    continue
                vstream = s
                break
        astream = c.streams.audio[0] if c.streams.audio else None

        duration = None
        if c.duration:
            duration = c.duration / 1_000_000
        for s in (vstream, astream):
            if s is not None and s.duration and s.time_base:
                d = float(s.duration * s.time_base)
                duration = max(duration or 0.0, d)
        if not duration:
            raise ValueError("não foi possível ler a duração")

        info = MediaInfo(
            path=os.path.abspath(path),
            name=os.path.basename(path),
            duration=duration,
            has_video=vstream is not None,
            has_audio=astream is not None,
        )

        if vstream is not None:
            rate = vstream.average_rate or vstream.base_rate or vstream.guessed_rate
            info.fps = Fraction(rate).limit_denominator(1001) if rate else Fraction(30)
            info.width = vstream.codec_context.width or 1920
            info.height = vstream.codec_context.height or 1080
            info.timecode = vstream.metadata.get("timecode") or c.metadata.get("timecode")

        if astream is not None:
            cc = astream.codec_context
            info.sample_rate = cc.sample_rate or astream.rate or 48000
            try:
                info.channels = cc.layout.nb_channels
            except Exception:  # noqa: BLE001
                info.channels = getattr(cc, "channels", 0) or 2
            info.channels = max(1, info.channels)
            if vstream is not None:
                a0 = _seconds(astream.start_time, astream.time_base)
                v0 = _seconds(vstream.start_time, vstream.time_base)
                if a0 is not None and v0 is not None and abs(a0 - v0) < 5:
                    info.audio_offset = a0 - v0
            if not info.timecode:
                info.timecode = astream.metadata.get("timecode") or c.metadata.get("timecode")

    return info


def decode_audio(container, stream):
    """Decodifica ``stream`` pacote a pacote, tolerando pacotes corrompidos.

    Gera ``AudioFrame`` normalmente. Quando um pacote não decodifica (arquivo
    de celular com trecho danificado, gravação interrompida…), gera um ``float``
    com a duração em segundos que deve virar silêncio, mantendo a linha do tempo
    exata — como fazem o FFmpeg e os editores.
    """
    sr = stream.codec_context.sample_rate or 48000
    errors = 0
    for packet in container.demux(stream):
        try:
            frames = packet.decode()
        except av.error.FFmpegError:
            errors += 1
            if errors > 1000:
                raise
            if packet.duration and packet.time_base:
                gap = float(packet.duration * packet.time_base)
            else:
                gap = 1024 / sr
            if packet.size:
                yield gap
            continue
        yield from frames


def load_audio(path: str, sr: int = ANALYSIS_SR, progress=None, cancelled=None,
               duration: float | None = None) -> np.ndarray:
    """Decodifica o primeiro fluxo de áudio como mono float32 na taxa ``sr``.

    ``progress(fração)`` é chamado durante a leitura; ``cancelled()`` interrompe.
    """
    chunks: list[np.ndarray] = []
    with av.open(path) as c:
        if not c.streams.audio:
            return np.zeros(0, np.float32)
        st = c.streams.audio[0]
        st.thread_type = "AUTO"
        if not duration and c.duration:
            duration = c.duration / 1_000_000
        resampler = av.AudioResampler(format="flt", layout="mono", rate=sr)
        n = 0
        for frame in decode_audio(c, st):
            if isinstance(frame, float):
                for out in resampler.resample(None):
                    chunks.append(out.to_ndarray().reshape(-1))
                resampler = av.AudioResampler(format="flt", layout="mono", rate=sr)
                chunks.append(np.zeros(int(round(frame * sr)), np.float32))
                continue
            n += 1
            if n % 64 == 0:
                if cancelled is not None and cancelled():
                    raise InterruptedError
                if progress is not None and duration and frame.time is not None:
                    progress(min(1.0, frame.time / duration))
            frame.pts = None
            for out in resampler.resample(frame):
                chunks.append(out.to_ndarray().reshape(-1))
        for out in resampler.resample(None):
            chunks.append(out.to_ndarray().reshape(-1))
    if not chunks:
        return np.zeros(0, np.float32)
    return np.concatenate(chunks).astype(np.float32, copy=False)
