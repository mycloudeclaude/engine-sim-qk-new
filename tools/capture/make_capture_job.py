#!/usr/bin/env python3
"""按 presets/<id>/record.json 生成社区版录音的按键计划（community_capture.py 用）。

用法：python make_capture_job.py presets/f136e 输出.json [--study | --idle]
  --idle：只录起动 + 怠速（先试听 idle.flac 用，模拟约 20 秒）
  起动 → 怠速 → 限速器 → 测功机定速分层（每个转速 × 每档油门）[→ 油门档位研究：3 个转速 × 12 档]
时间都是模拟里的秒。测功机转速社区版只能 100 转一格、最低 1000 转。
"""
import json
import sys

for _s in (sys.stdout, sys.stderr):      # Windows 机器的控制台是 cp1252，打印中文会崩
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass


def main():
    preset, out = sys.argv[1], sys.argv[2]
    study = "--study" in sys.argv
    idle_only = "--idle" in sys.argv
    mini = "--mini" in sys.argv          # 短试：低、中两个转速 × 油门 0 / 中间 / 全，验证测功机和细调油门
    cfg = json.load(open(preset + "/record.json", encoding="utf-8"))
    r, rpms = cfg["rpm"]["from"], []
    while r < cfg["rpm"]["to"] * 0.97:
        rpms.append(r)
        r *= cfg["rpm"]["ratio"]
    rpms.append(cfg["rpm"]["to"])
    top = cfg.get("dyno_max", cfg["rpm"]["to"])          # 社区版测功机最高 = 脚本的 redline
    grid = sorted({min(top, max(1000, int(round(x / 100.0)) * 100)) for x in rpms})
    thr = cfg["throttle"]
    if mini:
        grid = [grid[len(grid) // 5], grid[len(grid) // 2]]
        thr = [thr[0], thr[len(thr) // 2], thr[-1]]
        study = False
    settle, secs = cfg.get("settle", 1.5), cfg.get("secs", 2.5)
    # 怠速要一点油门的车（record.json idle.throttle > 0，例如 Emira、AE86）：像图形版那样先按住空格、把细调油门放到怠速油门，再按起动机；
    # 怠速录完松开空格（油门回 0）再做后面的
    # capture_idle_throttle：只给社区版内录用（社区版有缸壁传热，有的车油门 0 会熄火，例如水平对置 4 缸）
    ith = float(cfg.get("capture_idle_throttle", cfg.get("idle", {}).get("throttle", 0)) or 0)
    pre = [["fine_on"], ["fine_set", ith]] if ith > 0 else []
    head = [["wait", 3], ["mark", "ignition on"], ["tap", "A"], ["wait", 0.5]] + pre + [
            ["mark", "start"], ["hold", "S", 2.0], ["mark", "starter released"]]
    post = [["fine_set", 0.0], ["fine_off"]] if ith > 0 else []
    if idle_only:
        isecs = float(next((a.split("=")[1] for a in sys.argv if a.startswith("--idle-secs=")), 12))
        # 也录一段限速器（和整套一样按 R 4 秒）：补录起动怠速的车，整套那次可能已经熄火，限速器就是哑的
        plan = head + [["wait", isecs], ["mark", "idle end"]] + post + [
            ["mark", "limiter"], ["hold", "R", 4.0], ["mark", "limiter end"], ["wait", 1]]
        json.dump(plan, open(out, "w"), indent=0)
        print("只录起动 + 怠速：模拟约 %.0f 秒" % (3 + 0.5 + 2 + isecs + 1))
        return
    # 怠速录 14 秒：社区版着车后先冲高（F136E 约 1570 转）再回落，约 6.5 秒才稳，怠速循环要从稳了以后取
    plan = head + [["wait", 14.0], ["mark", "idle end"]] + post + [
            ["mark", "limiter"], ["hold", "R", 4.0], ["mark", "limiter end"], ["wait", 4.0],
            ["tap", "H"], ["tap", "D"], ["fine_on"]]
    for rpm in grid:
        plan.append(["dyno_set", rpm])
        for t in thr:
            plan.append(["fine_set", t])
            plan.append(["seg", "t%03d_%d" % (round(t * 100), rpm), settle, secs])
        plan.append(["fine_set", 0.0])
    if study:
        sthr = [0, 0.05, 0.1, 0.15, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.85, 1]
        for rpm in (1500, 3500, 6500):
            plan.append(["dyno_set", rpm])
            for t in sthr:
                plan.append(["fine_set", t])
                plan.append(["seg", "study/t%03d_%d" % (round(t * 100), rpm), 1.5, 2.0])
            plan.append(["fine_set", 0.0])
    plan += [["fine_off"], ["wait", 1]]
    json.dump(plan, open(out, "w"), indent=0)
    simsecs = sum(p[1] for p in plan if p[0] == "wait") + sum(p[2] for p in plan if p[0] == "hold") + sum(p[2] + p[3] for p in plan if p[0] == "seg")
    print(f"{len(grid)} 个转速 {grid}\n{len(thr)} 档油门；模拟时间约 {simsecs:.0f} 秒")


if __name__ == "__main__":
    main()
