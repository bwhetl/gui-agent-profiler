"""OpenAI-compatible HTTP client for vLLM-Omni image generation and editing.

Decodes generated images to disk and returns compact metadata (no raw Base64
payloads in tool responses) so multimodal agents do not bloat their context.
"""

from __future__ import annotations

import base64
from contextlib import ExitStack
from io import BytesIO
import mimetypes
import os
from pathlib import Path
import time
from typing import Any
from urllib.parse import urljoin
from uuid import uuid4

import requests


class OmniImageError(RuntimeError):
    """Raised when an Omni image generation or edit request fails."""


def _parse_size(size: str) -> tuple[int, int]:
    parts = size.lower().split("x")
    if len(parts) != 2:
        raise ValueError(f"Invalid image size {size!r}; expected '<width>x<height>'")
    w, h = int(parts[0]), int(parts[1])
    if w <= 0 or h <= 0:
        raise ValueError(f"Image dimensions must be positive, got {size!r}")
    return w, h


def _inspect_dimensions(raw: bytes) -> tuple[int | None, int | None]:
    try:
        from PIL import Image

        with Image.open(BytesIO(raw)) as img:
            return int(img.width), int(img.height)
    except Exception:
        return None, None


def _extract_stage_timings(payload: dict[str, Any]) -> dict[str, Any] | None:
    for key in ("stage_timings", "timings", "metrics"):
        val = payload.get(key)
        if isinstance(val, dict) and val:
            return val
    usage = payload.get("usage")
    if isinstance(usage, dict):
        timings = usage.get("stage_timings") or usage.get("timings")
        if isinstance(timings, dict) and timings:
            return timings
    return None


