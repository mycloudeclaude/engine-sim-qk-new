"""逐个检查资源包里的素材：循环接缝、内部突跳、削顶连续段、首尾"""
import sys, os, glob, subprocess, numpy as np
def rd(p):
    b = subprocess.run(["ffmpeg", "-v", "error", "-i", p, "-f", "s16le", "-ac", "1", "-"], capture_output=True)
    if b.stderr: print("解码错误", p, b.stderr[:200])
    return np.frombuffer(b.stdout, np.int16).astype(float) / 32768
tot = 0; issues = []
for root in sys.argv[1:]:
    for car in sorted(d for d in os.listdir(root) if os.path.isdir(os.path.join(root, d))):
        fs = sorted(glob.glob(os.path.join(root, car, "*.flac")))
        for f in fs:
            n = os.path.basename(f); x = rd(f); tot += 1
            d = np.abs(np.diff(x))
            ref = np.quantile(d, 0.999)
            # 内部突跳：二阶差分（真正的不连续两边都大）超过本文件 99.99% 分位的 3 倍
            d2 = np.abs(np.diff(x, 2)); r2 = np.quantile(d2, 0.9999)
            spikes = np.where(d2 > max(3 * r2, 0.3))[0]
            # 削顶：连续 ≥ 4 个样本在 ±满幅
            clip = np.abs(x) >= 32767 / 32768
            runs = 0; c = 0
            for v in clip:
                c = c + 1 if v else 0
                if c == 4: runs += 1
            seam = abs(x[0] - x[-1]) if n != "start.flac" else 0
            seam2 = abs((x[1] - x[0]) - (x[-1] - x[-2])) if n != "start.flac" else 0
            bad = []
            if n != "start.flac" and seam > max(ref, 0.03): bad.append(f"接缝 {seam:.3f}（正常步长 {ref:.3f}）")
            if len(spikes): bad.append(f"内部突跳 {len(spikes)} 处 @ {spikes[0] / 44100:.2f}s")
            if runs: bad.append(f"削顶连续段 {runs}")
            if n == "start.flac" and abs(x[0]) > 0.01: bad.append(f"起动声开头不是 0（{x[0]:.3f}）")
            if bad: issues.append((car, n, "; ".join(bad)))
print("文件", tot, "有问题", len(issues))
for i in issues: print(*i)
