# SPDX-License-Identifier: Apache-2.0
# Copyright Neural Magic / GuideLLM contributors.
# 来自 vllm-project/guidellm 2aeb2fbdd80e0b08d45dd318a9152737751b2a40。
# 仅提取无压测引擎依赖的渲染函数；资源读取改为相邻的固定版本目录。
from __future__ import annotations
import json
import math
from pathlib import Path
from typing import Any
from collections.abc import Sequence
ASSET_ROOT = Path(__file__).parent / 'upstream/guidellm/src/guidellm/benchmark/outputs/html_report'

def render_html_report(view: dict[str, Any]) -> str:
    """
    Render the packaged HTML template with report view data.

    :param view: Compact report dictionary from :func:`build_report_view`
    :return: Complete HTML document string
    """
    pkg = ASSET_ROOT
    template = (pkg / "template.html").read_text(encoding="utf-8")
    css = (pkg / "report.css").read_text(encoding="utf-8")
    js = (pkg / "report.js").read_text(encoding="utf-8")
    payload = json.dumps(view, ensure_ascii=False, allow_nan=False).replace(
        "<", "\\u003c"
    )
    html = (
        template.replace("__GUIDELLM_REPORT_CSS__", css)
        .replace("__GUIDELLM_REPORT_JS__", js)
        .replace("__GUIDELLM_REPORT_JSON__", payload)
        .replace(
            "__GUIDELLM_STATIC_TABLE__",
            _build_static_summary_table(view.get("runs") or []),
        )
        .replace(
            "__GUIDELLM_WARNINGS__",
            _build_warnings_html(view),
        )
    )
    for token, value in _static_text_defaults(view).items():
        html = html.replace(token, value)
    return html


def _html_escape(value: Any) -> str:
    return (
        str(value)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def _fmt_num(value: Any) -> str:
    """Format a number like the report JS ``fmt`` helper."""
    if value is None:
        return "—"
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "—"
    if math.isnan(number):
        return "—"
    abs_n = abs(number)
    if abs_n >= 100:  # noqa: PLR2004 — match report.js fmt thresholds
        return f"{number:.0f}"
    if abs_n >= 10:  # noqa: PLR2004 — match report.js fmt thresholds
        return f"{number:.1f}"
    return f"{number:.2f}"


def _fmt_pct(value: Any) -> str:
    """Format a ratio like the report JS ``pct`` helper."""
    if value is None:
        return "—"
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "—"
    if math.isnan(number):
        return "—"
    return f"{number * 100:.2f}%"


def _static_text_defaults(view: dict[str, Any]) -> dict[str, str]:
    """
    Peak-run / header defaults embedded in the HTML for no-JS viewers.

    JavaScript overwrites these on init when available.
    """
    header = view.get("header") or {}
    runs = view.get("runs") or []
    peak_index = int(header.get("peak_index") or 0)
    run = (
        runs[peak_index]
        if runs and 0 <= peak_index < len(runs)
        else (runs[0] if runs else {})
    )

    return {
        "__GUIDELLM_META_MODEL__": _html_escape(header.get("model") or "N/A"),
        "__GUIDELLM_META_TARGET__": _html_escape(header.get("target") or "N/A"),
        "__GUIDELLM_META_PROFILE__": _html_escape(header.get("profile") or "N/A"),
        "__GUIDELLM_META_TIME__": _html_escape(header.get("timestamp") or "N/A"),
        "__GUIDELLM_META_VERSION__": _html_escape(
            header.get("guidellm_version") or "N/A"
        ),
        "__GUIDELLM_KPI_RPS__": _html_escape(_fmt_num(run.get("request_rate"))),
        "__GUIDELLM_KPI_OUT_TPS__": _html_escape(_fmt_num(run.get("output_tps"))),
        "__GUIDELLM_KPI_TOTAL_TPS__": _html_escape(_fmt_num(run.get("total_tps"))),
        "__GUIDELLM_KPI_LAT_P95__": _html_escape(
            _fmt_num(run.get("request_latency_p95_ms"))
        ),
        "__GUIDELLM_KPI_LAT_P99__": _html_escape(
            _fmt_num(run.get("request_latency_p99_ms"))
        ),
        "__GUIDELLM_KPI_TTFT_P95__": _html_escape(_fmt_num(run.get("ttft_p95_ms"))),
        "__GUIDELLM_KPI_TTFT_P99__": _html_escape(_fmt_num(run.get("ttft_p99_ms"))),
        "__GUIDELLM_KPI_ITL_P95__": _html_escape(_fmt_num(run.get("itl_p95_ms"))),
        "__GUIDELLM_KPI_ITL_P99__": _html_escape(_fmt_num(run.get("itl_p99_ms"))),
        "__GUIDELLM_KPI_ERROR__": _html_escape(_fmt_pct(run.get("error_rate"))),
    }


def _build_warnings_html(view: dict[str, Any]) -> str:
    """
    Render warning cards for the top of the report.

    A report with no warnings returns an empty string so the page does not
    gain a blank gap. Multi-run reports label each card with its strategy.

    :param view: Compact report dictionary from :func:`build_report_view`
    :return: Escaped HTML for the warning section, or an empty string
    """
    warnings = view.get("warnings") or []
    if not warnings:
        return ""

    header = view.get("header") or {}
    show_strategy = bool(header.get("multi_run"))
    cards: list[str] = []
    for warning in warnings:
        strategy = ""
        if show_strategy:
            label = _html_escape(warning.get("strategy") or "")
            strategy = f'<p class="warning-card-context">{label}</p>'
        note = warning.get("note") or ""
        note_html = (
            f'<p class="warning-card-note">{_html_escape(note)}</p>' if note else ""
        )
        message = _html_escape(warning.get("message") or "")
        cards.append(
            '<article class="warning-card">'
            '<div class="warning-card-icon" aria-hidden="true">⚠</div>'
            '<div class="warning-card-body">'
            f"{strategy}"
            f'<p class="warning-card-message">{message}</p>'
            f"{note_html}"
            "</div>"
            "</article>"
        )
    return f'<section class="warnings" aria-label="Warnings">{"".join(cards)}</section>'


def _build_static_summary_table(runs: Sequence[dict[str, Any]]) -> str:
    """
    Build a static HTML comparison table for viewers without JavaScript.

    :param runs: Compact per-benchmark rows from the report view
    :return: Escaped HTML table markup (or an empty-state paragraph)
    """
    if not runs:
        return "<p>No benchmark runs in this report.</p>"

    def cell(value: Any) -> str:
        return f"<td>{_html_escape(value)}</td>"

    rows_html: list[str] = []
    for run in runs:
        label = run.get("label") or run.get("strategy") or "—"
        rows_html.append(
            "<tr>"
            + cell(label)
            + cell(_fmt_num(run.get("request_rate")))
            + cell(_fmt_num(run.get("total_tps")))
            + cell(_fmt_pct(run.get("error_rate")))
            + "</tr>"
        )
    return (
        "<table>"
        "<thead><tr>"
        "<th>Strategy</th><th>Req/s</th><th>Total tok/s</th><th>Error rate</th>"
        "</tr></thead>"
        f"<tbody>{''.join(rows_html)}</tbody>"
        "</table>"
    )
