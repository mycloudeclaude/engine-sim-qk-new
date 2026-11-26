#!/usr/bin/env python3
"""在 Windows（GitHub Actions 的 windows 机器）上自动操作 engine-sim 社区版 0.1.14a 并内录它的声音。

试验版（所有者 2026-11-26：「试试 github 的 windows 自动化能不能不卡顿不爆音」）：
  1. 把要录的脚本放进 assets/engines/qk/，写进 bin/session_info.tmp（社区版启动时载入上次的引擎）；
  2. 启动 exe，模拟按键（S 起动机、Q/W/E/R 油门、空格 + 滚轮细调油门、D 测功机、H 定速、G + 滚轮测功机转速）；
  3. 内录：bin 里放我们的假 dsound.dll（tools/capture/dsound_proxy），程序写给 DirectSound 的声音按播放指针原样存文件，
     不需要声卡、不经过 Windows 混音器、不重采样；播放指针追上程序没写的地方 = 断音，记在 capture.json 里；
  4. 每 2 秒截一张图（看转速、FPS、缓冲），记下每个动作的时刻。

用法：python community_capture.py 社区版目录 脚本.mr 输出目录 [计划.json]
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


def main():
    root, script, out = sys.argv[1], sys.argv[2], sys.argv[3]
    plan = json.load(open(sys.argv[4])) if len(sys.argv) > 4 and sys.argv[4] else DEFAULT_PLAN
    os.makedirs(os.path.join(out, "shots"), exist_ok=True)
    dst = os.path.join(root, "assets", "engines", "qk")
    os.makedirs(dst, exist_ok=True)
    shutil.copy(script, os.path.join(dst, os.path.basename(script)))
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
