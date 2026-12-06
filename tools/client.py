"""命令行调试客户端：每行一个工具请求，保持同一会话，图片只输出文件路径。"""
import argparse
import base64
import json
from pathlib import Path
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'server'))
from driver import Driver
from server import TOOLS
from jsonschema import validate


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config',type=Path,default=ROOT/'state/runtime.json')
    args=parser.parse_args()
    driver=Driver(args.config)
    try:
        for line in sys.stdin:
            try:
                request=json.loads(line)
                name=request['tool'];arguments=request.get('arguments',{})
                tool=next(v for v in TOOLS if v['name']==name)
                validate(arguments,tool['inputSchema'])
                result=driver.invoke(name,arguments)
                text=[json.loads(v['text']) for v in result['content'] if v['type']=='text']
                image_path = text[0].get('frame', {}).get('image') if text else None
                if name == 'ga_inspect':
                    # CLI 交付真实回看的局部图，不能把最新桌面图标成该次输出。
                    image_path = None
                    if not result['isError']:
                        metadata = text[0]
                        box_name = '_'.join(str(n) for n in metadata['source_box_px_ltrb'])
                        directory = driver.directory / 'inspections' / metadata['source_frame_id']
                        directory.mkdir(parents=True, exist_ok=True)
                        target = directory / (box_name + '.png')
                        block = next(v for v in result['content'] if v['type'] == 'image')
                        target.write_bytes(base64.b64decode(block['data'], validate=True))
                        image_path = str(target)
                response = {'isError': result['isError'], 'result': text, 'image_path': image_path}
                if (name == 'ga_act' and image_path and text
                        and (text[0].get('pixel_observation') or {}).get('historical')):
                    response['historical_image_path'] = str(Path(image_path).with_name('historical_pixels.png'))
                print(json.dumps(response, ensure_ascii=False), flush=True)
            except Exception as error:
                print(json.dumps({'isError':True,'error':str(error)},ensure_ascii=False),flush=True)
    finally:
        driver.dispose()


if __name__=='__main__':main()
