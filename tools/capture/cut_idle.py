#!/usr/bin/env python3
"""社区版内录（只录了起动 + 怠速，make_capture_job.py --idle）→ start.flac + idle.flac + start_idle_full.flac

用法：python cut_idle.py 内录目录 presets/<id> 输出目录
剪法和 record_preset.py 完全一样（make_loops --gui：不改增益、16 位 FLAC）：
  起动声 = 按下 S … 松开 S + 1.5 秒（结尾 80 ms 淡出）
  怠速循环 = 起动声结束后 1 秒起（不早于 record.json 的 loop_from），loop_cycles 个工作循环，首尾交叉淡化 50 ms
  怠速转速 = 那一段的发火频率
start_idle_full.flac = 从按 S 到「idle end」整段原样（试听对照用）
"""
import json
import os
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "es-record"))
sys.path.insert(0, HERE)
from from_capture import firing_rpm, load          # noqa: E402
from record_preset import loop_cut, write_flac     # noqa: E402

for _s in (sys.stdout, sys.stderr):      # Windows 机器的控制台是 cp1252，打印中文会崩
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass


def main():
    capdir, preset, out = sys.argv[1], sys.argv[2], sys.argv[3]
    cfg = json.load(open(os.path.join(preset, "record.json"), encoding="utf-8"))
    os.makedirs(out, exist_ok=True)
    sr, x, marks, info = load(capdir)
    t_s = next(t for t, e in marks if e == "hold S")
    t_r = next(t for t, e in marks if e == "release S")
    t_end = next(t for t, e in marks if e == "idle end")
    y = x[int(t_s * sr):int(t_end * sr)]
    crank = t_r - t_s
    start_secs = crank + 1.5
    loop_from = max(cfg["idle"]["loop_from"], start_secs + 1.0)
    cyl = cfg.get("cylinders", 8)
    # 怠速只在 400–1600 转里找（范围放大会抓到 3 倍谐波）
    rpm = firing_rpm(y[int(loop_from * sr):int((loop_from + 3) * sr)].astype(np.float64), sr, cyl, 400, 1600)
    rpm_end = firing_rpm(y[-int(4 * sr):].astype(np.float64), sr, cyl, 400, 1600)
    st = y[:int(start_secs * sr)].astype(np.float64).copy()
    n = int(0.08 * sr)
    st[-n:] *= np.cos(np.linspace(0, np.pi / 2, n)) ** 2
    write_flac(os.path.join(out, "start.flac"), st, sr)
    L = round(cfg["idle"]["loop_cycles"] * 120 / rpm * sr) / sr
    write_flac(os.path.join(out, "idle.flac"), loop_cut(y, sr, loop_from, loop_from + L), sr)
    write_flac(os.path.join(out, "start_idle_full.flac"), y.astype(np.float64), sr)
    # 自检：怠速每一下发火的峰值，超过中位数 1.4 倍的算「pon」（2026-11-28 旧内录约每 1.8 秒一次，所有者听出来了）
    T = 120.0 / rpm / cyl
    a = int((start_secs + 1.0) * sr)
    yy = y[a:].astype(np.float64)
    n = int(len(yy) / (T * sr))
    P = np.array([np.abs(yy[int(k * T * sr):int((k + 1) * T * sr)]).max() for k in range(n)])
    med = float(np.median(P))
    pops = [round((a + k * T * sr) / sr, 3) for k in range(n) if P[k] > 1.4 * med]
    res_pops = {"pulses": n, "pulse_max_over_median": round(float(P.max()) / med, 2), "pops_over_1_4x": len(pops), "pop_times_s": pops[:50]}
    res = {"sr": sr, "underruns": info.get("underrun_events"), "crank_secs": round(crank, 2),
           "start_secs": round(start_secs, 2), "loop_from": round(loop_from, 2), "loop_secs": round(L, 4),
           "idle_rpm": round(rpm), "idle_rpm_last4s": round(rpm_end), **res_pops}
    json.dump(res, open(os.path.join(out, "idle_info.json"), "w"), indent=1)
    print(res)


if __name__ == "__main__":
    main()
