#!/usr/bin/env python3
"""把录好的车型（out/<key>/）打成晴空 r313 的「声浪资源包」目录（之后用晴空的 pack.py 出 zip + SQL）。

用法：python3 tools/es-record/make_res_packs.py 输出目录 [版本号]
分包（所有者 2026-11-25 定）：雷克萨斯 LFA 留在仪表盘包里；另外 8 款按巡航转速分两个包。
每个资源包：manifest.json（provides engine，meta.engine = {api, cars: {key: {name, cylinders, layout, idle, limiter, cruise}}}）、
thumb.webp、<key>/engine.lua + <key>/*.flac、licenses/。仪表盘用 r:require("<key>/engine")、r:path("<key>/文件")。
"""
import json, os, re, shutil, sys
from PIL import Image, ImageDraw, ImageFont

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
NAMES = dict(emira='路特斯 Emira V6', m177='奔驰 M177 V8', cc850='柯尼塞格 CC850 V8', f1v12='法拉利 F1 V12', g63v12='奔驰 G63 V12',
             ae86='丰田 AE86 4A-GZE', boxer4='水平对置 4 缸 VVL', v6imp='改进版 60° V6', lfa='雷克萨斯 LFA V10')
SETS = {
    'engine_set_low': ('声浪包·低转巡航', ['g63v12', 'm177', 'emira', 'v6imp'], '巡航转速低（约 1700–2900 转起）的四款：大排量 V12 / V8 和两台 V6'),
    'engine_set_high': ('声浪包·高转巡航', ['ae86', 'cc850', 'boxer4', 'f1v12'], '巡航转速高（约 3000 转以上）的四款：高转四缸、超跑 V8、F1 V12'),
}
FONT = '/usr/share/fonts/opentype/noto/NotoSansCJK-%s.ttc'


def main():
    out = sys.argv[1]
    ver = int(sys.argv[2]) if len(sys.argv) > 2 else 1
    for pid, (title, keys, desc) in SETS.items():
        d = os.path.join(out, pid)
        shutil.rmtree(d, ignore_errors=True)
        os.makedirs(os.path.join(d, 'licenses'))
        cars, lic = {}, ['声浪素材由 engine-sim（MIT，github.com/ange-yaghi/engine-sim）按晴空的规则离线录制（engine-sim-qk 仓库）。', '']
        for k in keys:
            src = os.path.join(ROOT, 'out', k)
            os.makedirs(os.path.join(d, k))
            for f in os.listdir(src):
                if f.endswith('.flac') or f == 'engine.lua':
                    shutil.copy(os.path.join(src, f), os.path.join(d, k, f))
            rj = json.load(open(os.path.join(ROOT, 'presets', k, 'record.json')))
            t = open(os.path.join(src, 'engine.lua')).read()
            num = lambda n: int(float(re.search(n + r' = ([0-9.]+)', t).group(1)))
            cars[k] = dict(name=NAMES[k], cylinders=rj['cylinders'], layout=rj['layout'], idle=num('idle'), limiter=num('limiter'), cruise=num('cruise'))
            lic += ['== %s (%s) ==' % (NAMES[k], k), open(os.path.join(ROOT, 'presets', k, 'README.md')).read().strip(), '']
        open(os.path.join(d, 'licenses', 'SOURCES.txt'), 'w').write('\n'.join(lic))
        shutil.copy(os.path.join(ROOT, 'LICENSE'), os.path.join(d, 'licenses', 'LICENSE_engine-sim.txt'))
        m = {"format": 1, "type": "resource", "id": pid, "name": title, "author": "晴空", "version": ver, "min_app": 313,
             "provides": ["engine"], "meta": {"engine": {"api": 1, "cars": cars}}, "thumb": "thumb.webp",
             "licenses": ["licenses/SOURCES.txt", "licenses/LICENSE_engine-sim.txt"],
             "description": "%s：%s。engine-sim 模拟、和图形版一致的分层声浪素材，给仪表盘等用到「声浪」的动画用（在动画的参数菜单「声浪」里选车型）。" % (desc, '、'.join(NAMES[k] for k in keys))}
        json.dump(m, open(os.path.join(d, 'manifest.json'), 'w'), ensure_ascii=False, indent=1)
        W, H = 640, 360
        im = Image.new('RGB', (W, H), (14, 16, 22))
        g = ImageDraw.Draw(im)
        for i in range(H):
            g.line([(0, i), (W, i)], fill=(14 + i // 24, 16 + i // 30, 26 + i // 14))
        fb, fr = ImageFont.truetype(FONT % 'Bold', 44), ImageFont.truetype(FONT % 'Regular', 26)
        g.text((36, 30), title, font=fb, fill=(240, 240, 240))
        g.rectangle([36, 96, 180, 100], fill=(255, 140, 40) if 'high' in pid else (90, 180, 255))
        for j, k in enumerate(keys):
            g.text((40, 126 + j * 52), '● ' + NAMES[k], font=fr, fill=(215, 220, 230))
        im.save(os.path.join(d, 'thumb.webp'), quality=90)
        print(pid, keys)


if __name__ == '__main__':
    main()
