"""有界的动作后像素取证。只在调用方明确传入感兴趣区域时实例化。"""
import base64
import hashlib
import io
import time

from PIL import Image, ImageChops
from frame_coordinates import box_on_source

from visual_feedback import signature, VisualFeedback, changed_box, THRESHOLD


PROTOCOL = 'ga-pixel-window-v2'
MAX_SAMPLES = 24
MAX_PIXELS = 512 * 1024
MAX_BYTES = 512 * 1024
MAX_DURATION_MS = 1200
DEFAULT_DURATION_MS = 800
SCHEMA = {'type': 'object', 'additionalProperties': False, 'required': ['box_px'],
          'description': '按需观察当前前台已知区域的短暂像素变化。限一个单击或按键。可能增加等待与一张历史图，像素变化不能证明任务成功。',
          'properties': {
              'box_px': {'type': 'array', 'minItems': 4, 'maxItems': 4,
                           'items': {'type': 'integer', 'minimum': 0},
                           'description': '整张截图上的 [左,上,右,下]，原生 ROI 上限 524288 像素。'},
              'duration_ms': {'type': 'integer', 'minimum': 300, 'maximum': MAX_DURATION_MS,
                              'default': DEFAULT_DURATION_MS}}}


def validate_request(params):
    if 'evidence_window' not in params:
        return
    request = params['evidence_window']
    if not isinstance(request, dict) or set(request) - {'box_px', 'duration_ms'}:
        raise ValueError('evidence_window 仅支持 box_px 和 duration_ms')
    box = request.get('box_px')
    if (not isinstance(box, list) or len(box) != 4 or any(type(n) is not int for n in box)
            or not (0 <= box[0] < box[2] and 0 <= box[1] < box[3])):
        raise ValueError('evidence_window.box_px 需要四个整数，0≤左<右、0≤上<下')
    duration = request.get('duration_ms', DEFAULT_DURATION_MS)
    if type(duration) is not int or not 300 <= duration <= MAX_DURATION_MS:
        raise ValueError('evidence_window.duration_ms 需要 300～1200 的整数')
    actions = params.get('actions')
    if (not isinstance(actions, list) or len(actions) != 1 or not isinstance(actions[0], dict)
            or actions[0].get('action') not in ('click', 'press_key') or actions[0].get('click_count', 1) != 1
            or actions[0].get('modifiers') or 'watch_region' in actions[0] or 'expect_window' in actions[0] or 'settle_s' in params
            or 'target_window' in params):
        raise ValueError('evidence_window 仅支持当前前台的一次普通单击或按键，不能与多动作、修饰单击、settle_s、expect_window 或 target_window 合用')


class EvidencePreflightError(ValueError):
    """尺寸只能绑定最近一张图判断。拒绝时保留控制与该 frame。"""


def region(frame, request):
    width, height = frame['size']
    box = box_on_source(request['box_px'], frame['size'], frame['size'])
    if (box[2] - box[0]) * (box[3] - box[1]) > MAX_PIXELS:
        raise EvidencePreflightError('evidence_window 原生像素超过 524288，请缩小 ROI；未发送输入')
    if width * height > 16 * 1024 * 1024 or max(width, height) > 8192:
        raise EvidencePreflightError('evidence_window 源图超过 16 Mi 像素或 8192 边长；未发送输入')
    if not frame.get('window') or not frame['window'].get('id') or frame['window'].get('unqueryable'):
        raise EvidencePreflightError('evidence_window 需要可核实的前台窗口；未发送输入')
    return box


def difference_score(first, second):
    # 分母固定为 ROI 分析像素数，短光标/单线不能成为独立历史证据。
    box = changed_box(first, second)
    if not box or min(box[2] - box[0], box[3] - box[1]) < 2:
        return 0
    r, g, b = ImageChops.difference(first, second).split()
    mask = ImageChops.lighter(ImageChops.lighter(r, g), b).point(THRESHOLD)
    return mask.histogram()[255] / (first.width * first.height)


