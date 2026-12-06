"""直播授权和固定目标转发；不连接或操作真实 VM。"""
import socket
import threading
import struct
import time
import unittest
from pathlib import Path

from websockets.exceptions import InvalidStatus
from websockets.sync.client import connect
from workbench.live import LiveHub, CaptureAnchor, static_asset


class LiveCase(unittest.TestCase):
    def setUp(self):
        self.upstream=socket.socket()
        self.upstream.bind(('127.0.0.1',0));self.upstream.listen()
        self.addCleanup(self.upstream.close)
        self.hub=LiveHub({'name':'test','bind':'127.0.0.1','ws_port':0,'vnc_host':'127.0.0.1',
            'vnc_port':self.upstream.getsockname()[1],'view_password':'private',
            'allowed_clients':['127.0.0.1'],'origins':['http://127.0.0.1:18772']})
        self.hub.start();self.addCleanup(self.hub.stop)
        self.url='ws://127.0.0.1:'+str(self.hub.server.socket.getsockname()[1])+'/live?ticket='

    def rejected(self, token, origin='http://127.0.0.1:18772'):
        with self.assertRaises(InvalidStatus):
            with connect(self.url+token,origin=origin):pass

    def test_ticket_binding_expiry_and_origin(self):
        self.rejected('missing')
        self.rejected(self.hub.ticket('192.0.2.1'))
        token=self.hub.ticket('127.0.0.1')
        with self.hub.lock:self.hub.tickets[token]=(time.monotonic()-1,'127.0.0.1')
        self.rejected(token)
        self.rejected(self.hub.ticket('127.0.0.1'),'http://untrusted.example')

    def test_binary_roundtrip_and_ticket_single_use(self):
        def echo():
            connection,_=self.upstream.accept()
            with connection:
                data=connection.recv(256);connection.sendall(data)
        threading.Thread(target=echo,daemon=True).start()
        token=self.hub.ticket('127.0.0.1')
        with connect(self.url+token,origin='http://127.0.0.1:18772') as ws:
            ws.send(b'RFB test');self.assertEqual(ws.recv(timeout=2),b'RFB test')
        self.rejected(token)

    def test_static_scope(self):
        root=Path(__file__).resolve().parents[1]/'workbench/static'
        content,mime=static_asset(root,'/vendor/novnc/core/rfb.js')
        self.assertIn(b'class RFB',content);self.assertEqual(mime,'text/javascript')
        with self.assertRaises(FileNotFoundError):
            static_asset(root,'/vendor/novnc/../../../../state/workbench.json')

    def test_anchor_authenticates_without_frame_or_input_requests(self):
        from Crypto.Cipher import DES
        outcome={};done=threading.Event()
        def fake_vnc():
            connection,_=self.upstream.accept()
            with connection:
                def read(count):
                    data=b''
                    while len(data)<count:
                        chunk=connection.recv(count-len(data))
                        if not chunk:raise ConnectionError()
                        data+=chunk
                    return data
                try:
                    connection.sendall(b'RFB 003.008\n');outcome['version']=read(12)
                    connection.sendall(b'\x01\x02');outcome['security']=read(1)
                    challenge=bytes(range(16));connection.sendall(challenge)
                    outcome['response']=read(16)
                    connection.sendall(b'\0'*4);outcome['shared']=read(1)
                    connection.sendall(struct.pack('!HH',1920,1080)+b'\0'*16+struct.pack('!I',4)+b'test')
                    connection.settimeout(.2)
                    try:outcome['extra']=connection.recv(64)
                    except socket.timeout:outcome['extra']=b''
                finally:done.set()
        threading.Thread(target=fake_vnc,daemon=True).start()
        anchor=CaptureAnchor({'vnc_host':'127.0.0.1','vnc_port':self.upstream.getsockname()[1],'view_password':'test1234'})
        self.addCleanup(anchor.stop);anchor.start()
        self.assertTrue(anchor.alive());self.assertTrue(done.wait(2))
        key=bytes(int(f'{b:08b}'[::-1],2) for b in b'test1234')
        self.assertEqual(outcome['response'],DES.new(key,DES.MODE_ECB).encrypt(bytes(range(16))))
        self.assertEqual(outcome['shared'],b'\x01');self.assertEqual(outcome['extra'],b'')


if __name__=='__main__':unittest.main()
