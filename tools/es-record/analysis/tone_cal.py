#!/usr/bin/env python3
"""每台车的「音色校准」（附加处理，图形版没有；所有者 2026-11-28 要求，车机上每一项都能关）：
  A 模拟消音器：找出不随转速移动的固定共振尖峰（engine-sim 排气管 / 冲击响应留下的，耳朵听着是一直在的哨音），
    用窄带衰减（peaking）压到真车的水平。
  B 高频校准：高架（highshelf 1.5 kHz），只衰减不提升，让「2–8 kHz 比 63–500 Hz 低多少」接近真车排气麦。
  低音：低架（lowshelf 160 Hz），只提升不衰减，让「50–200 Hz 比 500–2000 Hz 高多少」接近真车排气麦。
  B 和低音随「负载」变：真车怠速很闷、低音很重，加油时高频多得多——一套固定的滤波满足不了两头，
    所以每台车算「怠速」「加油」两组值，车机上按负载 L（0 怠速 … 1 大油门）插值。
    L = 0.7 × min(1, 踏板 / 0.4) + 0.3 × min(1, (转速 − 怠速) / (0.6 × 转速范围))（和「真实音量起伏」用同一个）
  整体增益：低音提升后把峰值压回原来的峰值（不碰车机 −0.5 dBFS 的限幅器）：每个素材按它自己的 L 算，
    做成按 L 的表（makeupL），起动声单独一个（makeupStart，用怠速那组值；起动声本身小，只要不超过全部素材的最大峰值就不压）。

真车目标（2026-11-28，市面上一款超跑声浪 APP 里的真车录音，10 台车的排气麦：怠速 + 加油 1000–4000 转的颗粒，
Welch 功率谱密度，各项取 10 台的中位数；只用来定这几个数，不用它的声音）：
  怠速：高频倾斜 −43.1 dB，低音−中频 +33.3 dB；加油中段：高频倾斜 −31.2 dB，低音−中频 +11.1 dB
滤波器系数和车机的 Web Audio（BiquadFilterNode，RBJ cookbook，shelf 的 S = 1）完全一样，离线算的就是车上听到的。

用法：python3 tone_cal.py out/<id> [--write]（--write：写进 out/<id>/engine.lua 的 tone = {...}，和 tone.json）
"""
import json
import os
import re
import subprocess
import sys
import tempfile

import numpy as np
from scipy.io import wavfile
from scipy.ndimage import maximum_filter1d
from scipy.signal import medfilt, sosfilt, sosfreqz, welch

TARGET = {"idle": (-43.1, 33.3), "load": (-31.2, 11.1)}
W_IDLE, W_LOAD = 0.6, 0.4
HF_F, BASS_F = 1500.0, 160.0
HF_MIN, BASS_MAX = -12.0, 9.0
NOTCH_MIN_PROM, NOTCH_KEEP, NOTCH_MAX = 6.0, 4.5, 6


# ---------------------------------------------------------------- Web Audio biquad（规范里的公式）
def biquad(kind, f, fs, gain_db=0.0, q=0.7071):
    A = 10 ** (gain_db / 40)
    w0 = 2 * np.pi * f / fs
    c, s = np.cos(w0), np.sin(w0)
    if kind == "peaking":
        al = s / (2 * q)
        b = [1 + al * A, -2 * c, 1 - al * A]
        a = [1 + al / A, -2 * c, 1 - al / A]
    elif kind in ("lowshelf", "highshelf"):
        al = s / 2 * np.sqrt(2)      # S = 1
        sA = 2 * np.sqrt(A) * al
        if kind == "lowshelf":
            b = [A * ((A + 1) - (A - 1) * c + sA), 2 * A * ((A - 1) - (A + 1) * c), A * ((A + 1) - (A - 1) * c - sA)]
            a = [(A + 1) + (A - 1) * c + sA, -2 * ((A - 1) + (A + 1) * c), (A + 1) + (A - 1) * c - sA]
        else:
            b = [A * ((A + 1) + (A - 1) * c + sA), -2 * A * ((A - 1) + (A + 1) * c), A * ((A + 1) + (A - 1) * c - sA)]
            a = [(A + 1) - (A - 1) * c + sA, 2 * ((A - 1) - (A + 1) * c), (A + 1) - (A - 1) * c - sA]
    else:
        raise ValueError(kind)
    return np.array([b[0] / a[0], b[1] / a[0], b[2] / a[0], 1.0, a[1] / a[0], a[2] / a[0]])