class PixelWindow:
    def __init__(self, frame, request, baseline):
        self.box = region(frame, request)
        self.size = tuple(frame['size'])
        self.origin = tuple(frame['capture_origin'])
        self.foreground = frame['window']
        self.box_px = request['box_px']
        self.duration = request.get('duration_ms', DEFAULT_DURATION_MS) / 1000
        self.feedback = VisualFeedback(signature(baseline.crop(self.box)), self.foreground)
        self.candidates = []
        self.samples = 0
        self.invalid = None
        self.first_sample_ms = None
        self.input_mono = self.input_unix = None
        self.history_png = None

    def submitted(self):
        # 最后一次成功的 SendInput 返回时刻。鼠标移动与单击可有两次提交。
        self.input_mono = time.perf_counter()
        self.input_unix = time.time()

    def sample(self, picture, window, coherent, origin, captured, mono):
        elapsed = mono - self.input_mono
        ms = round(elapsed * 1000, 2)
        if self.first_sample_ms is None:
            self.first_sample_ms = ms
        self.samples += 1
        if not coherent or window != self.foreground or picture.size != self.size or origin != self.origin:
            self.invalid = 'window_or_geometry_changed'
            self.candidates.clear()
        done = elapsed >= self.duration or self.samples >= MAX_SAMPLES or bool(self.invalid and coherent)
        if not self.invalid:
            roi = picture.crop(self.box)
            state = self.feedback.sample(roi, window, elapsed, coherent)
            sig = self.feedback.previous
            if done:
                self.select(sig, mono)
            elif state and state['state'] == 'settled':
                strength = difference_score(self.feedback.baseline, sig)
                if strength:
                    same = next((c for c in self.candidates if not changed_box(c['sig'], sig)), None)
                    if same is not None:
                        same['stable_s'] = max(same['stable_s'], elapsed - self.feedback.quiet_since)
                    elif len(self.candidates) < 4:
                        self.candidates.append(dict(sig=sig, roi=roi, mono=mono, unix=captured, ms=ms,
                                                    strength=strength, stable_s=elapsed - self.feedback.quiet_since))
        if done:
            self.final_sample_ms = ms
            self.final_unix = captured
        return done

    def select(self, final, mono):
        eligible = []
        for c in self.candidates:
            score = min(c['strength'], difference_score(c['sig'], final))
            if score and c['mono'] < mono:
                eligible.append((score, c['stable_s'], -c['mono'], c))
        if not eligible:
            return
        best = max(eligible, key=lambda x: x[:3])[3]
        output = io.BytesIO()
        best['roi'].save(output, 'PNG')
        if output.tell() > MAX_BYTES:
            self.invalid = 'historical_png_exceeds_limit'
            return
        self.history_png = output.getvalue()
        self.history = {
            'kind': 'historical_pixel_change', 'actionable': False, 'captured_unix': best['unix'],
            'after_input_ms': best['ms'], 'source_size_px': list(self.size), 'capture_origin': list(self.origin),
            'box_px': self.box_px, 'source_box_px_ltrb': list(self.box),
            'image_size': list(best['roi'].size), 'image_mime_type': 'image/png',
            'image_bytes': len(self.history_png), 'sha256': hashlib.sha256(self.history_png).hexdigest(),
        }

    def result(self):
        meta = {'samples': self.samples, 'requested_ms': round(self.duration * 1000),
                'box_px': self.box_px, 'input_submitted_unix': self.input_unix,
                'first_sample_after_input_ms': self.first_sample_ms, 'latest_sample_after_input_ms': self.final_sample_ms,
                'latest_captured_unix': self.final_unix, 'business_success': None,
                'meaning': '仅观察到像素。历史裁剪不可用于点击；最后一张是最新可操作整图。'}
        if self.history_png is None:
            meta['history_omitted'] = self.invalid or 'no_distinct_stable_pixels'
            return {'pixel_observation': meta}
        meta['historical'] = self.history
        return {'pixel_observation': meta, 'history_png_base64': base64.b64encode(self.history_png).decode('ascii')}


def take_history(value, final_path):
    """从瞬态传输中移出图片，归档仅写二进制文件和元数据。"""
    encoded = value.pop('history_png_base64', None)
    observation = value.get('pixel_observation') or {}
    meta = observation.get('historical')
    if encoded is None:
        if meta is not None:
            raise ValueError('历史图声明缺少对应 PNG')
        return None
    frame = value['frame']
    if (not isinstance(meta, dict) or not isinstance(encoded, str) or len(encoded) > 4 * ((MAX_BYTES + 2) // 3)
            or meta.get('kind') != 'historical_pixel_change' or meta.get('actionable') is not False
            or 'frame_id' in meta or value.get('error') or meta['source_size_px'] != frame['size']
            or meta['capture_origin'] != frame['capture_origin'] or meta['box_px'] != observation['box_px']
            or not (0 <= meta['after_input_ms'] < observation['latest_sample_after_input_ms'])
            or observation['latest_captured_unix'] != frame['captured_unix']):
        raise ValueError('历史图协议、时序、来源或长度无效')
    box = box_on_source(meta['box_px'], frame['size'], frame['size'])
    if list(box) != meta['source_box_px_ltrb'] or [box[2] - box[0], box[3] - box[1]] != meta['image_size']:
        raise ValueError('历史图区域与源图不符')
    raw = base64.b64decode(encoded, validate=True)
    if len(raw) > MAX_BYTES or len(raw) != meta['image_bytes'] or hashlib.sha256(raw).hexdigest() != meta['sha256']:
        raise ValueError('历史图字节或哈希无效')
    with Image.open(io.BytesIO(raw), formats=('PNG',)) as im:
        if list(im.size) != meta['image_size'] or im.width * im.height > MAX_PIXELS:
            raise ValueError('历史图尺寸无效')
        im.verify()
    (final_path.parent / 'historical_pixels.png').write_bytes(raw)
    return {'type': 'image', 'mimeType': 'image/png', 'data': encoded}
