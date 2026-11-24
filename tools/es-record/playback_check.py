# 用剪好的循环分层模拟车机上的 createLayeredLoop（相邻两层等功率交叉淡化、按转速变调、on/off 用 blend 混）
# 用法：python3 playback_check.py 分层目录 输出.wav（检查分层回放和直接模拟是否一致）
import sys,json,subprocess,numpy as np
from scipy.io import wavfile
d=sys.argv[1]; out=sys.argv[2]; SR=32000
meta=json.load(open(d+'/layers.json'))['layers']
def load(f): return np.frombuffer(subprocess.run(['ffmpeg','-loglevel','error','-i',d+'/'+f,'-f','f32le','-ac','1','-'],capture_output=True).stdout,np.float32).astype(float)
sets={0:[],1:[]}
for m in meta: sets[m['set']].append((m['rpm'],load(m['file'])))
for k in sets: sets[k].sort(key=lambda a:a[0])
T=12.0; n=int(T*SR); t=np.arange(n)/SR
red=max(r for r,_ in sets[0])*0.97; idle=900
rpm=np.where(t<2,idle,np.where(t<8,idle+(red-idle)*(t-2)/6,red+(idle*1.5-red)*(t-8)/4))
thr=np.where((t>=2)&(t<8),1.0,0.0)
blend=np.convolve(1-thr,np.ones(int(0.05*SR))/int(0.05*SR),'same')
y=np.zeros(n)
for k,g in ((0,np.cos(blend*np.pi/2)),(1,np.sin(blend*np.pi/2))):
    L=sets[k]; rs=np.array([r for r,_ in L])
    for i,(r0,buf) in enumerate(L):
        lo=rs[i-1] if i>0 else None; hi=rs[i+1] if i<len(rs)-1 else None
        w=np.zeros(n)
        if lo is None: w[rpm<=r0]=1
        else: m=(rpm>lo)&(rpm<=r0); w[m]=np.sin((rpm[m]-lo)/(r0-lo)*np.pi/2)
        if hi is None: w[rpm>r0]=1
        else: m=(rpm>r0)&(rpm<hi); w[m]=np.cos((rpm[m]-r0)/(hi-r0)*np.pi/2)
        if not w.any(): continue
        pos=np.cumsum(rpm/r0)%len(buf)  # 变调：读速 = 当前转速 / 录音转速
        i0=pos.astype(int); fr=pos-i0
        s=buf[i0]*(1-fr)+buf[(i0+1)%len(buf)]*fr
        y+=s*w*g
y=y/np.abs(y).max()*0.89
wavfile.write(out,SR,y.astype(np.float32))
