"""将一条已知时间线和受控归档PNG导出为可双击的离线单文件HTML。"""
import argparse
import base64
from datetime import datetime, timezone
import hashlib
import io
import json
from pathlib import Path
import re
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from PIL import Image
from workbench import timeline_data as data
from workbench.timeline_render import render_offline

FRAME_ROUTE = re.compile(r"^/frames/(vm|host)/(\d{8}_\d{6}_[0-9a-f]{8})/([0-9a-f]{32})(/historical)?$")
PAGE = ROOT / "workbench/static/timeline"
MAX_IMAGE_BYTES = 48 * 1024 * 1024
MAX_TOTAL_BYTES = 512 * 1024 * 1024


def json_for_html(value):
    # JSON脚本内容不得提前关闭script标签，也不能注入HTML实体或行分隔符。
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False).translate(
        str.maketrans({"<":"\\u003c", ">":"\\u003e", "&":"\\u0026", "\u2028":"\\u2028", "\u2029":"\\u2029"}))


def image_fields(detail):
    for field, label in (("before","动作依据帧"),("after","返回帧")):
        if detail.get(field):
            yield detail[field], label
    for field, child, label in (("recheck","frame","上次动作返回帧"),("inspection","source","历史裁剪原帧")):
        if isinstance(detail.get(field),dict) and detail[field].get(child):
            yield detail[field][child], label
    history = (detail.get("pixel_observation") or {}).get("historical")
    if isinstance(history,dict):
        for field, label in (("image","历史像素证据"),("current_source","当前区域参考图")):
            if history.get(field):
                yield history[field], label


def export_timeline(key, output):
    output = Path(output).resolve()
    if output.suffix.casefold() != ".html":
        raise ValueError("输出必须是 .html 文件")
    value = data.timeline(key)
    images, references, missing = {}, {}, {}
    total_bytes = 0
    for event in value["events"] + value.get("unlocated_events",[]):
        detail = event["detail"]
        for url, label in list(image_fields(detail)):
            if url not in references:
                match = FRAME_ROUTE.fullmatch(url) if isinstance(url,str) else None
                if not match:
                    raise ValueError("截图引用不属于允许的归档帧路由")
                kind, run, fid, historical = match.groups()
                try:
                    path = data.frame_file(kind,run,fid,asset="historical_pixels.png" if historical else "screenshot.png")
                    with path.open("rb") as stream:
                        raw = stream.read(MAX_IMAGE_BYTES + 1)
                    if len(raw) > MAX_IMAGE_BYTES:
                        raise ValueError("image_too_large")
                    with Image.open(io.BytesIO(raw),formats=("PNG",)) as image:
                        image.verify()
                except ValueError:
                    references[url], missing[url] = None, "outside_controlled_root_or_limit"
                except OSError:
                    references[url], missing[url] = None, "missing_unreadable_or_invalid_png"
                else:
                    sha = hashlib.sha256(raw).hexdigest()
                    if sha not in images:
                        total_bytes += len(raw)
                        if total_bytes > MAX_TOTAL_BYTES:
                            raise ValueError("图片总量超过离线导出上限")
                        images[sha] = base64.b64encode(raw).decode("ascii")
                    references[url] = sha
            if references[url] is None:
                detail.setdefault("missing_images",[])
                if label not in detail["missing_images"]:
                    detail["missing_images"].append(label)
    summary = dict(key=key,created_utc=datetime.now(timezone.utc).isoformat(),
                   events=len(value["events"]),image_references=len(references),unique_images=len(images),
                   missing_image_references=len(missing),embedded_png_bytes=total_bytes)
    payload = dict(timeline=value,images=images,image_refs=references,summary=summary)
    banner = f'<p class="offline-banner">本地离线回放 · 仅包含这条记录 · 内嵌 {len(images)} 张去重截图 · 缺图 {len(missing)} 处引用</p>'
    html = render_offline(payload, banner)
    output.parent.mkdir(parents=True,exist_ok=True)
    write_atomic(output, html)
    summary.update(output_file=output.name,html_bytes=output.stat().st_size,missing=missing)
    write_atomic(output.with_suffix(".manifest.json"), json.dumps(summary,ensure_ascii=False,indent=2))
    return summary


def write_atomic(path, text):
    # 同目录写完后再替换，长会话导出中断也不会留下半份 HTML。
    with tempfile.TemporaryDirectory(dir=path.parent) as folder:
        pending = Path(folder) / path.name
        pending.write_text(text, encoding="utf-8")
        pending.replace(path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("key",help="只导出这一条记录，例如 codex/聊天ID")
    parser.add_argument("--output",type=Path,required=True,help="中文HTML文件路径")
    args = parser.parse_args()
    print(json.dumps(export_timeline(args.key,args.output),ensure_ascii=False,indent=2))


if __name__ == "__main__":
    main()
