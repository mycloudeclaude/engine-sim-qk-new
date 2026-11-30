#!/usr/bin/env python3
"""在 Windows（GitHub Actions 的 windows 机器）上自动操作 engine-sim 社区版 0.1.14a 并内录它的声音。

试验版（所有者 2026-11-26：「试试 github 的 windows 自动化能不能不卡顿不爆音」）：
  1. 把要录的脚本放进 assets/engines/qk/，写进 bin/session_info.tmp（社区版启动时载入上次的引擎）；
  2. 启动 exe，模拟按键（S 起动机、Q/W/E/R 油门、空格 + 滚轮细调油门、D 测功机、H 定速、G + 滚轮测功机转速）；
  3. 内录：bin 里放我们的假 dsound.dll（tools/capture/dsound_proxy），程序写给 DirectSound 的声音按播放指针原样存文件，
     不需要声卡、不经过 Windows 混音器、不重采样；播放指针追上程序没写的地方 = 断音，记在 capture.json 里；
  4. 每 2 秒截一张图（看转速、FPS、缓冲），记下每个动作的时刻。

用法：python community_capture.py 社区版目录 脚本.mr 输出目录 [计划.json]

锁步模式（环境变量 QK_LOCKSTEP=1，2026-11-28 起录音一律用它，见 dsound_proxy.cpp 开头）：
  计划先编译成「第几帧做什么」（compile_plan，每秒 60 帧），由程序里的假 dsound.dll 在每次 Present 时照做；
  这里只负责启动、截图、看进度（卡住 3 分钟或钩子失败就马上停），录完把标记换成录音里的秒数。
"""
import ctypes
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from ctypes import wintypes

import wave

import numpy as np
from PIL import ImageGrab

for _s in (sys.stdout, sys.stderr):      # Windows 机器的控制台是 cp1252，打印中文会崩
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

user32 = ctypes.WinDLL("user32", use_last_error=True)

# ---------------------------------------------------------------- 输入（SendInput，扫描码）
INPUT_MOUSE, INPUT_KEYBOARD = 0, 1
KEYEVENTF_KEYUP, KEYEVENTF_SCANCODE = 0x0002, 0x0008
MOUSEEVENTF_WHEEL = 0x0800
ULONG_PTR = ctypes.c_size_t


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD), ("wParamH", wintypes.WORD)]


class _U(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("u", _U)]


VK = {"A": 0x41, "D": 0x44, "E": 0x45, "G": 0x47, "H": 0x48, "Q": 0x51, "R": 0x52, "S": 0x53, "W": 0x57,
      "SPACE": 0x20, "ESC": 0x1B}


def _send(inp):
    n = user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))
    if n != 1:
        print("SendInput failed", ctypes.get_last_error(), flush=True)


def key(name, up=False):
    vk = VK[name]
    scan = user32.MapVirtualKeyW(vk, 0)
    i = INPUT(type=INPUT_KEYBOARD)
    i.u.ki = KEYBDINPUT(vk, scan, KEYEVENTF_KEYUP if up else 0, 0, 0)
    _send(i)


def wheel(units):
    """滚轮：units 是 WHEEL_DELTA 的原始数（120 = 一格）。社区版：空格 + 滚轮 = 油门 ±0.0001 × units"""
    i = INPUT(type=INPUT_MOUSE)
    i.u.mi = MOUSEINPUT(0, 0, ctypes.c_uint32(int(units)).value, MOUSEEVENTF_WHEEL, 0, 0)
    _send(i)


def find_window():
    found = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def cb(hwnd, _):
        n = user32.GetWindowTextLengthW(hwnd)
        if n > 0:
            buf = ctypes.create_unicode_buffer(n + 1)
            user32.GetWindowTextW(hwnd, buf, n + 1)
            if "Engine Sim" in buf.value and user32.IsWindowVisible(hwnd):
                found.append(hwnd)
        return True

    user32.EnumWindows(cb, 0)
    return found[0] if found else None


