#!/usr/bin/env python3
"""一条命令把一台引擎从脚本录成晴空声浪素材（规则见仓库根目录 AGENTS.md，必须遵守）。

    python3 tools/es-record/record_preset.py presets/emira [--es-record build/tools/es-record/es-record] [--jobs 2]

读 presets/<id>/record.json，输出到 out/<id>/：
  t<油门>_<转速>.flac   各档油门、各转速的循环分层（测功机定转速）
  idle.flac            自己转的怠速循环（不是测功机拖着）
  start.flac           起动（起动机 → 着车 → 怠速）
  limiter.flac         顶到限速器的循环（空挡全油门）
  layers.csv / layers.json   每段的实际转速、扭矩（扭矩给互动模式的整车模型用）
  engine.lua           给场景包用的描述（晴空仪表盘包的 engine/<id>/engine.lua）
全部：--leveler（图形版的自动音量）、44.1 kHz、16 位 FLAC，和图形版输出一致。
"""
import argparse
import csv
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor

import numpy as np
from scipy.io import wavfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))


def q16(y):
    # 图形版：lround 后限幅到 int16
    return np.clip(np.round(np.asarray(y, np.float64) * 32768.0), -32768, 32767).astype(np.int16)


def cruise_rpm(idle, lim, cfg):
    # 舒服的巡航转速下限（vcar 按车速自动换挡时，轻油门不低于它）：
    # 发火频率 ≥ 110 Hz（低于这个，每一下爆发听得出来，像怠速的「突突、嚓嚓」）、≥ 怠速 + 20% 转速范围、≥ 怠速 × 1.6；
    # 但不超过 怠速 + 30% 转速范围（4 缸不至于巡航就高转）。record.json 写了 cruise_rpm 就用它。
    if cfg.get("cruise_rpm"):
        r = int(cfg["cruise_rpm"])
        # 手写的巡航转速不能低于 怠速 × 1.35（vcar 低于这个就降挡防拖）；社区版 F1 V12 怠速 5283，原来写的 5000 就低了
        if r < idle * 1.35:
            r2 = int(round(idle * 1.35 / 10) * 10)
            print(f"注意：record.json 的 cruise_rpm {r} 低于 怠速 × 1.35，改用 {r2}")
            r = r2
        return r
    span = lim - idle
    r = max(110 * 120 / cfg.get("cylinders", 6), idle + 0.2 * span, idle * 1.6)
    return int(round(min(r, idle + 0.3 * span) / 10) * 10)


def write_flac(path, y, sr=44100):
    tmp = path + ".tmp.wav"
    wavfile.write(tmp, sr, q16(y))
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-i", tmp, "-c:a", "flac", "-compression_level", "8", path], check=True)
    os.remove(tmp)


