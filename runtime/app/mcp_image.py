"""MCP 截图传输。原始 PNG 用于留档、身份校验及截图像素坐标。"""

import base64
import io
import hashlib

from PIL import Image


def encode_frame(raw, original=False, preview_path=None):
    data, mime = raw, "image/png"
    with Image.open(io.BytesIO(raw)) as source:
        if source.format != "PNG":
            raise ValueError("截图必须为 PNG")
        size = list(source.size)
        if not original:
            preview = source.convert("RGB")
            preview.thumbnail((2048, 2048), Image.Resampling.LANCZOS)
            encoded = io.BytesIO()
            preview.save(encoded, "JPEG", quality=88, subsampling=0)
            if encoded.tell() <= len(raw) * 0.8:
                data, mime, size = encoded.getvalue(), "image/jpeg", list(preview.size)
    if preview_path is not None and mime == "image/jpeg":
        preview_path.write_bytes(data)
    metadata = dict(
        image_binding_version='ga-dsh-image-binding-v1',
        attachment_sha256=hashlib.sha256(data).hexdigest(),
        image_size=size,
        image_mime_type=mime,
        image_bytes=len(data),
        original_png_bytes=len(raw),
    )
    return metadata, {
        "type": "image",
        "mimeType": mime,
        "data": base64.b64encode(data).decode("ascii"),
    }

def compact_result(value):
    """保留业务判断字段；完整采样和输入记录已由驱动归档。"""
    result = dict(value)
    frame = result.get('frame')
    if frame and not result.get('pixel_observation', {}).get('historical'):
        result['frame'] = {k: frame[k] for k in ('frame_id', 'image_size', 'image', 'window', 'scope', 'capture_origin', 'size') if k in frame}
        if frame.get('image_size') == frame.get('size'):
            result['frame'].pop('size', None)
    if result.get('error') is None:
        result.pop('error', None)
    if frame:
        result.pop('model_requests', None)

    def feedback(info):
        return {k: info[k] for k in ('state', 'scope', 'sample_ms', 'expected_window', 'window_matched',
                                     'window_ready', 'changed_before_input') if k in info and (k != 'changed_before_input' or info[k])}
    if 'feedback' in result:
        result['feedback'] = feedback(result['feedback'])
    if 'receipts' in result:
        result['receipts'] = [
            {**{k: step[k] for k in ('action', 'input_sent', 'submitted_events') if k in step},
             **({'feedback': feedback(step['feedback'])} if 'feedback' in step else {})}
            for step in result['receipts']]
    return result
