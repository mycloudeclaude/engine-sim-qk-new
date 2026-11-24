#!/usr/bin/env python3
"""把 es-record layers 录的分层剪成能无缝循环的片段，并统一响度。

    python3 make_loops.py 录音目录 输出目录 [--secs 1.5] [--sr 32000] [--ogg]

- 每段取整数个发动机循环（四冲程 720° = 120 / 转速 秒），在 ±3% 里找首尾最像的长度，
  再把尾巴 25 ms 和开头交叉淡化，所以接缝没有「咔」。
- 同一台引擎的所有分层用同一个增益（最响那段的峰值到 -3 dBFS），各段之间的响度差保持真实。
- 输出 on_<rpm>.wav / off_<rpm>.wav（或 .ogg）和 layers.json（文件、录音时的平均转速、set 0 = 全油门 / 1 = 松油门）。
"""
import argparse
import csv
import json
import os
import subprocess

import numpy as np
from scipy.io import wavfile
from scipy.signal import resample_poly


def best_loop(x, sr, rpm, secs):
    period = sr * 120.0 / rpm                     # 一个工作循环多少样本
    cycles = max(1, round(secs * sr / period))
    n0 = int(round(cycles * period))
    start = int(0.3 * sr)                         # 跳过开头 0.3 秒
    win = int(0.04 * sr)
    ref = x[start:start + win]
    best, best_n = -2, n0
    for n in range(int(n0 * 0.97), int(n0 * 1.03) + 1):
        if start + n + win > len(x):
            break
        seg = x[start + n:start + n + win]
        c = float(np.dot(ref, seg) / (np.linalg.norm(ref) * np.linalg.norm(seg) + 1e-12))
        if c > best:
            best, best_n = c, n
    loop = x[start:start + best_n].astype(np.float64).copy()
    tail = x[start + best_n:start + best_n + int(0.025 * sr)].astype(np.float64)
    fade = len(tail)
    if fade > 0:
        w = np.sin(np.linspace(0, np.pi / 2, fade)) ** 2
        loop[:fade] = loop[:fade] * w + tail * (1 - w)   # 循环末尾接回开头时连续
    return loop, best, cycles


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("src")
    ap.add_argument("dst")
    ap.add_argument("--secs", type=float, default=1.5)
    ap.add_argument("--sr", type=int, default=32000)
    ap.add_argument("--ogg", action="store_true")
    ap.add_argument("--gui", action="store_true",
                    help="和图形版一致：录音必须是 --leveler 录的；不改采样率、不改增益，写 16 位 FLAC（图形版输出就是 16 位整数）")
    a = ap.parse_args()
    os.makedirs(a.dst, exist_ok=True)

    if a.gui:
        a.sr = 0
    rows = list(csv.DictReader(open(os.path.join(a.src, "layers.csv"))))
    loops = []
    for r in rows:
        sr, x = wavfile.read(os.path.join(a.src, r["file"]))
        x = x.astype(np.float64)
        rpm = float(r["mean_rpm"])
        loop, corr, cycles = best_loop(x, sr, rpm, a.secs)
        if a.sr and a.sr != sr:
            # 循环着重采样（拼 3 份取中间），否则两头的滤波边缘会在接缝处「咔」一下
            g = np.gcd(a.sr, sr)
            up, down = a.sr // g, sr // g
            n_out = int(round(len(loop) * up / down))
            y3 = resample_poly(np.tile(loop, 3), up, down)
            loop = y3[n_out:2 * n_out]
        loops.append((r, rpm, loop, corr, cycles))

    peak = max(np.abs(l[2]).max() for l in loops)
    gain = 1.0 if a.gui else 10 ** (-3 / 20) / peak
    out_sr = a.sr if a.sr else sr
    meta = []
    for r, rpm, loop, corr, cycles in loops:
        y = (loop * gain).astype(np.float32)
        base = os.path.splitext(r["file"])[0]
        wav = os.path.join(a.dst, base + ".wav")
        name = base + ".wav"
        if a.gui:
            # 和图形版一样取整到 16 位（图形版是 lround 再限幅到 int16）
            q = np.clip(np.round(y.astype(np.float64) * 32768.0), -32768, 32767).astype(np.int16)
            wavfile.write(wav, out_sr, q)
            flac = os.path.join(a.dst, base + ".flac")
            subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-i", wav, "-c:a", "flac", "-compression_level", "8", flac], check=True)
            os.remove(wav)
            name = base + ".flac"
            y = q.astype(np.float32) / 32768.0
        else:
            wavfile.write(wav, out_sr, y)
        if a.ogg and not a.gui:
            ogg = os.path.join(a.dst, base + ".ogg")
            subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-i", wav, "-c:a", "libvorbis", "-q:a", "5", ogg], check=True)
            os.remove(wav)
            name = base + ".ogg"
        meta.append({"file": name, "rpm": round(rpm, 1), "set": int(r["set"]),
                     "throttle": float(r.get("throttle", 1.0 if int(r["set"]) == 0 else 0.0)),
                     "torque_nm": float(r["torque_nm"]) if r.get("torque_nm") else None, "samples": len(y),
                     "rms_db": round(float(20 * np.log10(np.sqrt(np.mean(y ** 2)) + 1e-12)), 1)})
        print(f"{name:16s} {rpm:7.0f} rpm  {cycles:3d} 个循环  首尾相似度 {corr:.3f}  响度 {meta[-1]['rms_db']:6.1f} dBFS")
    json.dump({"gain": float(gain), "sample_rate": out_sr, "gui_identical": bool(a.gui), "layers": meta}, open(os.path.join(a.dst, "layers.json"), "w"), indent=1, ensure_ascii=False)


if __name__ == "__main__":
    main()