def loop_cut(x, sr, t0, t1, fade=0.05):
    a, b = int(t0 * sr), int(t1 * sr)
    seg = x[a:b].astype(np.float64).copy()
    tail = x[b:b + int(fade * sr)].astype(np.float64)
    # 后面不够交叉淡化：接缝会有跳变（车机上每圈「啪」一下），宁可停下来
    assert len(tail) == int(fade * sr) and len(seg) == b - a, f"循环 {t0}–{t1} 秒超出素材（{len(x) / sr:.2f} 秒），接缝没法淡化"
    w = np.sin(np.linspace(0, np.pi / 2, len(tail))) ** 2
    seg[:len(tail)] = seg[:len(tail)] * w + tail * (1 - w)
    return seg


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("preset")
    ap.add_argument("--es-record", default=os.path.join(ROOT, "build", "tools", "es-record", "es-record"))
    ap.add_argument("--jobs", type=int, default=2)
    ap.add_argument("--out", default=None)
    ap.add_argument("--capture", default=None, help="社区版内录的目录（tools/capture）：不用 es-record 录，用它剪")
    ap.add_argument("--capture-idle", default=None, help="起动 + 怠速用另一次内录（只补录了起动怠速时）")
    ap.add_argument("--oss-layers", default=None, help="开源版同一台的 layers.csv（只取扭矩表）")
    a = ap.parse_args()

    cfg = json.load(open(os.path.join(a.preset, "record.json"), encoding="utf-8"))
    pid = cfg["id"]
    out = a.out or os.path.join(ROOT, "out", pid)
    os.makedirs(out, exist_ok=True)
    script = os.path.abspath(os.path.join(a.preset, cfg["script"]))
    es = os.path.join(ROOT, "es") + "/"
    work = tempfile.mkdtemp(prefix="esrec_")
    def run(*args, trace=None):
        env = dict(os.environ)
        if trace:
            env["QK_TRACE"] = str(trace)
        return subprocess.run([a.es_record, script, *args, "--leveler", "--es", es], check=True, cwd=work,
                              stdout=subprocess.PIPE, text=True, env=env).stdout

    # 转速点：from 开始每次乘 ratio，最后一点是 to
    r, rpms = cfg["rpm"]["from"], []
    while r < cfg["rpm"]["to"] * 0.97:
        rpms.append(int(round(r / 10) * 10))
        r *= cfg["rpm"]["ratio"]
    rpms.append(cfg["rpm"]["to"])
    thr = ",".join(str(t) for t in cfg["throttle"])
    chunks = [rpms[i::a.jobs] for i in range(a.jobs)]
    print(f"{pid}：{len(rpms)} 个转速 × {len(cfg['throttle'])} 档油门，{a.jobs} 路并行")

    def layer_job(i):
        d = os.path.join(work, f"raw{i}")
        os.makedirs(d, exist_ok=True)
        run("layers", d, "--rpm", ",".join(map(str, chunks[i])), "--thr", thr,
            "--secs", str(cfg["secs"]), "--settle", str(cfg["settle"]))
        return d

    idle = cfg["idle"]
    lim = cfg["limiter"]

    traces = {}

    def extras_job():
        # --cold：从静止开始按起动机（起动声要录到「起动机 → 着车」整个过程）
        traces["idle"] = run("free", os.path.join(work, "start_idle.wav"), str(idle["throttle"]), str(idle["crank"]), str(idle["run"]), "0", "--cold", trace=2)
        traces["lim"] = run("free", os.path.join(work, "limiter.wav"), "1.0", "1.0", str(lim["run"]), "0", trace=2)

    if a.capture:
        sys.path.insert(0, os.path.join(ROOT, "tools", "capture"))
        import from_capture
        d, tr = from_capture.prepare(a.capture, work, cfg, a.oss_layers or os.path.join(out, "layers.csv"), a.capture_idle)
        dirs = [d]
        traces.update(tr)
        cfg["source_engine"] = "community 0.1.14a（CI 内录）"
        idle["throttle"] = float(cfg.get("capture_idle_throttle", cfg["idle"].get("throttle", 0)) or 0)   # 内录时起动前放的怠速油门（make_capture_job：> 0 才放；F430 社区版是 0）
        if cfg.get("inertia") is None:
            import re as _re
            ol = os.path.join(os.path.dirname(a.oss_layers or os.path.join(out, "layers.csv")), "engine.lua")
            if os.path.exists(ol):
                m = _re.search(r"inertia = ([0-9.]+)", open(ol).read())
                if m:
                    cfg["inertia"] = float(m.group(1))
    else:
        with ThreadPoolExecutor(a.jobs + 1) as ex:
            futs = [ex.submit(layer_job, i) for i in range(a.jobs)] + [ex.submit(extras_job)]
            dirs = [f.result() for f in futs[:-1]]
            futs[-1].result()

    # 合并录音，剪循环（make_loops.py --gui：不改采样率、不改增益、16 位 FLAC）
    allraw = os.path.join(work, "all")
    os.makedirs(allraw)
    rows = []
    for d in dirs:
        rd = list(csv.DictReader(open(os.path.join(d, "layers.csv"))))
        rows += rd
        for r_ in rd:
            shutil.copy(os.path.join(d, r_["file"]), allraw)
    with open(os.path.join(allraw, "layers.csv"), "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)
    shutil.copy(os.path.join(allraw, "layers.csv"), os.path.join(out, "layers.csv"))
    subprocess.run([sys.executable, os.path.join(HERE, "make_loops.py"), allraw, out, "--gui", "--secs", str(cfg["loop_secs"])], check=True)

    import re

    def trace_rows(txt, tag):
        return np.array([(float(m.group(1)), float(m.group(2)))
                         for m in re.finditer(r"\[%s\] t=([\d.]+) rpm=(\d+)" % tag, txt)])

    # 起动声的长度：起动机松开（着车）那一刻 + 1.5 秒；怠速循环从那之后 1 秒开始取
    crank_end = float(trace_rows(traces["idle"], "idle")[-1, 0]) if len(trace_rows(traces["idle"], "idle")) else idle["crank"]
    idle["start_secs"] = round(crank_end + 1.5, 2)
    st_rows = trace_rows(traces["idle"], "steady")
    if len(st_rows):
        # 社区版内录：起动声放到转速稳住（含着车后的冲高回落），怠速循环从稳了以后 1 秒取
        idle["start_secs"] = round(float(st_rows[-1, 0]), 2)
        idle["loop_from"] = idle["start_secs"] + 1.0
    idle["start_idle_at"] = round(idle["start_secs"] - 0.1, 2)
    idle["loop_from"] = max(idle["loop_from"], round(idle["start_secs"] + 1.0, 2))
    print(f"起动：{crank_end:.2f} 秒着车，起动声 {idle['start_secs']} 秒，怠速循环从 {idle['loop_from']} 秒取")
    # 怠速转速：怠速循环那一段的平均（发动机自己转，不是配置里的数）
    tr = trace_rows(traces["idle"], "thr")
    seg = tr[(tr[:, 0] >= idle["loop_from"]) & (tr[:, 0] <= idle["loop_from"] + 3)] if len(tr) else tr
    idle_rpm = float(np.mean(seg[:, 1])) if len(seg) else float(idle["rpm"])
    # 转动惯量：空挡全油门往上冲的那一段，I = 全油门扭矩 / 角加速度（扭矩用同一次录音的测功机扭矩表）
    tq1 = sorted((float(r_["mean_rpm"]), float(r_["torque_nm"])) for r_ in rows if float(r_["throttle"]) == float(cfg["throttle"][-1]))
    tq1 = np.array(tq1)
    tl = trace_rows(traces["lim"], "thr")
    top = cfg["rpm"]["to"]
    if len(tl) == 0:
        tl = np.zeros((0, 2))          # 社区版内录：没有转速记录，转动惯量用 record.json 里的
    first_cut = np.argmax(tl[:, 1] >= top * 0.98) if len(tl) and (tl[:, 1] >= top * 0.98).any() else len(tl)
    rise = tl[:first_cut]
    rise = rise[(rise[:, 1] > max(idle_rpm * 1.3, top * 0.25)) & (rise[:, 1] < top * 0.85)]
    inertia = cfg.get("inertia")
    if len(rise) >= 3:
        w = rise[:, 1] * np.pi / 30
        dw = np.gradient(w, rise[:, 0])
        est = np.interp(rise[:, 1], tq1[:, 0], tq1[:, 1]) / np.maximum(dw, 1e-6)
        fit = float(np.median(est[dw > 0]))
        print(f"转动惯量拟合 {fit:.3f} kg·m²（{len(rise)} 个点）；怠速 {idle_rpm:.0f} 转")
        if inertia is None:
            inertia = round(fit, 3)
    idle["rpm"] = int(round(idle_rpm))

    sr, x = wavfile.read(os.path.join(work, "start_idle.wav"))
    idle["start_rpm"] = idle["rpm"]
    if len(st_rows):
        # 起动声不等到「完全稳住」（所有者 2026-11-30：Emira 的起动声 11 秒，实际 3–4 秒就点着了，后面都是重复的；
        # 社区版着车以后怠速还要慢慢爬 5–8 秒，那一段听着就是同一个声音）：着车后音量到了怠速的 3 dB 以内、
        # 转速在怠速的 75%–110%（不在冲高）就收尾，再多 0.5 秒。车机上接怠速循环时从这时的转速慢慢升到怠速（startRpm）
        sys.path.insert(0, os.path.join(ROOT, "tools", "capture"))
        from from_capture import firing_rpm
        xf = x.astype(np.float64)
        if np.abs(xf).max() > 2:
            xf /= 32768
        cyl = cfg.get("cylinders", 8)
        rr = lambda a_, b_: firing_rpm(xf[int(a_ * sr):int(b_ * sr)], sr, cyl, 0.5 * idle_rpm, 1.3 * idle_rpm)
        fin = xf[int(idle["loop_from"] * sr):int((idle["loop_from"] + 2) * sr)]
        fdb = 20 * np.log10(np.sqrt(np.mean(fin ** 2)) + 1e-9)
        t_ = crank_end + 1.0
        while t_ < idle["start_secs"] - 0.5:
            w_ = xf[int((t_ - 1) * sr):int(t_ * sr)]
            ok_l = 20 * np.log10(np.sqrt(np.mean(w_ ** 2)) + 1e-9) >= fdb - 3
            r_ = rr(t_ - 1, t_)
            rw = firing_rpm(xf[int((t_ - 1) * sr):int(t_ * sr)], sr, cyl, 0.5 * idle_rpm, 2.5 * idle_rpm)   # 宽范围看是不是还在冲高（F430 着车后冲到 1600）
            if ok_l and 0.75 * idle_rpm <= r_ <= 1.10 * idle_rpm and rw <= 1.15 * idle_rpm:
                new = round(t_ + 0.5, 2)
                if new < idle["start_secs"]:
                    print(f"起动声提前收尾：{idle['start_secs']} → {new} 秒（这时 {r_:.0f} 转，怠速 {idle_rpm:.0f}）")
                    idle["start_secs"] = new
                    idle["start_idle_at"] = round(new - 0.1, 2)
                    idle["start_rpm"] = int(round(rr(new - 1, new)))
                break
            t_ += 0.25
    st = x[:int(idle["start_secs"] * sr)].astype(np.float64).copy()
    n = int(0.08 * sr)
    st[-n:] *= np.cos(np.linspace(0, np.pi / 2, n)) ** 2
    write_flac(os.path.join(out, "start.flac"), st, sr)
    # 怠速循环至少 2 秒（所有者 2026-11-29 同意）：F1 V12 怠速 5283 转时 20 个工作循环只有 0.45 秒，每秒重复两次多，听得出「机关枪」
    cyc = max(int(idle["loop_cycles"]), math.ceil(2.0 * idle["rpm"] / 120))
    L = round(cyc * 120 / idle["rpm"] * sr) / sr
    write_flac(os.path.join(out, "idle.flac"), loop_cut(x, sr, idle["loop_from"], idle["loop_from"] + L), sr)
    sr, y = wavfile.read(os.path.join(work, "limiter.wav"))
    l_from, l_secs = lim["from"], lim["secs"]
    room = len(y) / sr - 0.05 - 0.02          # 后面要留交叉淡化的 0.05 秒
    if l_from + l_secs > room:                # 内录里按 R 只按了 4 秒：从 1.5 秒（已经顶到断油）起，剪到松开前
        l_from = min(l_from, 1.5)
        l_secs = round(room - l_from, 2)
        print(f"限速器循环：{l_from} 秒起 {l_secs} 秒")
    lseg = loop_cut(y, sr, l_from, l_from + l_secs)
    write_flac(os.path.join(out, "limiter.flac"), lseg, sr)

    # engine.lua（给场景包）
    meta = json.load(open(os.path.join(out, "layers.json")))
    levels = cfg["throttle"]
    tq = {}
    for r_ in rows:
        tq.setdefault(float(r_["throttle"]), []).append((float(r_["mean_rpm"]), round(float(r_["torque_nm"]), 1)))
    c = cfg["car"]
    lua = [f'-- {cfg["name"]} · engine-sim 录音，和图形版一致（自动音量开、44.1 kHz、16 位 FLAC）',
           f'-- 自动生成：engine-sim-qk/tools/es-record/record_preset.py presets/{pid}（不要手改，改 record.json 重录）',
           'return {',
           f'  id = "{pid}", name = "{cfg["name"]}",',
           f'  idle = {idle["rpm"]}, idleThrottle = {idle["throttle"]}, limiter = {cfg["rpm"]["to"]}, limiterCut = {lim["cut"]}, redline = {cfg["rpm"]["to"]},',
           f'  inertia = {inertia},',
           '  levels = {' + ", ".join(str(v) for v in levels) + '},',
           '  pedalMap = {' + ", ".join("{%s, %s, %s}" % tuple(p) for p in cfg["pedal_map"]) + '},',
           '  layers = {']
    for m in meta["layers"]:
        lua.append('    {file = "%s", rpm = %d, level = %d},' % (m["file"], round(m["rpm"]), levels.index(m["throttle"]) + 1))
    lua += ['  },',
            f'  idleLoop = "idle.flac", start = "start.flac", startIdleAt = {idle["start_idle_at"]}, startRpm = {idle.get("start_rpm", idle["rpm"])}, limiterLoop = "limiter.flac",',
            '  torque = {']
    for k in levels:
        lua.append('    {' + ", ".join("{%d, %s}" % (r_, t_) for r_, t_ in sorted(tq[float(k)])) + '},')
    lua += ['  },',
            '  car = {mass = %s, gears = {%s}, final = %s, tireR = %s, cd = %s, area = %s, roll = %s, shift = %s, grip = %s},'
            % (c["mass"], ", ".join(map(str, c["gears"])), c["final"], c["tireR"], c["cd"], c["area"], c["roll"], c["shift"], c["grip"]),
            '  cruise = %d, layout = "%s",   -- 舒服的巡航转速下限（不发抖）；发动机位置（声场用）' % (cruise_rpm(idle["rpm"], cfg["rpm"]["to"], cfg), cfg.get("layout", "front")),
            '  -- 测出来的：怠速 %d 转（怠速油门 %s），转动惯量 %s' % (idle["rpm"], idle["throttle"], inertia),
            '}']
    open(os.path.join(out, "engine.lua"), "w", encoding="utf-8").write("\n".join(lua) + "\n")
    shutil.rmtree(work)
    print("写好了：", out)


if __name__ == "__main__":
    main()