def focus(hwnd):
    user32.ShowWindow(hwnd, 9)
    user32.SetForegroundWindow(hwnd)
    r = wintypes.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(r))
    user32.SetCursorPos((r.left + r.right) // 2, (r.top + r.bottom) // 2)
    return r


# ---------------------------------------------------------------- 内录（假 dsound.dll 写的 raw → wav）
def raw_to_wav(raw, info_path, wav_path):
    info = json.load(open(info_path))
    data = open(raw, "rb").read()
    with wave.open(wav_path, "wb") as w:
        w.setnchannels(info["channels"])
        w.setsampwidth(info["bits"] // 8)
        w.setframerate(info["rate"])
        w.writeframes(data)
    return info


# ---------------------------------------------------------------- 锁步：计划 → 帧
FPS = 60


def compile_plan(plan):
    """计划（模拟里的秒）→ [(帧, 动作, 参数)]。动作：down/up 虚拟键码、wheel 滚轮单位、mark 名字。
    按键语义和下面 SendInput 版一样（社区版 0.1.14a：空格按住 = 细调油门，滚轮 1 单位 = 0.0001；G 按住 + 滚轮一下 = 测功机 ±100 转，一帧只认一下）"""
    out, f = [], 0
    dyno, fine = {"rpm": None}, {"t": 0.0}

    def sec(x):
        return int(round(x * FPS))

    def add(op, arg):
        out.append((f, op, arg))

    for step in plan:
        op = step[0]
        if op == "wait":
            f += sec(step[1])
        elif op == "mark":
            add("mark", step[1])
        elif op == "shot":
            pass
        elif op == "tap":
            add("down", VK[step[1]]); f += 3; add("up", VK[step[1]]); add("mark", "tap " + step[1]); f += 18
        elif op == "hold":
            add("mark", "hold " + step[1]); add("down", VK[step[1]])
            f += sec(step[2])
            add("up", VK[step[1]]); add("mark", "release " + step[1])
        elif op in ("dyno_steps", "dyno_set"):
            if op == "dyno_steps":
                n = int(step[1])
            else:
                want = int(step[1])
                if dyno["rpm"] is None:        # 先压到最低（1000 转）再往上数
                    add("down", VK["G"]); f += 1
                    for _ in range(120):
                        add("wheel", -120); f += 1
                    add("up", VK["G"]); f += 1
                    dyno["rpm"] = 1000
                n = (want - dyno["rpm"]) // 100
                dyno["rpm"] += n * 100
            if n:
                add("down", VK["G"]); f += 1
                for _ in range(abs(n)):
                    add("wheel", 120 if n > 0 else -120); f += 1
                add("up", VK["G"]); f += 1
            add("mark", "dyno %s" % dyno["rpm"] if op == "dyno_set" else "dyno steps %d" % n)
        elif op == "fine_on":
            add("down", VK["SPACE"]); fine["t"] = 0.0; f += 6; add("mark", "fine on")
        elif op == "fine_off":
            add("up", VK["SPACE"]); add("mark", "fine off")
        elif op == "fine_set":
            units = int(round((step[1] - fine["t"]) / 0.0001))
            if units:
                add("wheel", units)
            fine["t"] += units * 0.0001
            f += 1
            add("mark", "throttle %.4f" % fine["t"])
        elif op == "seg":
            f += sec(step[2]); add("mark", "seg_start " + step[1])
            f += sec(step[3]); add("mark", "seg_end " + step[1])
        elif op == "fine":
            add("down", VK["SPACE"]); f += 6
            add("wheel", int(round(step[1] / 0.0001))); add("mark", "fine throttle %s" % step[1])
            f += sec(step[2])
            add("up", VK["SPACE"]); add("mark", "release SPACE")
        else:
            raise ValueError("不认识的动作 %r" % (op,))
    add("mark", "done")
    f += 30
    add("down", VK["ESC"]); f += 3; add("up", VK["ESC"])      # 正常退出：缓冲区 Release，文件收尾
    return out, f


class _Tee:
    def __init__(self, *fs):
        self.fs = fs

    def write(self, x):
        for f in self.fs:
            f.write(x)
            f.flush()

    def flush(self):
        for f in self.fs:
            f.flush()


def run_lockstep(root, env, out, plan):
    sys.stdout = _Tee(sys.__stdout__, open(os.path.join(out, "run_log.txt"), "w", encoding="utf-8"))
    frames, last = compile_plan(plan)
    plan_path = os.path.abspath(os.path.join(out, "plan_frames.txt"))
    with open(plan_path, "w", encoding="utf-8") as fh:
        for fr, op, arg in frames:
            fh.write("%d %s %s\n" % (fr, op, arg))
    env["QK_LOCKSTEP"] = "1"
    env["QK_PLAN"] = plan_path
    raw = env["QK_DS_OUT"]
    prog = raw + ".progress"
    print(f"锁步：{len(frames)} 个动作，{last} 帧（模拟 {last / FPS:.0f} 秒）", flush=True)
    t0 = time.perf_counter()
    proc = subprocess.Popen([os.path.join(root, "bin", "engine-sim-app.exe")], cwd=os.path.join(root, "bin"), env=env)
    hwnd = None
    for _ in range(120):
        time.sleep(0.5)
        hwnd = find_window()
        if hwnd or proc.poll() is not None:
            break
    if hwnd:
        focus(hwnd)          # 输入是程序里直接发给窗口的，不靠焦点；这里只是让截图好看
        # 窗口缩小：CI 机器没有显卡，时间几乎都花在软件画界面上，窗口小画得快；锁步下声音和窗口大小、机器快慢无关
        win = os.environ.get("QK_WIN", "")
        if win:
            w, h = (int(v) for v in win.lower().split("x"))
            ok = user32.SetWindowPos(hwnd, None, 0, 0, w, h, 0x0004 | 0x0010)   # SWP_NOZORDER | SWP_NOACTIVATE
            print(f"窗口改成 {w}x{h}：{bool(ok)}", flush=True)
    last_txt, last_change, shot_t, n_shot, fail = None, time.perf_counter(), 0, 0, None
    while proc.poll() is None:
        time.sleep(2)
        now = time.perf_counter()
        txt = open(prog).read().strip() if os.path.exists(prog) else ""
        if txt != last_txt:
            last_txt, last_change = txt, now
            print(f"{now - t0:7.0f}s 帧 / 计划 / 样本 / 断音: {txt}", flush=True)
        if txt.startswith("FAIL"):
            fail = txt
        elif now - last_change > (180 if txt else 240):
            fail = "卡住：%d 秒没有进度（%s）" % (now - last_change, txt or "一次 Present 都没有")
        if fail:
            print("停止：" + fail, flush=True)
            proc.kill()
            break
        if now - shot_t > 20:
            shot_t = now
            try:
                ImageGrab.grab().save(os.path.join(out, "shots", "%03d_%05.0f.png" % (n_shot, now - t0)))
                n_shot += 1
            except Exception as e:
                print("shot failed", e, flush=True)
    try:
        proc.wait(timeout=30)
    except subprocess.TimeoutExpired:
        proc.kill()
    # 诊断都放进输出目录（会随结果一起传到 Releases）
    if os.path.exists(raw + ".lockstep.log"):
        shutil.copy(raw + ".lockstep.log", os.path.join(out, "lockstep.log"))
        print(open(raw + ".lockstep.log", encoding="utf-8", errors="replace").read(), flush=True)
    for f in ("qk_d3d11_proxy.log", "error_log.log", "log.txt"):
        pth = os.path.join(root, "bin", f)
        if os.path.exists(pth):
            shutil.copy(pth, os.path.join(out, "bin_" + f))
    open(os.path.join(out, "exit.txt"), "w").write("exit code %s\nfail %s\n" % (proc.returncode, fail))
    info = raw_to_wav(raw, raw + ".json", os.path.join(out, "capture.wav")) if os.path.exists(raw + ".json") else {}
    events = []
    if os.path.exists(raw + ".marks"):
        for line in open(raw + ".marks", encoding="utf-8"):
            pos, secs, fr, name = line.rstrip("\n").split("\t", 3)
            events.append([float(secs), name])
    # 和旧格式兼容（from_capture.load）：时间已经是录音里的秒，所以基准 0、速度 1
    info = dict(info, start_qpc_s=0.0, speed=1.0)
    json.dump({"t_base_qpc_s": 0.0, "events": events, "dsound": info, "lockstep": True},
              open(os.path.join(out, "events.json"), "w"), ensure_ascii=False, indent=1)
    for extra in ("", ".marks", ".progress"):
        if extra and os.path.exists(raw + extra):
            shutil.copy(raw + extra, os.path.join(out, "capture" + extra))
    if os.path.exists(raw):
        os.remove(raw)
    print("dsound:", info, flush=True)
    if fail or not events or events[-1][1] != "done":
        print("没有录完", flush=True)
        sys.exit(1)
    if info.get("underrun_events", 0) > 1:
        print("断音 %d 次（锁步下不该有）" % info["underrun_events"], flush=True)
        sys.exit(1)


# 时间都是「模拟里的秒」；机器慢（GitHub 的机器没显卡，画面只有 4–5 帧）时 QK_DS_SPEED 放慢播放指针，程序的模拟跟着慢，
# 这里的按键时长也按同样的比例放长（墙上时间 = 模拟时间 / 速度）
DEFAULT_PLAN = [
    ["wait", 3], ["shot"],
    ["mark", "ignition on"], ["tap", "A"], ["wait", 1],
    ["hold", "S", 3.0], ["mark", "idle"], ["wait", 12],
    ["mark", "W 0.1"], ["hold", "W", 6.0], ["wait", 4],
    ["mark", "R 1.0 (limiter)"], ["hold", "R", 3.0], ["wait", 5],
    ["mark", "dyno on + hold"], ["tap", "D"], ["tap", "H"], ["wait", 2],
    ["mark", "dyno speed up"], ["dyno_steps", 20], ["wait", 4],
    ["mark", "space + throttle 0.15 on dyno"], ["fine", 0.15, 8.0],
    ["mark", "W on dyno"], ["hold", "W", 6.0], ["wait", 3],
]



def patch_ir(script, root):
    """社区预设常引用社区版库里没有的冲击响应（M177 的 smooth_21 / 22、CC850 的 smooth_34：作者自己改了 impulse_responses.mr）。
    社区版遇到就「SCRIPT FAILED TO COMPILE … UNDEFINED MEMBER」、整段静音（2026-11-28 两台因此白录）。
    这里只改拷进社区版的那份：缺的 ir_lib.名字 换成和开源版录音时一模一样的定义（本仓库 es/sound-library/impulse_responses.mr），原脚本不动。"""
    import re
    src = open(script, encoding="utf-8", errors="replace").read().replace("\r\n", "\n")
    lib14 = open(os.path.join(root, "es", "sound-library", "impulse_responses.mr"), encoding="utf-8", errors="replace").read()
    have = set(re.findall(r"output\s+([A-Za-z_0-9]+)\s*:", lib14))
    ours = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "es", "sound-library", "impulse_responses.mr"),
                encoding="utf-8").read()
    defs = dict(re.findall(r"output\s+([A-Za-z_0-9]+)\s*:\s*(impulse_response\([^)]*\))", ours))
    for name in sorted(set(re.findall(r"ir_lib\.([A-Za-z_0-9]+)", src))):
        if name in have:
            continue
        if name not in defs:
            print(f"冲击响应 {name}：社区版和本仓库都没有定义，脚本会编译失败", flush=True)
            continue
        # 路径是从「写这个定义的文件」所在目录算的：写进脚本里就得用绝对路径（社区版的 wav 在 assets/sound-library/ 或 es/sound-library/）
        fn = re.search(r'filename:\s*"([^"]+)"', defs[name]).group(1)
        full = None
        for base in (("assets", "sound-library"), ("es", "sound-library")):
            c = os.path.join(root, *base, *fn.split("/"))
            if os.path.exists(c):
                full = os.path.abspath(c).replace("\\", "/")
                break
        if not full:
            print(f"冲击响应 {name}：社区版里找不到 {fn}，脚本会编译失败", flush=True)
            continue
        d = defs[name].replace('"' + fn + '"', '"' + full + '"')
        src = re.sub(r"ir_lib\." + name + r"\b", d, src)
        print(f"冲击响应 {name}：社区版库里没有，换成 {d}", flush=True)
    return src


