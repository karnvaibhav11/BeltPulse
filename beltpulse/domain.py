from dataclasses import dataclass
from enum import IntEnum
import math, time

class Kind(IntEnum):
    FOREIGN_MATERIAL=1
    OVERSIZED_MATERIAL=2
    BELT_SWAY=3
    BELT_SLIP=4
    BELT_RIP=5
    SPILLAGE=6
    ABNORMAL_LOADING=7

@dataclass(frozen=True)
class Detection:
    belt: str
    camera: int
    kind: Kind
    confidence: float
    captured_ns: int
    evidence: str = ''
    source: str = 'external_model'
    def age_ms(self):
        return (time.monotonic_ns()-self.captured_ns)//1_000_000
    def validate(self, belts, cfg):
        if self.belt not in belts or type(self.camera) is not int or not 1<=self.camera<=65535:
            raise ValueError('Unknown belt or invalid camera')
        if not isinstance(self.kind,Kind): raise ValueError('Unknown anomaly')
        if not math.isfinite(self.confidence) or not cfg['min_confidence'][self.kind.name]<=self.confidence<=1:
            raise ValueError('Invalid or below-threshold confidence')
        if not 0<=self.age_ms()<=cfg['max_age_ms']: raise ValueError('Stale or future local frame')

def split32(n):
    if not 0<=n<=0xffffffff: raise ValueError('32-bit range')
    return [n>>16,n&65535]

def join32(hi,lo): return (hi<<16)|lo

# Each belt has an independent mailbox. No motor or safety tags.
# Event: sequence high/low, anomaly, confidence permille, camera, age ms, version.
# Health: heartbeat counter high/low, healthy. Receipt: sequence high/low, status.
EVENT, HEALTH, RECEIPT, STATE, STRIDE = 0,8,12,16,32

def encode(d,seq): return split32(seq)+[int(d.kind),round(d.confidence*1000),d.camera,d.age_ms(),1]
