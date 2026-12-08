"""Motor de sincronização.

Como funciona:
1. Extrai o áudio de cada clipe (mono, 8 kHz).
2. Calcula um "envelope de ataques" (spectral flux) a 200 quadros/s — uma
   assinatura do som que ignora diferença de volume e de microfone.
3. Faz a correlação cruzada (FFT) entre clipes de dispositivos diferentes e
   mede a confiança do pico.
4. Monta uma árvore com as ligações mais confiáveis, mede o encaixe em vários
   pontos de cada ligação (GCC-PHAT) para achar o deslocamento exato e o drift
   entre relógios, e posiciona tudo numa linha do tempo única.
"""

from __future__ import annotations

import math
import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from typing import Callable

import numpy as np

from .media import ANALYSIS_SR, MediaInfo, load_audio

HOP = 40  # 5 ms a 8 kHz
ENV_RATE = ANALYSIS_SR / HOP  # 200 quadros por segundo
N_FFT = 512
N_BANDS = 40
MIN_CONFIDENCE = 8.0  # pontuação mínima (desvios robustos acima do ruído)
DRIFT_MIN = 0.010  # drift acumulado (s) a partir do qual oferecemos correção
DRIFT_MIN_PPM = 2.0  # relógios mais próximos que isso são considerados iguais

Progress = Callable[[float, str], None]


@dataclass
class Clip:
    info: MediaInfo
    device: str
    start: float = 0.0  # posição do início da mídia na linha do tempo (s), modelo com drift
    synced: bool = False
    confidence: float = 0.0
    group: int = 0  # 0 = grupo principal
    note: str = ""
    rate: float = 1.0  # relógio do dispositivo em relação ao relógio mestre
    envelope: np.ndarray | None = field(default=None, repr=False)
    audio: np.ndarray | None = field(default=None, repr=False)

    @property
    def end(self) -> float:
        return self.start + self.info.duration

    @property
    def drift(self) -> float:
        """Quanto o clipe se afasta do relógio mestre do início ao fim (s)."""
        return (self.rate - 1.0) * self.info.duration

    @property
    def has_drift(self) -> bool:
        return self.synced and abs(self.drift) >= DRIFT_MIN

    @property
    def correctable(self) -> bool:
        """Só arquivos de áudio são corrigidos (vídeo não pode ser reamostrado)."""
        return self.has_drift and not self.info.has_video

    def placed_start(self, correct: bool) -> float:
        if self.has_drift and not (correct and self.correctable):
            # sem correção: alinha pelo meio do clipe (erro dividido entre início e fim)
            return self.start + (self.rate - 1.0) * self.info.duration / 2
        return self.start


@dataclass
class SyncResult:
    clips: list[Clip]
    devices: list[str]
    master_device: str = ""

    @property
    def duration(self) -> float:
        return max((c.end for c in self.clips), default=0.0)

    @property
    def synced_count(self) -> int:
        return sum(1 for c in self.clips if c.synced)

    @property
    def drift_clips(self) -> list[Clip]:
        return [c for c in self.clips if c.has_drift]

    @property
    def has_drift(self) -> bool:
        return bool(self.drift_clips)

    def placed(self, correct: bool, replacements: dict[str, str] | None = None,
               unsynced_at_end: bool = False) -> "SyncResult":
        """Cópia "achatada" para exportar/desenhar: posições finais, sem modelo de drift.

        ``replacements`` troca o caminho de arquivos de áudio corrigidos.
        ``unsynced_at_end``: clipes sem sync vão depois de tudo (como o PluralEyes);
        senão ficam na ordem original da faixa, logo após o clipe anterior.
        """
        replacements = replacements or {}
        out = []
        for c in self.clips:
            info = c.info
            if correct and c.correctable:
                info = replace(info, duration=info.duration * c.rate)
                new_path = replacements.get(c.info.path)
                if new_path:
                    info = replace(info, path=new_path, name=os.path.basename(new_path))
            out.append(Clip(info=info, device=c.device, start=c.placed_start(correct), synced=c.synced,
                            confidence=c.confidence, group=c.group, note=c.note))
        if not unsynced_at_end:
            _keep_order(out)
        return SyncResult(out, list(self.devices), self.master_device)


