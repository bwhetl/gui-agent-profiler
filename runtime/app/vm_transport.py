"""宿主机与单台 Hyper-V 客体之间的有界 RPC；不用 TCP 或宿主机键鼠。"""
from __future__ import annotations

from concurrent.futures import Future
import json
import socket
import struct
import threading
import uuid

MAX_MESSAGE = 16 * 1024 * 1024


class RemoteError(RuntimeError):
    """保留远端错误类型，避免把运行时异常误当成协议不支持。"""
    def __init__(self, remote_type, remote_message):
        self.remote_type, self.remote_message = remote_type, remote_message
        super().__init__(remote_type + ': ' + remote_message)


def read_exact(stream, size):
    result = bytearray()
    while len(result) < size:
        chunk = stream.recv(size - len(result))
        if not chunk:
            raise ConnectionError('虚拟机通信已断开；动作结果未知时不得自动重发')
        result.extend(chunk)
    return bytes(result)


def read_message(stream):
    size = struct.unpack('!I', read_exact(stream, 4))[0]
    if not 0 < size <= MAX_MESSAGE:
        raise ValueError('虚拟机消息长度超出限制')
    value = json.loads(read_exact(stream, size))
    if not isinstance(value, dict):
        raise ValueError('虚拟机消息必须为对象')
    return value


class Peer:
    def __init__(self, stream, handler, on_close=None):
        self.stream, self.handler, self.on_close = stream, handler, on_close or (lambda _: None)
        self.send_lock, self.lock = threading.Lock(), threading.Lock()
        self.pending, self.seen = {}, set()
        self.closed = threading.Event()
        self.thread = threading.Thread(target=self._read, name='vm-rpc-reader', daemon=True)
        self.thread.start()

    def _send(self, value):
        payload = json.dumps(value, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
        if len(payload) > MAX_MESSAGE:
            raise ValueError('虚拟机消息长度超出限制')
        with self.send_lock:
            self.stream.sendall(struct.pack('!I', len(payload)) + payload)

    def request(self, method, params=None, *, timeout=30):
        if self.closed.is_set():
            raise ConnectionError('虚拟机执行器未连接')
        identifier, future = uuid.uuid4().hex, Future()
        with self.lock:
            self.pending[identifier] = future
        try:
            self._send({'id': identifier, 'method': method, 'params': params or {}})
            return future.result(timeout)
        finally:
            with self.lock:
                self.pending.pop(identifier, None)

    def _handle(self, value):
        identifier = value['id']
        try:
            result = self.handler(value['method'], value.get('params', {}))
            self._send({'id': identifier, 'result': result})
        except Exception as error:
            try:
                self._send({'id': identifier, 'error': {'type': type(error).__name__, 'message': str(error)}})
            except OSError:
                pass

    def _read(self):
        try:
            while not self.closed.is_set():
                value = read_message(self.stream)
                identifier = value.get('id')
                if not isinstance(identifier, str) or len(identifier) != 32:
                    raise ValueError('RPC 标识无效')
                if 'method' in value:
                    with self.lock:
                        if identifier in self.seen:
                            raise ValueError('重复 RPC，不重复执行')
                        self.seen.add(identifier)
                    threading.Thread(target=self._handle, args=(value,), daemon=True).start()
                else:
                    with self.lock:
                        future = self.pending.pop(identifier, None)
                    if future is None:
                        continue  # 超时响应只能丢弃，不能引发动作。
                    if 'error' in value:
                        future.set_exception(RemoteError(value['error']['type'], value['error']['message']))
                    else:
                        future.set_result(value.get('result'))
        except Exception as error:
            self.close(str(error))

    def close(self, reason='通信关闭'):
        if self.closed.is_set():
            return
        self.closed.set()
        try:
            self.stream.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.stream.close()
        with self.lock:
            pending, self.pending = list(self.pending.values()), {}
        for future in pending:
            if not future.done():
                future.set_exception(ConnectionError(reason))
        self.on_close(reason)


def hv_socket():
    if not hasattr(socket, 'AF_HYPERV'):
        raise RuntimeError('此实现需要 Windows Python 3.12 及 AF_HYPERV')
    return socket.socket(socket.AF_HYPERV, socket.SOCK_STREAM, socket.HV_PROTOCOL_RAW)
