# 分析脚本（2026-11-24 定油门档位 / 转速间隔 / pedal_map 用）。录音目录写死在 /tmp/st/{thr,rpm}，用前改路径：
#   thr：es-record 引擎.mr layers /tmp/st/thr --rpm 1500,3000,5000 --thr 0,0.05,0.1,0.15,0.2,0.3,0.4,0.5,0.6,0.7,0.85,1 --secs 2 --settle 1.5 --leveler
#   rpm：es-record 引擎.mr layers /tmp/st/rpm --rpm (2000 起每 2.5%) --thr 1,0 --secs 2 --settle 1.2 --leveler
import numpy as np,csv,itertools
from scipy.io import wavfile
def bands(n=6):
    e=[40*2**(k/n) for k in range(0,int(n*np.log2(10000/40))+1)]; return np.array(e)
E_=bands()
def P(f,scale=1.0):
    sr,x=wavfile.read(f); x=x.astype(float); N=8192; acc=0; c=0
    for i in range(0,len(x)-N,N//2): acc=acc+np.abs(np.fft.rfft(x[i:i+N]*np.hanning(N)))**2; c+=1
    fr=np.fft.rfftfreq(N,1/sr)*scale   # 变调：频率整体乘 scale
    return np.array([acc[(fr>=a)&(fr<b)].sum()/c*(1/scale) for a,b in zip(E_[:-1],E_[1:])])+1e-12
def db(p): return 10*np.log10(p)
def dist(pa,pb):  # 1/6 倍频程各带的 dB 差的均方根（按带能量加权，忽略比最响带低 40 dB 的带）
    da,dbb=db(pa),db(pb); m=(da>da.max()-40)|(dbb>dbb.max()-40)
    return float(np.sqrt(np.mean((da[m]-dbb[m])**2)))
# ---- 油门
rows=list(csv.DictReader(open('/tmp/st/thr/layers.csv')))
for rpm in sorted(set(int(float(r['target_rpm'])) for r in rows)):
    R={float(r['throttle']):P('/tmp/st/thr/'+r['file']) for r in rows if int(float(r['target_rpm']))==rpm}
    T=sorted(R)
    print(f'\n转速 {rpm}：相邻油门档的差（dB）', ' '.join(f'{a:.2f}→{b:.2f}:{dist(R[a],R[b]):.1f}' for a,b in zip(T,T[1:])))
    print('   各档响度', ' '.join(f'{t:.2f}:{db(R[t].sum()):.1f}' for t in T))
    best={}
    for k in (2,3,4):
        res=[]
        for mid in itertools.combinations(T[1:-1],k-2):
            L=[T[0],*mid,T[-1]]; worst=0
            for t in T:
                if t in L: continue
                a=max(l for l in L if l<t); b=min(l for l in L if l>t)
                e=min(dist(np.cos(w*np.pi/2)**2*R[a]+np.sin(w*np.pi/2)**2*R[b],R[t]) for w in np.linspace(0,1,41))
                worst=max(worst,e)
            res.append((worst,L))
        res.sort(); print(f'   {k} 档最好：', [ (round(w,2),L) for w,L in res[:3]])
# ---- 5、6 档
for rpm in sorted(set(int(float(r['target_rpm'])) for r in rows)):
    R={float(r['throttle']):P('/tmp/st/thr/'+r['file']) for r in rows if int(float(r['target_rpm']))==rpm}
    T=sorted(R)
    for k in (5,6):
        res=[]
        for mid in itertools.combinations(T[1:-1],k-2):
            L=[T[0],*mid,T[-1]]; worst=0
            for t in T:
                if t in L: continue
                a=max(l for l in L if l<t); b=min(l for l in L if l>t)
                worst=max(worst,min(dist(np.cos(w*np.pi/2)**2*R[a]+np.sin(w*np.pi/2)**2*R[b],R[t]) for w in np.linspace(0,1,21)))
            res.append((worst,L))
        res.sort(); print(rpm,f'{k} 档最好：', [ (round(w,2),L) for w,L in res[:2]])