def _keep_order(clips: list[Clip]) -> None:
    """Recoloca os clipes sem sync na ordem original de cada faixa.

    Os sincronizados ficam onde estão. Cada grupo sem sync (um clipe sozinho ou
    vários que se acharam entre si) entra logo depois do clipe que vem antes dele
    na faixa, mantendo as posições relativas dentro do grupo.
    """
    groups: dict[int, list[int]] = {}
    for k, c in enumerate(clips):
        if not c.synced:
            groups.setdefault(c.group, []).append(k)
    if not groups:
        return
    done = [c.synced for c in clips]
    for g in sorted(groups, key=lambda g: min(groups[g])):
        members = groups[g]
        base = min(clips[k].start for k in members)
        shift = 0.0
        for k in members:
            prev_end = max((clips[j].end for j in range(k) if done[j] and clips[j].device == clips[k].device),
                           default=0.0)
            shift = max(shift, prev_end - (clips[k].start - base))
        for k in members:
            clips[k].start = clips[k].start - base + shift
            done[k] = True


@dataclass
class Analysis:
    """Tudo o que a sincronização precisa de um arquivo (calculado uma vez só)."""
    envelope: np.ndarray
    audio: np.ndarray  # mono int16 a 8 kHz
    peaks: np.ndarray  # forma de onda para desenhar (PEAK_RATE valores por segundo, 0–1)


PEAK_RATE = 50


def analyse(path: str, duration: float | None = None, progress=None, cancelled=None) -> Analysis:
    """Lê o áudio e calcula assinatura + forma de onda. ``progress`` recebe 0–1."""
    prog = progress or (lambda f: None)
    audio = load_audio(path, progress=lambda f: prog(0.9 * f), cancelled=cancelled, duration=duration)
    if cancelled is not None and cancelled():
        raise InterruptedError
    env = onset_envelope(audio)
    step = ANALYSIS_SR // PEAK_RATE
    n = len(audio) // step
    if n:
        peaks = np.abs(audio[:n * step]).reshape(n, step).max(axis=1)
        ref = float(np.percentile(peaks, 99.5)) or 1.0
        peaks = np.clip(peaks / ref, 0, 1).astype(np.float32)
    else:
        peaks = np.zeros(0, np.float32)
    a16 = (np.clip(audio, -1, 1) * 32767).astype(np.int16)
    prog(1.0)
    return Analysis(env, a16, peaks)


# ----------------------------------------------------------------------------
# Assinatura de áudio
# ----------------------------------------------------------------------------

