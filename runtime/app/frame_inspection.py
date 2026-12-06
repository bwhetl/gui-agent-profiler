"""从本次 MCP 已经返回的帧中读取像素。这个模块不依赖桌面或输入后端。"""
import base64
import hashlib
import io
import json
from pathlib import Path
import re
import time

from PIL import Image
from frame_coordinates import box_on_source, source_actions, executor_action


FRAME_ID = r"^[0-9a-f]{32}$"
MAX_SOURCE_EDGE = 16384
MAX_SOURCE_PIXELS = 32 * 1024 * 1024
MAX_SOURCE_BYTES = 48 * 1024 * 1024
MAX_CROP_PIXELS = 4 * 1024 * 1024
MAX_CROP_BYTES = 4 * 1024 * 1024


class FrameInspection:
    def __init__(self, directory):
        self.directory = Path(directory).resolve()
        self.returned = {}

    def remember(self, frame, view_size=None):
        self.returned[frame['frame_id']] = (frame['sha256'], view_size or frame['size'], frame['size'])

    def action_arguments(self, args):
        binding = self.returned.get(args['frame_id'])
        if binding is None:
            raise ValueError('frame_id 需要引用本会话返回的截图；未发送输入')
        return source_actions(dict(args, actions=[executor_action(a) for a in args['actions']]), binding[1], binding[2])

    def invoke(self, arguments, steps, save):
        began = time.perf_counter()
        entry = {'tool': 'ga_inspect', 'arguments': {}}
        try:
            frame_id = arguments.get('frame_id')
            box = arguments.get('box_px')
            if isinstance(frame_id, str) and re.fullmatch(FRAME_ID, frame_id):
                entry['arguments']['frame_id'] = frame_id
            if self.valid_box_values(box):
                entry['arguments']['box_px'] = box
            if set(arguments) != {'frame_id', 'box_px'}:
                raise ValueError('ga_inspect 仅接受 frame_id 和 box_px，两个参数均必填')
            metadata, data = self.inspect(frame_id, box)
            entry['result'] = metadata
            visible = {key: value for key, value in metadata.items() if key != 'source_sha256'}
            return {'content': [
                {'type': 'text', 'text': json.dumps(visible, ensure_ascii=False)},
                {'type': 'image', 'mimeType': 'image/png', 'data': base64.b64encode(data).decode('ascii')},
            ], 'isError': False}
        except Exception as error:
            entry['error'] = str(error)[:256]
            raise
        finally:
            entry.update(time=time.time(), elapsed_s=time.perf_counter() - began)
            steps.append(entry)
            save()

    @staticmethod
    def valid_box_values(box):
        return (isinstance(box, list) and len(box) == 4
                and all(type(n) is int and 0 <= n for n in box))

    def inspect(self, frame_id, box_px):
        if not isinstance(frame_id, str) or not re.fullmatch(FRAME_ID, frame_id) or frame_id not in self.returned:
            latest = next(reversed(self.returned), None)
            raise ValueError(f'只能检查本次 MCP 会话已返回的 frame_id；可查阅 {latest}' if latest else '请先观察并取得 frame_id')
        if not self.valid_box_values(box_px):
            raise ValueError('box_px 需要四个非负整数')
        left, top, right, bottom = box_px
        if left >= right or top >= bottom:
            raise ValueError('box_px 需要满足 left < right、top < bottom')

        path = self.directory / 'frames' / frame_id / 'screenshot.png'
        if path.resolve(strict=True) != path:
            raise ValueError('归档截图路径已重定向')
        with path.open('rb') as stream:
            raw = stream.read(MAX_SOURCE_BYTES + 1)
        if len(raw) > MAX_SOURCE_BYTES:
            raise ValueError('归档 PNG 超过源文件字节上限')
        if hashlib.sha256(raw).hexdigest() != self.returned[frame_id][0]:
            raise ValueError('归档截图哈希不符')
        with Image.open(io.BytesIO(raw), formats=('PNG',)) as source:
            width, height = source.size
            if max(width, height) > MAX_SOURCE_EDGE or width * height > MAX_SOURCE_PIXELS:
                raise ValueError('归档 PNG 超过源图像素上限')
            box = box_on_source(box_px, self.returned[frame_id][1], [width, height])
            crop_size = [box[2] - box[0], box[3] - box[1]]
            if crop_size[0] * crop_size[1] > MAX_CROP_PIXELS:
                raise ValueError('裁剪区域超过像素上限，请缩小 box_px')
            with source.crop(box) as crop:
                output = io.BytesIO()
                crop.save(output, 'PNG')
        data = output.getvalue()
        if len(data) > MAX_CROP_BYTES:
            raise ValueError('裁剪 PNG 超过字节上限，请缩小 box_px')
        metadata = {
            'kind': 'historical_frame_crop', 'source_frame_id': frame_id,
            'source_sha256': self.returned[frame_id][0], 'source_size_px': [width, height],
            'box_px': box_px, 'input_size_px': self.returned[frame_id][1], 'source_box_px_ltrb': box, 'image_size': crop_size,
            'image_mime_type': 'image/png', 'image_bytes': len(data), 'actionable': False,
            'coordinate_system': 'box_px 使用回传整图像素；source_box_px_ltrb 对应原图，均左上包含、右下不含。仅用于阅读历史证据；禁止依据裁剪图点击。',
        }
        return metadata, data
