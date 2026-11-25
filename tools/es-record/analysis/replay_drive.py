# 用车上的真实日志（50 Hz 加速度 + 车速）重放：vcar.stepDrive + enginesound.update + 车机 LayeredLoop 的混音，离线出声
import numpy as np,subprocess,re,sys,json
from scipy.io import wavfile
sr=44100; DT=0.02; BLK=882
def ld(f): return np.frombuffer(subprocess.run(['ffmpeg','-loglevel','error','-i',f,'-f','f32le','-ac','1','-'],capture_output=True).stdout,np.float32).astype(np.float64)
def lua_def(p):
    s=open(f'/home/claude/v8/engine/{p}/engine.lua').read()
    num=lambda k: float(re.search(k+r' = ([0-9.]+)',s).group(1))
    d=dict(idle=num('idle'),idleThrottle=num('idleThrottle'),limiter=num('limiter'),inertia=num('inertia'))
    d['levels']=[float(x) for x in re.search(r'levels = \{([^}]*)\}',s).group(1).split(',')]
    d['pedalMap']=[[float(y) for y in x.split(',')] for x in re.findall(r'\{([0-9.]+, [0-9]+, [0-9.]+)\}',re.search(r'pedalMap = \{(.*?)\}\},',s,re.S).group(1)+'}')]
    d['layers']=[(f,int(r),int(l)) for f,r,l in re.findall(r'file = "([^"]+)", rpm = (\d+), level = (\d+)',s)]
    tq=re.search(r'torque = \{(.*?)\n  \},',s,re.S).group(1)
    d['torque']=[[[float(a),float(b)] for a,b in re.findall(r'\{([0-9.]+), (-?[0-9.]+)\}',row)] for row in re.findall(r'\{(\{.*?\})\}',tq)]
    c=re.search(r'car = \{(.*)\}',s).group(1)
    car={k:float(v) for k,v in re.findall(r'(\w+) = ([0-9.]+)',re.sub(r'gears = \{[^}]*\}','',c))}
    car['gears']=[float(x) for x in re.search(r'gears = \{([^}]*)\}',c).group(1).split(',')]
    d['car']=car; return d
def interp(tab,x): return float(np.interp(x,[a for a,b in tab],[b for a,b in tab]))
def pedalPos(d,p):
    pm=d['pedalMap']; p=min(1,max(0,p))
    for a,b in zip(pm,pm[1:]):
        if p<=b[0]:
            f=(p-a[0])/max(1e-9,b[0]-a[0]); seg=int(a[1]); wA=a[2]; wB=b[2] if int(b[1])==seg else 1
            return seg+1, wA+(wB-wA)*f
    return len(d['levels'])-1,1
def torque(d,rpm,p):
    lo,w=pedalPos(d,p); ta=interp(d['torque'][lo-1],rpm); tb=interp(d['torque'][min(len(d['levels']),lo+1)-1],rpm); return ta+(tb-ta)*w
class Car:
    def __init__(s,d,variant):
        s.d=d;s.c=d['car'];s.rpm=d['idle'];s.gear=0;s.pedal=0;s.pin=0;s.v=0;s.shiftT=0;s.hold=0;s.stopT=0;s.mode='off';s.deepT=0;s.var=variant
    def wr(s,v,g): return v/s.c['tireR']*60/(2*np.pi)*s.c['gears'][g-1]*s.c['final']
    def shift(s,g): s.gearFrom=s.gear; s.gear=g; s.shiftT=s.c['shift']; s.hold=1.0 if g>s.gearFrom else 0.6
    def autoShift(s,dt):
        d,c=s.d,s.c; s.hold-=dt
        if s.gear<1 or s.shiftT>0 or s.hold>0: return
        p=s.pin; span=d['limiter']-d['idle']
        low=d['idle']+(0.3 if s.var in ('now','lift') else 0.45)*span
        upAt=low+(d['limiter']*0.96-low)*np.clip((p-0.1)/0.5,0,1)**1.2
        r=s.wr(s.v,s.gear)
        s.deepT=s.deepT+dt if p>0.9 else 0
        if s.gear<len(c['gears']) and r>upAt: s.shift(s.gear+1)
        elif s.gear>1:
            lower=s.wr(s.v,s.gear-1)
            want=p>0.35 and r<d['idle']+0.17*span+0.42*span*(p-0.35) and lower<upAt*0.85
            floor=d['idle']*1.6 if s.var in ('now','lift') else d['idle']+0.25*span
            if (r<floor and lower<upAt*0.95) or r<d['idle']*1.6 or want or (s.deepT>0.3 and r<d['limiter']*0.6 and lower<d['limiter']*0.8):
                s.shift(s.gear-1); s.deepT=0
    def rpmInGear(s):
        d=s.d; w=s.wr(s.v,s.gear)
        if s.gear==1:
            launch=d['idle']+0.33*(d['limiter']-d['idle'])*np.clip(s.pin*2.5,0,1)
            if w<launch: return w+(launch-w)*np.clip(1-s.v/6,0,1)
        return max(w,d['idle']*0.95)
    def smooth(s,t,dt):
        tau=0.03 if t>s.pin else 0.08; s.pin+=(t-s.pin)*min(1,dt/tau)
    def step(s,dt,v,a):
        d,c=s.d,s.c; s.v=v
        if s.shiftT>0: s.shiftT-=dt
        s.stopT = s.stopT+dt if (v<0.3 and abs(a)<0.03) else 0
        if s.stopT>1: s.gear=0; s.smooth(0,dt); s.pedal=0; s.mode='off'; s.rpm=d['idle']; return
        if s.gear==0: s.gear=1
        s.autoShift(dt); r=s.rpmInGear()
        F=c['mass']*a*9.81+((c['roll']+0.5*1.2*c['cd']*c['area']*v*v) if v>0.5 else 0)
        s.aS=getattr(s,'aS',a)+(a-getattr(s,'aS',a))*min(1,dt/0.3)
        if s.var!='now' and a<0 and s.aS>-0.08:      # 轻微减速（滑行、跟车微调）：按「巡航」算，不掉到拖转那档
            a=0; F=((c['roll']+0.5*1.2*c['cd']*c['area']*v*v) if v>0.5 else 0)
        T=F*c['tireR']/(c['gears'][s.gear-1]*c['final']*0.9); p=0
        if a>-0.03:
            for i in range(101):
                p=i/100
                if torque(d,r,p)>=T: break
        s.smooth(p,dt)
        if s.shiftT>0: s.pedal=0; s.rpm+=(r-s.rpm)*min(1,dt/(c['shift']*0.4))
        else: s.pedal=s.pin; s.rpm+=(r-s.rpm)*min(1,dt/0.05)
        s.mode='run'