def kweight(x, fs):
    """ITU-R BS.1770 的 K 计权（高架 +4 dB @ 1682 Hz + 高通 38 Hz），算响度用"""
    hs = biquad("highshelf", 1681.97, fs, 4.0)
    w0 = 2 * np.pi * 38.135 / fs
    c, sn = np.cos(w0), np.sin(w0)
    al = sn / (2 * 0.5003)
    b = [(1 + c) / 2, -(1 + c), (1 + c) / 2]
    a = [1 + al, -2 * c, 1 - al]
    hp = np.array([b[0] / a[0], b[1] / a[0], b[2] / a[0], 1.0, a[1] / a[0], a[2] / a[0]])
    return sosfilt(np.array([hs, hp]), x)


def loudness(x, fs):
    return float(np.mean(kweight(x, fs) ** 2))


def limiter(x, fs, att=0.001, rel=0.08, ratio=20.0):
    """和车机 DynamicsCompressorNode 一样的算法（阈值 0 dBFS、硬拐点）"""
    a = np.exp(-1 / (att * fs)); r = np.exp(-1 / (rel * fs))
    xdb = 20 * np.log10(np.maximum(np.abs(x), 1e-6))
    over = np.maximum(0.0, xdb) * (1 - 1 / ratio)
    env = 0.0
    out = np.empty_like(x)
    idx = np.nonzero(over > 0)[0]
    if len(idx) == 0:
        return x.copy()
    # 只有过了阈值的地方、和它后面释放的那一段要算；其余 env 指数衰减
    e = np.empty(len(x))
    for i in range(len(x)):
        red = over[i]
        env = a * env + (1 - a) * red if red > env else r * env + (1 - r) * red
        e[i] = env
    return x * 10 ** (-e / 20)


BASS_LEVELS = ("mid", "high")


def bass_db(cal, level):
    """和 lib/enginesound.lua 的 M.bassDb 一样：中 = 按真车算的值，至少 +4；高 = 中 + 4，最多 +13"""
    g = max(cal, 4.0)
    if level == "high":
        g = min(13.0, g + 4.0)
    return g


def load_factor(pedal, rpm, idle, lim):
    span = max(1.0, lim - idle)
    return float(np.clip(0.7 * min(1.0, pedal / 0.4) + 0.3 * min(1.0, max(0.0, rpm - idle) / (0.6 * span)), 0, 1))


def gains_at(tone, L):
    gh = tone["hf"]["idle"] + (tone["hf"]["load"] - tone["hf"]["idle"]) * L
    gb = tone["bass"]["idle"] + (tone["bass"]["load"] - tone["bass"]["idle"]) * L
    return gh, gb


def chain_sos(tone, fs, parts=("notch", "hf", "bass"), L=0.0):
    s = []
    gh, gb = gains_at(tone, L)
    if "notch" in parts:
        for n in tone["notches"]:
            s.append(biquad("peaking", n["f"], fs, n["g"], n["q"]))
    if "hf" in parts and gh < 0:
        s.append(biquad("highshelf", tone["hf"]["f"], fs, gh))
    if "bass" in parts and gb > 0:
        s.append(biquad("lowshelf", tone["bass"]["f"], fs, gb))
    return np.array(s) if s else None


def mag2(sos, f, fs):
    if sos is None:
        return np.ones_like(f)
    _, h = sosfreqz(sos, worN=f, fs=fs)
    return np.abs(h) ** 2


# ---------------------------------------------------------------- 读素材
def read(p):
    t = tempfile.mktemp(suffix=".wav")
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-i", p, "-c:a", "pcm_s16le", t], check=True)
    sr, x = wavfile.read(t)
    os.remove(t)
    x = x.astype(np.float64)
    if x.ndim > 1:
        x = x.mean(1)
    return sr, x / 32768


def parse_engine(d):
    s = open(os.path.join(d, "engine.lua"), encoding="utf-8").read()
    layers = [(m.group(1), int(m.group(2)), int(m.group(3)))
              for m in re.finditer(r'file = "([^"]+)", rpm = (\d+), level = (\d+)', s)]
    levels = [float(v) for v in re.search(r"levels = \{([^}]*)\}", s).group(1).split(",")]
    idle = int(re.search(r"\bidle = (\d+)", s).group(1))
    lim = int(re.search(r"limiter = (\d+)", s).group(1))
    return s, layers, levels, idle, lim


