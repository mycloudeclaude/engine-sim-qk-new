#!/usr/bin/env python3
"""一台引擎的油门档位 + pedal_map（AGENTS.md 第四节的方法，一条命令）。

    es-record 引擎.mr layers 目录 --rpm 低,中,高 --thr 0,0.05,0.1,0.15,0.2,0.3,0.4,0.5,0.6,0.7,0.85,1 --secs 2 --settle 1.5 --leveler
    python3 levels_for.py 目录 [--k 3]

对每种 k 档组合（必须含 0 和 1）：在所有转速上，用相邻两档等功率混合去拟合中间每一档油门（混合比例取最像的），
1/6 倍频程频谱的 dB 均方根误差取最大值；选最大误差最小的组合。再给出这个组合的 pedal_map（各转速平均的最佳混合比例）。
"""
import argparse
import csv
import itertools
import json

import numpy as np
from scipy.io import wavfile

EDGES = np.array([40 * 2 ** (k / 6) for k in range(0, int(6 * np.log2(10000 / 40)) + 1)])


def spec(path):
    sr, x = wavfile.read(path)
    x = x.astype(float)
    n, acc, c = 8192, 0, 0
    for i in range(0, len(x) - n, n // 2):
        acc = acc + np.abs(np.fft.rfft(x[i:i + n] * np.hanning(n))) ** 2
        c += 1
    fr = np.fft.rfftfreq(n, 1 / sr)
    return np.array([acc[(fr >= a) & (fr < b)].sum() / c for a, b in zip(EDGES[:-1], EDGES[1:])]) + 1e-12


def dist(pa, pb):
    da, db = 10 * np.log10(pa), 10 * np.log10(pb)
    m = (da > da.max() - 40) | (db > db.max() - 40)
    return float(np.sqrt(np.mean((da[m] - db[m]) ** 2)))


WS = np.linspace(0, 1, 41)


def best_w(R, a, b, t):
    errs = [dist(np.cos(w * np.pi / 2) ** 2 * R[a] + np.sin(w * np.pi / 2) ** 2 * R[b], R[t]) for w in WS]
    i = int(np.argmin(errs))
    return WS[i], errs[i]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("dir")
    ap.add_argument("--k", type=int, default=0, help="固定档数；不给 = 按规则自动选（见下）")
    ap.add_argument("--tol", type=float, default=0.5, help="和 6 档相比最多差多少 dB")
    ap.add_argument("--floor", type=float, default=2.5, help="噪声底：同一工况录两次本身就差约 2.3 dB，低于这个不再加档")
    a = ap.parse_args()
    rows = list(csv.DictReader(open(a.dir + "/layers.csv")))
    by = {}
    for r in rows:
        by.setdefault(int(float(r["target_rpm"])), {})[float(r["throttle"])] = spec(a.dir + "/" + r["file"])
    T = sorted(next(iter(by.values())).keys())
    cache = {}

    def worst(L):
        w = 0
        for rpm, R in by.items():
            for t in T:
                if t in L:
                    continue
                lo = max(l for l in L if l < t)
                hi = min(l for l in L if l > t)
                key = (rpm, lo, hi, t)
                if key not in cache:
                    cache[key] = best_w(R, lo, hi, t)
                w = max(w, cache[key][1])
        return w

    result = {}
    for k in (2, 3, 4, 5, 6):
        res = sorted((worst([T[0], *mid, T[-1]]), [T[0], *mid, T[-1]]) for mid in itertools.combinations(T[1:-1], k - 2))
        result[k] = res[0]
        print(f"{k} 档：最好 {res[0][1]}，最大误差 {res[0][0]:.2f} dB；次好 {[(round(e, 2), L) for e, L in res[1:3]]}")
    # 规则（所有者 2026-11-24：车机 4 GB 起步，容量大点没关系，3 档和 4 档差别多的就加到 4 档，差别大的尽量多档）：
    # 选最少的档数 k（3–6），让最大误差 ≤ max(6 档的误差 + tol, floor)。
    # floor：同一工况录两次本身就差约 2.3 dB，再往下加档听不出来，只多占内存
    k = a.k
    if not k:
        target = max(result[6][0] + a.tol, a.floor)
        k = next(kk for kk in (3, 4, 5, 6) if result[kk][0] <= target)
    print(f"选 {k} 档")
    L = result[k][1]
    pm = []
    for t in T:
        if t in L:
            seg = L.index(t)
            pm.append([t, min(seg, len(L) - 2), 0.0 if seg < len(L) - 1 else 1.0])
            continue
        lo = max(l for l in L if l < t)
        hi = min(l for l in L if l > t)
        ws = [cache[(rpm, lo, hi, t)][0] for rpm in by]
        pm.append([t, L.index(lo), round(float(np.mean(ws)), 2)])
    print("levels =", L)
    print("pedal_map =", json.dumps(pm))
    json.dump({"levels": L, "pedal_map": pm, "k": k, "max_err_db": round(result[k][0], 2),
               "err_by_k": {k: round(v[0], 2) for k, v in result.items()}}, open(a.dir + "/levels.json", "w"))


if __name__ == "__main__":
    main()
