"""用显式测量建议一次屏幕拖动。此离线入口只读 JSON，无 GUI 或输入后端。"""
from __future__ import annotations

import argparse
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np


class Refusal(ValueError):
    def __init__(self, reason: str, detail: str):
        super().__init__(detail)
        self.reason = reason


def fields(value: Any, required: set[str], label: str) -> dict:
    if not isinstance(value, dict) or set(value) != required:
        raise Refusal("invalid_input", f"{label} 需要字段 {', '.join(sorted(required))}")
    return value


def pixels(value: Any, size: int, label: str) -> tuple[int, ...]:
    if not isinstance(value, list) or len(value) != size:
        raise Refusal("invalid_input", f"{label} 需要 {size} 个整数屏幕坐标")
    if any(type(v) is not int or abs(v) > 2**30 for v in value):
        raise Refusal("invalid_input", f"{label} 含无效的屏幕坐标")
    return tuple(value)


def check_box(box: tuple[int, ...], roi: tuple[int, ...], margin: int, label: str) -> None:
    left, top, right, bottom = box
    if right <= left or bottom <= top:
        raise Refusal("invalid_box", f"{label} 必须是非退化外框")
    x, y, end_x, end_y = roi
    if min(left - x, top - y, end_x - 1 - right, end_y - 1 - bottom) < margin:
        raise Refusal("unsafe_margin", f"{label} 距画布边缘不足 {margin} 像素")


def scope(value: Any) -> dict:
    obj = fields(value, {"app", "version", "tool", "settings", "roi"}, "context")
    for key in ("app", "version", "tool", "settings"):
        if not isinstance(obj[key], str) or not obj[key].strip():
            raise Refusal("invalid_context", f"context.{key} 需要非空文本")
    left, top, right, bottom = pixels(obj["roi"], 4, "context.roi")
    if right <= left or bottom <= top:
        raise Refusal("invalid_context", "画布 ROI 需要正的宽和高")
    return obj


@dataclass(frozen=True)
class Sample:
    start: tuple[int, ...]
    end: tuple[int, ...]
    box: tuple[int, ...]

    @property
    def feature(self) -> tuple[int, int, int]:
        return 1, self.end[0] - self.start[0], self.end[1] - self.start[1]

    @property
    def offsets(self) -> np.ndarray:
        return np.asarray(self.box, dtype=float) - np.asarray(self.start * 2, dtype=float)


def samples(block: dict, roi: tuple[int, ...], minimum: int, label: str) -> list[Sample]:
    items = block["samples"]
    if not isinstance(items, list) or len(items) < minimum:
        raise Refusal("insufficient_samples", f"{label} 至少需要 {minimum} 次测量")
    result = []
    for index, item in enumerate(items, start=1):
        origin = f"{label}[{index}]"
        row = fields(item, {"start", "end", "box"}, origin)
        start = pixels(row["start"], 2, origin + ".start")
        end = pixels(row["end"], 2, origin + ".end")
        box = pixels(row["box"], 4, origin + ".box")
        if end[0] <= start[0] or end[1] <= start[1]:
            raise Refusal("unsupported_direction", "本版本只接受向右下方的非零拖动")
        if not all(roi[0] <= x < roi[2] and roi[1] <= y < roi[3] for x, y in (start, end)):
            raise Refusal("unsafe_input_point", f"{origin} 的输入点超出画布")
        check_box(box, roi, 3, origin + ".box")
        result.append(Sample(start, end, box))
    signatures = {(r.start, r.end) for r in result}
    if len(signatures) != len(result):
        raise Refusal("duplicate_probe", f"{label} 存在重复手势")
    return result


def suggest(payload: Any) -> dict:
    """每次从同一显式上下文的拟合和独立验证记录重新判断，返回 JSON 可序列化结果。"""
    try:
        return _suggest(payload)
    except Refusal as error:
        return {"accepted": False, "reason": error.reason, "detail": str(error)}
    except np.linalg.LinAlgError:
        return {"accepted": False, "reason": "numerical_failure", "detail": "线性系统求解失败"}


