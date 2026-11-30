#!/usr/bin/env python3
"""把录好的车型（out/<key>/）打成晴空 r313 的「声浪资源包」目录（之后用晴空的 pack.py 出 zip + SQL）。

用法：python3 tools/es-record/make_res_packs.py 输出目录 [版本号] [仪表盘目录] [--only 包id,包id]
分包（所有者 2026-11-25 定）：雷克萨斯 LFA 留在仪表盘包里；另外 8 款按巡航转速分两个包。
每个资源包：manifest.json（provides engine，meta.engine = {api, cars: {key: {name, cylinders, layout, idle, limiter, cruise}}}）、
thumb.webp、<key>/engine.lua + <key>/*.flac、licenses/。仪表盘用 r:require("<key>/engine")、r:path("<key>/文件")。
"""
import json, os, re, shutil, sys
from PIL import Image, ImageDraw, ImageFont

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
NAMES = dict(emira='路特斯 Emira V6', m177='奔驰 M177 V8', cc850='柯尼塞格 CC850 V8', f1v12='法拉利 F1 V12（赛车）', g63v12='奔驰 G63 V12',
             ae86='丰田 AE86 4A-GZE', boxer4='斯巴鲁 FA24 水平对置4缸 竞技版', v6imp='福特 GT 3.5 V6', lfa='雷克萨斯 LFA V10', f136e='法拉利 F430 V8')
SETS = {
    'engine_set_low': ('声浪包·低转巡航', ['emira', 'f136e', 'lfa', 'v6imp'], '巡航转速低（约 2200–3100 转起）的四款：法拉利 V8、雷克萨斯 V10 和两台 V6。全部是社区版 engine-sim 0.1.14a 内录（和图形版一样的物理），带音色校准'),
    'engine_set_high': ('声浪包·高转巡航', ['ae86', 'cc850', 'boxer4', 'f1v12'], '巡航转速高（约 3000 转以上）的四款：高转四缸、超跑 V8、F1 V12。全部是社区版 engine-sim 0.1.14a 内录（和图形版一样的物理），带音色校准'),
    # 所有者 2026-11-28：单独一个 F430，带音色校准（消音器 / 高频 / 低音，tone_cal.py），上车对比改善了没有
    # 所有者 2026-11-29：沙沙声全去掉少了真实感，5 台重录的按脚本原值的 50% 再录一版单独打包，上车对比（素材在 out/<key>_hf50）
    'engine_hf50': ('声浪包·高频噪声 50% 对比', ['f136e', 'ae86', 'cc850', 'boxer4', 'f1v12'], '对比用：高频噪声（图形版按 B 调的 high freq. noise）是脚本原值的 50%%（正式包里是按真车校准的值），其他和正式包一样。社区版 engine-sim 0.1.14a 内录', dict(src='_hf50', name='（高频 50%）', accent=(80, 210, 120))),
    'engine_f430': ('法拉利 F430 声浪（音色校准试听）', ['f136e'], '社区版 engine-sim 0.1.14a 内录（和图形版一样的物理：怠速约 915 转、着车后冲高回落）；带按真车排气录音算的音色校准（模拟消音器、高频校准、低音），要仪表盘 v28 以上才用得上这些开关'),
}
FONT = '/usr/share/fonts/opentype/noto/NotoSansCJK-%s.ttc'


LAYOUT = dict(front='前置', mid='中置', rear='后置')
KIND = dict(emira='V6', m177='V8 双涡轮', cc850='V8 双涡轮', f1v12='V12', g63v12='V12', ae86='直列 4 缸', boxer4='水平对置 4 缸 VVL', v6imp='60° V6', lfa='V10', f136e='V8 平面曲轴')


