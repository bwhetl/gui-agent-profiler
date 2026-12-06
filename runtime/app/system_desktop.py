"""虚拟机交互桌面的纯执行核心；复用 Win32 输入原语，不调用模型。"""
from contextlib import nullcontext
import ctypes as c
from ctypes import wintypes as w
from datetime import datetime
import hashlib
import json
from pathlib import Path
import time
import uuid

from desktop_backend import (DesktopBackend, DesktopError, DesktopPaused, apis, initialize_dpi,
                             point_on_source, absolute_point, window_identity)
from record_storage import atomic_json
from frame_coordinates import source_actions
from visual_feedback import signature, changed_box, VisualFeedback, RegionFeedback
import pixel_window
from system_contract import (ACTIONS, VERSION, MODIFIERS, key_codes, validate_action,
                             matches_window_selector, validate_window_selector)


def windows():
    initialize_dpi()
    u, _, _ = apis()
    values = []
    callback_type = c.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)

    @callback_type
    def visit(hwnd, _):
        if u.IsWindowVisible(hwnd):
            try:
                item = window_identity(hwnd)
                if item['title'] and not item['title'].startswith(('GUI Agent：','GUI-Agent 操作提示')):
                    rect = w.RECT()
                    u.GetWindowRect(hwnd, c.byref(rect))
                    item.update(rect=[rect.left, rect.top, rect.right, rect.bottom],
                                minimized=bool(u.IsIconic(hwnd)), maximized=bool(u.IsZoomed(hwnd)),
                                foreground=hwnd == u.GetForegroundWindow())
                    values.append(item)
            except (DesktopError, OSError):
                pass
        return True

    if not u.EnumWindows(visit, 0):
        raise c.WinError(c.get_last_error())
    return values


