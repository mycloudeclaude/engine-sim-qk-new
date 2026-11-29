#!/usr/bin/env python3
"""把社区版内录（community_capture.py 的 capture.wav + events.json）剪成 record_preset.py 要的那些原始录音。

  分层：每个 seg_start … seg_end 剪成 raw/tXXX_RPM.wav，写 layers.csv（扭矩社区版读不到：用开源版同一台的扭矩表插值，只给互动模式反推油门用）
  起动 + 怠速：从按 S 到「idle end」→ start_idle.wav；怠速转速按发火频率算
  限速器：从按 R 开始 → limiter.wav
  油门档位研究：study/tXXX_RPM.wav（给 analysis/levels_for.py）

record_preset.py --capture 目录 会调用这里。
"""
import csv
import json
import sys
import os

import numpy as np
from scipy.io import wavfile

for _s in (sys.stdout, sys.stderr):      # Windows 机器的控制台是 cp1252，打印中文会崩
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass


def load(capdir):
    sr, x = wavfile.read(os.path.join(capdir, "capture.wav"))
    if x.ndim > 1:
        x = x[:, 0]
    if x.dtype == np.int16:
        x = x.astype(np.float32) / 32768.0   # 和 es-record 一样存 ±1 的浮点（write_flac 再 ×32768 取整，一位不差）
    ev = json.load(open(os.path.join(capdir, "events.json"), encoding="utf-8"))
    d = ev["dsound"]
    t0 = d["start_qpc_s"] - ev["t_base_qpc_s"]
    sp = d["speed"]
    marks = [((t - t0) * sp, e) for t, e in ev["events"]]   # 换成录音里的秒（模拟时间）
    return sr, x, marks, d


def firing_rpm(x, sr, cyl, lo=300, hi=3000):
    """发火频率 → 转速（4 冲程：每两转每缸一次）"""
    X = np.abs(np.fft.rfft(x * np.hanning(len(x))))
    fr = np.fft.rfftfreq(len(x), 1 / sr)
    flo, fhi = lo * cyl / 120, hi * cyl / 120
    m = (fr > flo) & (fr < fhi)
    return float(fr[m][np.argmax(X[m])] * 120 / cyl)


def torque_table(oss_csv):
    rows = list(csv.DictReader(open(oss_csv)))
    tab = {}
    for r in rows:
        tab.setdefault(float(r["throttle"]), []).append((float(r["mean_rpm"]), float(r["torque_nm"])))
    return {t: np.array(sorted(v)) for t, v in tab.items()}


def torque_at(tab, thr, rpm):
    ts = sorted(tab)
    if thr <= ts[0]:
        a = b = ts[0]
    elif thr >= ts[-1]:
        a = b = ts[-1]
    else:
        b = next(t for t in ts if t >= thr)
        a = ts[ts.index(b) - 1]
    ta = np.interp(rpm, tab[a][:, 0], tab[a][:, 1])
    tb = np.interp(rpm, tab[b][:, 0], tab[b][:, 1])
    w = 0 if b == a else (thr - a) / (b - a)
    return float(ta + (tb - ta) * w)


