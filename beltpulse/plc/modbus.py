"""Actual Modbus TCP FC03/FC16 loopback frames, plus optional isolated-lab PyModbus adapter."""
import socket,socketserver,struct,threading
from beltpulse.domain import *

def pack(*words):return struct.pack('>'+('H'*len(words)),*words)
def unpack(data):return list(struct.unpack('>'+('H'*(len(data)//2)),data))
def recv_exact(sock,n):
    out=b''
    while len(out)<n:
        x=sock.recv(n-len(out))
        if not x:raise ConnectionError('Unexpected EOF')
        out+=x
    return out

class RegisterBank:
    def __init__(self,plc,belts):
        self.plc=plc;self.base={b:(v['index']-1)*STRIDE for b,v in belts.items()};self.reverse={v:k for k,v in self.base.items()}
    def locate(self,address):
        base=address-address%STRIDE
        if base not in self.reverse:raise ValueError('Unknown register')
        return self.reverse[base],address-base
    def read(self,address,count):
        b,off=self.locate(address)
        if (off,count)==(RECEIPT,3):return self.plc.receipt(b)
        if (off,count)==(STATE,2):return self.plc.state(b)
        raise ValueError('Read outside dedicated receipt/state blocks')
    def write(self,address,words):
        b,off=self.locate(address)
        if off==EVENT and len(words)==7:self.plc.publish(b,words)
        elif off==HEALTH and len(words)==3 and words[2] in (0,1):self.plc.heartbeat(b,join32(*words[:2]),bool(words[2]))
        else:raise ValueError('Write outside dedicated advisory mailbox')

class Handler(socketserver.BaseRequestHandler):
    def handle(self):
        self.request.settimeout(2)
        while True:
            try:
                tid,pid,length,uid=struct.unpack('>HHHB',recv_exact(self.request,7))
                if pid or not 2<=length<=254:return
                pdu=recv_exact(self.request,length-1);fc=pdu[0]
                try:
                    if uid!=1:raise ValueError('Invalid simulated unit')
                    if fc==3 and len(pdu)==5:
                        a,n=unpack(pdu[1:]);vals=self.server.bank.read(a,n);response=bytes([3,len(vals)*2])+pack(*vals)
                    elif fc==16 and len(pdu)>=6:
                        a,n=unpack(pdu[1:5]);size=pdu[5]
                        if n*2!=size or len(pdu)!=6+size:raise ValueError('Malformed write')
                        self.server.bank.write(a,unpack(pdu[6:]));response=bytes([16])+pack(a,n)
                    else:response=bytes([fc|128,1])
                except (ValueError,KeyError):response=bytes([fc|128,2])
                except ConnectionError:response=bytes([fc|128,4])
                self.request.sendall(struct.pack('>HHHB',tid,0,len(response)+1,uid)+response)
            except (OSError,ConnectionError,struct.error):return

class LoopbackServer(socketserver.ThreadingTCPServer):
    daemon_threads=True;allow_reuse_address=True
    def __init__(self,bank):
        super().__init__(('127.0.0.1',0),Handler);self.bank=bank;self.thread=None
    def __enter__(self):
        self.thread=threading.Thread(target=self.serve_forever,kwargs={'poll_interval':.02},daemon=True);self.thread.start();return self
    def __exit__(self,*args):self.shutdown();self.server_close();self.thread.join()

class RegisterTransport:
    def __init__(self,base):self.base=base
    def heartbeat(self,b,counter,healthy):self.write(self.base[b]+HEALTH,split32(counter)+[int(healthy)])
    def publish(self,b,payload):self.write(self.base[b]+EVENT,payload)
    def receipt(self,b):return self.read(self.base[b]+RECEIPT,3)
    def state(self,b):return self.read(self.base[b]+STATE,2)

class LoopbackTransport(RegisterTransport):
    def __init__(self,port,base):super().__init__(base);self.port=port;self.tid=0;self.sock=None;self.trace=None
    def close(self):
        if self.sock:self.sock.close();self.sock=None
    def call(self,pdu):
        self.tid=(self.tid+1)%65536
        try:
            if self.sock is None:self.sock=socket.create_connection(('127.0.0.1',self.port),timeout=.25)
            request=struct.pack('>HHHB',self.tid,0,len(pdu)+1,1)+pdu
            self.sock.sendall(request)
            if self.trace:self.trace('TX',request)
            t,p,n,u=struct.unpack('>HHHB',recv_exact(self.sock,7))
            if (t,p,u)!=(self.tid,0,1) or not 2<=n<=254:raise IOError('Bad Modbus header')
            r=recv_exact(self.sock,n-1)
            if self.trace:self.trace('RX',struct.pack('>HHHB',t,p,n,u)+r)
            if r[0]!=pdu[0]:raise IOError(f'Modbus exception or invalid reply: {r.hex()}')
            return r
        except Exception:self.close();raise
    def read(self,a,n):
        r=self.call(b'\x03'+pack(a,n))
        if len(r)!=2+2*n or r[1]!=2*n:raise IOError('Invalid read length')
        return unpack(r[2:])
    def write(self,a,words):
        r=self.call(b'\x10'+pack(a,len(words))+bytes([len(words)*2])+pack(*words))
        if r!=b'\x10'+pack(a,len(words)):raise IOError('Invalid write response')

class PyModbusLabTransport(RegisterTransport):
    """Optional adapter; intentionally no executable live-site CLI or default addresses."""
    def __init__(self,host,port,device_id,base,*,isolated_lab_approved=False):
        if not isolated_lab_approved:raise PermissionError('Isolated lab approval required')
        if not host or not base or any(type(v) is not int or not 0<=v<=65535-STRIDE for v in base.values()):raise ValueError('Explicit approved map required')
        intervals=sorted(base.values())
        if any(b-a<STRIDE for a,b in zip(intervals,intervals[1:])):raise ValueError('Overlapping mailboxes')
        super().__init__(base)
        from pymodbus.client import ModbusTcpClient
        self.client=ModbusTcpClient(host,port=port,timeout=.25,retries=0);self.unit=device_id
    def open(self):
        if not self.client.connect():raise ConnectionError('Lab connection failed')
        return self
    def close(self):self.client.close()
    def read(self,a,n):
        r=self.client.read_holding_registers(a,count=n,device_id=self.unit)
        if r.isError() or len(r.registers)!=n:raise IOError(str(r))
        return r.registers
    def write(self,a,words):
        r=self.client.write_registers(a,words,device_id=self.unit)
        if r.isError():raise IOError(str(r))
