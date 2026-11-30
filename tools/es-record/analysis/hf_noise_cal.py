#!/usr/bin/env python3
"""高频噪声（脚本 engine 的 jitter = 图形版按住 B 调的「high freq. noise」）按真车校准。

所有者 2026-11-29：几乎所有声浪都带很重的「沙沙」声。查下来是脚本作者把 jitter 设得很高（F430 0.8、水平对置 4 缸 1.0），
引擎在两下爆发之间也一直有一层宽频噪声（真车的高频是跟着爆发一阵一阵的）。车机上滤不掉（和发动机本身的高频同一频段），
只能在录音时把 jitter 调小（= 图形版里按 B 往下滚）。

做法：开源版 es-record 按一串 jitter 录怠速（free），算两个数，和真车（市面上那款超跑声浪 APP 的真车录音）对齐：
  倾斜 = 2–8 kHz 比 63–500 Hz 低多少（真车怠速 10 台中位 −43.1 dB，tone_cal 的目标）
  底噪 = 3–10 kHz 包络的 10% 分位相对整体（两下爆发之间的沙沙声；真车 44 段中位 −46 dB）
取 |倾斜 + 43.1| + |底噪 + 46| 最小的 jitter（不超过脚本原值：只降不升）。写进 record.json 的 capture_jitter。
所有者听水平对置 4 缸 原样 1.0 / 0.25 / 0.15 / 0.1 / 0 以后定的：按推荐来（这台 0.15）。

用法：python3 hf_noise_cal.py presets/<id> [--es-record 路径] [--write]
"""
import os, sys, json, re, argparse, subprocess, tempfile
import numpy as np
from scipy.io import wavfile
from scipy.signal import welch, butter, sosfilt
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", "..", ".."))
sys.path.insert(0, os.path.join(ROOT, "tools", "capture"))
from script_patch import patch_jitter

TILT, FLOOR = -43.1, -46.0
GRID = [1.0, 0.8, 0.5, 0.35, 0.25, 0.2, 0.15, 0.12, 0.1, 0.07, 0.05, 0.03, 0.0]


def metrics(sr, y):
    f, P = welch(y, sr, nperseg=8192)
    b = lambda a, c: 10 * np.log10(P[(f >= a) & (f < c)].mean())
    tilt = b(2000, 8000) - b(63, 500)
    hp = sosfilt(butter(4, [3000, 10000], 'bandpass', fs=sr, output='sos'), y)
    w = int(0.002 * sr); n = len(hp) // w
    e = np.sqrt((hp[:n * w].reshape(n, w) ** 2).mean(1)) + 1e-9
    floor = 20 * np.log10(np.percentile(e, 10) / (np.sqrt((y ** 2).mean()) + 1e-9))
    return tilt, floor


def orig_jitter(text):
    m = re.search(r"\bjitter\s*:\s*([0-9.]+)", text)
    if m:
        return float(m.group(1))
    m = re.search(r"\bjitter\s*:\s*([A-Z_]+)", text)
    if m:
        d = re.search(r"label\s+%s\s*\(\s*([0-9.]+)" % m.group(1), text)
        if d:
            return float(d.group(1))
    return 0.5          # engine 节点的默认值


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("preset")
    ap.add_argument("--es-record", default=os.path.join(ROOT, "build", "tools", "es-record", "es-record"))
    ap.add_argument("--write", action="store_true")
    a = ap.parse_args()
    pid = os.path.basename(os.path.normpath(a.preset))
    cfg = json.load(open(os.path.join(a.preset, "record.json"), encoding="utf-8"))
    text = open(os.path.join(a.preset, "engine.mr"), encoding="utf-8", errors="replace").read().replace("\r\n", "\n")
    j0 = orig_jitter(text)
    idle = cfg["idle"]
    # 开源版录的：用开源版的怠速油门（社区版有的车油门 0 就能怠速，开源版会熄火，例如 F430）
    thr = max(float(idle.get("throttle", 0) or 0), float(cfg.get("capture_idle_throttle", 0) or 0))
    rows = []
    with tempfile.TemporaryDirectory(dir=a.preset) as td:
        for j in [j0] + [g for g in GRID if g < j0 - 1e-9]:
            sp = os.path.join(td, "e.mr")
            open(sp, "w", encoding="utf-8").write(patch_jitter(text, j))
            out = os.path.join(td, "i.wav")
            subprocess.run([a.es_record, sp, "free", out, str(thr), str(idle.get("crank", 3)), str(idle.get("run", 8) + 6), "0",
                            "--cold", "--leveler", "--es", os.path.join(ROOT, "es")], check=True, cwd=td,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            sr, x = wavfile.read(out); x = x.astype(np.float64)
            y = x[-int(6 * sr):]
            if np.sqrt((y ** 2).mean()) < 0.01:
                print(f"  jitter {j}: 熄火了，跳过"); continue
            t, fl = metrics(sr, y)
            # 加油分层也要看（2026-11-30：60° V6 怠速正好，开起来还是沙沙——分层比真车多 5 dB）
            lim = float(cfg.get("rpm", {}).get("to", 6000))
            ld = os.path.join(td, "L"); os.makedirs(ld, exist_ok=True)
            rp = ",".join(str(int(r)) for r in (0.35 * lim, 0.5 * lim, 0.7 * lim))
            subprocess.run([a.es_record, sp, "layers", ld, "--rpm", rp, "--thr", "0.05,0.15,0.3", "--secs", "2",
                            "--leveler", "--es", os.path.join(ROOT, "es")], check=True, cwd=td,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            lf = []
            for f in sorted(os.listdir(ld)):
                if f.endswith(".wav"):
                    s2, z = wavfile.read(os.path.join(ld, f)); z = z.astype(np.float64)
                    if np.sqrt((z ** 2).mean()) > 0.01:
                        lf.append(metrics(s2, z)[1])
            lfl = float(np.median(lf)) if lf else fl
            rows.append((j, t, fl, abs(t - TILT) + abs(fl - FLOOR) + abs(lfl - FLOOR), lfl))
            print(f"  jitter {j:<5}  怠速倾斜 {t:6.1f}（真车 {TILT}）  怠速底噪 {fl:6.1f}  加油底噪 {lfl:6.1f}（真车 {FLOOR}）  误差 {rows[-1][3]:5.1f}")
    best = min(rows, key=lambda r: r[3])
    print(f"{pid}: 脚本原值 {j0} → 推荐 {best[0]}")
    if best[0] < 0.5 * j0:
        print("  注意：低于原值的 50%。所有者实车（2026-11-30）：F1 V12 降到 0 声音完全变样、很怪，50% 更好——降得多的要出原值 / 50% / 推荐三版给所有者听")
    if a.write:
        p = os.path.join(a.preset, "record.json")
        c = json.load(open(p, encoding="utf-8"))
        c["capture_jitter"] = best[0]
        c["capture_jitter_note"] = f"高频噪声按真车校准（hf_noise_cal.py，2026-11-29）：脚本原值 {j0}，怠速倾斜 {best[1]:.1f} / 底噪 {best[2]:.1f} dB（真车 {TILT} / {FLOOR}）"
        json.dump(c, open(p, "w", encoding="utf-8"), ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
