# 分析脚本（2026-11-24 定油门档位 / 转速间隔 / pedal_map 用）。录音目录写死在 /tmp/st/{thr,rpm}，用前改路径：
#   thr：es-record 引擎.mr layers /tmp/st/thr --rpm 1500,3000,5000 --thr 0,0.05,0.1,0.15,0.2,0.3,0.4,0.5,0.6,0.7,0.85,1 --secs 2 --settle 1.5 --leveler
#   rpm：es-record 引擎.mr layers /tmp/st/rpm --rpm (2000 起每 2.5%) --thr 1,0 --secs 2 --settle 1.2 --leveler
import numpy as np,csv,sys
sys.argv=['x']; exec(open(__file__.replace('rpm_spacing','throttle_levels').replace('pedal_map','throttle_levels')).read().split('# ---- 油门')[0])
rows=list(csv.DictReader(open('/tmp/st/rpm/layers.csv')))
for thr in (1.0,0.0):
    rs=sorted((float(r['target_rpm']),r['file']) for r in rows if float(r['throttle'])==thr)
    print('油门',thr)
    for step in (1,2,4,6,8,10):   # 相邻层的间隔 = 1.025^(2*step)；中点 = 隔 step 格
        q=1.025**(2*step); errs=[]
        for i in range(0,len(rs)-2*step):
            r0,f0=rs[i]; rm,fm=rs[i+step]; r1,f1=rs[i+2*step]
            pa=P('/tmp/st/rpm/'+f0,rm/r0); pb=P('/tmp/st/rpm/'+f1,rm/r1); real=P('/tmp/st/rpm/'+fm)
            errs.append(dist(0.5*pa+0.5*pb,real))
        print(f'  层间隔 {100*(q-1):4.0f}%：中点误差 平均 {np.mean(errs):.2f} 最大 {np.max(errs):.2f} dB')
