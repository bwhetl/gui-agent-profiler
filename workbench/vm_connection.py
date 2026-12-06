"""启动配置的 Hyper-V 客体并发现直播地址，不打开 VMConnect。"""
import json
from pathlib import Path
import socket
import subprocess
import sys
import threading
import time
import uuid


class VmConnector:
    def __init__(self,root,hub):
        self.root=Path(root);self.hub=hub;self.lock=threading.Lock()
        self.state={'busy':False,'ready':False,'ga_ready':False,'phase':'idle','message':'尚未连接'}

    def status(self):
        with self.lock:return dict(self.state)

    def update(self,**values):
        with self.lock:self.state.update(values)

    def start(self):
        with self.lock:
            if self.state['busy']:return dict(self.state)
            self.state={'busy':True,'ready':False,'ga_ready':False,'phase':'preparing','message':'正在检查虚拟机'}
        threading.Thread(target=self.run,daemon=True).start()
        return self.status()

    def inspect(self, vm_id):
        sys.path.insert(0,str(self.root/'runtime/app'))
        from vm_readiness import inspect_vm
        return inspect_vm(vm_id,network=True)

    def ensure_executor(self, config):
        sys.path.insert(0,str(self.root/'runtime/app'))
        from vm_readiness import ensure_ready
        def progress(**state):
            self.update(phase=state['phase'],message=state['message'],ga_ready=state['ready'],ready=False)
        return ensure_ready(config,notify=progress,root=self.root)

    def run(self):
        try:
            c=json.loads((self.root/'config/connection.json').read_text(encoding='utf-8'))
            vm_id=str(uuid.UUID(c['vm_id']))
            if self.hub.config['vm_id']!=vm_id:raise ValueError('直播目标与虚拟机配置不一致')
            self.ensure_executor(c)
            self.update(ga_ready=True,phase='waiting_live',message='GA 已就绪，等待虚拟机直播服务')
            deadline=time.monotonic()+100
            while time.monotonic()<deadline:
                info=self.inspect(vm_id)
                addresses=info['addresses']
                if len(addresses)>1:raise ValueError('虚拟机存在多个 IPv4 地址，请明确直播网络配置')
                if info['state']=='Running' and len(addresses)==1:
                    try:
                        with socket.create_connection((addresses[0],self.hub.config['vnc_port']),timeout=2) as stream:
                            banner=b''
                            while len(banner)<12:
                                chunk=stream.recv(12-len(banner))
                                if not chunk:break
                                banner+=chunk
                        if banner!=b'RFB 003.008\n':raise ValueError('目标端口没有返回预期的 VNC 协议')
                    except OSError:
                        time.sleep(2);continue
                    with self.hub.lock:self.hub.config['vnc_host']=addresses[0]
                    path=self.root/'state/live.json'
                    temporary=path.with_suffix('.tmp')
                    temporary.write_text(json.dumps(self.hub.config,ensure_ascii=False,indent=2),encoding='utf-8')
                    temporary.replace(path)
                    self.update(busy=False,ready=True,ga_ready=True,phase='ready',message='已连接 '+info['name']);return
                time.sleep(2)
            raise TimeoutError('虚拟机已请求启动，直播服务尚未就绪；请检查客体登录或直播服务后重新连接')
        except subprocess.TimeoutExpired:
            self.update(busy=False,ready=False,message='虚拟机管理请求超时，启动结果未确认；请重新检查状态')
        except Exception as error:
            self.update(busy=False,ready=False,message=str(error))
