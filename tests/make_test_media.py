"""Gera mídias de teste (2 câmeras + gravador + 1 áudio sem relação) com
deslocamentos conhecidos. Requer ffmpeg no PATH.

uso: python tests/make_test_media.py <pasta_saida> [drift_ppm]

drift_ppm: faz o relógio do gravador (ZOOM0001.wav) andar diferente das câmeras.
"""

import json
import os
import subprocess
import sys
import wave

import numpy as np

SR = 48000
rng = np.random.default_rng(7)


def speechlike(seconds: float, seed: int) -> np.ndarray:
    r = np.random.default_rng(seed)
    n = int(seconds * SR)
    t = np.arange(n) / SR
    noise = r.standard_normal(n)
    # sílabas: envelopes aleatórios de 80–300 ms, com pausas
    env = np.zeros(n)
    pos = 0
    while pos < n:
        dur = int(r.uniform(0.08, 0.3) * SR)
        if r.random() < 0.75:
            env[pos:pos + dur] = np.hanning(min(dur, n - pos)) * r.uniform(0.3, 1.0)
        pos += dur + int(r.uniform(0.02, 0.25) * SR)
    pitch = 120 + 40 * np.sin(2 * np.pi * 0.3 * t)
    voiced = np.sin(2 * np.pi * np.cumsum(pitch) / SR) + 0.5 * np.sin(4 * np.pi * np.cumsum(pitch) / SR)
    sig = env * (0.6 * voiced + 0.4 * noise)
    # alguns "claps"
    for k in r.uniform(0, seconds, int(seconds / 15)):
        i = int(k * SR)
        sig[i:i + 2000] += r.standard_normal(min(2000, n - i)) * np.exp(-np.arange(min(2000, n - i)) / 300) * 2
    return sig / np.abs(sig).max() * 0.8


def colour(x: np.ndarray, kind: str) -> np.ndarray:
    # filtros simples para simular microfones diferentes
    if kind == "low":
        from numpy.fft import irfft, rfft
        X = rfft(x)
        f = np.fft.rfftfreq(len(x), 1 / SR)
        X *= 1 / np.sqrt(1 + (f / 2500) ** 4)
        return irfft(X, len(x))
    if kind == "high":
        from numpy.fft import irfft, rfft
        X = rfft(x)
        f = np.fft.rfftfreq(len(x), 1 / SR)
        X *= (f / 400) ** 2 / (1 + (f / 400) ** 2)
        return irfft(X, len(x))
    return x


def write_wav(path, data, channels=2):
    data = np.clip(data, -1, 1)
    pcm = (data * 32767).astype(np.int16)
    if channels == 2:
        pcm = np.stack([pcm, pcm], axis=1).reshape(-1)
    with wave.open(path, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(pcm.tobytes())


def main(out, drift_ppm=0.0):
    os.makedirs(out, exist_ok=True)
    master = speechlike(130, 1)
    truth = {}

    def take(t0, t1, kind, gain, noise):
        seg = master[int(t0 * SR):int(t1 * SR)].copy()
        seg = colour(seg, kind) * gain + rng.standard_normal(len(seg)) * noise
        return seg

    # gravador: 0–125 s. Com drift, cada amostra dele cobre um pouco mais (ou menos) de tempo real.
    k = 1.0 + drift_ppm * 1e-6
    n_z = int(125 / k * SR)
    real_t = np.arange(n_z) * k / SR
    zoom = np.interp(real_t, np.arange(len(master)) / SR, master)
    zoom = zoom + rng.standard_normal(n_z) * 0.003
    write_wav(os.path.join(out, "ZOOM0001.wav"), zoom)
    truth["ZOOM0001.wav"] = 0.0
    truth["_zoom_rate"] = k

    cams = {
        "CAM_A/C0001.mp4": (12.34, 58.0, "low", 0.25, 0.02, 25),
        "CAM_A/C0002.mp4": (66.5, 118.0, "low", 0.25, 0.02, 25),
        "CAM_B/GH010001.mp4": (4.72, 101.3, "high", 0.6, 0.03, 30000 / 1001),
    }
    for name, (t0, t1, kind, gain, noise, fps) in cams.items():
        p = os.path.join(out, name)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        tmp = p + ".wav"
        write_wav(tmp, take(t0, t1, kind, gain, noise))
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i",
                        f"testsrc2=size=640x360:rate={fps}", "-i", tmp, "-shortest",
                        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                        "-c:a", "aac", "-b:a", "128k", p], check=True)
        os.remove(tmp)
        truth[name] = t0

    # áudio sem relação nenhuma
    write_wav(os.path.join(out, "outro_dia.wav"), speechlike(40, 99) * 0.5, channels=1)
    truth["outro_dia.wav"] = None

    with open(os.path.join(out, "truth.json"), "w") as fh:
        json.dump(truth, fh, indent=2)
    print("ok", out)


if __name__ == "__main__":
    main(sys.argv[1], float(sys.argv[2]) if len(sys.argv) > 2 else 0.0)
