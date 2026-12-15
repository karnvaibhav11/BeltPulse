"""Owns the loopback Modbus simulator, transport and gateway; never opens plant connections."""
from contextlib import ExitStack
from threading import RLock

from .config import load
from .plc.gateway import Gateway
from .plc.mock import MockPLC
from .plc.modbus import LoopbackServer, LoopbackTransport, RegisterBank


class Runtime:
    def __init__(self):
        self.cfg, self.belts = load()
        self.lock = RLock()
        self.modbus_belts = {b: v for b, v in self.belts.items() if v['candidate_protocol'] == 'modbus'}
        self.modbus_plc = MockPLC(self.modbus_belts, self.cfg)
        self.bank = RegisterBank(self.modbus_plc, self.modbus_belts)
        with ExitStack() as stack:
            server = stack.enter_context(LoopbackServer(self.bank))
            self.port = server.server_address[1]
            self.transport = LoopbackTransport(self.port, self.bank.base)
            stack.callback(self.transport.close)
            self.modbus = Gateway(self.transport, self.modbus_belts, self.cfg)
            stack.callback(self.modbus.close)
            self.stack = stack.pop_all()

    def gateway(self, belt):
        if belt not in self.modbus_belts:
            raise ValueError(f'No simulated Modbus route for {belt}')
        return self.modbus

    def close(self):
        self.stack.close()
