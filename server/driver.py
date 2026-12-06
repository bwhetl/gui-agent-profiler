"""GA 插件的宿主机客户端：只能连接明确选择的 Hyper-V 客体。"""
from datetime import datetime
import hashlib
import json
from pathlib import Path
import sys
import time
import threading
from urllib.parse import urlsplit
import uuid

import requests
sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'runtime/app'))
from runtime_config import RUNTIME_KIND, VERSION, validate_config
from action_schema import validate_act_arguments
from mcp_image import encode_frame, compact_result
from frame_inspection import FrameInspection
import pixel_window
import capabilities
import application_reference
from vm_readiness import ensure_ready


class Driver:
    def __init__(self, config_path):
        self.config=validate_config(json.loads(Path(config_path).read_text(encoding='utf-8')))
        self.vm_id=str(uuid.UUID(self.config['vm_id']))
        self.service_id=str(uuid.UUID(self.config['service_id']))
        self.url=self.config['controller_url'].rstrip('/')
        p=urlsplit(self.url)
        if p.scheme!='http' or p.hostname!='127.0.0.1' or not p.port or p.path or p.query or p.fragment or p.username:
            raise ValueError('插件只允许连接本机 Hyper-V 控制器，禁止本机桌面执行')
        self.http=requests.Session();self.http.trust_env=False
        self.http.headers['Authorization']='Bearer '+self.config['controller_token']
        self.heartbeat_http=requests.Session();self.heartbeat_http.trust_env=False
        self.heartbeat_http.headers.update(self.http.headers)
        self.heartbeat_stop=threading.Event();self.heartbeat_thread=None;self.heartbeat_error=None
        self.id=uuid.uuid4().hex;self.opened=False;self.lock=None;self.last_frame=None
        self.operation_lock=threading.RLock();self.record_lock=threading.Lock()
        self.directory=Path(self.config['records_root'])/(datetime.now().strftime('%Y%m%d_%H%M%S')+'_'+self.id[:8])
        self.directory.mkdir(parents=True)
        self.inspection = FrameInspection(self.directory)
        self.record={'version':VERSION,'runtime_kind':RUNTIME_KIND,'session_id':self.id,'vm_id':self.vm_id,'started_unix':time.time(),
                     'host_input_injection':False,'model_requests':0,'status':'created','steps':[]}
        self.save()

    def save(self):
        with self.record_lock:
            target=self.directory/'session.json';temporary=target.with_name('session.'+uuid.uuid4().hex+'.tmp')
            try:
                temporary.write_text(json.dumps(self.record,ensure_ascii=False,indent=2),encoding='utf-8')
                # Windows 文件扫描造成短暂共享锁时只重试落盘，不重试工具或输入。
                for attempt in range(11):
                    try:temporary.replace(target);break
                    except PermissionError as error:
                        if getattr(error,'winerror',None) not in (5,32) or attempt==10:raise
                        time.sleep(min(.01*2**attempt,.1))
            finally:
                temporary.unlink(missing_ok=True)

    def call(self,path,body=None):
        response=self.http.get(self.url+path,timeout=(3,8)) if body is None else self.http.post(self.url+path,json=body,timeout=(3,60))
        value=response.json()
        if not response.ok:raise RuntimeError(str(value.get('error',response.status_code)))
        return value

    def status(self,require_desktop=True):
        self._controller_status=None
        value=self.call('/api/status')
        self._controller_status=value
        if (value.get('vm_id')!=self.vm_id or value.get('service_id')!=self.service_id
                or value.get('runtime_kind')!=RUNTIME_KIND or not value.get('connected')):
            raise RuntimeError('控制器 VM 身份不符或未连接；没有本机执行路径')
        guest=value.get('guest') or {}
        if guest.get('vm_id')!=self.vm_id or guest.get('model')!='Virtual Machine' or guest.get('runtime_kind')!=RUNTIME_KIND:
            raise RuntimeError('客体身份无效')
        if (require_desktop and guest.get('desktop_error')) or guest.get('stopped') or value.get('guest_error'):
            raise RuntimeError(guest.get('desktop_error') or value.get('guest_error') or '客体已停止')
        if self.opened and self.heartbeat_error:
            raise RuntimeError('会话心跳失效，需要重新建立会话：'+self.heartbeat_error)
        return {**guest,'vm_lease':value.get('lease',{}),
                'controller_session_id':value.get('session_id'),
                'controller_pixel_window_protocol':value.get('pixel_window_protocol')}

    def status_diagnostic(self):
        """故障只读诊断；健康且持有会话时保留既有 system_status。"""
        result={'target':'vm','host_input_injection':False,'runtime_kind':RUNTIME_KIND,
                'session_open':self.opened,'model_requests':0,'identity_verified':False,
                'connected':None,'gui_interactive':None,'this_session_owner':None,
                'vm_occupied':None,'evidence_window_supported':None,
                'maintenance':{'entry':'ga_exec','attempt_eligible':False}}
        try:
            guest=self.status(require_desktop=False)
        except Exception:
            state=getattr(self,'_controller_status',None) or {}
            if (state.get('vm_id')==self.vm_id and state.get('service_id')==self.service_id
                    and state.get('runtime_kind')==RUNTIME_KIND):
                result.update(controller_verified=True,hvsock_listening=state.get('hvsock_listening'),
                              channel_phase=state.get('channel_phase'),channel_error=state.get('channel_error'))
            preparation=getattr(self,'record',{}).get('preparation')
            if preparation:result['preparation']=preparation
            result.update(error='vm_status_unverified',diagnostic='身份、连接或执行器状态尚未核实。首次 ga_observe 会通过统一流程准备已配置虚拟机和通道，再核实执行器与桌面后截图。准备失败时查看返回阶段；其他任务占用或人工暂停时保持现场。结果未知的动作不要重发。')
            return result
        occupied=guest.get('vm_lease',{}).get('occupied')
        owner=bool(self.opened and occupied is True and guest.get('controller_session_id')==self.id)
        interactive=(False if guest.get('desktop_error') else
                     True if 'desktop_error' in guest and guest['desktop_error'] is None and guest.get('desktop') else None)
        supported=(guest.get('pixel_window_protocol')==pixel_window.PROTOCOL
                   and guest.get('controller_pixel_window_protocol')==pixel_window.PROTOCOL)
        result.update(identity_verified=True,connected=True,gui_interactive=interactive,
                      this_session_owner=owner,vm_occupied=occupied,
                      evidence_window_supported=supported,guest_paused=guest.get('paused'),
                      record_directory=str(self.directory))
        result['evidence_window_status']='supported' if supported else 'protocol_not_advertised_by_both_peers'
        result['maintenance']['attempt_eligible']=guest.get('administrator') is True and (occupied is False or owner)
        if interactive is not True:
            if interactive is None:
                result.update(error='gui_status_unknown',diagnostic='已核实配置 VM 在线，GUI 可交互状态未核实。请 agent 主动排查；maintenance.attempt_eligible=true 时可在已有授权范围内尝试 ga_exec 维护，其他任务占用时应等待。恢复后重新 ga_status、ga_observe；无法恢复或缺少必要条件时直接向用户求助，说明已尝试的操作。')
                return result
            result.update(error='gui_not_interactive',diagnostic='已核实配置 VM 在线，GUI 当前不可交互。请 agent 主动排查登录、锁定及桌面连接；maintenance.attempt_eligible=true 时可在已有授权范围内尝试 ga_exec 维护，其他任务占用时应等待。恢复后重新 ga_status、ga_observe，取得新帧再继续；无法恢复或缺少必要条件时直接向用户求助，说明已尝试的操作。')
        else:
            result.update(vm_id=self.vm_id,service_id=self.service_id,controller_url=self.url,
                          desktop=guest['desktop'],administrator=guest.get('administrator'),
                          maintenance_source=self.config.get('maintenance_source',str(Path(__file__).resolve().parents[1])))
            if occupied and not owner:
                result['diagnostic']='VM 已占用；等待占用方结束，不申请或释放其控制权。'
            elif owner:
                try:
                    result.update(self.rpc('system_status'))
                except Exception:
                    result.update(error='session_status_unverified',diagnostic='本会话状态读取失败。请 agent 先用 ga_status 重新核实连接和占用，在已有授权范围内排查恢复；结果未知的动作不要重发。无法恢复或缺少必要条件时直接向用户求助，说明故障和已尝试的操作。')
            else:
                result['diagnostic']='配置 VM 状态已核实；状态查询未取得输入控制。'
        return result

    def rpc(self,method,params=None):
        return self.call('/api/rpc',{'method':method,'params':{'session_id':self.id,**(params or {})}})

    def open(self):
        if self.opened:return
        try:guest=self.status()
        except (requests.RequestException,RuntimeError):
            ensure_ready(self.config,notify=self.preparation_progress)
            guest=self.status()
        if not guest.get('paused'):raise RuntimeError('虚拟机已有任务运行，请先暂停或结束')
        self.rpc('system_open');self.opened=True;self.last_frame=None
        self.heartbeat_stop.clear();self.heartbeat_error=None
        self.heartbeat_thread=threading.Thread(target=self.heartbeat,name='ga-client-heartbeat',daemon=True)
        self.heartbeat_thread.start()
        self.record['status']='running';self.record.pop('finished_unix',None);self.save()

    def preparation_progress(self,**state):
        self.record['preparation']=state
        self.save()

    def heartbeat(self):
        while not self.heartbeat_stop.wait(2):
            try:
                response=self.heartbeat_http.post(self.url+'/api/heartbeat',json={'session_id':self.id},timeout=(2,4))
                if not response.ok:raise RuntimeError(response.json().get('error','心跳被拒绝'))
            except Exception as error:
                self.heartbeat_error=str(error)
                return

    def image(self,value,original=False):
        if 'frame' not in value:return None
        frame=dict(value['frame'])
        if frame.get('vm_id')!=self.vm_id:raise RuntimeError('截图来自错误的虚拟机')
        source=Path(frame['image']);raw=source.read_bytes()
        if hashlib.sha256(raw).hexdigest()!=frame['sha256']:raise RuntimeError('截图哈希不符')
        folder=self.directory/'frames'/frame['frame_id'];folder.mkdir(parents=True,exist_ok=True)
        target=folder/'screenshot.png';target.write_bytes(raw)
        frame['controller_image']=str(source);frame['image']=str(target)
        (folder/'frame.json').write_text(json.dumps(frame,ensure_ascii=False,indent=2),encoding='utf-8')
        self.last_frame=frame
        metadata, block = encode_frame(raw,original,folder / 'preview.jpg')
        value['frame']={key:frame[key] for key in ('frame_id','image','size','monitor','capture_origin','window','captured_unix')}
        value['frame'].update(**metadata,
                              source_png_sha256=frame['sha256'],
                              source_png_verification='driver_file_sha256_match',
                              coordinate_system='回传整图像素',scope='vm_desktop')
        if block['mimeType'] == 'image/jpeg':
            value['frame']['image'] = str(folder / 'preview.jpg')
        value.pop('frame_path',None);value.pop('guest_frame_path',None)
        return block

    def invoke(self,name,args):
        if name == 'ga_recall':
            return application_reference.invoke(args, self.record['steps'], self.save)
        # 暂停/接管可抢先通知客体取消，不等待当前动作完成；其他调用串行。
        if name=='ga_control' and args.get('action') in ('pause','takeover') and self.opened:
            return self._invoke(name,args)
        with self.operation_lock:
            return self._invoke(name,args)

    @staticmethod
    def public_result(value):
        """完整回执留档，给大脑只返回本轮判断需要的信息。"""
        result=json.loads(json.dumps(value,ensure_ascii=False))
        result.pop('rpc_timing',None)
        def window(item):
            return {**{k:item[k] for k in ('id','title','rect','foreground','maximized','minimized') if k in item},
                    **({'executable':Path(item['app']).name} if item.get('app') else {})}
        if 'windows' in result:result['windows']=[window(v) for v in result['windows']]
        if result.get('foreground'):result['foreground']=window(result['foreground'])
        if result.get('frame',{}).get('window'):result['frame']['window']=window(result['frame']['window'])
        if 'receipt' in result and 'window' in result['receipt']:
            receipt=result['receipt'];geometry=receipt.get('result',{})
            result['receipt']={'action':receipt['action'],'window':window(receipt['window']),
                               **{k:geometry[k] for k in ('foreground','maximized','minimized') if k in geometry}}
        for receipt in result.get('receipts',[]):
            for component in receipt.get('components',[]):
                if 'text' in component:component['characters']=len(component.pop('text'))
        return compact_result(result)

    def _invoke(self,name,args):
        if name == 'ga_capabilities':
            return capabilities.invoke(args, self.record['steps'], self.save, self.query_capabilities)
        if name == 'ga_inspect':
            return self.inspection.invoke(args, self.record['steps'], self.save)
        if name=='ga_act':validate_act_arguments(args)
        if name == 'ga_act' and 'evidence_window' in args:
            if not self.opened or not self.last_frame or self.last_frame['frame_id'] != args['frame_id']:
                raise pixel_window.EvidencePreflightError('取证窗需要已打开会话最近一次返回的整图；未发送输入')
            pixel_window.region(self.last_frame, self.inspection.action_arguments(args)['evidence_window'])
        began=time.perf_counter()
        if name=='ga_status':
            value=self.status_diagnostic()
        elif name=='ga_exec':
            if self.opened:self.close()
            try:self.status(require_desktop=False)
            except (requests.RequestException,RuntimeError):
                ensure_ready(self.config,require_desktop=False,notify=self.preparation_progress)
                self.status(require_desktop=False)
            self.last_frame=None
            value=self.call('/api/exec',args)
        elif name=='ga_control':
            action=args['action']
            if action=='close':
                self.close();value={'closed':True,'host_input_injection':False,'record_directory':str(self.directory)}
            else:
                self.open()
                guest=self.call('/api/control',{'action':action,'session_id':self.id})
                self.last_frame=None
                value={key:guest.get(key) for key in ('vm_id','paused','stopped','epoch','owned_inputs','input_gate','desktop_error')}
        else:
            self.open();guest=self.status()
            params={'epoch':guest['epoch'],**args}
            if name=='ga_observe':value=self.rpc('system_observe',params)
            elif name=='ga_windows':value=self.rpc('system_windows',params)
            elif name=='ga_window':value=self.rpc('system_window',params)
            elif name=='ga_act':
                if not self.last_frame or args.get('frame_id')!=self.last_frame['frame_id']:
                    hint = f"frame_id={self.last_frame['frame_id']}" if self.last_frame else '请重新观察'
                    raise RuntimeError(f'动作必须绑定本会话最近一次返回的截图；{hint}，未发送输入')
                params = dict(self.inspection.action_arguments(args), epoch=guest['epoch'], coordinate_space='source_px')
                if (any('point' in a or 'watch_region' in a for a in params['actions'])
                        and guest.get('pixel_window_protocol') != pixel_window.PROTOCOL):
                    raise ValueError('客体尚未升级到截图像素协议；未发送输入')
                if 'evidence_window' in args:
                    if (guest.get('pixel_window_protocol') != pixel_window.PROTOCOL
                            or guest.get('controller_pixel_window_protocol') != pixel_window.PROTOCOL):
                        raise ValueError('配置的控制器或客体尚未提供取证窗协议；未发送输入')
                self.last_frame=None
                value=self.rpc('system_act',params)
            else:raise ValueError('未知工具')
        source_frame = value.get('frame')
        image=self.image(value,original=name=='ga_observe' and args.get('original',False))
        history = None
        if 'pixel_observation' in value or 'history_png_base64' in value:
            if name != 'ga_act' or 'evidence_window' not in args:
                raise ValueError('客体返回了未经请求的取证窗数据')
            history = pixel_window.take_history(value, Path(value['frame']['image']))
            value['pixel_observation']['driver_images_prepared_unix'] = time.time()
        entry={'tool':name,'arguments':args,'elapsed_s':time.perf_counter()-began,'time':time.time(),
               'result':value}
        if name == 'ga_act':
            entry['source_actions'] = params['actions']
        self.record['steps'].append(entry);self.save()
        content=[{'type':'text','text':json.dumps(self.public_result(value),ensure_ascii=False)}]
        if history:
            content.append(history)
        if image:
            content.append(image)
            self.inspection.remember(source_frame, value['frame']['image_size'])
        return {'content':content,'isError':bool(value.get('error'))}

    def query_capabilities(self, arguments):
        # 不走 status()：旧客体的 status 可能因桌面断开而暂停已有 GUI 会话。
        response = self.http.post(self.url + '/api/capabilities', json=arguments, timeout=(3, 15))
        if response.status_code in (404, 405, 501):
            return {**capabilities.unsupported(), 'vm_id': self.vm_id, 'service_id': self.service_id,
                'runtime_kind': RUNTIME_KIND, 'identity_verified': False}
        if not response.ok:
            raise RuntimeError('配置客体能力查询失败，未切换目标')
        value = response.json()
        if (value.get('protocol') != capabilities.PROTOCOL or value.get('target') != 'vm'
                or value.get('vm_id') != self.vm_id or value.get('service_id') != self.service_id
                or value.get('runtime_kind') != RUNTIME_KIND):
            raise ValueError('能力查询返回的 VM 身份或协议不符')
        if (value.get('launch_verified') is not False or value.get('status') not in ('ok', 'unsupported')
                or (value['status'] == 'ok' and (value.get('identity_verified') is not True
                    or value.get('model') != 'Virtual Machine'))
                or (value['status'] == 'unsupported' and value.get('facts') != [])):
            raise ValueError('能力查询返回的来源或验证状态不符')
        return value

    def close(self):
        try:
            if self.opened:
                self.rpc('system_close');self.opened=False;self.last_frame=None
                self.record.update(status='closed',finished_unix=time.time());self.save()
        finally:
            self.heartbeat_stop.set()
            if self.heartbeat_thread:self.heartbeat_thread.join(5)

    def dispose(self):
        try:self.close()
        finally:self.http.close();self.heartbeat_http.close()
