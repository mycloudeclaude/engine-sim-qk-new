# 分析脚本（2026-11-24 定油门档位 / 转速间隔 / pedal_map 用）。录音目录写死在 /tmp/st/{thr,rpm}，用前改路径：
#   thr：es-record 引擎.mr layers /tmp/st/thr --rpm 1500,3000,5000 --thr 0,0.05,0.1,0.15,0.2,0.3,0.4,0.5,0.6,0.7,0.85,1 --secs 2 --settle 1.5 --leveler
#   rpm：es-record 引擎.mr layers /tmp/st/rpm --rpm (2000 起每 2.5%) --thr 1,0 --secs 2 --settle 1.2 --leveler
import numpy as np,csv
exec(open(__file__.replace('rpm_spacing','throttle_levels').replace('pedal_map','throttle_levels')).read().split('# ---- 油门')[0])
rows=list(csv.DictReader(open('/tmp/st/thr/layers.csv')))
res={}
for rpm in (1500,3000,5000):
    R={float(r['throttle']):P('/tmp/st/thr/'+r['file']) for r in rows if int(float(r['target_rpm']))==rpm}
    for t in sorted(R):
        if t in (0,0.1,1): continue
        a,b=(0,0.1) if t<0.1 else (0.1,1)
        ws=np.linspace(0,1,51); e=[dist(np.cos(w*np.pi/2)**2*R[a]+np.sin(w*np.pi/2)**2*R[b],R[t]) for w in ws]
        res.setdefault(t,[]).append((ws[int(np.argmin(e))],min(e)))
for t in sorted(res): print(t,[(round(w,2),round(e,1)) for w,e in res[t]], '平均 w',round(np.mean([w for w,_ in res[t]]),2))