def metrics(f, P):
    def m(lo, hi):
        k = (f >= lo) & (f < hi)
        return 10 * np.log10(P[k].mean() + 1e-30)
    return m(2000, 8000) - m(63, 500), m(50, 200) - m(500, 2000)


# ---------------------------------------------------------------- A：固定共振
def find_notches(psds, f):
    """所有素材（各转速、各油门）的 dB 谱先平均：跟着转速走的发火谐波被摊平，固定的共振叠在一起留下来。
    只在 1–12 kHz 找（刺耳的那一段；1 kHz 以下的共振是发动机的「肉」，不动）。"""
    lo, hi = 1000.0, 12000.0
    Lavg = np.mean([10 * np.log10(P + 1e-30) for P in psds], 0)
    grid = np.exp(np.linspace(np.log(lo / 1.5), np.log(hi * 1.2), int(48 * np.log2(hi * 1.2 / (lo / 1.5)))))
    edges = np.concatenate([[grid[0] / 1.007], np.sqrt(grid[:-1] * grid[1:]), [grid[-1] * 1.007]])
    Lg = np.array([Lavg[(f >= edges[i]) & (f < edges[i + 1])].max() if np.any((f >= edges[i]) & (f < edges[i + 1])) else -300
                   for i in range(len(grid))])
    prom = Lg - medfilt(Lg, 25)          # 和 ±1/4 倍频程的中位数比

    def logspec(L):
        return np.array([L[(f >= edges[i]) & (f < edges[i + 1])].max() if np.any((f >= edges[i]) & (f < edges[i + 1])) else -300
                         for i in range(len(grid))])
    # 每个素材自己的突出度（深度按这个算：平均谱会把漂移的尖峰摊矮）
    per = np.array([(lambda Lf: Lf - medfilt(Lf, 25))(logspec(10 * np.log10(P + 1e-30))) for P in psds])
    cand = [(prom[i], i) for i in range(1, len(grid) - 1)
            if lo <= grid[i] <= hi and prom[i] >= NOTCH_MIN_PROM and prom[i] >= prom[i - 1] and prom[i] >= prom[i + 1]]
    cand.sort(reverse=True)
    out = []
    for p, i in cand:
        a = i
        while a > 0 and prom[a] > p - 3:
            a -= 1
        b = i
        while b < len(grid) - 1 and prom[b] > p - 3:
            b += 1
        fc = float(np.sqrt(grid[a] * grid[b]))
        if any(abs(np.log2(fc / o["f"])) < 1 / 12 for o in out):
            continue
        q = float(np.clip(fc / max(grid[b] - grid[a], 1e-6), 3.0, 20.0))
        pf = float(np.median(per[:, a:b + 1].max(1)))      # 每个素材在这段里的峰有多突出，取中位数
        g = float(np.clip(-(pf - NOTCH_KEEP), -18.0, -2.0))
        out.append({"f": round(fc, 1), "g": round(g, 1), "q": round(q, 2), "prom": round(pf, 1), "prom_avg": round(float(p), 1)})
        if len(out) >= NOTCH_MAX:
            break
    return sorted(out, key=lambda n: n["f"]), (grid, prom, per)