def onset_envelope(x: np.ndarray) -> np.ndarray:
    """Envelope de ataques (spectral flux em escala log), normalizado."""
    if len(x) < N_FFT * 2:
        return np.zeros(0, np.float32)
    win = np.hanning(N_FFT).astype(np.float32)
    n_frames = 1 + (len(x) - N_FFT) // HOP
    # bandas em escala logarítmica de ~60 Hz a 4 kHz
    freqs = np.fft.rfftfreq(N_FFT, 1 / ANALYSIS_SR)
    edges = np.geomspace(60, ANALYSIS_SR / 2, N_BANDS + 1)
    band_of = np.searchsorted(edges, freqs) - 1
    keep = (band_of >= 0) & (band_of < N_BANDS)
    pool = np.zeros((keep.sum(), N_BANDS), np.float32)
    pool[np.arange(keep.sum()), band_of[keep]] = 1.0
    used = np.flatnonzero(pool.any(axis=0))
    pool = pool[:, used]

    energy = np.empty((n_frames, pool.shape[1]), np.float32)
    step = 6000  # quadros por bloco (30 s)
    for f0 in range(0, n_frames, step):
        f1 = min(n_frames, f0 + step)
        seg = x[f0 * HOP:(f1 - 1) * HOP + N_FFT]
        frames = np.lib.stride_tricks.sliding_window_view(seg, N_FFT)[::HOP]
        spec = np.abs(np.fft.rfft(frames * win, axis=1)[:, keep]) ** 2
        energy[f0:f1] = spec.astype(np.float32) @ pool

    # piso de ruído por banda: bandas dominadas por ruído quase não contribuem
    floor = np.percentile(energy[:: max(1, n_frames // 20000)], 30, axis=0) + 1e-9
    logs = np.log(energy + 2 * floor)
    d = np.diff(logs, axis=0, prepend=logs[:1])
    env = np.maximum(d, 0).sum(axis=1).astype(np.float32)
    del energy, logs, d

    # remove tendência lenta (média móvel de 1 s) e normaliza
    k = int(ENV_RATE)
    if len(env) > k:
        kernel = np.ones(k, np.float32) / k
        env = env - np.convolve(env, kernel, mode="same")
    std = float(env.std()) or 1.0
    env = (env - env.mean()) / std
    return np.clip(env, -3, 10).astype(np.float32)


def _fft_len(n: int) -> int:
    return 1 << max(1, math.ceil(math.log2(n)))


def correlate(a: np.ndarray, b: np.ndarray) -> tuple[float, float]:
    """Retorna (deslocamento em s, confiança).

    deslocamento d significa: o instante 0 de ``b`` acontece em ``d`` segundos de ``a``.
    """
    la, lb = len(a), len(b)
    if la < 50 or lb < 50:
        return 0.0, 0.0
    n = _fft_len(la + lb)
    c = np.fft.irfft(np.fft.rfft(a, n) * np.conj(np.fft.rfft(b, n)), n)
    c = np.concatenate([c[n - (lb - 1):], c[:la]])
    lags = np.arange(-(lb - 1), la)
    overlap = np.minimum(la, lags + lb) - np.maximum(0, lags)
    min_ov = min(int(4 * ENV_RATE), int(0.6 * min(la, lb)))
    valid = overlap >= max(min_ov, 20)
    if not valid.any():
        return 0.0, 0.0
    score = np.full(len(c), -np.inf)
    score[valid] = c[valid] / np.sqrt(overlap[valid])
    vals = score[valid]
    med = float(np.median(vals))
    mad = float(np.median(np.abs(vals - med))) * 1.4826 or float(vals.std()) or 1.0
    i = int(np.argmax(score))
    peak = score[i]

    # refinamento sub-amostra (parábola)
    frac = 0.0
    if 0 < i < len(score) - 1 and np.isfinite(score[i - 1]) and np.isfinite(score[i + 1]):
        y0, y1, y2 = score[i - 1], peak, score[i + 1]
        den = y0 - 2 * y1 + y2
        if den != 0:
            frac = float(np.clip(0.5 * (y0 - y2) / den, -0.5, 0.5))

    # o pico precisa se destacar do segundo melhor (fora de ±0,25 s)
    guard = int(0.25 * ENV_RATE)
    masked = score.copy()
    masked[max(0, i - guard):i + guard + 1] = -np.inf
    second = float(np.max(masked)) if np.isfinite(masked).any() else med
    z_peak = (peak - med) / mad
    z_second = (second - med) / mad
    confidence = float(min(z_peak, z_peak * 2 - z_second))  # penaliza ambiguidade
    return float((lags[i] + frac) / ENV_RATE), confidence


def local_offset(a: np.ndarray, b: np.ndarray, d: float, tb: float, seg: float,
                 search: float = 0.03) -> float | None:
    """Deslocamento local (GCC-PHAT) numa janela de ``seg`` s centrada no instante ``tb`` de ``b``.

    Retorna d' tal que o instante t de ``b`` (perto de tb) acontece em t + d' de ``a``.
    """
    sr = ANALYSIS_SR
    s = int(search * sr)
    n_b = int(seg * sr)
    b0 = int((tb - seg / 2) * sr)
    a0 = int((tb - seg / 2 + d) * sr) - s
    if n_b < sr // 2 or a0 < 0 or b0 < 0 or a0 + n_b + 2 * s > len(a) or b0 + n_b > len(b):
        return None
    A = a[a0:a0 + n_b + 2 * s].astype(np.float32)
    B = b[b0:b0 + n_b].astype(np.float32)
    if not A.any() or not B.any():
        return None
    n = _fft_len(len(A) + len(B))
    X = np.fft.rfft(A, n) * np.conj(np.fft.rfft(B, n))
    X /= np.abs(X) + 1e-9
    c = np.fft.irfft(X, n)[:2 * s + 1]
    k = int(np.argmax(c))
    med = float(np.median(np.abs(c))) or 1e-9
    if c[k] < 6 * med or k == 0 or k == len(c) - 1:  # pico fraco ou na borda da busca
        return None
    den = c[k - 1] - 2 * c[k] + c[k + 1]
    frac = float(np.clip(0.5 * (c[k - 1] - c[k + 1]) / den, -0.5, 0.5)) if den != 0 else 0.0
    return (a0 + k + frac - b0) / sr


@dataclass
class EdgeFit:
    tb: float  # instante de referência em b (s)
    ta: float  # instante correspondente em a (s)
    rate: float | None = None  # inclinação: d(ta)/d(tb) - 1
    se: float = 0.0  # erro padrão da inclinação


def measure_edge(a: np.ndarray, b: np.ndarray, d: float) -> EdgeFit:
    """Mede o encaixe entre dois clipes em vários pontos para achar offset e drift."""
    sr = ANALYSIS_SR
    lo, hi = max(0.0, -d), min(len(b) / sr, len(a) / sr - d)
    length = hi - lo
    tb_c = (lo + hi) / 2
    seg_c = min(20.0, length - 0.2)
    d_c = local_offset(a, b, d, tb_c, seg_c) if seg_c > 1 else None
    if d_c is None:
        d_c = d
    fit = EdgeFit(tb=tb_c, ta=tb_c + d_c)
    if length < 20:
        return fit

    # janelas espalhadas pela sobreposição, medidas do centro para fora
    seg = 5.0
    margin = seg / 2 + 0.2
    k = int(np.clip(length / 12, 6, 30))
    centers = np.linspace(lo + margin, hi - margin, k)
    centers = sorted(centers, key=lambda t: abs(t - tb_c))
    pts_t, pts_d = [tb_c], [d_c]
    slope = 0.0
    for t in centers:
        pred = d_c + slope * (t - tb_c)
        v = local_offset(a, b, pred, t, seg, search=0.02)
        if v is None:
            continue
        pts_t.append(t)
        pts_d.append(v)
        if len(pts_t) >= 4:
            slope = float(np.polyfit(pts_t, pts_d, 1)[0])
    t_arr, d_arr = np.array(pts_t), np.array(pts_d)
    if len(t_arr) < 5:
        return fit
    # ajuste robusto: descarta medidas ruins e reajusta
    for _ in range(3):
        p = np.polyfit(t_arr, d_arr, 1)
        res = d_arr - np.polyval(p, t_arr)
        tol = max(0.0015, 3 * 1.4826 * float(np.median(np.abs(res))))
        keep = np.abs(res) <= tol
        if keep.all() or keep.sum() < 5:
            break
        t_arr, d_arr = t_arr[keep], d_arr[keep]
    p = np.polyfit(t_arr, d_arr, 1)
    res = d_arr - np.polyval(p, t_arr)
    sxx = float(np.sum((t_arr - t_arr.mean()) ** 2)) or 1.0
    se = math.sqrt(max(float(np.sum(res ** 2)) / max(1, len(t_arr) - 2), 1e-10) / sxx)
    fit.rate = float(p[0])
    fit.se = se
    fit.ta = tb_c + float(np.polyval(p, tb_c))
    return fit


def refine(a: np.ndarray, b: np.ndarray, d: float) -> float:
    """Ajuste fino do deslocamento ``d`` (compatibilidade)."""
    f = measure_edge(a, b, d)
    return f.ta - f.tb


def solve_device_rates(edges: list[tuple[str, str, EdgeFit]], devices: list[str], master: str) -> dict[str, float]:
    """Mínimos quadrados nos log-relógios dos dispositivos (mestre = 1)."""
    idx = {d: i for i, d in enumerate(devices)}
    rows, rhs, w = [], [], []
    for da, db, f in edges:
        if f.rate is None:
            continue
        r = np.zeros(len(devices))
        r[idx[db]] += 1
        r[idx[da]] -= 1
        rows.append(r)
        rhs.append(math.log1p(f.rate))
        w.append(1.0 / (f.se ** 2 + 1e-12))
    rates = {d: 1.0 for d in devices}
    if not rows:
        return rates
    r = np.zeros(len(devices))
    r[idx[master]] = 1
    rows.append(r)
    rhs.append(0.0)
    w.append(max(w) * 1e3)
    A = np.array(rows) * np.sqrt(w)[:, None]
    y = np.array(rhs) * np.sqrt(w)
    x, *_ = np.linalg.lstsq(A, y, rcond=None)
    # erro padrão de cada dispositivo
    cov = np.linalg.pinv(A.T @ A)
    connected = set()
    for da, db, f in edges:
        if f.rate is not None:
            connected.update((da, db))
    for d, i in idx.items():
        se = math.sqrt(max(cov[i, i], 0.0))
        if d in connected and abs(x[i]) > 4 * se and abs(x[i]) > DRIFT_MIN_PPM * 1e-6:
            rates[d] = math.exp(x[i])
    return rates


# ----------------------------------------------------------------------------
# Sincronização completa
# ----------------------------------------------------------------------------

def synchronize(devices: list[tuple[str, list[MediaInfo]]], progress: Progress | None = None,
                cancelled: Callable[[], bool] | None = None,
                analyses: dict[str, Analysis | None] | None = None) -> SyncResult:
    """Sincroniza. Com ``analyses`` (já calculadas pela interface), pula a leitura do áudio."""
    progress = progress or (lambda p, m: None)
    cancelled = cancelled or (lambda: False)
    clips = [Clip(info=m, device=name) for name, medias in devices for m in medias]
    device_names = [name for name, medias in devices if medias]
    if not clips:
        return SyncResult(clips, device_names)

    # 1) extrair áudio e calcular assinaturas
    audible = [c for c in clips if c.info.has_audio]
    done = 0

    if analyses is not None:
        for c in audible:
            an = analyses.get(c.info.path)
            if an is None:
                c.note = c.note or "erro ao ler áudio"
            else:
                c.envelope, c.audio = an.envelope, an.audio
        audible = []

    def analyse_clip(clip: Clip):
        an = analyse(clip.info.path, clip.info.duration, cancelled=cancelled)
        clip.envelope, clip.audio = an.envelope, an.audio
        return clip

    progress(0.0, "Lendo o áudio das mídias…")
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(analyse_clip, c) for c in audible]
        for fut, clip in zip(futures, audible):
            if cancelled():
                pool.shutdown(cancel_futures=True)
                raise InterruptedError
            try:
                fut.result()
            except Exception as exc:  # noqa: BLE001
                clip.envelope = None
                clip.note = f"erro ao ler áudio: {exc}"
            done += 1
            progress(0.5 * done / max(1, len(audible)), f"Analisando áudio ({done}/{len(audible)}): {clip.info.name}")

    # 2) comparar pares de dispositivos diferentes
    idx = [i for i, c in enumerate(clips) if c.envelope is not None and len(c.envelope) > 0]
    pairs = [(i, j) for a, i in enumerate(idx) for j in idx[a + 1:] if clips[i].device != clips[j].device]
    edges: list[tuple[float, int, int, float]] = []
    for n, (i, j) in enumerate(pairs, 1):
        if cancelled():
            raise InterruptedError
        offset, conf = correlate(clips[i].envelope, clips[j].envelope)
        if conf >= MIN_CONFIDENCE:
            edges.append((conf, i, j, offset))  # instante 0 de j = instante offset de i
        if n % 3 == 0 or n == len(pairs):
            progress(0.5 + 0.35 * n / len(pairs), f"Comparando clipes ({n}/{len(pairs)})…")

    # 3) árvore de ligações mais fortes (Kruskal) + medição fina e de drift
    parent = list(range(len(clips)))

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    tree: list[tuple[float, int, int, float]] = []
    for e in sorted(edges, reverse=True):
        ri, rj = find(e[1]), find(e[2])
        if ri != rj:
            parent[ri] = rj
            tree.append(e)

    adj: dict[int, list[tuple[int, EdgeFit, bool, float]]] = {i: [] for i in range(len(clips))}
    fits: list[tuple[str, str, EdgeFit]] = []
    for n, (conf, i, j, off) in enumerate(tree, 1):
        if cancelled():
            raise InterruptedError
        progress(0.85 + 0.13 * n / max(1, len(tree)), f"Ajuste fino e verificação de drift ({n}/{len(tree)})…")
        if clips[i].audio is not None and clips[j].audio is not None:
            f = measure_edge(clips[i].audio, clips[j].audio, off)
        else:
            f = EdgeFit(tb=0.0, ta=off)
        fits.append((clips[i].device, clips[j].device, f))
        adj[i].append((j, f, True, conf))   # i é "a", j é "b"
        adj[j].append((i, f, False, conf))

    for c in clips:
        c.audio = None  # libera memória

    # componentes
    comps: dict[int, list[int]] = {}
    for i in range(len(clips)):
        comps.setdefault(find(i), []).append(i)
    comp_list = sorted(comps.values(), key=lambda m: (len(m) > 1, sum(clips[k].info.duration for k in m)), reverse=True)

    # relógio mestre: dispositivo com mais vídeo no grupo principal (senão, mais material)
    main = comp_list[0]
    weight: dict[str, float] = {}
    for k in main:
        c = clips[k]
        weight[c.device] = weight.get(c.device, 0.0) + c.info.duration * (1000 if c.info.has_video else 1)
    master = max(weight, key=weight.get) if weight else device_names[0]
    dev_rate = solve_device_rates(fits, device_names, master) if len(main) > 1 else {d: 1.0 for d in device_names}

    # 4) posicionar cada componente
    cursor = 0.0
    for g, members in enumerate(comp_list):
        root = members[0]
        rate = {k: (dev_rate.get(clips[k].device, 1.0) if g == 0 else 1.0) for k in members}
        pos = {root: 0.0}  # posição do instante 0 do áudio
        conf_of = {root: 0.0}
        stack = [root]
        while stack:
            u = stack.pop()
            for v, f, u_is_a, conf in adj[u]:
                if v in pos:
                    continue
                # o mesmo som acontece em ta (no clipe "a") e tb (no clipe "b")
                if u_is_a:
                    pos[v] = pos[u] + rate[u] * f.ta - rate[v] * f.tb
                else:
                    pos[v] = pos[u] + rate[u] * f.tb - rate[v] * f.ta
                conf_of[v] = conf
                stack.append(v)
        starts = {k: pos[k] - clips[k].info.audio_offset * rate[k] for k in members}
        base = min(starts.values())
        linked = len(members) > 1
        for k in members:
            c = clips[k]
            c.group = g
            c.synced = linked and g == 0
            c.rate = rate[k] if c.synced else 1.0
            c.confidence = max([conf_of[k]] + [e[3] for e in adj[k]])
            c.start = (0.0 if g == 0 else cursor) + starts[k] - base
            if not c.synced and not c.note:
                if not c.info.has_audio:
                    c.note = "sem áudio para sincronizar"
                elif linked:
                    c.note = "sincronizado entre si, mas não com o grupo principal"
                else:
                    c.note = "não encontrou correspondência"
        cursor = max(clips[k].end for k in members) + 5.0

    # garante que nada começa antes de zero depois do alinhamento sem correção
    shift = min(min(c.placed_start(False), c.start) for c in clips)
    if shift < 0:
        for c in clips:
            c.start -= shift

    progress(1.0, "Pronto!")
    return SyncResult(clips, device_names, master)


def lanes_for_device(clips: list[Clip]) -> list[list[Clip]]:
    """Distribui clipes de um mesmo dispositivo em faixas sem sobreposição."""
    lanes: list[list[Clip]] = []
    for c in sorted(clips, key=lambda c: c.start):
        for lane in lanes:
            if lane[-1].end <= c.start + 1e-3:
                lane.append(c)
                break
        else:
            lanes.append([c])
    return lanes
