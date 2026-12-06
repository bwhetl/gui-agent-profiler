"""验证两个后端的 PNG 原图、按大小择图和预览坐标尺寸。"""
import base64
import copy
import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'server'))
from driver import Driver
from host.driver import HostDriver
from mcp_image import encode_frame


class OriginalImageTests(unittest.TestCase):
    def test_detailed_desktop_uses_smaller_preview_and_original_can_be_requested(self):
        import random
        size = (2304, 720)
        picture = Image.frombytes("RGB", size, random.Random(7).randbytes(size[0]*size[1]*3))
        buffer = io.BytesIO()
        picture.save(buffer, "PNG")
        raw = buffer.getvalue()
        for original in (False, True):
            metadata, block = encode_frame(raw, original)
            encoded = base64.b64decode(block["data"])
            self.assertEqual(metadata["image_bytes"], len(encoded))
            if original:
                self.assertEqual(encoded, raw)
            else:
                self.assertEqual(block["mimeType"], "image/jpeg")
                self.assertEqual(metadata["image_size"], [2048,640])
                self.assertLessEqual(len(encoded), len(raw)*.8)

    def test_both_backends_preserve_landscape_and_portrait_png_bytes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for size in ((2560, 1440), (1440, 2560)):
                picture = Image.new('RGB', size, '#f7f3ec')
                picture.putpixel((size[0] - 1, size[1] - 1), (3, 17, 250))
                buffer = io.BytesIO(); picture.save(buffer, 'PNG')
                raw = buffer.getvalue()
                source = root / 'source.png'; source.write_bytes(raw)
                frame = {'frame_id': 'frame', 'image': str(source), 'size': list(size), 'monitor': 1,
                         'capture_origin': [0, 0], 'window': None, 'captured_unix': 123,
                         'sha256': hashlib.sha256(raw).hexdigest(), 'vm_id': 'test-vm',
                         'scope': 'host_desktop', 'target': 'host'}
                for kind in ('vm', 'host'):
                    with self.subTest(size=size, backend=kind):
                        value = {'frame': copy.deepcopy(frame)}
                        if kind == 'vm':
                            driver = Driver.__new__(Driver)
                            driver.vm_id = 'test-vm'; driver.directory = root / kind
                            image = driver.image(value)
                        else:
                            driver = HostDriver.__new__(HostDriver); driver.directory = root / kind
                            result = driver.result(value)
                            image = next(x for x in result['content'] if x['type'] == 'image')
                            value = json.loads(result['content'][0]['text'])
                        self.assertEqual(image['mimeType'], 'image/png')
                        self.assertEqual(base64.b64decode(image['data']), raw)
                        self.assertEqual(value['frame']['image_size'], list(size))
                        if kind == 'host':
                            self.assertNotIn('image_bytes', value['frame'])
                        else:
                            self.assertEqual(value['frame']['image_bytes'], len(raw))


if __name__ == '__main__':
    unittest.main()