class SystemDesktopBackend(DesktopBackend):
    def __init__(self, control, root, overlay, desktop_check):
        initialize_dpi()
        self.u, self.k, self.d = apis()
        self.control, self.frame_root = control, Path(root)
        self.action_overlay, self.desktop_check = overlay, desktop_check
        self.pressed_keys, self.pressed_buttons = set(), set()
        self.consumed = set()
        self.input_events = 0
        self.monitor_index = 1
        self.window = None

    def monitors(self):
        import mss
        with mss.MSS() as camera:
            return [dict(index=i, **m) for i, m in enumerate(camera.monitors)]

    def _released_inputs(self):
        # 空闲时没有钩子，接管前必须同时检查普通字母键，避免吞掉接管前按键的 key-up。
        held = [key for key in range(1,256) if self.u.GetAsyncKeyState(key) & 0x8000]
        if held:
            codes = ', '.join(f'VK_{key:02X}' for key in held)
            raise DesktopPaused(f'请先松开按键或鼠标按钮再继续。当前按下：{codes}')

    def foreground(self):
        hwnd = self.u.GetForegroundWindow()
        if not hwnd:
            return None
        try:
            return window_identity(hwnd)
        except (DesktopError, OSError):
            return {'id': int(hwnd), 'unqueryable': True}

    def observe(self, monitor=None, require_foreground=False):
        # 启动应用时允许重新截图；这里只重试观察，绝不重发键鼠动作。
        for attempt in range(4):
            try:return self._capture(monitor)
            except DesktopPaused as error:
                if str(error)!='截图期间前台窗口变化，请重新观察' or attempt==3:raise
                self.control.wait(.12)

    def feedback_region(self, window, baseline_window, monitor):
        """前台换成小窗口时，排除任务栏和背景动画对稳定判断的干扰。"""
        if not window or window == baseline_window:
            return None
        hwnd = window.get('id')
        bounds = w.RECT()
        if not hwnd or not self.u.GetWindowRect(hwnd, c.byref(bounds)):
            return None
        width, height = monitor['width'], monitor['height']
        left = max(0, bounds.left-monitor['left'])
        top = max(0, bounds.top-monitor['top'])
        right = min(width, bounds.right-monitor['left'])
        bottom = min(height, bounds.bottom-monitor['top'])
        if right-left < 64 or bottom-top < 32 or (right-left)*(bottom-top) > .8*width*height:
            return None
        return (left,top,right,bottom)

    def _capture(self, monitor=None, *, feedback=None, epoch=None, evidence=None):
        import mss
        from PIL import Image
        self.control.checkpoint()
        self.desktop_check()
        if monitor is not None:
            if type(monitor) is not int or not 0 <= monitor < len(self.monitors()):
                raise ValueError('显示器编号无效；0 为多屏联合桌面')
            self.monitor_index = monitor
        began = time.perf_counter()
        observation = None
        with self.action_overlay.capture(), mss.MSS() as camera:
            if self.monitor_index >= len(camera.monitors):
                raise DesktopPaused('显示器列表已变化')
            selected = camera.monitors[self.monitor_index]
            while True:
                self.control.checkpoint(epoch)
                self.desktop_check()
                before = self.foreground()
                shot = camera.grab(selected)
                captured = time.time()
                if evidence is not None:
                    captured_mono = time.perf_counter()
                after = self.foreground()
                picture = Image.frombytes('RGB', shot.size, shot.bgra, 'raw', 'BGRX')
                elapsed = time.perf_counter() - began
                if feedback is not None:
                    region = self.feedback_region(after, feedback.initial_window, selected)
                    observation = feedback.sample(picture, after, elapsed, before == after, region)
                if evidence is not None:
                    done = evidence.sample(picture, after, before == after, (selected['left'], selected['top']),
                                           captured, captured_mono)
                    if done:
                        self.control.checkpoint(epoch)
                        if before != after:
                            raise DesktopPaused('取证窗末帧前台变化，请重新观察')
                        break
                    remaining = evidence.input_mono + evidence.duration - time.perf_counter()
                    self.control.wait(max(0, min(.055, remaining)), epoch)
                    continue
                if before == after and (feedback is None or observation is not None):
                    break
                if feedback is None or elapsed >= feedback.capture_limit:
                    raise DesktopPaused('截图期间前台窗口变化，请重新观察')
                self.control.wait(.055, epoch)
        sampling_done = time.perf_counter()
        self.signature = feedback.previous if isinstance(feedback, VisualFeedback) else signature(picture)
        identifier = uuid.uuid4().hex
        folder = self.frame_root / (datetime.now().strftime('%Y%m%d_%H%M%S_%f')+'_'+identifier[:8])
        folder.mkdir(parents=True)
        image = folder/'screenshot.png'
        picture.save(image)
        self.window = after
        frame = {'backend':'win32_system', 'scope':'desktop', 'frame_id':identifier, 'screenshot_id':identifier,
                 'image':str(image.resolve()), 'sha256':hashlib.sha256(image.read_bytes()).hexdigest(),
                 'size':list(picture.size), 'capture_origin':[selected['left'],selected['top']],
                 'capture_rect':[selected['left'],selected['top'],selected['left']+selected['width'],selected['top']+selected['height']],
                 'monitors':self.monitors(), 'monitor':self.monitor_index, 'window':after,
                 'observation_epoch':self.control.epoch, 'captured_unix':captured}
        self.signature_frame_id = identifier
        if observation is not None:
            observation['save_ms'] = round((time.perf_counter() - sampling_done) * 1000)
            frame['visual_feedback'] = observation
        atomic_json(folder/'frame.json',frame)
        self.last_capture_ms = {'observation_ms': round((sampling_done-began)*1000, 1),
                                'save_ms': round((time.perf_counter()-sampling_done)*1000, 1)}
        return folder/'frame.json',frame

    def feedback_baseline(self, frame, epoch, expected=None, evidence_request=None, watch_region=None):
        """在输入前重新取样，区分模型决策期间桌面自行发生的变化。"""
        import mss
        from PIL import Image
        if self.signature_frame_id != frame['frame_id']:
            raise DesktopPaused('采样基准帧已变化，请重新观察')
        self.control.checkpoint(epoch)
        self.desktop_check()
        with self.action_overlay.capture(), mss.MSS() as camera:
            if self.monitor_index >= len(camera.monitors):
                raise DesktopPaused('显示器列表已变化')
            selected = camera.monitors[self.monitor_index]
            if evidence_request is not None and self.foreground() != frame['window']:
                raise DesktopPaused('取证窗输入前的前台已变化，请重新观察')
            shot = camera.grab(selected)
            picture = Image.frombytes('RGB', shot.size, shot.bgra, 'raw', 'BGRX')
            if evidence_request is not None:
                if (self.foreground() != frame['window'] or list(picture.size) != frame['size']
                        or [selected['left'], selected['top']] != frame['capture_origin']):
                    raise DesktopPaused('取证窗输入前的前台或显示器已变化，请重新观察')
                return pixel_window.PixelWindow(frame, evidence_request, picture)
            baseline = signature(picture)
        window = frame['window']
        sampler = RegionFeedback(picture, window, watch_region) if watch_region else VisualFeedback(baseline, window, expected)
        return sampler, bool(changed_box(self.signature, baseline))

    def observe_after(self, feedback, epoch):
        return self._capture(feedback=feedback, epoch=epoch)

    def validate_frame(self, frame):
        self.control.checkpoint(frame['observation_epoch'])
        self.desktop_check()
        if frame['frame_id'] in self.consumed or frame.get('backend')!='win32_system':
            raise DesktopPaused('截图已经使用或类型不符')
        if frame['window']!=self.foreground() or frame['monitors']!=self.monitors():
            raise DesktopPaused('前台窗口或显示器状态变化，必须重新观察')
        if time.time()-frame['captured_unix']>300:
            raise DesktopPaused('截图已过期')
        if hashlib.sha256(Path(frame['image']).read_bytes()).hexdigest()!=frame['sha256']:
            raise DesktopError('截图哈希不符')

    def _screen_point(self, point, frame):
        x,y=point_on_source(point, frame['size'], frame['size'])
        return x+frame['capture_origin'][0],y+frame['capture_origin'][1]

    def _send(self, events, epoch):
        self.control.checkpoint(epoch)
        self.desktop_check()
        count=self.u.SendInput(len(events),(type(events[0])*len(events))(*events),c.sizeof(events[0]))
        self.input_events+=count
        if count!=len(events):
            raise DesktopError(f'SendInput 仅提交 {count}/{len(events)}，请重新观察；不自动重发')
        tracker = getattr(self, 'submission_tracker', None)
        if tracker is not None:
            tracker.submitted()

    def _chord(self, chord, epoch):
        codes=key_codes(chord)
        self.pressed_keys.update(codes)
        try:
            self._send([self._key(vk=v) for v in codes]+[self._key(vk=v,flags=2) for v in reversed(codes)],epoch)
            self.pressed_keys.clear()
        finally:
            self.release_owned_inputs()

    def execute(self, plan, frame, epoch=None):
        plan=validate_action(plan)
        epoch=self.control.epoch if epoch is None else epoch
        self.validate_frame(frame)
        self._released_inputs()
        self.consumed.add(frame['frame_id'])
        started=time.time();counter=self.input_events;components=[]
        action=plan['action']
        virtual=frame['monitors'][0]
        rect=[virtual['left'],virtual['top'],virtual['left']+virtual['width'],virtual['top']+virtual['height']]

        def move(point):
            x,y=self._screen_point(point,frame)
            ax,ay=absolute_point(x,y,rect)
            self._send([self._mouse(0xC001,ax,ay)],epoch)

        def click():
            button=plan.get('button','left');down,up={'left':(2,4),'right':(8,16),'middle':(32,64)}[button]
            for i in range(plan.get('click_count',1)):
                self.pressed_buttons.add(button)
                self._send([self._mouse(down),self._mouse(up)],epoch)
                self.pressed_buttons.discard(button)
                if i==0 and plan.get('click_count',1)==2:self.control.wait(.08,epoch)
            components.append({'action':'click','point':plan['point'],'button':button,'click_count':plan.get('click_count',1)})

        try:
            if plan.get('point') is not None:
                x,y=self._screen_point(plan['point'],frame)
                self.action_overlay.event('preview',{'screen_point':[x,y],'action':action,'target':action},'started')
            if action in ('click','fill_text','hover','drag','scroll'):
                move(plan['point'])
                components.append({'action':'move','point':plan['point']})
            codes=[MODIFIERS[x] for x in plan.get('modifiers',[])]
            if codes:
                self.pressed_keys.update(codes);self._send([self._key(vk=v) for v in codes],epoch)
                components.append({'action':'key_down','keys':plan['modifiers']})
            if action in ('click','fill_text'):click()
            if action in ('type_text','fill_text'):
                if plan.get('replace'):
                    self._chord('Ctrl+A',epoch);components.append({'action':'press_key','key':'Ctrl+A'})
                    self.control.wait(.08,epoch)
                text=plan['text'].replace('\r\n','\n').replace('\r','\n')
                pending=[]
                for ch in text:
                    if ch in '\n\t':
                        if pending:
                            self._send(pending,epoch);pending=[]
                            self.control.wait(.08,epoch)
                        self._chord('Enter' if ch=='\n' else 'Tab',epoch)
                        # WinUI 文本控件异步处理 Unicode 字符；等文字落入控件
                        # 后再发送下一行，避免 Enter 抢先改变插入位置。
                        self.control.wait(.08,epoch)
                    else:
                        raw=ch.encode('utf-16-le')
                        for i in range(0,len(raw),2):
                            unit=int.from_bytes(raw[i:i+2],'little')
                            pending.extend([self._key(scan=unit,flags=4),self._key(scan=unit,flags=6)])
                    if len(pending)>=128:
                        self._send(pending,epoch);pending=[];self.control.wait(.04,epoch)
                if pending:self._send(pending,epoch)
                self.control.wait(.12,epoch)
                components.append({'action':'type_text','text':plan['text']})
            elif action=='press_key':
                self._chord(plan['key'],epoch);components.append({'action':action,'key':plan['key']})
            elif action=='scroll':
                direction=plan.get('direction','down');delta=120*(1 if direction in ('up','right') else -1)
                with self.action_overlay.input_pass_through():
                    for _ in range(plan.get('steps',2)):
                        self._send([self._mouse(0x800 if direction in ('up','down') else 0x1000,data=delta)],epoch)
                        self.control.wait(.04,epoch)
                components.append({'action':action,'direction':direction,'steps':plan.get('steps',2),'modifiers':plan.get('modifiers',[])})
            elif action=='drag':
                self.pressed_buttons.add('left');self._send([self._mouse(2)],epoch)
                for i in range(1,21):
                    move([round(a+(b-a)*i/20) for a,b in zip(plan['point'],plan['end_point'])])
                    self.control.wait(max(.01,plan.get('duration_s',.3)/20),epoch)
                self._send([self._mouse(4)],epoch);self.pressed_buttons.discard('left')
                components.append({'action':action,'point':plan['point'],'end_point':plan['end_point']})
            elif action in ('hover','wait'):
                self.control.wait(plan.get('duration_s',.35),epoch)
                components.append({'action':action,'duration_s':plan.get('duration_s',.35)})
            self.release_owned_inputs()
            return {'action':action,'input_sent':self.input_events>counter,'submitted_events':self.input_events-counter,
                    'components':components,'executed_unix':started,'elapsed_s':time.time()-started,
                    'backend':'win32_system_sendinput','business_success':None}
        finally:
            self.release_owned_inputs()

    def window_action(self, identifier, action, bounds=None, expected=None):
        self.desktop_check();self.control.checkpoint()
        selected=next((v for v in windows() if v['id']==identifier),None)
        if not selected:raise DesktopError('窗口不存在，请刷新窗口列表')
        identity=window_identity(identifier)
        if expected is not None and any(identity.get(k)!=expected.get(k) for k in ('id','pid','app','process_created')):
            raise DesktopPaused('窗口身份变化或标识已被复用，请刷新窗口列表')
        bound=DesktopBackend(identity,self.control,self.frame_root,expected_executable=Path(identity['app']).name)
        if action=='activate':receipt=bound.activate_window()
        elif action in ('maximize','minimize','restore'):receipt=bound.set_window_state(action)
        elif action=='move_resize':
            if not isinstance(bounds,list) or len(bounds)!=4 or any(type(x) is not int for x in bounds) or min(bounds[2:])<100:
                raise ValueError('bounds 为 left,top,width,height；尺寸至少 100')
            receipt=bound.move_resize(*bounds)
        else:raise ValueError('窗口动作无效')
        return {'action':action,'window':selected,'result':receipt}


