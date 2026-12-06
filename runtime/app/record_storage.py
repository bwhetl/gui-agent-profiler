"""JSON 原子保存；Windows 短暂读锁只重试文件替换，不重试桌面动作。"""
import json
import os
from pathlib import Path
import time
import uuid


def read_json(path):
    path=Path(path)
    for attempt in range(5):
        try:return json.loads(path.read_text(encoding='utf-8'))
        except PermissionError as error:
            transient_windows_denial=getattr(error,'winerror',None) in (5,32) or (os.name=='nt' and error.errno==13)
            if not transient_windows_denial or attempt==4:raise
            time.sleep(.002*2**attempt)


def atomic_json(path, value):
    import observation
    with observation.span('保存 JSON','storage'):
        return _atomic_json(path,value)


def _atomic_json(path,value):
    path=Path(path)
    path.parent.mkdir(parents=True,exist_ok=True)
    temporary=path.with_name(path.name+'.'+uuid.uuid4().hex+'.tmp')
    try:
        temporary.write_text(json.dumps(value,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
        for attempt in range(11):
            try:
                os.replace(temporary,path)
                return
            except PermissionError as error:
                if getattr(error,'winerror',None) not in (5,32) or attempt==10:
                    raise
                time.sleep(min(.01*2**attempt,.1))
    finally:
        temporary.unlink(missing_ok=True)
