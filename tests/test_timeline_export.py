import io
import json
import os
from html.parser import HTMLParser
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image
from tools import export_timeline as exporter


class PayloadParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.payload = ""
        self.inside = False
        self.scripts = 0
        self.injected_images = 0

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "script":
            self.scripts += 1
            self.inside = attrs.get("id") == "offline-data"
        if tag == "img":
            self.injected_images += 1

    def handle_endtag(self, tag):
        if tag == "script":
            self.inside = False

    def handle_data(self, data):
        if self.inside:
            self.payload += data


class TimelineExportTests(unittest.TestCase):
    def value(self, before=None, after=None):
        return {"key":"codex/"+"a"*36,"title":"</script><img src=https://invalid.test onerror=alert(1)>",
                "events":[{"lane":"GA 工具","name":"ga_act","start":1,"end":2,
                           "detail":{"before":before,"after":after,"window":"<script>window.injected=true</script>"}}],
                "unlocated_events":[],"breakdown":{}}

    def test_json_script_injection_is_escaped_and_identical_pngs_are_deduplicated(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            run, a, b = "20260101_000000_ab123456", "a"*32, "b"*32
            png = io.BytesIO()
            Image.new("RGB",(12,8),"red").save(png,"PNG")
            for fid in (a,b):
                path = base/run/"frames"/fid/"screenshot.png"
                path.parent.mkdir(parents=True)
                path.write_bytes(png.getvalue())
            value = self.value(f"/frames/vm/{run}/{a}",f"/frames/vm/{run}/{b}")
            with patch.object(exporter.data,"timeline",return_value=value), patch.dict(exporter.data.RUNS,{"vm":base}):
                result = exporter.export_timeline(value["key"],base/"回放.html")
            self.assertEqual(result["unique_images"],1)
            self.assertEqual(result["image_references"],2)
            self.assertEqual(result["missing_image_references"],0)
            html = (base/"回放.html").read_text(encoding="utf-8")
            parser = PayloadParser()
            parser.feed(html)
            payload = json.loads(parser.payload)
            self.assertEqual(payload["timeline"]["title"],value["title"])
            self.assertEqual(parser.scripts,2)
            self.assertEqual(parser.injected_images,0)
            self.assertNotIn("</script><img",html)
            self.assertEqual(len(set(payload["image_refs"].values())),1)

    def test_missing_image_is_reported_and_arbitrary_urls_are_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            url = "/frames/vm/20260101_000000_ab123456/"+"a"*32
            value = self.value(after=url)
            with patch.object(exporter.data,"timeline",return_value=value), patch.dict(exporter.data.RUNS,{"vm":base}):
                result = exporter.export_timeline(value["key"],base/"缺图.html")
            self.assertEqual(result["unique_images"],0)
            self.assertEqual(result["missing_image_references"],1)
            self.assertEqual(value["events"][0]["detail"]["missing_images"],["返回帧"])
            for url in ("https://invalid.test/a.png","file:///C:/private.png","/frames/vm/../../private.png"):
                value = self.value(after=url)
                with patch.object(exporter.data,"timeline",return_value=value), self.assertRaises(ValueError):
                    exporter.export_timeline(value["key"],base/"不可生成.html")
            self.assertFalse((base/"不可生成.html").exists())

    @unittest.skipUnless(os.name == "nt","Windows真实junction")
    def test_export_does_not_embed_png_through_escaping_junction(self):
        import _winapi
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            root, outside = base/"runs",base/"outside"
            run, fid = "20260101_000000_ab123456", "a"*32
            (root/run/"frames").mkdir(parents=True)
            outside.mkdir()
            Image.new("RGB",(12,8),"red").save(outside/"screenshot.png")
            _winapi.CreateJunction(str(outside),str(root/run/"frames"/fid))
            value = self.value(after=f"/frames/vm/{run}/{fid}")
            with patch.object(exporter.data,"timeline",return_value=value),patch.dict(exporter.data.RUNS,{"vm":root}):
                result = exporter.export_timeline(value["key"],base/"拒绝外图.html")
            self.assertEqual(result["unique_images"],0)
            self.assertEqual(result["missing_image_references"],1)
            self.assertEqual(next(iter(result["missing"].values())),"outside_controlled_root_or_limit")
