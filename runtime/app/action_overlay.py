"""客体操作提示层：只绘制，不注入输入，不取得焦点。"""
from contextlib import contextmanager
import ctypes
import threading
import time
import uuid


class ActionOverlay:
    def __init__(self):
        self.hwnd=None;self.error=None;self.current=None;self.enabled=False;self.hidden=False;self.requested=True;self.active=False
        self.done=threading.Event();self.ready=threading.Event();self.last_point=None;self.history=[]
        self.paint_count=0;self.last_paint_at=None
        self.context={'goal':'等待下一步', 'stage':'Agent 已连接'}
        self.capture_lock=threading.Lock();self.capture_ack=None;self.hud_only=False;self.input_ack=None
        self.thread=threading.Thread(target=self._run,name='ga-action-overlay',daemon=True);self.thread.start()
        if not self.ready.wait(5):raise RuntimeError('操作提示层启动超时')
        if self.error:raise RuntimeError(self.error)

    def enable(self,value):self.active=bool(value);self.enabled=self.active and self.requested

    def configure(self,enabled):self.requested=bool(enabled);self.enable(self.active);return self.snapshot()

    def update_context(self, goal='', stage=''):
        if goal: self.context['goal']=str(goal)[:180]
        if stage: self.context['stage']=str(stage)[:80]
        return self.snapshot()

    def event(self,kind,parameters,phase):
        if self.current and self.current['kind']==kind and phase!='started':parameters={**self.current['parameters'],**parameters}
        self.current={'kind':kind,'parameters':dict(parameters),'phase':phase,'time':time.time()}
        if parameters.get('goal'): self.context['goal']=parameters['goal'][:180]
        if kind=='preview': self.context['stage']='即将操作 · '+parameters.get('target','')[:60]
        elif phase=='started': self.context['stage']='正在操作'
        elif phase=='unknown_or_partial': self.context['stage']='操作结果待确认'
        else: self.context['stage']='操作已发出 · 正在核对画面'
        if phase!='started':
            import win32gui
            self.current['point']=list(win32gui.GetCursorPos())
        self.history.append(self.current);self.history=self.history[-32:]

    def snapshot(self):
        return {'ready':bool(self.hwnd),'enabled':self.enabled,'error':self.error,'point':self.last_point,
                'context':dict(self.context),'hud_only':self.hud_only,
                'last_action':self.current,'capture_exclusion':getattr(self,'capture_exclusion',False),
                'paint_count':self.paint_count,'last_paint_at':self.last_paint_at}

    @contextmanager
    def input_pass_through(self):
        """滚轮期间窗口只保留右上角目标面板，避免透明全屏窗口接收滚轮。"""
        with self.capture_lock:
            ack=threading.Event();self.hud_only=True;self.input_ack=ack
            try:
                if not ack.wait(2):raise RuntimeError('操作提示层未确认输入穿透')
                yield
            finally:self.hud_only=False;self.input_ack=None

    @contextmanager
    def capture(self):
        """截图期间同步隐藏；不把提示图案送进模型。"""
        self.capture_lock.acquire()
        self.hidden=True
        acknowledgement=threading.Event();self.capture_ack=acknowledgement
        try:
            # 窗口操作只由窗口所属线程执行并确认，避免跨线程同步消息死锁。
            if not acknowledgement.wait(2):raise RuntimeError('操作提示层未确认截图隐藏')
            yield
        finally:self.hidden=False;self.capture_ack=None;self.capture_lock.release()

    def _run(self):
        import win32gui as g,win32con as c,win32api as a
        try:
            cls=g.WNDCLASS();cls.hInstance=a.GetModuleHandle(None);cls.lpszClassName='GAOverlay_'+uuid.uuid4().hex
            cls.lpfnWndProc=self._message;atom=g.RegisterClass(cls);self.atom=atom
            self.origin=(a.GetSystemMetrics(76),a.GetSystemMetrics(77));self.size=(a.GetSystemMetrics(78),a.GetSystemMetrics(79))
            style=c.WS_EX_LAYERED|c.WS_EX_TRANSPARENT|c.WS_EX_NOACTIVATE|c.WS_EX_TOOLWINDOW|c.WS_EX_TOPMOST
            self.hwnd=g.CreateWindowEx(style,atom,'GUI-Agent 操作提示',c.WS_POPUP,*self.origin,*self.size,0,0,cls.hInstance,None)
            g.SetLayeredWindowAttributes(self.hwnd,a.RGB(1,2,3),225,c.LWA_COLORKEY|c.LWA_ALPHA)
            api=ctypes.windll.user32.SetWindowDisplayAffinity;api.argtypes=[ctypes.c_void_p,ctypes.c_uint];api.restype=ctypes.c_int
            # 客体直播需要提示层；GA 截图仍由 capture() 同步隐藏。
            api(self.hwnd,0);self.capture_exclusion=False;self.ready.set()
            previous=None;layout=None
            while not self.done.wait(.025):
                g.PumpWaitingMessages()
                if self.hidden:
                    g.ShowWindow(self.hwnd,c.SW_HIDE);ctypes.windll.dwmapi.DwmFlush()
                    acknowledgement=self.capture_ack
                    if acknowledgement:acknowledgement.set()
                    continue
                if layout != self.hud_only:
                    hx=max(16,self.size[0]-490)
                    rectangle=(self.origin[0]+hx,self.origin[1]+72,470,110) if self.hud_only else (*self.origin,*self.size)
                    g.SetWindowPos(self.hwnd,c.HWND_TOPMOST,*rectangle,c.SWP_NOACTIVATE|c.SWP_NOOWNERZORDER)
                    layout=self.hud_only;previous=None
                if self.input_ack:self.input_ack.set()
                visible=self.enabled
                if visible:
                    self.last_point=list(g.GetCursorPos());age=time.time()-self.current['time'] if self.current else 100
                    active=age<4
                    signature=(tuple(self.last_point),int(age*10) if active else -1,repr(self.context),self.current['time'] if self.current else None)
                    if signature!=previous or not g.IsWindowVisible(self.hwnd):
                        g.ShowWindow(self.hwnd,c.SW_SHOWNOACTIVATE);g.InvalidateRect(self.hwnd,None,False);g.UpdateWindow(self.hwnd);previous=signature
                elif g.IsWindowVisible(self.hwnd):g.ShowWindow(self.hwnd,c.SW_HIDE)
            g.DestroyWindow(self.hwnd);g.UnregisterClass(atom,cls.hInstance);self.hwnd=None
        except Exception as error:self.error=str(error);self.ready.set()

    def _message(self,hwnd,msg,wp,lp):
        import win32gui as g,win32con as c,win32api as a
        if msg==c.WM_MOUSEACTIVATE:return c.MA_NOACTIVATE
        if msg==c.WM_NCHITTEST:return c.HTTRANSPARENT
        if msg==c.WM_ERASEBKGND:return 1
        if msg!=c.WM_PAINT:return g.DefWindowProc(hwnd,msg,wp,lp)
        target,paint=g.BeginPaint(hwnd);objects=[]
        dc=g.CreateCompatibleDC(target);bitmap=g.CreateCompatibleBitmap(target,*self.size);old_bitmap=g.SelectObject(dc,bitmap)
        try:
            bg=g.CreateSolidBrush(a.RGB(1,2,3));objects.append(bg);g.FillRect(dc,(0,0,*self.size),bg)
            cursor=self.last_point or list(g.GetCursorPos());x,y=cursor[0]-self.origin[0],cursor[1]-self.origin[1]
            pen=g.CreatePen(c.PS_SOLID,2,a.RGB(75,220,195));brush=g.CreateSolidBrush(a.RGB(245,250,255));objects.extend([pen,brush])
            oldpen=g.SelectObject(dc,pen);oldbrush=g.SelectObject(dc,brush)
            g.Polygon(dc,[(x,y),(x+3,y+26),(x+9,y+19),(x+15,y+31),(x+20,y+28),(x+14,y+17),(x+24,y+17)])
            current=self.current;age=time.time()-current['time'] if current else 10
            click=next((e for e in reversed(self.history) if e['kind']=='click' and e.get('point') and time.time()-e['time']<4),None)
            if click:
                cx,cy=click['point'][0]-self.origin[0],click['point'][1]-self.origin[1];radius=24
                g.SelectObject(dc,g.GetStockObject(c.NULL_BRUSH));g.Ellipse(dc,cx-radius,cy-radius,cx+radius,cy+radius)
            if current and current['kind']=='preview':
                point=current['parameters'].get('screen_point')
                if point:
                    px,py=point[0]-self.origin[0],point[1]-self.origin[1]
                    g.SelectObject(dc,g.GetStockObject(c.NULL_BRUSH));g.Ellipse(dc,px-24,py-24,px+24,py+24)
                    g.MoveToEx(dc,px-32,py);g.LineTo(dc,px+32,py);g.MoveToEx(dc,px,py-32);g.LineTo(dc,px,py+32)
            label=''
            if current:
                kind=current['kind'];p=current['parameters'];g.SelectObject(dc,g.GetStockObject(c.NULL_BRUSH))
                if kind in ('click','hover','move'):
                    if age<4: g.Ellipse(dc,x-22,y-22,x+22,y+22)
                if kind=='drag':
                    start=p.get('screen_point');end=p.get('screen_end_point')
                    if start and end:g.MoveToEx(dc,start[0]-self.origin[0],start[1]-self.origin[1]);g.LineTo(dc,end[0]-self.origin[0],end[1]-self.origin[1])
                label={'click':('双击' if p.get('click_count')==2 else '右键' if p.get('button')=='right' else '点击'),
                       'type_text':'输入文字 · '+str(len(p.get('text','')))+' 字','replace_selection':'全选',
                       'press_key':p.get('key','快捷键'),'scroll':('Ctrl + 滚轮 · ' if p.get('scroll_modifier')=='Ctrl' else '')+{'up':'↑ 向上','down':'↓ 向下','left':'← 向左','right':'→ 向右'}.get(p.get('direction'),'滚动'),
                       'drag':'拖动','hover':'悬停'}.get(kind,'')
                if label and age<4:
                    g.SetTextColor(dc,a.RGB(235,255,250));g.SetBkMode(dc,c.OPAQUE);g.SetBkColor(dc,a.RGB(24,56,68))
                    lx=min(max(0,x+32),self.size[0]-260);ly=min(max(0,y+28),self.size[1]-35)
                    g.DrawText(dc,label,-1,(lx,ly,lx+250,ly+28),c.DT_LEFT|c.DT_SINGLELINE|c.DT_VCENTER)
            # 固定的目标与最近动作一直保留，避免一次提示闪过后无法理解进度。
            hx=max(16,self.size[0]-490);hy=72
            panel=g.CreateSolidBrush(a.RGB(31,49,43));objects.append(panel)
            g.FillRect(dc,(hx,hy,hx+470,hy+110),panel)
            lf=g.LOGFONT();lf.lfFaceName='Microsoft YaHei UI';lf.lfHeight=-17
            font=g.CreateFontIndirect(lf);objects.append(font);oldfont=g.SelectObject(dc,font)
            g.SetBkMode(dc,c.TRANSPARENT);g.SetTextColor(dc,a.RGB(227,240,231))
            g.DrawText(dc,'GUI Agent · '+self.context['stage'],-1,(hx+16,hy+10,hx+452,hy+34),c.DT_SINGLELINE|c.DT_END_ELLIPSIS)
            g.DrawText(dc,self.context['goal'],-1,(hx+16,hy+37,hx+452,hy+81),c.DT_WORDBREAK|c.DT_END_ELLIPSIS)
            g.SetTextColor(dc,a.RGB(162,199,175));g.DrawText(dc,'最近操作：'+(label or '准备中'),-1,(hx+16,hy+82,hx+452,hy+106),c.DT_SINGLELINE|c.DT_END_ELLIPSIS)
            g.SelectObject(dc,oldfont)
            g.SelectObject(dc,oldpen);g.SelectObject(dc,oldbrush)
            if self.hud_only:g.BitBlt(target,0,0,470,110,dc,hx,hy,c.SRCCOPY)
            else:g.BitBlt(target,0,0,*self.size,dc,0,0,c.SRCCOPY)
            self.paint_count+=1;self.last_paint_at=time.time()
        except Exception as error:self.error=str(error)
        finally:
            for obj in objects:g.DeleteObject(obj)
            g.SelectObject(dc,old_bitmap);g.DeleteObject(bitmap);g.DeleteDC(dc)
            g.EndPaint(hwnd,paint)
        return 0

    def close(self):self.done.set();self.thread.join(3)