class OmniImageClient:
    """Thin HTTP client for vLLM-Omni `/v1/images/generations` and `/v1/images/edits`."""

    def __init__(
        self,
        base_url: str | None = None,
        model: str | None = None,
        api_key: str | None = None,
        output_dir: str | Path | None = None,
        timeout_s: float = 180.0,
        session: requests.Session | None = None,
    ) -> None:
        self.base_url = (
            base_url
            or os.environ.get("OMNI_BASE_URL")
            or "http://127.0.0.1:8000"
        ).rstrip("/") + "/"
        self.model = model or os.environ.get("OMNI_MODEL") or "Qwen-Image-2.1-Turbo"
        self.api_key = api_key if api_key is not None else os.environ.get("OMNI_API_KEY", "")
        self.output_dir = Path(
            output_dir or os.environ.get("OMNI_OUTPUT_DIR") or "./omni_outputs"
        ).resolve()
        self.timeout_s = float(timeout_s)
        self._session = session or requests.Session()

    def _headers(self) -> dict[str, str]:
        headers: dict[str, str] = {}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        return headers

    def _resolve_output_path(self, output_path: str | Path | None, prefix: str) -> Path:
        if output_path:
            target = Path(output_path).expanduser().resolve()
        else:
            target = self.output_dir / f"{prefix}_{int(time.time())}_{uuid4().hex[:8]}.png"
        target.parent.mkdir(parents=True, exist_ok=True)
        return target

    def _decode_and_save(self, payload: dict[str, Any], target: Path) -> bytes:
        data = payload.get("data")
        if not isinstance(data, list) or not data or not isinstance(data[0], dict):
            raise OmniImageError("Response missing non-empty 'data[0]' image entry")
        item = data[0]
        if item.get("b64_json"):
            raw = base64.b64decode(item["b64_json"])
        elif item.get("url"):
            resp = self._session.get(item["url"], headers=self._headers(), timeout=self.timeout_s)
            if resp.status_code >= 400:
                raise OmniImageError(f"Failed to fetch image URL ({resp.status_code}): {resp.text[:240]}")
            raw = resp.content
        else:
            raise OmniImageError("Image response contained neither 'b64_json' nor 'url'")
        target.write_bytes(raw)
        return raw

    def _build_metadata(
        self,
        *,
        target: Path,
        raw: bytes,
        elapsed_ms: float,
        model: str,
        payload: dict[str, Any],
        requested_size: str,
    ) -> dict[str, Any]:
        width, height = _inspect_dimensions(raw)
        if width is None or height is None:
            width, height = _parse_size(requested_size)
        meta: dict[str, Any] = {
            "output_path": str(target),
            "width": width,
            "height": height,
            "bytes": len(raw),
            "elapsed_ms": round(elapsed_ms, 2),
            "model": model,
        }
        timings = _extract_stage_timings(payload)
        if timings is not None:
            meta["stage_timings"] = timings
        return meta

    def generate_image(
        self,
        prompt: str,
        *,
        size: str = "1024x1024",
        steps: int = 8,
        seed: int | None = None,
        output_path: str | Path | None = None,
        model: str | None = None,
        negative_prompt: str | None = None,
        guidance_scale: float | None = None,
        extra_body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Generate an image via `/v1/images/generations` and persist it to disk."""
        if not prompt or not prompt.strip():
            raise ValueError("prompt must be non-empty")
        _parse_size(size)
        chosen_model = model or self.model
        body: dict[str, Any] = {
            "model": chosen_model,
            "prompt": prompt,
            "size": size,
            "n": 1,
            "response_format": "b64_json",
            "num_inference_steps": int(steps),
        }
        if seed is not None:
            body["seed"] = int(seed)
        if negative_prompt is not None:
            body["negative_prompt"] = negative_prompt
        if guidance_scale is not None:
            body["guidance_scale"] = float(guidance_scale)
        if extra_body:
            body.update(extra_body)

        url = urljoin(self.base_url, "v1/images/generations")
        t0 = time.perf_counter()
        resp = self._session.post(
            url,
            json=body,
            headers=self._headers(),
            timeout=self.timeout_s,
        )
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        if resp.status_code >= 400:
            raise OmniImageError(f"Image generation failed ({resp.status_code}): {resp.text[:300]}")
        payload = resp.json()
        target = self._resolve_output_path(output_path, "omni_gen")
        raw = self._decode_and_save(payload, target)
        return self._build_metadata(
            target=target,
            raw=raw,
            elapsed_ms=elapsed_ms,
            model=chosen_model,
            payload=payload,
            requested_size=size,
        )

    def edit_image(
        self,
        prompt: str,
        ref_images: list[str | Path],
        *,
        size: str = "1024x1024",
        strength: float | None = None,
        steps: int = 8,
        seed: int | None = None,
        output_path: str | Path | None = None,
        model: str | None = None,
        transport: str = "multipart",
        extra_body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Edit one or more reference images via `/v1/images/edits` and persist output."""
        if not prompt or not prompt.strip():
            raise ValueError("prompt must be non-empty")
        if not ref_images:
            raise ValueError("ref_images must contain at least one image path")
        _parse_size(size)
        resolved_refs = [Path(p).expanduser().resolve() for p in ref_images]
        for ref in resolved_refs:
            if not ref.is_file():
                raise FileNotFoundError(f"Reference image not found: {ref}")

        chosen_model = model or self.model
        url = urljoin(self.base_url, "v1/images/edits")
        t0 = time.perf_counter()

        if transport == "multipart":
            form_data: dict[str, str] = {
                "model": chosen_model,
                "prompt": prompt,
                "size": size,
                "n": "1",
                "response_format": "b64_json",
                "num_inference_steps": str(int(steps)),
            }
            if strength is not None:
                form_data["strength"] = str(float(strength))
            if seed is not None:
                form_data["seed"] = str(int(seed))
            if extra_body:
                for k, v in extra_body.items():
                    form_data[k] = str(v)

            field_name = "image" if len(resolved_refs) == 1 else "image[]"
            with ExitStack() as stack:
                files = []
                for ref in resolved_refs:
                    mime, _ = mimetypes.guess_type(ref.name)
                    fh = stack.enter_context(ref.open("rb"))
                    files.append((field_name, (ref.name, fh, mime or "image/png")))
                resp = self._session.post(
                    url,
                    data=form_data,
                    files=files,
                    headers=self._headers(),
                    timeout=self.timeout_s,
                )
        elif transport == "json":
            encoded_refs = []
            for ref in resolved_refs:
                mime, _ = mimetypes.guess_type(ref.name)
                b64 = base64.b64encode(ref.read_bytes()).decode("ascii")
                encoded_refs.append(f"data:{mime or 'image/png'};base64,{b64}")
            body: dict[str, Any] = {
                "model": chosen_model,
                "prompt": prompt,
                "image": encoded_refs[0] if len(encoded_refs) == 1 else encoded_refs,
                "size": size,
                "n": 1,
                "response_format": "b64_json",
                "num_inference_steps": int(steps),
            }
            if strength is not None:
                body["strength"] = float(strength)
            if seed is not None:
                body["seed"] = int(seed)
            if extra_body:
                body.update(extra_body)
            resp = self._session.post(
                url,
                json=body,
                headers=self._headers(),
                timeout=self.timeout_s,
            )
        else:
            raise ValueError(f"Unsupported transport {transport!r}; expected 'multipart' or 'json'")

        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        if resp.status_code >= 400:
            raise OmniImageError(f"Image edit failed ({resp.status_code}): {resp.text[:300]}")
        payload = resp.json()
        target = self._resolve_output_path(output_path, "omni_edit")
        raw = self._decode_and_save(payload, target)
        return self._build_metadata(
            target=target,
            raw=raw,
            elapsed_ms=elapsed_ms,
            model=chosen_model,
            payload=payload,
            requested_size=size,
        )
