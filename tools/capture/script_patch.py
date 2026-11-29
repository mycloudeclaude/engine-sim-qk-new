"""录音前改脚本副本用的小函数（Linux 上也能 import，community_capture 只能在 Windows 上跑）"""
import re


def patch_jitter(text, value):
    """把脚本里 engine(...) 的 jitter（= 图形版按住 B 调的「高频噪声」）改成 value；
    没写 jitter 的脚本（用默认 0.5）在 name: 那一行后面补一行。返回改好的文本。"""
    v = "%g" % float(value)
    new, n = re.subn(r"(\bjitter\s*:\s*)[^,\n)]+", lambda m: m.group(1) + v, text, count=1)
    if n == 0:
        new, n = re.subn(r"(\bengine\s+\w+\s*\(\s*\n(\s*)name\s*:[^\n]*\n)", lambda m: m.group(1) + m.group(2) + "jitter: " + v + ",\n", text, count=1)
    if n == 0:
        raise SystemExit("脚本里找不到 engine(...) 的 jitter / name，没法改高频噪声")
    return new