def main():
    d = sys.argv[1]
    write = "--write" in sys.argv
    src, layers, levels, idle, lim = parse_engine(d)
    span = lim - idle
    files = {}
    sr = None
    for fn, rpm, lv in layers:
        sr, x = read(os.path.join(d, fn))
        files[fn] = (rpm, lv, x)
    for fn in ("idle.flac", "start.flac", "limiter.flac"):
        sr, x = read(os.path.join(d, fn))
        files[fn] = (None, None, x)
    psd = {}
    for fn, (_, _, x) in files.items():
        f, P = welch(x, sr, nperseg=8192)
        psd[fn] = P
    # A：所有分层 + 怠速一起找固定共振
    notches, _ = find_notches([psd[fn] for fn, _, _ in layers] + [psd["idle.flac"]], f)
    all_psd = [psd[fn] for fn, _, _ in layers] + [psd["idle.flac"]]

    def residual(nts):
        Hn = mag2(chain_sos({"notches": nts, "hf": {"f": HF_F, "idle": 0, "load": 0}, "bass": {"f": BASS_F, "idle": 0, "load": 0}},
                            sr, ("notch",)), f, sr)
        _, (g2, _p2, per2) = find_notches([P * Hn for P in all_psd], f)
        r = {}
        for n in nts:
            k = (g2 > n["f"] / (1 + 0.5 / n["q"])) & (g2 < n["f"] * (1 + 0.5 / n["q"]))
            r[n["f"]] = float(np.median(per2[:, k].max(1))) if k.any() else 0.0
        return r

    # 压完还突出（共振在漂、窄带盖不全）：再加深，每轮 2 dB，最多 −18 dB
    for _ in range(6):
        r = residual(notches)
        more = [n for n in notches if r[n["f"]] > NOTCH_KEEP + 1 and n["g"] > -18]
        if not more:
            break
        for n in more:
            n["g"] = round(max(-18.0, n["g"] - 2.0), 1)

    # 每个素材的负载 L（分层：踏板 = 这一档的油门值）
    Lof = {fn: load_factor(levels[lv - 1], rpm, idle, lim) for fn, rpm, lv in layers}
    Lof["idle.flac"] = 0.0
    Lof["limiter.flac"] = 1.0
    # 怠速组：L ≤ 0.1；加油组：L ≥ 0.7 且转速在前 60%（真车颗粒只到约 4000 转）
    idle_set = [fn for fn in Lof if Lof[fn] <= 0.1 and fn != "limiter.flac"]
    load_set = [fn for fn, rpm, lv in layers if Lof[fn] >= 0.7 and rpm <= idle + 0.6 * span]

    def fit(fl, target):
        th, tb = target
        best = None
        for gh in np.arange(0.0, HF_MIN - 0.01, -0.5):
            for gb in np.arange(0.0, BASS_MAX + 0.01, 0.5):
                t = {"notches": notches, "hf": {"f": HF_F, "idle": gh, "load": gh}, "bass": {"f": BASS_F, "idle": gb, "load": gb}}
                H = mag2(chain_sos(t, sr), f, sr)
                ms = np.array([metrics(f, psd[fn] * H) for fn in fl])
                e = (np.median(ms[:, 0]) - th) ** 2 + (np.median(ms[:, 1]) - tb) ** 2
                if best is None or e < best[0]:
                    best = (e, float(gh), float(gb))
        return best[1], best[2]

    ghi, gbi = fit(idle_set, TARGET["idle"])
    ghl, gbl = fit(load_set, TARGET["load"])
    tone = {"notches": notches, "hf": {"f": HF_F, "idle": round(ghi, 1), "load": round(ghl, 1)},
            "bass": {"f": BASS_F, "idle": round(gbi, 1), "load": round(gbl, 1)}}

    # 整体增益表：每个素材在它自己的 L 下过滤，峰值比原来大多少；按 L 分 5 格取最坏
    def makeup_table(parts):
        ratio = []
        for fn, (_, _, x) in files.items():
            if fn == "start.flac":
                continue
            L = Lof[fn]
            sos = chain_sos(tone, sr, parts, L)
            y = sosfilt(sos, x) if sos is not None else x
            ratio.append((L, np.max(np.abs(y)) / max(np.max(np.abs(x)), 1e-9)))
        tab = []
        for c in (0.0, 0.25, 0.5, 0.75, 1.0):
            r = max([q for L, q in ratio if abs(L - c) <= 0.125 + 1e-9] or [1.0])
            tab.append([c, round(float(min(1.0, 1 / r)), 4)])
        # 起动声：只要不超过这台车所有素材里最大的峰值就不压（engine-sim 的起动声本身比怠速小很多，
        # 低音补上去以后用这段余量，着车那一下低音才「澎湃」——所有者 2026-11-28 要的）
        sos = chain_sos(tone, sr, parts, 0.0)
        x = files["start.flac"][2]
        y = sosfilt(sos, x) if sos is not None else x
        return tab, round(float(min(1.0, ref_peak / np.max(np.abs(y)))), 4)

    ref_peak = max(np.max(np.abs(x)) for _, (_, _, x) in files.items())
    # 开着低音时：按「只开低音」算（A、B 只衰减，开着峰值只会更小，这样最保险）；低音关：按 A + B 算
    tone["makeupL"], tone["makeupStart"] = makeup_table(("bass",))
    tone["makeupLNoBass"], tone["makeupStartNoBass"] = makeup_table(("notch", "hf"))

    # 低音增强（中 / 高）：响度（K 计权）补回不开低音时的样子，峰值交给车机上的限幅（阈值 0 dBFS）
    def loud_gain(x, gb):
        y = sosfilt(np.array([biquad("lowshelf", BASS_F, sr, gb)]), x) if gb > 0 else x
        ref = loudness(x, sr)
        g = np.sqrt(ref / max(loudness(y, sr), 1e-12))
        for _ in range(2):                 # 限幅吃掉一点响度：按压完以后的再补一次
            z = limiter(g * y, sr)
            g *= np.sqrt(ref / max(loudness(z, sr), 1e-12))
        return float(min(g, 10 ** (12 / 20)))
    tone["loud"] = {}
    for lev in BASS_LEVELS:
        rows = []
        for fn, (_, _, x) in files.items():
            if fn == "start.flac":
                continue
            rows.append((Lof[fn], fn, x))
        tab = []
        for c in (0.0, 0.25, 0.5, 0.75, 1.0):
            sel = [(fn, x) for L, fn, x in rows if abs(L - c) <= 0.125 + 1e-9][:4]
            if not sel:
                tab.append([c, 1.0]); continue
            gb = bass_db(gains_at(tone, c)[1], lev)
            tab.append([c, round(float(np.median([loud_gain(x, gb) for _, x in sel])), 4)])
        gb0 = bass_db(gains_at(tone, 0.0)[1], lev)
        tone["loud"][lev] = {"L": tab, "start": round(loud_gain(files["start.flac"][2], gb0), 4)}

    def report(parts, fl, L):
        H = mag2(chain_sos(tone, sr, parts, L), f, sr)
        ms = np.array([metrics(f, psd[fn] * H) for fn in fl])
        return [round(float(np.median(ms[:, 0])), 1), round(float(np.median(ms[:, 1])), 1)]

    before = {"idle": report((), idle_set, 0), "load": report((), load_set, 1)}
    after = {"idle": report(("notch", "hf", "bass"), idle_set, 0), "load": report(("notch", "hf", "bass"), load_set, 1)}
    Hn = mag2(chain_sos(tone, sr, ("notch",)), f, sr)
    _, (g2, _p2, per2) = find_notches([psd[fn] * Hn for fn, _, _ in layers] + [psd["idle.flac"] * Hn], f)
    resid = {}
    for n in notches:
        k = (g2 > n["f"] / (1 + 0.5 / n["q"])) & (g2 < n["f"] * (1 + 0.5 / n["q"]))
        resid[n["f"]] = round(float(np.median(per2[:, k].max(1))), 1) if k.any() else None
    info = {"tone": tone, "before": before, "after": after, "target": TARGET, "notch_residual_prom": resid,
            "idle_set": len(idle_set), "load_set": len(load_set)}
    print(json.dumps(info, ensure_ascii=False, indent=1))
    if write:
        json.dump(info, open(os.path.join(d, "tone.json"), "w"), ensure_ascii=False, indent=1)
        nl = ", ".join('{f = %s, g = %s, q = %s}' % (n["f"], n["g"], n["q"]) for n in tone["notches"])
        tab = lambda t: "{" + ", ".join("{%s, %s}" % (a, b) for a, b in t) + "}"
        lua = ('  -- 音色校准（tools/es-record/analysis/tone_cal.py；附加处理，车机上能关）：A 消音器（固定共振）、B 高频、低音（按负载 L 插值）、整体增益（按 L 的表）\n'
               '  tone = {notches = {%s},\n          hf = {f = %s, idle = %s, load = %s}, bass = {f = %s, idle = %s, load = %s},\n'
               '          makeupL = %s, makeupStart = %s, makeupLNoBass = %s, makeupStartNoBass = %s,\n'
               '          loud = {%s}},\n'
               % (nl, tone["hf"]["f"], tone["hf"]["idle"], tone["hf"]["load"], tone["bass"]["f"], tone["bass"]["idle"], tone["bass"]["load"],
                  tab(tone["makeupL"]), tone["makeupStart"], tab(tone["makeupLNoBass"]), tone["makeupStartNoBass"],
                  ", ".join("%s = {L = %s, start = %s}" % (k, tab(v["L"]), v["start"]) for k, v in tone["loud"].items())))
        s = re.sub(r"  -- 音色校准.*?\n  tone = \{.*?\},\n(?=\})", "", src, flags=re.S)
        k = s.rstrip().rfind("}")
        s = s[:k] + lua + s[k:]
        open(os.path.join(d, "engine.lua"), "w", encoding="utf-8").write(s)


if __name__ == "__main__":
    main()