def main():
    root, script, out = sys.argv[1], sys.argv[2], sys.argv[3]
    plan = json.load(open(sys.argv[4])) if len(sys.argv) > 4 and sys.argv[4] else DEFAULT_PLAN
    os.makedirs(os.path.join(out, "shots"), exist_ok=True)
    dst = os.path.join(root, "assets", "engines", "qk")
    os.makedirs(dst, exist_ok=True)
    text = patch_ir(script, root)
    # 高频噪声（= 图形版按住 B 调的 jitter）按真车校准过的值：record.json 的 capture_jitter（hf_noise_cal.py 算的）
    rj = os.path.join(os.path.dirname(os.path.abspath(script)), "record.json")
    jit = json.load(open(rj, encoding="utf-8")).get("capture_jitter") if os.path.exists(rj) else None
    if os.environ.get("QK_JITTER"):                 # push_opts 的 jitter：对比用的临时值，优先
        jit = float(os.environ["QK_JITTER"])
    if jit is not None:
        from script_patch import patch_jitter
        text = patch_jitter(text, jit)
        print(f"高频噪声 jitter = {jit}（record.json capture_jitter）")
    open(os.path.join(dst, os.path.basename(script)), "w", encoding="utf-8", newline="\n").write(text)
    with open(os.path.join(root, "bin", "session_info.tmp"), "w") as f:
        f.write("..\\assets\\engines\\qk\\" + os.path.basename(script))

    dll = os.environ.get("QK_DSOUND_DLL")
    if dll:
        shutil.copy(dll, os.path.join(root, "bin", "dsound.dll"))
    env = dict(os.environ)
    env["QK_DS_OUT"] = os.path.abspath(os.path.join(out, "capture.raw"))
    env.setdefault("QK_DS_SPEED", "1")
    t_base = time.perf_counter()
    events = []

    def ev(what):
        t = time.perf_counter() - t_base
        events.append([round(t, 3), what])
        print(f"{t:8.2f}s  {what}", flush=True)

    if os.environ.get("QK_LOCKSTEP") == "1":
        run_lockstep(root, env, out, plan)
        return

    if os.environ.get("QK_DIAG"):
        # 诊断：只启动、等 15 秒，看程序还活着没有（退出码）、截图
        proc = subprocess.Popen([os.path.join(root, "bin", "engine-sim-app.exe")], cwd=os.path.join(root, "bin"), env=env)
        for k in range(15):
            time.sleep(1)
            if proc.poll() is not None:
                break
        ImageGrab.grab().save(os.path.join(out, "diag.png"))
        code = proc.poll()
        print("DIAG alive" if code is None else "DIAG exited with code %d (0x%08X)" % (code, code & 0xffffffff), flush=True)
        for f in ("error_log.log", "log.txt"):
            pth = os.path.join(root, "bin", f)
            if os.path.exists(pth):
                print("----", f, "\n", open(pth, errors="replace").read()[-3000:], flush=True)
        if code is None:
            proc.kill()
        if os.path.exists(env["QK_DS_OUT"] + ".json"):
            print("dsound json:", open(env["QK_DS_OUT"] + ".json").read(), flush=True)
        return

    ev("launch")
    proc = subprocess.Popen([os.path.join(root, "bin", "engine-sim-app.exe")], cwd=os.path.join(root, "bin"), env=env)
    hwnd = None
    for _ in range(120):
        time.sleep(0.5)
        hwnd = find_window()
        if hwnd:
            break
    ev(f"window {hwnd}")
    time.sleep(6)
    focus(hwnd)

    shot_n = [0]
    stop_shots = [False]

    def shots():
        while not stop_shots[0]:
            try:
                ImageGrab.grab().save(os.path.join(out, "shots", "%03d_%06.1f.png" % (shot_n[0], time.perf_counter() - t_base)))
            except Exception as e:
                print("shot failed", e, flush=True)
            shot_n[0] += 1
            time.sleep(2.0 / float(env.get("QK_DS_SPEED", "1")))

    threading.Thread(target=shots, daemon=True).start()

    speed = float(env.get("QK_DS_SPEED", "1"))
    k = 1.0 / speed
    dyno_state, fine_state = {}, {"t": 0.0}
    for step in plan:
        op = step[0]
        focus(hwnd)
        if op == "wait":
            time.sleep(step[1] * k)
        elif op == "mark":
            ev(step[1])
        elif op == "shot":
            pass
        elif op == "tap":
            key(step[1]); time.sleep(0.08); key(step[1], up=True); ev("tap " + step[1]); time.sleep(0.3)
        elif op == "hold":
            ev("hold " + step[1]); key(step[1])
            t_end = time.time() + step[2] * k
            while time.time() < t_end:
                time.sleep(0.05)
            key(step[1], up=True); ev("release " + step[1])
        elif op == "dyno_steps":
            # G 按住 + 滚轮：每一下 ± dyno_hold_step
            key("G"); time.sleep(0.1)
            for _ in range(abs(step[1])):
                wheel(120 if step[1] > 0 else -120); time.sleep(0.06)
            key("G", up=True); ev(f"dyno steps {step[1]}")
        elif op == "dyno_set":
            # 测功机定速：社区版只能 G + 滚轮一格 ±100 转（dyno_hold_step），范围 1000 转 … redline；先压到最低再往上数
            want = int(step[1])
            if dyno_state.get("rpm") is None:
                key("G"); time.sleep(0.1)
                for _ in range(120):
                    wheel(-120); time.sleep(0.03)
                key("G", up=True)
                dyno_state["rpm"] = 1000
            n = (want - dyno_state["rpm"]) // 100
            if n:
                key("G"); time.sleep(0.1)
                for _ in range(abs(n)):
                    wheel(120 if n > 0 else -120); time.sleep(0.03)
                key("G", up=True)
                dyno_state["rpm"] += n * 100
            ev(f"dyno {dyno_state['rpm']}")
        elif op == "fine_on":
            key("SPACE"); fine_state["t"] = 0.0; time.sleep(0.1); ev("fine on")
        elif op == "fine_off":
            key("SPACE", up=True); ev("fine off")
        elif op == "fine_set":
            # 空格一直按着；滚轮 1 个单位 = 0.0001 油门（社区版 speed control）
            units = int(round((step[1] - fine_state["t"]) / 0.0001))
            if units:
                wheel(units)
            fine_state["t"] += units * 0.0001
            ev(f"throttle {fine_state['t']:.4f}")
        elif op == "seg":
            # ["seg", 名字, 稳定秒数, 录的秒数]：等稳定，再标出要剪的那一段
            time.sleep(step[2] * k)
            ev("seg_start " + step[1])
            time.sleep(step[3] * k)
            ev("seg_end " + step[1])
        elif op == "fine":
            # 空格按住 = 细调模式（松开空格油门就回 0）；滚轮 1 个单位 = 0.0001
            target, secs = step[1], step[2]
            key("SPACE"); time.sleep(0.1)
            wheel(int(round(target / 0.0001))); ev(f"fine throttle {target}")
            t_end = time.time() + secs * k
            while time.time() < t_end:
                time.sleep(0.05)
            key("SPACE", up=True); ev("release SPACE")

    ev("done")
    stop_shots[0] = True
    time.sleep(1)
    focus(hwnd)
    key("ESC"); time.sleep(0.1); key("ESC", up=True)       # 正常退出：缓冲区 Release，文件收尾
    try:
        proc.wait(timeout=15)
    except subprocess.TimeoutExpired:
        proc.kill()
    raw = env["QK_DS_OUT"]
    info = raw_to_wav(raw, raw + ".json", os.path.join(out, "capture.wav")) if os.path.exists(raw + ".json") else {}
    if os.path.exists(raw):
        os.remove(raw)
    json.dump({"t_base_qpc_s": t_base, "events": events, "dsound": info}, open(os.path.join(out, "events.json"), "w"), ensure_ascii=False, indent=1)
    print("dsound:", info, flush=True)


if __name__ == "__main__":
    main()