class SystemSession:
    def target_frame(self, frame, selector, epoch):
        """键盘批次切窗。只选择当前唯一匹配项，重新抓图并核对窗口身份。"""
        self.backend.validate_frame(frame)
        self.backend._released_inputs()
        title = selector.get('title','').casefold()
        matches = [v for v in windows() if matches_window_selector(v,selector)]
        if len(matches) != 1:
            raise DesktopPaused(f'匹配到 {len(matches)} 个目标窗口，请用 ga_windows 核对 app 与 title')
        target = matches[0]
        if not target['foreground']:
            self.backend.window_action(target['id'],'activate',expected=target)
        self.guest.control.checkpoint(epoch)
        _, current = self.backend.observe()
        seen = current.get('window') or {}
        if (any(target.get(k)!=seen.get(k) for k in ('id','pid','app','process_created'))
                or title not in seen.get('title','').casefold()):
            raise DesktopPaused('切换后的窗口身份或标题不符')
        return current

    def __init__(self, guest, identifier):
        self.guest,self.id=guest,identifier
        self.backend=SystemDesktopBackend(guest.control,guest.directory/'system_frames',guest.action_overlay,input_check(guest))
        self.frames={};self.last_frame_id=None;self.known_windows={}

    def observe(self,monitor=None):
        path,frame=self.backend.observe(monitor)
        self.frames={frame['frame_id']:frame};self.last_frame_id=frame['frame_id']
        if frame['window']:self.known_windows[frame['window']['id']]=frame['window']
        return self.guest.image(path,frame)

    def invoke(self,method,params):
        if params.get('session_id')!=self.id:raise RuntimeError('纯执行会话身份不符')
        if method=='system_status':
            return {'version':VERSION,'scope':'vm_desktop','session_id':self.id,'actions':list(ACTIONS),
                    'monitors':self.backend.monitors(),'foreground':self.backend.foreground(),
                    'paused':not self.guest.control.resume_event.is_set(),'model_requests':0}
        if method=='system_windows':
            values=windows();self.known_windows={v['id']:v for v in values}
            return {'windows':values}
        if method=='system_observe':return self.observe(params.get('monitor'))
        self.guest.control.checkpoint(params.get('epoch'))
        if method=='system_window':
            baseline = self.frames.get(self.last_frame_id)
            self.frames.clear()
            expected=self.known_windows.get(params['window_id'])
            if expected is None:raise DesktopPaused('先 ga_windows 或 ga_observe 获取窗口，再操作该窗口')
            if baseline:
                sampler, drift = self.backend.feedback_baseline(baseline, params.get('epoch'))
            receipt=self.backend.window_action(params['window_id'],params['action'],params.get('bounds'),expected)
            if baseline:
                path, frame = self.backend.observe_after(sampler, params.get('epoch'))
                frame['visual_feedback']['changed_before_input'] = drift
                self.frames = {frame['frame_id']: frame}
                self.last_frame_id = frame['frame_id']
                if frame['window']:
                    self.known_windows[frame['window']['id']] = frame['window']
                return dict(self.guest.image(path,frame),receipt=receipt,feedback=frame['visual_feedback'])
            self.guest.control.wait(.3)
            return dict(self.observe(),receipt=receipt)
        if method=='system_act':
            pixel_window.validate_request(params)
            request = params.get('evidence_window')
            actions=params.get('actions')
            if not isinstance(actions,list) or not 1<=len(actions)<=8:raise ValueError('每次 1～8 个动作')
            actions=[validate_action(v) for v in actions]
            selector=params.get('target_window')
            if selector is not None:
                validate_window_selector(selector)
                if any(a['action'] not in ('type_text','press_key') for a in actions):
                    raise ValueError('target_window 只能用于纯键盘批次')
            settle=params.get('settle_s',.35)
            if type(settle) not in (int,float) or not 0<=settle<=3:raise ValueError('settle_s 必须在 0～3 秒内')
            if request and params.get('frame_id') in self.frames:
                pixel_window.region(self.frames[params['frame_id']], request)
            frame=self.frames.get(params.get('frame_id'),None)
            if frame is None or frame['frame_id']!=self.last_frame_id:raise DesktopPaused('必须绑定最近一次观察，旧截图不可复用')
            # 坐标协议迁移后，旧客户端不能把小于 1000 的数静默当成像素。
            uses_geometry = any('point' in a or 'watch_region' in a for a in actions) or request
            if uses_geometry and params.get('coordinate_space') != 'source_px':
                raise ValueError('客户端需要截图像素协议；未发送输入')
            if uses_geometry:
                source_actions(params, frame['size'], frame['size'])
            self.frames.pop(frame['frame_id'])
            receipts=[];error=None;guard_stopped=False
            evidence = None
            target_info = None
            if selector is not None:
                try:
                    frame=self.target_frame(frame,selector,params['epoch'])
                    target_info={'id':frame['window']['id'],'title':frame['window']['title'],'app':selector['app']}
                except Exception as problem:
                    result=self.observe()
                    return dict(result,receipts=[],error={'message':str(problem),'unsent_actions':len(actions),
                                'task_input_sent':False},model_requests=0)
            for index,action in enumerate(actions):
                try:
                    step_started = time.perf_counter()
                    expected = action.get('expect_window')
                    adaptive = bool(expected or action.get('watch_region')) or ('settle_s' not in params and action['action'] != 'wait')
                    if request:
                        evidence = self.backend.feedback_baseline(frame, params['epoch'], evidence_request=request)
                    elif action.get('watch_region'):
                        sampler, drift = self.backend.feedback_baseline(frame, params['epoch'], watch_region=action['watch_region'])
                    elif adaptive:
                        sampler, drift = self.backend.feedback_baseline(frame, params['epoch'], expected)
                    baseline_done = time.perf_counter()
                    if evidence is None:
                        receipt=self.backend.execute(action,frame,params['epoch'])
                    else:
                        self.backend.submission_tracker = evidence
                        try:
                            receipt=self.backend.execute(action,frame,params['epoch'])
                        finally:
                            self.backend.submission_tracker = None
                        if evidence.input_mono is None:
                            raise DesktopError('执行器未确认输入提交时间，请重新观察')
                    input_done = time.perf_counter()
                    self.guest.actions+=1;receipts.append(receipt)
                    self.guest.log('system_action',session_id=self.id,before_frame_id=frame['frame_id'],plan=action,receipt=receipt)
                    before_id = frame['frame_id']
                    before_window = (frame.get('window') or {}).get('id')
                    fixed_wait_ms = 0.0
                    observe_started = time.perf_counter()
                    if evidence is not None:
                        path,frame=self.backend._capture(epoch=params['epoch'], evidence=evidence)
                    elif not adaptive:
                        wait_started = time.perf_counter()
                        self.guest.control.wait(settle if 'settle_s' in params else 0, params['epoch'])
                        fixed_wait_ms = (time.perf_counter()-wait_started)*1000
                        observe_started = time.perf_counter()
                        path,frame=self.backend.observe()
                    else:
                        path,frame=self.backend.observe_after(sampler, params['epoch'])
                        frame['visual_feedback']['changed_before_input'] = drift
                    observe_ms = (time.perf_counter()-observe_started)*1000
                    capture = getattr(self.backend, 'last_capture_ms', {})
                    receipt.update(before_frame_id=before_id, after_frame_id=frame['frame_id'])
                    receipt['stage_ms'] = {
                        'before_sample': round((baseline_done-step_started)*1000, 1),
                        'validate_and_execute': round((input_done-baseline_done)*1000, 1),
                        'feedback_and_save': round((time.perf_counter()-input_done)*1000, 1),
                        'fixed_wait': round(fixed_wait_ms, 1),
                        'explicit_wait': round((input_done-baseline_done)*1000, 1) if action['action']=='wait' else 0.0,
                        'observation': capture.get('observation_ms'),
                        'save': capture.get('save_ms'),
                        'observation_overhead': round(max(0, observe_ms-sum(capture.values())), 1),
                        'feedback_mode': 'evidence' if evidence is not None else ('adaptive' if adaptive else 'snapshot'),
                    }
                    if 'visual_feedback' in frame:
                        receipt['feedback'] = frame['visual_feedback']
                    if expected and not receipt['feedback']['window_ready']:
                        guard_stopped=True
                        error={'action_index':index,'message':'目标窗口未就绪。该动作已执行，后续动作未发送；请依据返回帧决定下一步。',
                               'result_may_be_partial':True,'unsent_actions':len(actions)-index-1}
                        break
                    if (selector and index+1<len(actions) and not expected
                            and (frame.get('window') or {}).get('id')!=before_window):
                        guard_stopped=True
                        error={'action_index':index,'message':'目标窗口已切换，后续键盘输入未发送。',
                               'result_may_be_partial':True,'unsent_actions':len(actions)-index-1}
                        break
                except Exception as problem:
                    error={'action_index':index,'message':str(problem),'result_may_be_partial':True,
                           'unsent_actions':len(actions)-index-1};break
            if error and not guard_stopped:
                self.backend.release_owned_inputs()
                try:result=self.observe()
                except Exception:result={}
            else:
                self.frames={frame['frame_id']:frame};self.last_frame_id=frame['frame_id']
                if frame.get('window'):
                    self.known_windows[frame['window']['id']] = frame['window']
                result=self.guest.image(path,frame)
                if evidence is not None and not error:
                    self.guest.control.checkpoint(params['epoch'])
                    result.update(evidence.result())
            if target_info:
                result['target_window']=target_info
            return dict(result,receipts=receipts,error=error,model_requests=0)
        raise ValueError('未知纯执行方法')


def input_check(guest):
    def check():
        return guest.desktop_check()
    return check
