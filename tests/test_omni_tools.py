"""Unit tests for omni_tools HTTP client and MCP tool dispatcher."""

from __future__ import annotations

import base64
from http.server import BaseHTTPRequestHandler, HTTPServer
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import unittest

from PIL import Image

from omni_tools.client import OmniImageClient, OmniImageError
from omni_tools.mcp_server import dispatch_tool


def _make_png_bytes(width: int, height: int, color: tuple[int, int, int] = (30, 120, 200)) -> bytes:
    buf = BytesIO()
    Image.new("RGB", (width, height), color).save(buf, format="PNG")
    return buf.getvalue()


class _FakeOmniHandler(BaseHTTPRequestHandler):
    recorded_requests: list[dict] = []
    status_override: int | None = None

    def log_message(self, format: str, *args) -> None:  # noqa: A002
        return

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length", "0"))
        raw_body = self.rfile.read(length)
        content_type = self.headers.get("Content-Type", "")
        self.recorded_requests.append(
            {
                "path": self.path,
                "content_type": content_type,
                "body": raw_body,
            }
        )
        if self.status_override is not None:
            self.send_response(self.status_override)
            self.end_headers()
            self.wfile.write(b'{"error":"upstream failure"}')
            return

        png = _make_png_bytes(64, 32)
        payload = {
            "data": [{"b64_json": base64.b64encode(png).decode("ascii")}],
            "stage_timings": {"encoder_ms": 180.5, "dit_ms": 920.0, "vae_ms": 210.2},
        }
        encoded = json.dumps(payload).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)


class OmniToolsTests(unittest.TestCase):
    def setUp(self) -> None:
        _FakeOmniHandler.recorded_requests = []
        _FakeOmniHandler.status_override = None
        self.server = HTTPServer(("127.0.0.1", 0), _FakeOmniHandler)
        self.port = self.server.server_port
        self.thread = Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    def test_generate_image_writes_disk_and_returns_compact_metadata(self) -> None:
        with TemporaryDirectory() as tmp:
            out_path = Path(tmp) / "out.png"
            client = OmniImageClient(base_url=f"http://127.0.0.1:{self.port}", output_dir=tmp)
            meta = dispatch_tool(
                client,
                "omni_generate_image",
                {
                    "prompt": "a clean system architecture diagram",
                    "size": "1024x1024",
                    "steps": 8,
                    "seed": 42,
                    "output_path": str(out_path),
                },
            )
            self.assertTrue(out_path.is_file())
            self.assertEqual((meta["width"], meta["height"]), (64, 32))
            self.assertEqual(meta["bytes"], out_path.stat().st_size)
            self.assertIn("stage_timings", meta)
            self.assertNotIn("b64_json", json.dumps(meta))
            req = json.loads(_FakeOmniHandler.recorded_requests[0]["body"].decode("utf-8"))
            self.assertEqual(req["seed"], 42)
            self.assertEqual(req["num_inference_steps"], 8)

    def test_edit_image_multipart_and_json_transports(self) -> None:
        with TemporaryDirectory() as tmp:
            ref1 = Path(tmp) / "ref1.png"
            ref2 = Path(tmp) / "ref2.png"
            ref1.write_bytes(_make_png_bytes(16, 16, (255, 0, 0)))
            ref2.write_bytes(_make_png_bytes(16, 16, (0, 255, 0)))
            out_mp = Path(tmp) / "edited_mp.png"
            out_js = Path(tmp) / "edited_js.png"

            client = OmniImageClient(base_url=f"http://127.0.0.1:{self.port}", output_dir=tmp)
            meta_mp = dispatch_tool(
                client,
                "omni_edit_image",
                {
                    "prompt": "turn cup blue",
                    "ref_images": [str(ref1), str(ref2)],
                    "strength": 0.65,
                    "output_path": str(out_mp),
                    "transport": "multipart",
                },
            )
            self.assertTrue(out_mp.is_file())
            self.assertEqual(meta_mp["width"], 64)
            self.assertIn("multipart/form-data", _FakeOmniHandler.recorded_requests[0]["content_type"])

            meta_js = dispatch_tool(
                client,
                "omni_edit_image",
                {
                    "prompt": "turn cup blue",
                    "ref_images": [str(ref1)],
                    "output_path": str(out_js),
                    "transport": "json",
                },
            )
            self.assertTrue(out_js.is_file())
            self.assertEqual(meta_js["height"], 32)
            body_js = json.loads(_FakeOmniHandler.recorded_requests[1]["body"].decode("utf-8"))
            self.assertTrue(body_js["image"].startswith("data:image/png;base64,"))

    def test_http_error_raises_omni_image_error(self) -> None:
        _FakeOmniHandler.status_override = 500
        with TemporaryDirectory() as tmp:
            client = OmniImageClient(base_url=f"http://127.0.0.1:{self.port}", output_dir=tmp)
            with self.assertRaises(OmniImageError):
                client.generate_image("failing request")


if __name__ == "__main__":
    unittest.main()
