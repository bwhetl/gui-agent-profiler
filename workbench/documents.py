"""把一张截图上的多条意见导出为带编号总览、区域图与 Markdown。"""
import io
import math
from pathlib import Path
import zipfile

from PIL import Image, ImageDraw, ImageFont

COLORS = ['#c35920', '#167565', '#3267b0', '#875395', '#a54d60', '#77631c']


def draw_annotation(draw, annotation, width, height, offset=(0, 0)):
    item_id = annotation['item_id']
    color = COLORS[(item_id - 1) % len(COLORS)]
    points = [(p[0] * width - offset[0], p[1] * height - offset[1]) for p in annotation['points']]
    first, last = points[0], points[-1]
    line = max(3, round(width / 550))
    if annotation['kind'] == 'rect':
        draw.rectangle((min(first[0], last[0]), min(first[1], last[1]),
                        max(first[0], last[0]), max(first[1], last[1])), outline=color, width=line)
    else:
        draw.line(points, fill=color, width=line)
        if annotation['kind'] == 'arrow':
            angle = math.atan2(last[1] - first[1], last[0] - first[0])
            length = max(15, width / 80)
            ends = [(last[0] - length * math.cos(angle + sign * .45),
                     last[1] - length * math.sin(angle + sign * .45)) for sign in (-1, 1)]
            for end in ends:
                draw.line((last, end), fill=color, width=line)
    radius = max(13, round(width / 120))
    x, y = max(radius, first[0]), max(radius, first[1])
    draw.ellipse((x-radius, y-radius, x+radius, y+radius), fill=color, outline='white', width=2)
    try:
        font = ImageFont.truetype('C:/Windows/Fonts/arialbd.ttf', int(radius * 1.2))
    except OSError:
        font = ImageFont.load_default()
    text = str(item_id)
    box = draw.textbbox((0, 0), text, font=font)
    draw.text((x-(box[2]-box[0])/2, y-(box[3]-box[1])/2-box[1]), text, fill='white', font=font)


def write_material(folder, feedback, render_images=True):
    folder = Path(folder)
    if render_images:
        with Image.open(folder / 'capture.png') as source:
            original = source.convert('RGB')
        width, height = original.size
        overview = original.copy()
        draw = ImageDraw.Draw(overview)
        for annotation in feedback['annotations']:
            draw_annotation(draw, annotation, width, height)
        overview.save(folder / 'annotated.png')
        for item in feedback['items']:
            shapes = [a for a in feedback['annotations'] if a['item_id'] == item['id']]
            if not shapes:
                continue
            xs = [p[0]*width for a in shapes for p in a['points']]
            ys = [p[1]*height for a in shapes for p in a['points']]
            padding = max(30, round(width / 50))
            bounds = (max(0, int(min(xs)-padding)), max(0, int(min(ys)-padding)),
                      min(width, int(max(xs)+padding)), min(height, int(max(ys)+padding)))
            region = original.crop(bounds)
            region_draw = ImageDraw.Draw(region)
            for annotation in shapes:
                draw_annotation(region_draw, annotation, width, height, bounds[:2])
            region.save(folder / f"region-{item['id']}.png")
    context = feedback['context']
    lines = ['# 界面修改意见', '',
        f"页面版本：{context['build']}。共 {len(feedback['items'])} 条意见。当前状态：{feedback['status']}。", '',
        '画面中的编号与下面的意见编号一一对应；区域图来自同一张冻结截图。', '',
        '![带编号的界面总览](annotated.png)', '']
    if context.get('session'):
        lines += [f"关联记录：{context['session']}，原始步骤索引 {context.get('step')}。", '']
    for item in feedback['items']:
        lines += [f"## 意见 {item['id']}", '',
                  f"状态：{item['status']}。定位：{'整张界面' if item['scope']=='page' else '总览图中的编号 '+str(item['id'])}。", '']
        if (folder / f"region-{item['id']}.png").exists():
            lines += [f"![意见 {item['id']} 对应的区域](region-{item['id']}.png)", '']
        lines += ['修改说明：', '', *('> '+line for line in item['description'].splitlines()), '']
        if item.get('has_sketch'):
            lines += [f"![意见 {item['id']} 的草图](sketch-{item['id']}.png)", '']
        for entry in feedback['history']:
            if entry.get('item_id') in (None, item['id']):
                lines += [f"处理记录（{entry['time']}，{entry['status']}）：", '',
                          *(('> '+line) for line in entry['message'].splitlines()), '']
                if entry.get('evidence_session'):
                    lines += [f"验证记录：{entry['evidence_session']}。", '']
    lines += ['## 原始材料', '', '[未标注的冻结截图](capture.png)', '']
    (folder / 'feedback.md').write_text('\n'.join(lines), encoding='utf-8')


def material_zip(folder):
    folder = Path(folder)
    output = io.BytesIO()
    with zipfile.ZipFile(output, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(folder.glob('*.png')):
            archive.write(path, path.name)
        archive.write(folder / 'feedback.md', 'feedback.md')
    return output.getvalue()
