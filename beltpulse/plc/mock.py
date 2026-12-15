"""In-memory PLC application emulator. No machinery control."""
import threading,time
from beltpulse.domain import *
class MockPLC:
    def __init__(self,belts,cfg):
        self.belts=belts;self.cfg=cfg;self.lock=threading.RLock();self.available=True
        self.rows={b:{'receipt':[0,0,0],'mask':0,'hb':None,'last':None,'healthy':False,'payload':[0]*7,'health_words':[0]*3} for b in belts}
    def _check(self):
        if not self.available:raise ConnectionError('Simulated PLC offline')
    def healthy(self,b):
        r=self.rows[b];return bool(r['healthy'] and r['last'] is not None and time.monotonic()-r['last']<self.cfg['heartbeat_timeout_s'])
    def heartbeat(self,b,counter,healthy):
        with self.lock:
            self._check();r=self.rows[b]
            if counter!=r['hb']:
                r.update(hb=counter,last=time.monotonic(),healthy=bool(healthy),health_words=split32(counter)+[int(healthy)])
    def receipt(self,b):
        with self.lock:self._check();return list(self.rows[b]['receipt'])
    def publish(self,b,payload):
        with self.lock:
            self._check();r=self.rows[b];hi,lo,k,c,cam,age,ver=payload;seq=join32(hi,lo)
            if seq<=join32(*r['receipt'][:2]):return
            r['payload']=list(payload)
            ok=(seq>0 and self.healthy(b) and 1<=k<=7 and 1<=cam<=65535 and 0<=age<=self.cfg['max_age_ms'] and ver==1)
            if ok:ok=round(self.cfg['min_confidence'][Kind(k).name]*1000)<=c<=1000
            if ok:r['mask']|=1<<(k-1)
            r['receipt']=[hi,lo,1 if ok else 2]
    def clear_alarm(self,b,kind):
        with self.lock:
            self._check()
            bit=1<<(int(kind)-1)
            if not self.rows[b]['mask']&bit:raise ValueError('No active alarm')
            self.rows[b]['mask']&=~bit
    def state(self,b):
        with self.lock:
            self._check();r=self.rows[b];return [r['mask'],int(self.healthy(b))]
    def snapshot(self,b):
        with self.lock:
            mask,healthy=self.state(b)
            return {'belt':b,'healthy':bool(healthy),'alarms':[k.name for k in Kind if mask&(1<<(k-1))],'receipt':self.receipt(b)}