class Sound:
    def __init__(s,p,d):
        s.d=d; base=f'/home/claude/v8/engine/{p}/'
        s.L=[[] for _ in d['levels']]
        for f,r,l in d['layers']: s.L[l-1].append([r,ld(base+f),0.0,0.0])   # rpm, data, pos, wPrev
        for L in s.L: L.sort(key=lambda x:x[0])
        s.g=[0.0]*len(d['levels']); s.rpm=d['idle']; s.out=0.0
    def block(s,rpm,pedal,mode):
        e=np.exp(-DT/0.025); tgt=[0.0]*len(s.g)
        if mode=='run':
            lo,w=pedalPos(s.d,pedal); tgt[lo-1]=np.cos(w*np.pi/2)
            if lo<len(tgt): tgt[lo]=np.sin(w*np.pi/2)
        g0=list(s.g); s.g=[t+(g-t)*e for g,t in zip(s.g,tgt)]
        o0=s.out; s.out=(1 if mode!='off' else 0)+(s.out-(1 if mode!='off' else 0))*np.exp(-DT/(0.08 if mode!='off' else 0.6))
        s.rpm=rpm+(s.rpm-rpm)*np.exp(-DT/0.012)
        y=np.zeros(BLK); ramp=(np.arange(BLK)+1)/BLK
        for li,L in enumerate(s.L):
            gl=g0[li]+(s.g[li]-g0[li])*ramp
            rs=[x[0] for x in L]; v=s.rpm
            hi=np.searchsorted(rs,v); lo=max(0,hi-1); hi=min(hi,len(rs)-1)
            if rs[lo]>v: hi=lo
            t=0 if hi==lo else (v-rs[lo])/(rs[hi]-rs[lo])
            ws={}
            if hi==lo: ws[lo]=1
            else: ws[lo]=np.cos(t*np.pi/2); ws[hi]=np.sin(t*np.pi/2)
            for k,ly in enumerate(L):
                w1=ws.get(k,0)*1.0; w0=ly[3]
                if w0<1e-5 and w1<1e-5: ly[3]=w1; continue
                data=ly[1]; r=min(8,max(0.0625,v/ly[0]))
                pos=ly[2]+r*np.arange(BLK); idx=pos%len(data)
                i0=np.floor(idx).astype(int); fr=idx-i0; smp=data[i0]*(1-fr)+data[(i0+1)%len(data)]*fr
                y+=smp*(w0+(w1-w0)*ramp)*gl
                ly[2]=(ly[2]+r*BLK)%len(data); ly[3]=w1
        return y*(o0+(s.out-o0)*ramp)*0.944
if __name__=='__main__':
    p,var,t0,dur=sys.argv[1],sys.argv[2],float(sys.argv[3]),float(sys.argv[4])
    D=np.load('/tmp/log/cr.npy'); t,g,v=D[:,0],D[:,1],D[:,2]
    # 车机给的加速度按 0.05 s 低通近似
    gl=np.empty_like(g); s_=g[0]
    for i,x in enumerate(g): s_+=(x-s_)*0.4; gl[i]=s_
    d=lua_def(p); car=Car(d,var); snd=Sound(p,d)
    # 先空跑 20 秒让挡位就位
    out=[];log=[]
    for i in np.where((t>=t0-20)&(t<t0+dur))[0]:
        car.step(DT,v[i]/3.6,gl[i])
        if t[i]>=t0:
            out.append(snd.block(car.rpm,car.pedal,car.mode)); log.append((t[i]-t0,v[i],gl[i],car.gear,car.rpm,car.pedal,torque(d,car.rpm,car.pedal)))
        else: snd.block(car.rpm,car.pedal,car.mode)
    y=np.concatenate(out); y=np.clip(np.round(y*32767),-32768,32767).astype(np.int16)
    wavfile.write(f'{p}_{var}.wav',sr,y)
    L=np.array(log); m=(L[:,1]>38)&(L[:,1]<62)
    print(f'   拖转（发动机扭矩<0，没在烧）的时间 {(L[m,6]<0).mean()*100:.0f}%')
    print(f'{p} {var}: 40-60 km/h 时 转速 10/50/90% = {np.percentile(L[m,4],[10,50,90]).astype(int)}  挡位 {np.unique(L[m,3].astype(int),return_counts=True)[0]}  油门中位 {np.median(L[m,5]):.2f}')
    np.save(f'{p}_{var}_log.npy',L)