def car_thumb(path, key, info, accent):
    """菜单格子用的 16:9 缩略图：车名 + 发动机 + 怠速 / 断油 / 巡航转速"""
    W, H = 480, 270
    im = Image.new('RGB', (W, H), (12, 14, 20))
    g = ImageDraw.Draw(im)
    for i in range(H):
        g.line([(0, i), (W, i)], fill=(12 + i // 20, 14 + i // 26, 22 + i // 11))
    # 转速表的一段弧（装饰）：从怠速到断油，巡航那段高亮
    import math
    cx, cy, R = W - 92, H - 70, 150
    for a in range(200, 341, 2):
        t = math.radians(a)
        g.line([(cx + R * math.cos(t), cy + R * math.sin(t)), (cx + (R - 10) * math.cos(t), cy + (R - 10) * math.sin(t))], fill=(60, 66, 80), width=2)
    lim = info['limiter']
    lo, hi = info['cruise'] / lim, min(1, info['cruise'] * 1.35 / lim)
    for a in range(int(200 + 140 * lo), int(200 + 140 * hi) + 1, 2):
        t = math.radians(a)
        g.line([(cx + R * math.cos(t), cy + R * math.sin(t)), (cx + (R - 14) * math.cos(t), cy + (R - 14) * math.sin(t))], fill=accent, width=3)
    fb, fm, fs = (ImageFont.truetype(FONT % 'Bold', 38), ImageFont.truetype(FONT % 'Regular', 24), ImageFont.truetype(FONT % 'Regular', 18))
    name = info['name']
    sz = 38                                      # 名字长的缩小字号，别画出格子（例如「斯巴鲁 FA24 水平对置4缸 竞技版」）
    while sz > 22 and g.textlength(name, font=fb) > W - 52:
        sz -= 2
        fb = ImageFont.truetype(FONT % 'Bold', sz)
    g.text((26, 24 + (38 - sz) // 2), name, font=fb, fill=(242, 242, 242))
    g.rectangle([26, 78, 110, 81], fill=accent)
    g.text((26, 100), '%s · %s' % (KIND.get(key, ''), LAYOUT.get(info['layout'], '')), font=fm, fill=(210, 215, 225))
    g.text((26, 200), '怠速 %d  断油 %d  巡航 %d 转起' % (info['idle'], info['limiter'], info['cruise']), font=fs, fill=(160, 168, 182))
    im.save(path, quality=90)


def car_info(k, src):
    rj = json.load(open(os.path.join(ROOT, 'presets', k, 'record.json')))
    t = open(os.path.join(src, 'engine.lua')).read()
    num = lambda n: int(float(re.search(n + r' = ([0-9.]+)', t).group(1)))
    return dict(name=NAMES[k], cylinders=rj['cylinders'], layout=rj['layout'], idle=num('idle'), limiter=num('limiter'), cruise=num('cruise'))


def main():
    only = None
    if '--only' in sys.argv:
        i = sys.argv.index('--only')
        only = sys.argv[i + 1].split(',')
        del sys.argv[i:i + 2]
    out = sys.argv[1]
    ver = int(sys.argv[2]) if len(sys.argv) > 2 else 2
    for pid, spec in SETS.items():
        title, keys, desc = spec[:3]
        opt = spec[3] if len(spec) > 3 else {}
        if only and pid not in only:
            continue
        accent = opt.get('accent') or ((255, 140, 40) if 'high' in pid else ((230, 40, 40) if 'f430' in pid else (90, 180, 255)))
        d = os.path.join(out, pid)
        shutil.rmtree(d, ignore_errors=True)
        os.makedirs(os.path.join(d, 'licenses'))
        items, lic = [], ['声浪素材由 engine-sim（MIT，github.com/ange-yaghi/engine-sim）按晴空的规则离线录制（engine-sim-qk 仓库）。', '']
        for k in keys:
            src = os.path.join(ROOT, 'out', k + opt.get('src', ''))
            os.makedirs(os.path.join(d, k))
            # 只拷 engine.lua 用到的素材（out/<id> 里可能留着旧的开源版文件，转速格子不一样，名字不重）
            lua = open(os.path.join(src, 'engine.lua'), encoding='utf-8').read()
            used = sorted(set(re.findall(r'[A-Za-z0-9_]+\.flac', lua)))
            for f in used + ['engine.lua']:
                shutil.copy(os.path.join(src, f), os.path.join(d, k, f))
            info = car_info(k, src)
            if pid == 'engine_f430':
                info['name'] = NAMES[k] + '（校准）'
            if opt.get('name'):
                info['name'] = NAMES[k] + opt['name']
            car_thumb(os.path.join(d, k, 'thumb.webp'), k, info, accent)
            meta = {kk: info[kk] for kk in ('cylinders', 'layout', 'idle', 'limiter', 'cruise')}
            meta['api'] = 1
            nm = NAMES[k] + ('（校准）' if pid == 'engine_f430' else opt.get('name', ''))      # 和正式包里那台分得清
            items.append({"id": k, "name": nm, "thumb": k + "/thumb.webp", "entry": k + "/engine.lua", "meta": meta})
            lic += ['== %s (%s) ==' % (NAMES[k], k), open(os.path.join(ROOT, 'presets', k, 'README.md')).read().strip(), '']
        open(os.path.join(d, 'licenses', 'SOURCES.txt'), 'w').write('\n'.join(lic))
        shutil.copy(os.path.join(ROOT, 'LICENSE'), os.path.join(d, 'licenses', 'LICENSE_engine-sim.txt'))
        m = {"format": 1, "type": "resource", "id": pid, "name": title, "author": "晴空", "version": ver, "min_app": 314,
             "provides": ["engine"], "items": {"engine": items}, "thumb": "thumb.webp",
             "licenses": ["licenses/SOURCES.txt", "licenses/LICENSE_engine-sim.txt"],
             "description": "包含 %d 款声浪：%s。%s。engine-sim 模拟、和图形版一致的分层声浪素材；装好以后在仪表盘等动画的参数菜单「声浪」里一款一格选。" % (len(keys), '、'.join(NAMES[k] for k in keys), desc)}
        json.dump(m, open(os.path.join(d, 'manifest.json'), 'w'), ensure_ascii=False, indent=1)
        W, H = 640, 360
        im = Image.new('RGB', (W, H), (14, 16, 22))
        g = ImageDraw.Draw(im)
        for i in range(H):
            g.line([(0, i), (W, i)], fill=(14 + i // 24, 16 + i // 30, 26 + i // 14))
        fb, fr = ImageFont.truetype(FONT % 'Bold', 44), ImageFont.truetype(FONT % 'Regular', 26)
        g.text((36, 30), title, font=fb, fill=(240, 240, 240))
        g.rectangle([36, 96, 180, 100], fill=accent)
        # 超过 4 款分两列（所有者 2026-11-28：低转包 5 款封面只显示了 4 款，第 5 款画到图外面去了）
        cols = 1 if len(keys) <= 4 else 2
        rows = -(-len(keys) // cols)
        step = min(52, (H - 30 - 126) // max(rows, 1))
        fr2 = fr if cols == 1 else ImageFont.truetype(FONT % 'Regular', 23)
        for j, k in enumerate(keys):
            cx, cy = 40 + (j // rows) * 290, 126 + (j % rows) * step
            g.text((cx, cy), '● ' + NAMES[k], font=fr2, fill=(215, 220, 230))
        im.save(os.path.join(d, 'thumb.webp'), quality=90)
        print(pid, keys)
    # 仪表盘自带的 LFA：缩略图 + 自带项（打印出来给 manifest 用）
    if len(sys.argv) > 3:
        dash = sys.argv[3]
        info = car_info('lfa', os.path.join(ROOT, 'out', 'lfa'))
        car_thumb(os.path.join(dash, 'engine', 'lfa', 'thumb.webp'), 'lfa', info, (230, 60, 60))
        meta = {kk: info[kk] for kk in ('cylinders', 'layout', 'idle', 'limiter', 'cruise')}
        meta['api'] = 1
        print(json.dumps({"id": "lfa", "name": NAMES['lfa'], "thumb": "engine/lfa/thumb.webp", "entry": "engine/lfa/engine.lua", "meta": meta}, ensure_ascii=False))


if __name__ == '__main__':
    main()
