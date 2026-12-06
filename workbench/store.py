"""读取 GA 原始证据，独立保存界面反馈；不发起 VM 操作。"""
import base64
from datetime import datetime, timezone
import io
import json
import os
from pathlib import Path
import re
import threading
import time
import uuid

import psutil
from PIL import Image
from workbench.documents import write_material

STATES = ('待处理', '处理中', '待验收', '已完成')
IDENTIFIER = re.compile(r'^[A-Za-z0-9_-]{1,100}$')


def identifier(value):
    if not isinstance(value, str) or not IDENTIFIER.fullmatch(value):
        raise ValueError('记录标识无效')
    return value


def read_json(path):
    for attempt in range(6):
        try:
            return json.loads(Path(path).read_text(encoding='utf-8'))
        except PermissionError:
            if attempt == 5:
                raise
            time.sleep(.01 * (attempt + 1))


def save_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + '.' + uuid.uuid4().hex + '.tmp')
    try:
        temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')
        for attempt in range(10):
            try:
                os.replace(temporary, path)
                return
            except PermissionError:
                if attempt == 9:
                    raise
                time.sleep(.02 * (attempt + 1))
    finally:
        temporary.unlink(missing_ok=True)


def action_text(action):
    name = action.get('action')
    point = action.get('point')
    location = f' ({point[0]}, {point[1]})' if point else ''
    prefix = '+'.join(action.get('modifiers', []))
    prefix = prefix + '+' if prefix else ''
    if name == 'click':
        button = {'left': '左键', 'right': '右键', 'middle': '中键'}.get(action.get('button', 'left'), '')
        return prefix + button + ('双击' if action.get('click_count') == 2 else '点击') + location
    if name == 'drag':
        return prefix + '拖动' + location + ' → ' + str(action.get('end_point'))
    if name in ('type_text', 'fill_text'):
        text = action.get('text', '')
        return ('填写' if name == 'fill_text' else '输入') + '：' + text
    if name == 'press_key':
        return '按键 ' + action.get('key', '')
    if name == 'scroll':
        direction = {'up': '上', 'down': '下', 'left': '左', 'right': '右'}.get(action.get('direction', 'down'), '')
        return prefix + '向' + direction + '滚动 ' + str(action.get('steps', 2)) + ' 格' + location
    if name == 'hover':
        return '移动鼠标' + location
    if name == 'wait':
        return '等待 ' + str(action.get('duration_s', .35)) + ' 秒'
    return str(name or '观察')


def public_record(value):
    """调试时输入过的工作台认证片段不进入网页的工具详情。"""
    if isinstance(value, str):
        return re.sub(r'(#token=)[A-Za-z0-9_-]+', r'\1[认证已省略]', value)
    if isinstance(value, dict):
        return {key: public_record(item) for key, item in value.items()}
    if isinstance(value, list):
        return [public_record(item) for item in value]
    return value


def lease_owner(path):
    try:
        lease = read_json(path)
        process = psutil.Process(lease['pid'])
        if process.create_time() <= lease['since'] and process.is_running():
            return lease['owner']
    except (FileNotFoundError, psutil.NoSuchProcess):
        pass
    return None


def step_error(step):
    return step.get('error') or (step.get('result') or {}).get('error')


