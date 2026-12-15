"""Optional Logix lab adapter; actual CIP communication requires compatible hardware."""
import re
from beltpulse.domain import split32
class LogixLabTransport:
    def __init__(self,route,prefixes,*,isolated_lab_approved=False):
        if not isolated_lab_approved:raise PermissionError('Isolated lab approval required')
        if not route or not prefixes or any(not re.fullmatch(r'AI_[A-Za-z0-9_]+',p) for p in prefixes.values()) or len(set(prefixes.values()))!=len(prefixes):raise ValueError('Unique dedicated AI tag prefixes required')
        from pycomm3 import LogixDriver
        self.driver=LogixDriver(route,init_program_tags=False);self.prefixes=prefixes
    def open(self):
        if not self.driver.open():raise ConnectionError('Lab connection failed')
        return self
    def close(self):self.driver.close()
    def _tag(self,b,s,n):return self.prefixes[b]+'_'+s+'{'+str(n)+'}'
    def _read(self,b,s,n):
        r=self.driver.read(self._tag(b,s,n))
        if r.error is not None or not isinstance(r.value,list) or len(r.value)!=n:raise IOError(str(r))
        return r.value
    def _write(self,b,s,words):
        r=self.driver.write((self._tag(b,s,len(words)),words))
        if r.error is not None:raise IOError(str(r))
    def heartbeat(self,b,counter,healthy):self._write(b,'HealthIn',split32(counter)+[int(healthy)])
    def publish(self,b,payload):self._write(b,'EventIn',payload)
    def receipt(self,b):return self._read(b,'Receipt',3)
    def state(self,b):return self._read(b,'State',2)
