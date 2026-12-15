import unittest,time,tempfile,os
from beltpulse.config import load
from beltpulse.domain import *
from beltpulse.plc.mock import MockPLC
from beltpulse.plc.gateway import Gateway
from beltpulse.plc.modbus import RegisterBank,LoopbackServer,LoopbackTransport,PyModbusLabTransport
from beltpulse.plc.logix import LogixLabTransport
class Tests(unittest.TestCase):
    def setUp(self):
        self.cfg,self.belts=load();self.plc=MockPLC(self.belts,self.cfg);self.g=Gateway(self.plc,self.belts,self.cfg);self.g.heartbeat('P1',True)
    def tearDown(self):self.g.close()
    def event(self,confidence=.97,age=0,belt='P1',kind=Kind.FOREIGN_MATERIAL):return Detection(belt,1,kind,confidence,time.monotonic_ns()-age*1000000)
    def test_inventory(self):self.assertEqual(len(self.belts),39);self.assertEqual(sum(v['length_xlsx_m'] for v in self.belts.values()),14747);self.assertFalse(any(v['routing_verified'] for v in self.belts.values()))
    def test_accept(self):self.assertEqual(self.g.send(self.event())['status'],'ACCEPTED');self.assertEqual(self.plc.state('P1'),[1,1])
    def test_low_confidence(self):
        with self.assertRaises(ValueError):self.g.send(self.event(.5))
    def test_nan(self):
        with self.assertRaises(ValueError):self.g.send(self.event(float('nan')))
    def test_stale(self):
        with self.assertRaises(ValueError):self.g.send(self.event(age=1000))
    def test_future(self):
        with self.assertRaises(ValueError):self.g.send(self.event(age=-1000))
    def test_unknown_belt(self):
        with self.assertRaises(ValueError):self.g.send(self.event(belt='X'))
    def test_latched_on_camera_loss(self):
        self.g.send(self.event());self.g.heartbeat('P1',False);self.assertEqual(self.plc.state('P1'),[1,0])
    def test_watchdog(self):
        self.g.send(self.event());self.plc.rows['P1']['last']-=2;self.assertEqual(self.plc.state('P1'),[1,0])
    def test_unhealthy_rejected(self):
        self.g.heartbeat('P1',False);self.assertEqual(self.g.send(self.event())['status'],'REJECTED')
    def test_duplicate_sequence(self):
        self.g.send(self.event());self.plc.publish('P1',encode(self.event(kind=Kind.BELT_RIP),1));self.assertEqual(self.plc.state('P1')[0],1)
    def test_all_seven_alarm_codes(self):
        for k in Kind:
            self.g.send(self.event(kind=k))
        self.assertEqual(self.plc.state('P1')[0],127)
    def test_real_modbus_loopback(self):
        bank=RegisterBank(self.plc,self.belts)
        with LoopbackServer(bank) as s:
            t=LoopbackTransport(s.server_address[1],bank.base);g=Gateway(t,self.belts,self.cfg)
            try:g.heartbeat('P1',True);self.assertEqual(g.send(self.event())['status'],'ACCEPTED');self.assertEqual(t.state('P1'),[1,1])
            finally:g.close();t.close()
    def test_modbus_write_allowlist(self):
        bank=RegisterBank(self.plc,self.belts)
        with LoopbackServer(bank) as s:
            t=LoopbackTransport(s.server_address[1],bank.base)
            try:
                with self.assertRaises(IOError):t.write(bank.base['P1']+RECEIPT,[0,0,1])
            finally:t.close()
    def test_uncertain_recovery(self):
        class Fault:
            def __init__(self,p):self.p=p
            def receipt(self,b):return self.p.receipt(b)
            def publish(self,b,words):self.p.publish(b,words);raise IOError('lost response')
        with tempfile.TemporaryDirectory() as tmp:
            path=os.path.join(tmp,'journal.sqlite');g=Gateway(Fault(self.plc),self.belts,self.cfg,path)
            with self.assertRaises(IOError):g.send(self.event())
            g.close();g=Gateway(self.plc,self.belts,self.cfg,path)
            try:
                with self.assertRaises(RuntimeError):g.send(self.event())
                self.assertEqual(g.reconcile('P1'),'ACCEPTED');self.assertEqual(g.send(self.event())['seq'],2)
            finally:g.close()
    def test_uncertain_not_delivered(self):
        class Fault:
            def receipt(_,b):return self.plc.receipt(b)
            def publish(_,b,words):raise IOError('not delivered')
        g=Gateway(Fault(),self.belts,self.cfg)
        try:
            with self.assertRaises(IOError):g.send(self.event())
            self.assertEqual(g.reconcile('P1'),'ENGINEERING_REVIEW_REQUIRED')
        finally:g.close()
    def test_plc_reset_detected(self):
        self.g.send(self.event());self.plc.rows['P1']['receipt']=[0,0,0]
        with self.assertRaises(RuntimeError):self.g.send(self.event())
    def test_lab_approval(self):
        with self.assertRaises(PermissionError):PyModbusLabTransport(None,None,None,{})
        with self.assertRaises(PermissionError):LogixLabTransport(None,{})
    def test_32_bit_encoding(self):self.assertEqual(join32(*split32(0xffffffff)),0xffffffff)
    def test_plc_offline(self):
        self.plc.available=False
        with self.assertRaises(ConnectionError):self.g.send(self.event())
        self.assertEqual(self.g.events(),[])
    def test_separate_belt_state(self):
        self.g.send(self.event());self.assertEqual(self.plc.state('P2'),[0,0])
if __name__=='__main__':unittest.main()
