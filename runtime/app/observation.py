"""轻量运行事件：调用处只入队；文件写入和可选采集由独立线程处理。"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
import json
from pathlib import Path
import queue
import sys
import threading
import time
import traceback
import uuid
from functools import lru_cache

from project_paths import ROOT, CONFIG

SETTINGS_PATH = CONFIG / 'observability.json'
DEFAULTS = {'enabled': True, 'capture_error_stack': False, 'capture_process_resources': False,
            'metrics': {'enabled': False, 'mode': 'scrape', 'url': '', 'interval_s': 10, 'timeout_s': 3}}
_current = ContextVar('agent_observation', default=None)
_scope = ContextVar('agent_observation_scope', default={})
_parent_span = ContextVar('agent_parent_span',default=None)
_collector = ContextVar('agent_timing_collector',default=None)


def settings(path=SETTINGS_PATH):
    value = json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}
    return {**DEFAULTS, **value, 'metrics': {**DEFAULTS['metrics'], **value.get('metrics', {})}}


@lru_cache(maxsize=512)
def relative(path):
    if path is None:
        return None
    try:
        return Path(path).resolve().relative_to(ROOT).as_posix()
    except ValueError:
        return str(path)


def source_location(frame):
    return {'file': relative(frame.f_code.co_filename), 'function': frame.f_code.co_name,
            'line': frame.f_lineno, 'meaning': '记录时的位置；仅提供当前源码参考，不维护旧版对应关系'}


class TraceRecorder:
    def __init__(self, directory, config=None, *, capacity=4096):
        self.directory = Path(directory)
        self.config = config if config is not None else settings()
        self.run_id = self.directory.name
        self.path = self.directory / 'trace.jsonl'
        self.queue = queue.Queue(maxsize=capacity)
        self.stop_event = threading.Event()
        self.lock = threading.Lock()
        self.sequence = 0
        self.dropped = 0
        self.written = 0
        self.error = None
        self.started = time.perf_counter()
        self.started_unix=time.time()
        self.thread = None

    def start(self):
        if self.config['enabled']:
            self.thread = threading.Thread(target=self._write, name='agent-observation-writer', daemon=True)
            self.thread.start()
        return self

    def emit(self, event_name, *, source=None, occurred_at=None, **values):
        if not self.config['enabled'] or self.stop_event.is_set():
            return
        with self.lock:
            self.sequence += 1
            item = {'schema_version': 1, 'event_id': uuid.uuid4().hex, 'seq': self.sequence,
                    'run_id': self.run_id, 'event': event_name, 'occurred_at': time.time() if occurred_at is None else occurred_at,
                    'elapsed_s': round(time.perf_counter() - self.started, 6),
                    **_scope.get(), 'source': source, 'data': values}
            try:
                self.queue.put_nowait(item)
            except queue.Full:
                self.dropped += 1

    def _write(self):
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            with self.path.open('a', encoding='utf-8', buffering=1) as stream:
                while not self.stop_event.is_set() or not self.queue.empty():
                    try:
                        item = self.queue.get(timeout=.1)
                    except queue.Empty:
                        continue
                    item['written_at'] = time.time()
                    if self.config['capture_process_resources']:
                        try:
                            import resource_observation
                            item['process_resources'] = resource_observation.sample()
                        except Exception as error:
                            item['resource_sampling_error'] = type(error).__name__
                    stream.write(json.dumps(item, ensure_ascii=False, default=str, allow_nan=False) + '\n')
                    self.written += 1
        except Exception as error:
            self.error = f'{type(error).__name__}: {error}'

    def close(self):
        self.stop_event.set()
        if self.thread:
            self.thread.join(2)
        status = {'enabled': self.config['enabled'], 'emitted': self.sequence,
                  'duration_s':time.perf_counter()-self.started,'started_unix':self.started_unix,
                  'enqueued': self.sequence - self.dropped, 'written': self.written,
                  'dropped': self.dropped, 'writer_error': self.error,
                  'writer_still_running': bool(self.thread and self.thread.is_alive()),
                  'capture_error_stack': self.config['capture_error_stack'],
                  'capture_process_resources': self.config['capture_process_resources']}
        try:
            (self.directory / 'observation_status.json').write_text(json.dumps(status, ensure_ascii=False, indent=2), encoding='utf-8')
        except OSError:
            pass
        return status


def bind(recorder):
    return _current.set(recorder)


def unbind(token):
    _current.reset(token)


@contextmanager
def scope(**values):
    token = _scope.set({**_scope.get(), **values})
    try:
        yield
    finally:
        _scope.reset(token)


def emit(event_name, **values):
    recorder = _current.get()
    if recorder:
        recorder.emit(event_name, source=source_location(sys._getframe(1)), **values)


def failure(event_name, error, **values):
    recorder = _current.get()
    if recorder:
        if recorder.config['capture_error_stack']:
            values['error_stack'] = ''.join(traceback.format_exception(error))
        recorder.emit(event_name, source=source_location(sys._getframe(1)), error_type=type(error).__name__,
                      error=str(error), **values)


def identity():
    recorder = _current.get()
    return {'run_id': recorder.run_id, **_scope.get()} if recorder else {}


@contextmanager
def collect_timings():
    value={'started':time.perf_counter(),'spans':[]}
    token=_collector.set(value)
    try:yield value
    finally:
        value['duration_s']=time.perf_counter()-value['started']
        _collector.reset(token)


@contextmanager
def span(name,lane,**attributes):
    """只打阶段时间戳；不截图、不采样进程、不等待写盘。"""
    recorder=_current.get();collector=_collector.get()
    if recorder and recorder.stop_event.is_set():recorder=None
    if (not recorder or not recorder.config.get('enabled')) and collector is None:
        yield None;return
    identifier=uuid.uuid4().hex;started=time.perf_counter();parent=_parent_span.get()
    token=_parent_span.set(identifier);status='completed'
    try:yield identifier
    except BaseException:
        status='failed';raise
    finally:
        finished=time.perf_counter();_parent_span.reset(token)
        origin=recorder.started if recorder else collector['started']
        value={'id':identifier,'parent_id':parent,'name':name,'lane':lane,'start_s':started-origin,
               'end_s':finished-origin,'duration_s':finished-started,'status':status,'attributes':attributes,
               'clock':'host' if recorder else 'rpc_local','placement':'measured'}
        if recorder:recorder.emit('timing.span',**value)
        if collector is not None:
            collector['spans'].append(dict(value,start_s=started-collector['started'],end_s=finished-collector['started'],clock='rpc_local'))


def import_remote_timing(value,started,finished,method):
    recorder=_current.get()
    if not recorder or not recorder.config.get('enabled') or not value:return
    duration=value.get('duration_s',0)
    slack=max(0,finished-started-duration);anchor=started-recorder.started+slack/2
    for item in value.get('spans',[]):
        recorder.emit('timing.span',**{**item,'id':'guest_'+item['id'],'parent_id':'guest_'+item['parent_id'] if item.get('parent_id') else _parent_span.get(),
            'start_s':anchor+item['start_s'],'end_s':anchor+item['end_s'],'clock':'guest',
            'placement':'rpc_center_estimate','placement_uncertainty_s':slack/2,'rpc_method':method})


def import_server_timing(value,started,finished,request_id):
    """服务端使用自身单调时钟测量；跨机位置用客户端请求区间约束。"""
    import math
    recorder=_current.get()
    if not recorder or not recorder.config.get('enabled') or not value:return
    if value.get('request_id')!=request_id:raise ValueError('服务端计时请求标识不匹配')
    duration=value['duration_s']
    if not math.isfinite(duration) or duration<0 or duration>finished-started+.2:raise ValueError('服务端计时区间无效')
    slack=max(0,finished-started-duration);anchor=started-recorder.started+slack/2
    for item in value['spans']:
        a,b=item['start_s'],item['end_s']
        if not all(math.isfinite(x) for x in (a,b)) or not -.01<=a<=b<=duration+.01:raise ValueError('服务端阶段计时超出请求区间')
    for item in value['spans']:
        recorder.emit('timing.span',id='server_'+item['id'],parent_id=_parent_span.get(),name=item['name'],lane=item['lane'],
            start_s=anchor+item['start_s'],end_s=anchor+item['end_s'],duration_s=item['duration_s'],status='completed',
            clock='server',placement='request_interval_center_estimate',placement_uncertainty_s=slack/2,
            attributes={**item.get('attributes',{}),'request_id':request_id,'provider':'server'})


@contextmanager
def component(kind, backend, receipts, **parameters):
    """只记录实际进入的子动作；输入返回值只证明事件提交，不证明界面效果。"""
    start = backend.input_events
    item = {'kind': kind, 'parameters': parameters, 'started_at': time.time(), 'status': 'started'}
    receipts.append(item)
    overlay=getattr(backend,'action_overlay',None)
    if overlay:overlay.event(kind,parameters,'started')
    emit('executor.component_started', component_index=len(receipts), kind=kind, parameters=parameters)
    try:
        yield
        item['status'] = 'submitted' if backend.input_events > start else 'completed_without_input'
    except Exception as error:
        item['status'] = 'unknown_or_partial'
        failure('executor.component_failed', error, component_index=len(receipts), kind=kind)
        raise
    finally:
        item.update(finished_at=time.time(), submitted_events=backend.input_events - start)
        emit('executor.component_finished', component_index=len(receipts), **item)
        if overlay:overlay.event(kind,parameters,item['status'])