def prepare(capdir, work, cfg, oss_layers_csv, idle_capdir=None):
    """返回 (分层目录, traces)：和 record_preset 自己用 es-record 录出来的一样的东西。
    idle_capdir：起动 + 怠速改用另一次内录（只补录起动怠速时用，例如水平对置 4 缸整套里油门 0 熄火了）"""
    sr, x, marks, info = load(capdir)
    print(f"社区版内录：{len(x) / sr:.0f} 秒，断音 {info['underrun_events']} 次（开头那 1 次是程序还没开始写）")
    tab = torque_table(oss_layers_csv)
    raw = os.path.join(work, "raw_capture")
    study = os.path.join(work, "study")
    os.makedirs(raw, exist_ok=True)
    os.makedirs(study, exist_ok=True)
    start = {}
    segs = {}
    rows = []
    levels = [float(t) for t in cfg["throttle"]]
    for t, e in marks:
        if e.startswith("seg_start "):
            start[e[10:]] = t
        elif e.startswith("seg_end "):
            name = e[8:]
            a, b = start[name], t
            segs[name] = (int(a * sr), int(b * sr))
            seg = x[int(a * sr):int(b * sr)]
            base = os.path.basename(name)
            thr = int(base[1:4]) / 100.0
            rpm = int(base.split("_")[1])
            if name.startswith("study/"):
                wavfile.write(os.path.join(study, base + ".wav"), sr, seg)
                continue
            wavfile.write(os.path.join(raw, base + ".wav"), sr, seg)
            f = seg.astype(np.float64)
            if np.abs(f).max() > 2:          # 老的 int16 录音
                f /= 32768
            rows.append({"file": base + ".wav", "set": levels.index(thr) if thr in levels else 0, "throttle": thr,
                         "target_rpm": rpm, "mean_rpm": rpm, "rpm_jitter": 0,
                         "rms_db": round(20 * np.log10(np.sqrt(np.mean(f ** 2)) + 1e-12), 4), "samples": len(seg),
                         "torque_nm": round(torque_at(tab, thr, rpm), 4)})
    with open(os.path.join(raw, "layers.csv"), "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)
    if os.listdir(study):
        # levels_for.py 读 layers.csv 的 file / throttle / target_rpm
        srows = []
        for fn in sorted(os.listdir(study)):
            if fn.endswith(".wav"):
                srows.append({"file": fn, "throttle": int(fn[1:4]) / 100.0, "target_rpm": int(fn[:-4].split("_")[1]),
                              "mean_rpm": int(fn[:-4].split("_")[1])})
        with open(os.path.join(study, "layers.csv"), "w", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=list(srows[0].keys()))
            w.writeheader()
            w.writerows(srows)

    def at(name):
        return next(t for t, e in marks if e == name)

    # 起动 + 怠速：t = 0 是按下 S（可以来自另一次内录）
    xs, ms = x, marks
    if idle_capdir:
        sr2, xs, ms, _ = load(idle_capdir)
        assert sr2 == sr
        print(f"起动和怠速用另一次内录：{idle_capdir}")
    t_start = next(t for t, e in ms if e == "hold S")
    t_rel = next(t for t, e in ms if e == "release S")
    t_idle_end = next(t for t, e in ms if e == "idle end")
    wavfile.write(os.path.join(work, "start_idle.wav"), sr, xs[int(t_start * sr):int(t_idle_end * sr)])
    cyl = cfg.get("cylinders", 8)
    # 找怠速转速的范围按这台车的怠速定（以前写死 400–1600，F1 V12 怠速 3840、CC850 1790 都会找错）
    ir = float(cfg.get("idle", {}).get("rpm", 900))
    rlo, rhi = 0.4 * ir, max(1700.0, 1.7 * ir)
    seen0 = float(cfg.get("capture_idle_rpm_seen", 0) or 0)
    if seen0:      # 截图上的转速表读过：只在它 ±15% 里找（V12 的发火频率 2 倍常比基频强，G63 会认成 1400）
        rlo, rhi = 0.85 * seen0, 1.15 * seen0   # 上限再宽会把 2 倍认成怠速（60° V6 1420 → 2840）
    # 社区版着车后先冲高再回落（F136E 约 6.5 秒才稳）：起动声放到稳住为止，怠速循环从稳了以后取（和 cut_idle.py 一样）
    y = xs[int(t_start * sr):int(t_idle_end * sr)]
    final = firing_rpm(y[-int(6 * sr):].astype(np.float64), sr, cyl, rlo, rhi)
    crank_end = t_rel - t_start
    # 2 秒窗的分辨率是 0.5 Hz = 60/缸数 转；4 缸 990 转时 2% 不到 2 格，会一直判成「没稳」
    tol = max(0.02 * final, 2 * 60.0 / cyl + 1)
    steady = None
    us = np.arange(crank_end + 0.5, len(y) / sr - 2, 0.5)
    rr = [firing_rpm(y[int(u * sr):int((u + 2) * sr)].astype(np.float64), sr, cyl, rlo, rhi) for u in us]
    for i, tt in enumerate(us):
        # 第一个窗必须在范围内；后面允许个别窗找错（例如找到 1.5 倍的谐波），最多 10%
        bad = [abs(r - final) > tol for r in rr[i:]]
        if not bad[0] and sum(bad) <= max(1, len(bad) // 10):
            steady = tt
            break
    if steady is None or steady > len(y) / sr - 4:
        raise SystemExit("怠速一直没稳住（最后 6 秒 %.0f 转）" % final)
    idle_rpm = firing_rpm(y[int((steady + 1) * sr):int((steady + 4) * sr)].astype(np.float64), sr, cyl, rlo, rhi)
    # 自检：同一个找法用在转速已知（测功机定住）的油门 0 分层上，必须找对
    near = [(abs(int(k.split("_")[1]) - idle_rpm), k) for k in segs if k.startswith("t000_")]
    if near:
        k = min(near)[1]
        a, b = segs[k]
        got = firing_rpm(x[a:b].astype(np.float64), sr, cyl, rlo, rhi)
        want = int(k.split("_")[1])
        print(f"怠速找法自检：{k} 找到 {got:.0f} 转")
        seen = float(cfg.get("capture_idle_rpm_seen", 0) or 0)   # 截图上图形版转速表读到的怠速（人工核对过）
        if abs(got / want - 1) > 0.03 and seen and abs(idle_rpm / seen - 1) <= 0.03:
            print(f"自检没过，但和截图上转速表读的 {seen:.0f} 转一致，接受")
        elif abs(got / want - 1) > 0.03:
            raise SystemExit(f"怠速转速的找法在 {k} 上找错了（{got:.0f}），怠速 {idle_rpm:.0f} 不可信")
    tr_idle = "[idle] t=%.2f rpm=%d\n" % (crank_end, idle_rpm)
    tr_idle += "".join("[thr] t=%.2f rpm=%d\n" % (q, idle_rpm) for q in np.arange(crank_end, t_idle_end - t_start, 0.5))
    tr_idle += "[steady] t=%.2f rpm=%d\n" % (steady, idle_rpm)
    print(f"怠速（发火频率算的）{idle_rpm:.0f} 转；起动机按了 {crank_end:.2f} 秒；{steady:.1f} 秒稳住")
    # 限速器：只要按住 R 的那一段（以前多剪了松开 R 以后的 0.5 秒，循环里带着掉转速，而且接缝没有交叉淡化 → 每圈「啪」一下）
    lx, lm = x, marks
    if idle_capdir and any(e == "hold R" for _, e in ms):
        lx, lm = xs, ms            # 补录的那次里也录了限速器：用它（整套那次可能已经熄火，例如水平对置 4 缸）
        print("限速器也用补录的那次")
    t_lim = next(t for t, e in lm if e == "hold R")
    t_lim_end = next(t for t, e in lm if e == "release R")
    seg = lx[int(t_lim * sr):int(t_lim_end * sr)]
    if np.sqrt(np.mean((seg.astype(np.float64) / (32768 if np.abs(seg).max() > 2 else 1)) ** 2)) < 1e-3:
        raise SystemExit("限速器那段没声音（发动机熄火了？）：要补录（push_opts 的 modes 写 idle，idle 模式也录限速器）")
    wavfile.write(os.path.join(work, "limiter.wav"), sr, seg)
    return raw, {"idle": tr_idle, "lim": ""}
