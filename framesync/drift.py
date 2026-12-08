"""Correção de drift: gera uma cópia do áudio reamostrada para o relógio mestre.

O arquivo original nunca é alterado. A cópia sai em WAV 24 bits, na mesma taxa
de amostragem e com os mesmos canais, só que com a duração ajustada pelo fator
``rate`` (ex.: 1.00004 = o gravador "andou" 40 ppm mais devagar que a câmera).
"""

from __future__ import annotations

import os
import wave
from typing import Callable

import av
import numpy as np

from .media import decode_audio

HALF = 16  # taps de cada lado do filtro (32 no total)
PHASES = 4096  # resolução da posição fracionária
CHUNK = 65536  # amostras de saída por bloco
MAX_WAV_BYTES = 4_000_000_000


def _kernel_table() -> np.ndarray:
    """Tabela de sinc janelada (Blackman-Harris) para cada fase."""
    frac = np.arange(PHASES, dtype=np.float64) / PHASES
    taps = np.arange(-HALF + 1, HALF + 1, dtype=np.float64)  # -15..16
    x = taps[None, :] - frac[:, None]
    w = 0.35875 + 0.48829 * np.cos(np.pi * x / HALF) + 0.14128 * np.cos(2 * np.pi * x / HALF) \
        + 0.01168 * np.cos(3 * np.pi * x / HALF)
    k = np.sinc(x) * np.where(np.abs(x) < HALF, w, 0.0)
    k /= k.sum(axis=1, keepdims=True)
    return k.astype(np.float32)


_TABLE: np.ndarray | None = None


def _frame_to_array(frame) -> np.ndarray:
    """AudioFrame -> float32 (canais, amostras) em [-1, 1]."""
    arr = frame.to_ndarray()
    fmt = frame.format.name
    ch = len(frame.layout.channels)
    if not frame.format.is_planar:
        arr = arr.reshape(-1, ch).T
    base = fmt.rstrip("p")
    if base == "s16":
        arr = arr.astype(np.float32) / 32768.0
    elif base == "s32":
        arr = arr.astype(np.float32) / 2147483648.0
    elif base == "u8":
        arr = (arr.astype(np.float32) - 128.0) / 128.0
    else:
        arr = arr.astype(np.float32)
    return arr


class _StreamResampler:
    """Interpolação por sinc janelada em fluxo contínuo (memória constante)."""

    def __init__(self, rate: float, channels: int):
        global _TABLE
        if _TABLE is None:
            _TABLE = _kernel_table()
        self.step = 1.0 / rate  # avanço na entrada por amostra de saída
        self.channels = channels
        self.buf = np.zeros((channels, HALF), np.float32)  # pré-silêncio
        self.buf_start = -HALF  # índice global da primeira amostra do buffer
        self.n_out = 0
        self.n_in = 0

    def _render(self, n_max_out: int) -> np.ndarray:
        outs = []
        buf_end = self.buf_start + self.buf.shape[1]
        while self.n_out < n_max_out:
            n = min(CHUNK, n_max_out - self.n_out)
            pos = (self.n_out + np.arange(n, dtype=np.float64)) * self.step
            last_needed = int(pos[-1]) + HALF
            if last_needed >= buf_end:
                # só até onde a entrada já chegou
                n = int((buf_end - HALF - 1) / self.step) - self.n_out
                if n <= 0:
                    break
                pos = pos[:n]
            i0 = np.floor(pos).astype(np.int64)
            ph = ((pos - i0) * PHASES).astype(np.int64)
            ph = np.minimum(ph, PHASES - 1)
            idx = (i0 - self.buf_start)[:, None] + np.arange(-HALF + 1, HALF + 1)[None, :]
            w = _TABLE[ph]
            out = np.empty((self.channels, n), np.float32)
            for c in range(self.channels):
                out[c] = np.einsum("ij,ij->i", self.buf[c][idx], w)
            outs.append(out)
            self.n_out += n
        # descarta entrada que não será mais usada
        keep_from = int(self.n_out * self.step) - HALF - 2
        drop = keep_from - self.buf_start
        if drop > 0:
            self.buf = self.buf[:, drop:]
            self.buf_start += drop
        return np.concatenate(outs, axis=1) if outs else np.zeros((self.channels, 0), np.float32)

    def push(self, x: np.ndarray) -> np.ndarray:
        self.buf = np.concatenate([self.buf, x], axis=1)
        self.n_in += x.shape[1]
        return self._render(10 ** 15)

    def flush(self, rate: float) -> np.ndarray:
        self.buf = np.concatenate([self.buf, np.zeros((self.channels, HALF + 2), np.float32)], axis=1)
        total = int(round(self.n_in * rate))
        return self._render(total)


def _write_block(w: wave.Wave_write, block: np.ndarray) -> None:
    inter = np.clip(block.T, -1.0, 1.0)
    ints = np.round(inter * 8388607.0).astype("<i4").reshape(-1)
    raw = ints.view(np.uint8).reshape(-1, 4)[:, :3]
    w.writeframesraw(raw.tobytes())


def render_corrected(src: str, dst: str, rate: float, duration: float,
                     progress: Callable[[float], None] | None = None,
                     cancelled: Callable[[], bool] | None = None) -> None:
    """Gera ``dst`` (WAV 24 bits) com o áudio de ``src`` esticado/encolhido por ``rate``."""
    progress = progress or (lambda p: None)
    cancelled = cancelled or (lambda: False)
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    with av.open(src) as c:
        st = c.streams.audio[0]
        sr = st.codec_context.sample_rate
        channels = None
        w = None
        rs = None
        try:
            for frame in decode_audio(c, st):
                if cancelled():
                    raise InterruptedError
                if isinstance(frame, float):
                    if channels is None:
                        continue
                    x = np.zeros((channels, int(round(frame * sr))), np.float32)
                else:
                    x = _frame_to_array(frame)
                if channels is None:
                    channels = x.shape[0]
                    est = duration * rate * sr * channels * 3
                    if est > MAX_WAV_BYTES:
                        raise ValueError("arquivo grande demais para um WAV (mais de 4 GB)")
                    rs = _StreamResampler(rate, channels)
                    w = wave.open(dst, "wb")
                    w.setnchannels(channels)
                    w.setsampwidth(3)
                    w.setframerate(sr)
                if x.shape[0] != channels:
                    continue
                out = rs.push(x)
                if out.shape[1]:
                    _write_block(w, out)
                if not isinstance(frame, float) and frame.time is not None and duration:
                    progress(min(0.999, frame.time / duration))
            if rs is not None:
                out = rs.flush(rate)
                if out.shape[1]:
                    _write_block(w, out)
        except BaseException:
            if w is not None:
                w.close()
                w = None
            if os.path.exists(dst):
                os.remove(dst)
            raise
        finally:
            if w is not None:
                w.close()
    progress(1.0)