def _suggest(payload: Any) -> dict:
    data = fields(payload, {"calibration", "verification", "request"}, "顶层")
    training = fields(data["calibration"], {"context", "samples"}, "calibration")
    verification = fields(data["verification"], {"context", "samples"}, "verification")
    request = fields(data["request"], {"context", "target_box"}, "request")
    context = scope(training["context"])
    if scope(verification["context"]) != context or scope(request["context"]) != context:
        raise Refusal("context_mismatch", "应用、版本、工具、设置和画布 ROI 必须逐项相同")
    roi = tuple(context["roi"])
    fit = samples(training, roi, 5, "calibration.samples")
    checks = samples(verification, roi, 2, "verification.samples")
    if {(r.start, r.end) for r in fit} & {(r.start, r.end) for r in checks}:
        raise Refusal("verification_not_independent", "验证记录重复了拟合手势")
    target = pixels(request["target_box"], 4, "request.target_box")
    check_box(target, roi, 4, "目标外框")

    # 用起点作坐标原点。每条边的偏移均允许同时依赖横向与纵向拖距。
    x = np.asarray([r.feature for r in fit], dtype=float)
    y = np.asarray([r.offsets for r in fit])
    if np.linalg.matrix_rank(x) != 3:
        raise Refusal("unidentifiable_fit", "探针需要提供至少三个非共线的宽高组合")
    normalized = (x[:, 1:] - x[:, 1:].mean(axis=0)) / x[:, 1:].std(axis=0)
    if np.linalg.cond(normalized) > 100:
        raise Refusal("unidentifiable_fit", "探针宽高组合接近共线")
    coefficients = np.linalg.lstsq(x, y, rcond=None)[0]
    fit_error = float(np.max(np.abs(x @ coefficients - y)))
    if fit_error > 2:
        raise Refusal("non_affine_fit", f"拟合的最大边误差为 {fit_error:.2f} px，上限为 2 px")

    # 列顺序是左、上、右、下；两对相减给出宽和高的映射。
    spans = coefficients[:, 2:] - coefficients[:, :2]
    singular_values = np.linalg.svd(spans[1:], compute_uv=False)
    if singular_values[1] < 0.2 or singular_values[0] / singular_values[1] > 12:
        raise Refusal("uncontrollable_extents", "两条轴无法稳定、独立地反求")
    check_errors = [float(np.max(np.abs(r.feature @ coefficients - r.offsets))) for r in checks]
    if max(check_errors) > 2:
        raise Refusal("verification_failed", f"独立验证的最大边误差为 {max(check_errors):.2f} px")

    target_span = np.asarray(target[2:], dtype=float) - np.asarray(target[:2], dtype=float)
    delta = np.linalg.solve(spans[1:].T, target_span - spans[0])
    lower = x[:, 1:].min(axis=0) * 0.5
    upper = x[:, 1:].max(axis=0) * 1.5
    if np.any(delta < lower) or np.any(delta > upper):
        raise Refusal("outside_calibrated_range", "目标需要的拖距超出实测范围的保守窗口")
    feature = np.asarray([1.0, *delta])
    start = np.rint(np.asarray(target[:2]) - (feature @ coefficients)[:2]).astype(int)
    end = np.rint(start + delta).astype(int)
    if any(not (roi[0] + 2 <= a < roi[2] - 2 and roi[1] + 2 <= b < roi[3] - 2)
           for a, b in (start, end)):
        raise Refusal("unsafe_input_point", "反解的屏幕起点或终点过于接近画布边缘")
    actual_feature = np.asarray([1.0, *(end - start)])
    predicted = actual_feature @ coefficients + np.tile(start, 2)
    quantization_error = float(np.max(np.abs(predicted - target)))
    if quantization_error > 2:
        raise Refusal("quantization_error", "反解取整后的预期外框误差超过 2 px")
    return {
        "accepted": True,
        "context": context,
        "start": start.tolist(),
        "end": end.tolist(),
        "predicted_box": predicted.round(6).tolist(),
        "fit_max_edge_error_px": round(fit_error, 6),
        "verification_max_edge_errors_px": [round(v, 6) for v in check_errors],
        "rounding_max_edge_error_px": round(quantization_error, 6),
        "offset_coefficients": coefficients.round(8).tolist(),
        "span_singular_values": singular_values.round(8).tolist(),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path, help="包含拟合、独立验证和目标的 UTF-8 JSON")
    args = parser.parse_args()
    try:
        with args.input.open(encoding="utf-8-sig") as stream:
            result = suggest(json.load(stream))
    except (OSError, UnicodeError, ValueError) as error:
        result = {"accepted": False, "reason": "unreadable_input", "detail": str(error)}
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["accepted"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
