#!/usr/bin/env python3
"""CI 里「录（社区版）」这一步的全部逻辑（PowerShell 只负责设环境变量、调这个），好在本机用同一个 Python 测：
  选模式（手动触发的输入 / 推分支时读 tools/capture/push_opts.json）→ 生成计划 → 检查计划 → 锁步内录。
用法：python ci_run.py 社区版目录 [--dry]（--dry：只生成、检查计划，不启动程序）
环境变量（workflow 传进来）：QK_EVENT（push / workflow_dispatch）、QK_IN_MODE、QK_IN_PRESET、QK_IN_STUDY、QK_IN_IDLE_SECS
"""
import json
import os
import subprocess
import sys

for _s in (sys.stdout, sys.stderr):      # Windows 机器的控制台是 cp1252，打印中文会崩
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))


def main():
    es_root = sys.argv[1] if len(sys.argv) > 1 else ""
    dry = "--dry" in sys.argv
    mode = os.environ.get("QK_IN_MODE") or "idle"
    preset = os.environ.get("QK_IN_PRESET") or "f136e"
    study = (os.environ.get("QK_IN_STUDY") or "yes") == "yes"
    idle_secs = os.environ.get("QK_IN_IDLE_SECS") or "12"
    opts_path = os.path.join(HERE, "push_opts.json")
    o = {}
    if os.environ.get("QK_EVENT") == "push" and os.path.exists(opts_path):
        o = json.load(open(opts_path, encoding="utf-8"))
        mode = o.get("mode", mode)
        preset = o.get("preset", preset)
        idle_secs = str(o.get("idle_secs", idle_secs))
        study = o.get("study", study)
    if os.environ.get("QK_MATRIX_PRESET"):          # 一次录几台：每台一个任务，车型由 workflow 的 matrix 给
        preset = os.environ["QK_MATRIX_PRESET"]
    mode = (o.get("modes") or {}).get(preset, mode)  # 每台可以单独指定（例如只补录起动怠速的用 idle）
    if "study_presets" in o:                          # 只给这几台做油门档位研究（社区版重测 pedal_map）
        study = preset in o["study_presets"]
    print(f"模式 {mode}，车型 {preset}，怠速 {idle_secs} 秒，油门研究 {study}", flush=True)
    if mode not in ("idle", "mini", "full"):
        sys.exit(f"mode 只能是 idle / mini / full：{mode}")
    pdir = os.path.join(ROOT, "presets", preset)
    if not os.path.exists(os.path.join(pdir, "record.json")):
        sys.exit(f"没有这个车型：{pdir}")
    job = os.path.join(ROOT, "job.json")
    args = [sys.executable, os.path.join(HERE, "make_capture_job.py"), pdir, job]
    if mode == "idle":
        args += ["--idle", "--idle-secs=" + idle_secs]
    elif mode == "mini":
        args += ["--mini"]
    elif study:
        args += ["--study"]
    print("计划：", " ".join(args[2:]), flush=True)
    subprocess.run(args, check=True)
    plan = json.load(open(job, encoding="utf-8"))
    nseg = sum(1 for p in plan if p[0] == "seg")
    has_dyno = any(p[0] == "dyno_set" for p in plan)
    print(f"计划 {len(plan)} 步，{nseg} 段，测功机 {has_dyno}", flush=True)
    if mode == "idle" and (has_dyno or not any(p == ["mark", "idle end"] for p in plan)):
        sys.exit("idle 模式的计划不对")
    if mode == "mini" and not (0 < nseg <= 10):
        sys.exit(f"mini 模式却有 {nseg} 段")
    if mode == "full" and nseg < 50:
        sys.exit(f"full 模式只有 {nseg} 段")
    if dry:
        print("（--dry：不启动）")
        return
    script = os.path.join(pdir, "engine.mr")
    out = os.path.join(ROOT, "capture_out")
    os.makedirs(out, exist_ok=True)
    env = dict(os.environ)
    jo = (o.get("jitter") or {}).get(preset)        # 对比用：这次录音临时改高频噪声（不改 record.json）
    if jo is not None:
        env["QK_JITTER"] = str(jo)
    r = subprocess.run([sys.executable, os.path.join(HERE, "community_capture.py"), es_root, script, out, job], env=env)
    sys.exit(r.returncode)


if __name__ == "__main__":
    main()