class Store:
    def __init__(self, records, data, vm_leases=None):
        self.records = Path(records).resolve()
        self.data = Path(data).resolve()
        self.vm_leases = vm_leases or {}
        self.lock = threading.RLock()
        self.cache = {}

    def record_path(self, session):
        return self.records / identifier(session) / 'session.json'

    def load_record(self, session):
        path = self.record_path(session)
        stat = path.stat()
        revision = f'{stat.st_mtime_ns}:{stat.st_size}'
        with self.lock:
            cached = self.cache.get(session)
            if cached and cached[0] == revision:
                return cached[1], revision
            value = read_json(path)
            if value.get('runtime_kind') != 'ga-windows-independent':
                raise ValueError('不是独立 GA 记录')
            self.cache[session] = (revision, value)
            return value, revision

    def metadata(self):
        path = self.data / 'session_labels.json'
        return read_json(path) if path.exists() else {}

    def session_status(self, raw, owners):
        status = raw.get('status', 'created')
        if status == 'created' and any(step_error(step) for step in raw.get('steps', [])):
            return 'start_failed'
        if status != 'running':
            return status
        vm_id = raw.get('vm_id')
        path = self.vm_leases.get(vm_id)
        if not path:
            return 'unverified'
        if vm_id not in owners:
            try:
                owners[vm_id] = lease_owner(path)
            except (OSError, ValueError, KeyError, TypeError, psutil.Error):
                return 'unverified'
        owner = owners[vm_id]
        return 'running' if owner and owner == raw.get('session_id') else 'interrupted'

    def sessions(self):
        labels = self.metadata()
        result = []
        owners = {}
        for path in self.records.glob('*/session.json'):
            try:
                raw, revision = self.load_record(path.parent.name)
                steps = raw.get('steps', [])
                result.append({
                    'id': path.parent.name, 'revision': revision,
                    'label': labels.get(path.parent.name, {}).get('label', ''),
                    'purpose': labels.get(path.parent.name, {}).get('purpose', 'task'),
                    'status': self.session_status(raw, owners),
                    'started': raw.get('started_unix'), 'finished': raw.get('finished_unix'),
                    'actions': sum(len(s.get('arguments', {}).get('actions', [])) for s in steps),
                    'frames': sum(bool((s.get('result') or {}).get('frame')) for s in steps),
                    'errors': sum(bool(step_error(s)) for s in steps),
                })
            except (OSError, ValueError, KeyError):
                continue
        return sorted(result, key=lambda row: row.get('started') or 0, reverse=True)

    def set_label(self, session, value):
        self.load_record(session)
        label = str(value.get('label', '')).strip()
        purpose = value.get('purpose', 'task')
        if len(label) > 100 or purpose not in ('task', 'workbench_test'):
            raise ValueError('名称或记录用途无效')
        with self.lock:
            labels = self.metadata()
            labels[session] = {'label': label, 'purpose': purpose}
            save_json(self.data / 'session_labels.json', labels)
        return labels[session]

    def session(self, session):
        raw, revision = self.load_record(session)
        steps, previous = [], None
        for index, item in enumerate(raw.get('steps', [])):
            item = public_record(item)
            result = item.get('result') or {}
            frame = result.get('frame') or {}
            current = frame.get('frame_id')
            error = step_error(item)
            if isinstance(error, dict):
                error = error.get('message') or json.dumps(error, ensure_ascii=False)
            tool = item.get('tool', '')
            args = item.get('arguments') or {}
            if not current and not error:
                continue
            actions = args.get('actions', [])
            if tool == 'ga_window':
                descriptions = ['窗口：' + {'activate': '聚焦', 'maximize': '最大化', 'restore': '还原',
                    'minimize': '最小化', 'move_resize': '调整位置与尺寸'}.get(args.get('action'), str(args.get('action')))]
            elif actions:
                descriptions = [action_text(a) for a in actions]
            else:
                descriptions = ['观察画面' if tool == 'ga_observe' else tool]
            receipts = result.get('receipts', [])
            steps.append({
                'id': index, 'tool': tool, 'time': item.get('time'),
                'elapsed_s': item.get('elapsed_s'), 'descriptions': descriptions,
                'before': previous, 'after': current, 'size': frame.get('size'),
                'window': frame.get('window'), 'error': error,
                'actions': item.get('source_actions', actions), 'pixel_actions': 'source_actions' in item, 'receipts': receipts,
                'submitted_events': sum(r.get('submitted_events', 0) for r in receipts),
                'input_sent': any(r.get('input_sent') for r in receipts),
                'raw': item,
            })
            if current:
                previous = current
        return {'id': session, 'revision': revision, 'status': self.session_status(raw, {}),
                'started': raw.get('started_unix'), 'vm_id': raw.get('vm_id'),
                'label': self.metadata().get(session, {}).get('label', ''),
                'steps': steps, 'raw_count': len(raw.get('steps', []))}

    def image_path(self, session, frame):
        raw, _ = self.load_record(session)
        identifier(frame)
        # 只接受该会话已登记的帧；从受控目录定位，不读取记录里的任意绝对路径。
        if not any((s.get('result', {}).get('frame') or {}).get('frame_id') == frame for s in raw.get('steps', [])):
            raise FileNotFoundError('该步骤没有此图片')
        root = (self.records / identifier(session)).resolve()
        path = (root / 'frames' / frame / 'screenshot.png').resolve()
        if not path.is_relative_to(root):
            raise ValueError('图片路径无效')
        return path

    def feedback_path(self, key):
        return self.data / 'feedback' / identifier(key) / 'feedback.json'

    def feedback(self, key):
        return read_json(self.feedback_path(key))

    def feedback_list(self):
        result = []
        for path in (self.data / 'feedback').glob('*/feedback.json'):
            value = read_json(path)
            result.append({k: value.get(k) for k in ('id', 'title', 'description', 'status', 'created',
                'updated', 'context', 'annotation_count', 'item_count')})
        return sorted(result, key=lambda x: x['created'], reverse=True)

    @staticmethod
    def decode_picture(value):
        if not isinstance(value, str) or not value.startswith('data:image/') or ',' not in value:
            raise ValueError('请提供 PNG、JPEG 或 WebP 图片')
        raw = base64.b64decode(value.split(',', 1)[1], validate=True)
        if len(raw) > 12 * 1024 * 1024:
            raise ValueError('图片请控制在 12 MB 以内')
        with Image.open(io.BytesIO(raw)) as picture:
            if picture.width * picture.height > 20_000_000:
                raise ValueError('图片尺寸过大')
            picture.load()
            buffer = io.BytesIO()
            picture.convert('RGB').save(buffer, format='PNG')
            return buffer.getvalue(), [picture.width, picture.height]

    def create_feedback(self, body, build):
        items = body.get('items')
        if not isinstance(items, list) or not 1 <= len(items) <= 50:
            raise ValueError('每张截图支持 1～50 条修改意见')
        normalized, sketches, seen = [], {}, set()
        for item in items:
            key, description = item.get('id'), str(item.get('description', '')).strip()
            if type(key) is not int or not 1 <= key <= 999 or key in seen:
                raise ValueError('意见编号无效或重复')
            if not description or len(description) > 10000:
                raise ValueError(f'请填写意见 {key} 的文字（最多一万字）')
            scope = item.get('scope', 'region')
            if scope not in ('region', 'page'):
                raise ValueError('意见的定位范围无效')
            if item.get('sketch'):
                sketches[key] = self.decode_picture(item['sketch'])[0]
            normalized.append({'id': key, 'description': description, 'scope': scope,
                               'status': '待处理', 'has_sketch': key in sketches})
            seen.add(key)
        annotations = body.get('annotations', [])
        if not isinstance(annotations, list) or len(annotations) > 200:
            raise ValueError('标注数量过多')
        for annotation in annotations:
            if annotation.get('item_id') not in seen:
                raise ValueError('每个标注必须归属已有的意见编号')
            if annotation.get('kind') not in ('rect', 'arrow', 'pen'):
                raise ValueError('标注类型无效')
            points = annotation.get('points')
            if not isinstance(points, list) or not 2 <= len(points) <= 2000:
                raise ValueError('标注点数量无效')
            for point in points:
                if not isinstance(point, list) or len(point) != 2 or any(
                        type(v) not in (float, int) or not 0 <= v <= 1 for v in point):
                    raise ValueError('标注坐标必须在画面范围内')
        for item in normalized:
            if item['scope'] == 'region' and not any(a['item_id'] == item['id'] for a in annotations):
                raise ValueError(f"请为意见 {item['id']} 标注区域，或选择“整张界面”")
        capture, size = self.decode_picture(body.get('capture'))
        context = body.get('context') or {}
        session = context.get('session')
        if session:
            record = self.session(session)
            step = context.get('step')
            if step is not None and step not in [s['id'] for s in record['steps']]:
                raise ValueError('反馈所关联的步骤不存在')
        # 不保存整个浏览器 URL，以免 fragment/查询参数带入认证信息。
        context = {key: context.get(key) for key in ('session', 'step', 'before', 'after', 'view')}
        context['build'] = build
        identifier_value = uuid.uuid4().hex
        folder = self.feedback_path(identifier_value).parent
        folder.mkdir(parents=True)
        (folder / 'capture.png').write_bytes(capture)
        for key, sketch in sketches.items():
            (folder / f'sketch-{key}.png').write_bytes(sketch)
        now = datetime.now(timezone.utc).isoformat()
        description = '\n'.join(f"{i['id']}. {i['description']}" for i in normalized)
        value = {'id': identifier_value, 'title': normalized[0]['description'].splitlines()[0][:40],
            'description': description, 'status': '待处理', 'created': now, 'updated': now,
            'context': context, 'capture_size': size, 'annotations': annotations,
            'annotation_count': len(annotations), 'items': normalized, 'item_count': len(normalized), 'history': []}
        write_material(folder, value)
        save_json(folder / 'feedback.json', value)
        return value

    def update_feedback(self, key, body):
        with self.lock:
            value = self.feedback(key)
            state = body.get('status', value['status'])
            message = str(body.get('message', '')).strip()
            evidence = body.get('evidence_session')
            item_id = body.get('item_id')
            if item_id is not None and item_id not in [i['id'] for i in value['items']]:
                raise ValueError('意见编号不存在')
            if 'status' not in body and item_id is not None:
                state = next(i['status'] for i in value['items'] if i['id'] == item_id)
            if state not in STATES or len(message) > 10000:
                raise ValueError('处理状态或说明无效')
            if evidence:
                self.load_record(evidence)
            now = datetime.now(timezone.utc).isoformat()
            for item in value['items']:
                if item_id is None or item['id'] == item_id:
                    item['status'] = state
            states = [i['status'] for i in value['items']]
            value['status'] = ('已完成' if all(s == '已完成' for s in states) else '待验收' if '待验收' in states
                               else '处理中' if any(s in ('处理中', '已完成') for s in states) else '待处理')
            value['updated'] = now
            value['history'].append({'time': now, 'status': state, 'message': message,
                                      'evidence_session': evidence, 'build': body.get('build'), 'item_id': item_id})
            save_json(self.feedback_path(key), value)
            write_material(self.feedback_path(key).parent, value, render_images=False)
            return value
