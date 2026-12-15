"""Durable journal, single serialized writer, no blind replay after ambiguous delivery."""
import sqlite3,threading,time
from beltpulse.domain import encode,join32
class Gateway:
    def __init__(self,transport,belts,cfg,db_path=':memory:'):
        self.transport=transport;self.belts=belts;self.cfg=cfg;self.lock=threading.RLock()
        self.db=sqlite3.connect(db_path,check_same_thread=False)
        self.db.execute('CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY,belt TEXT,seq INTEGER,kind TEXT,confidence REAL,source TEXT,evidence TEXT,status TEXT,latency_ms INTEGER,created_at TEXT DEFAULT CURRENT_TIMESTAMP,UNIQUE(belt,seq))');self.db.commit()
        self.counter=int(time.monotonic_ns()//1000000)%0xffffffff
    def close(self):self.db.close()
    def heartbeat(self,b,healthy):
        with self.lock:
            if b not in self.belts:raise ValueError('Unknown belt')
            self.counter=self.counter%0xffffffff+1;self.transport.heartbeat(b,self.counter,healthy)
    def _pending(self,b):return self.db.execute("SELECT seq FROM events WHERE belt=? AND status IN ('PENDING','UNCERTAIN')",(b,)).fetchone()
    def _status(self,b,seq,status,latency=None):
        self.db.execute('UPDATE events SET status=?,latency_ms=? WHERE belt=? AND seq=?',(status,latency,b,seq));self.db.commit()
    def send(self,d):
        with self.lock:
            d.validate(self.belts,self.cfg)
            if self._pending(d.belt):raise RuntimeError('Unresolved delivery; reconcile before new writes')
            r=self.transport.receipt(d.belt);last=self.db.execute('SELECT COALESCE(MAX(seq),0) FROM events WHERE belt=?',(d.belt,)).fetchone()[0]
            # PLC reset or foreign writer must be reviewed, not silently reconciled.
            remote=join32(*r[:2])
            if last and remote!=last:raise RuntimeError('PLC/journal sequence mismatch; engineering review required')
            seq=remote+1
            if seq>0xffffffff:raise OverflowError('Sequence exhausted; approved reset required')
            d.validate(self.belts,self.cfg)
            self.db.execute('INSERT INTO events(belt,seq,kind,confidence,source,evidence,status) VALUES(?,?,?,?,?,?,?)',(d.belt,seq,d.kind.name,d.confidence,d.source,d.evidence,'PENDING'));self.db.commit()
            try:
                d.validate(self.belts,self.cfg);self.transport.publish(d.belt,encode(d,seq))
                deadline=time.monotonic()+self.cfg['receipt_timeout_s']
                while time.monotonic()<deadline:
                    r=self.transport.receipt(d.belt)
                    if join32(*r[:2])==seq and r[2] in (1,2):
                        status='ACCEPTED' if r[2]==1 else 'REJECTED';age=d.age_ms();self._status(d.belt,seq,status,age)
                        return {'belt':d.belt,'seq':seq,'status':status,'capture_to_receipt_ms':age}
                    time.sleep(.01)
                raise TimeoutError('Application receipt unavailable')
            except Exception:
                self._status(d.belt,seq,'UNCERTAIN');raise
    def reconcile(self,b):
        with self.lock:
            p=self._pending(b)
            if not p:return 'NO_PENDING'
            r=self.transport.receipt(b)
            if join32(*r[:2])==p[0] and r[2] in (1,2):
                status='ACCEPTED' if r[2]==1 else 'REJECTED';self._status(b,p[0],status);return status
            return 'ENGINEERING_REVIEW_REQUIRED'
    def events(self):
        with self.lock:
            cur=self.db.execute('SELECT belt,seq,kind,confidence,source,status,latency_ms,created_at FROM events ORDER BY id DESC LIMIT 100')
            return [dict(zip([x[0] for x in cur.description],row)) for row in cur]
