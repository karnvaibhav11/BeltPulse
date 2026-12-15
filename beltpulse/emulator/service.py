"""SCADA simulator: independent state read, alarm ACK and gateway reconciliation."""
import time

from beltpulse.domain import Kind
from beltpulse.plc.modbus import LoopbackTransport
from beltpulse.runtime import Runtime


def protocol_trace(trace, channel, start):
    def record(direction, frame):
        pdu = frame[7:]
        fc = pdu[0]
        entry = {'channel': channel, 'direction': direction, 'at_ms': round((time.perf_counter_ns() - start) / 1e6, 3),
                 'tid': int.from_bytes(frame[:2], 'big'), 'fc': fc, 'hex': frame.hex(' ')}
        if direction == 'TX' and fc in (3, 16):
            entry.update(address=int.from_bytes(pdu[1:3], 'big'), count=int.from_bytes(pdu[3:5], 'big'))
            if fc == 16:
                entry['words'] = [int.from_bytes(pdu[i:i + 2], 'big') for i in range(6, len(pdu), 2)]
        elif direction == 'RX' and fc == 3:
            entry['words'] = [int.from_bytes(pdu[i:i + 2], 'big') for i in range(2, len(pdu), 2)]
        trace.append(entry)
    return record


class ScadaSimulator:
    def __init__(self):
        self.runtime = Runtime()
        self.lock = self.runtime.lock
        self.run_number = 0
        self.scada = LoopbackTransport(self.runtime.port, self.runtime.bank.base)
        self.acks = set()

    def close(self):
        self.scada.close()
        self.runtime.close()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def read_scada(self, belt):
        mask, healthy = self.scada.state(belt)
        receipt = self.scada.receipt(belt)
        alarms = [{'kind': k.name, 'operator_ack': (belt, k.name) in self.acks}
                  for k in Kind if mask & (1 << (int(k) - 1))]
        return {'belt': belt, 'healthy': bool(healthy), 'mask': mask, 'alarms': alarms, 'receipt': receipt,
                'source': 'Independent Modbus TCP read FC03'}

    def acknowledge(self, belt, kind):
        with self.lock:
            state = self.read_scada(belt)
            alarm = next((a for a in state['alarms'] if a['kind'] == kind), None)
            if alarm is None:
                raise ValueError('No active alarm')
            self.acks.add((belt, kind))
            alarm['operator_ack'] = True
            return state

    def reconcile(self, belt):
        with self.lock:
            gateway = self.runtime.gateway(belt)
            pending = gateway._pending(belt)
            status = gateway.reconcile(belt)
            if status == 'ACCEPTED' and pending:
                row = next((r for r in gateway.events() if r['belt'] == belt and r['seq'] == pending[0]), None)
                if row:
                    self.acks.discard((belt, row['kind']))
            return {'status': status, 'scada': self.read_scada(belt)}
