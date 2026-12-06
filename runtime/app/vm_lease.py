"""按 VM UUID 协调输入占用；协议与其他执行方共用，源码互不导入。"""
import json
import msvcrt
import os
from pathlib import Path
import time
import uuid


class VmBusy(RuntimeError):
    pass


class VmLease:
    def __init__(self, root, vm_id):
        root = Path(root)
        if not root.is_absolute():
            raise ValueError('共享占用目录必须是绝对路径')
        self.path = root / (uuid.UUID(vm_id).hex + '.lock')
        self.metadata_path = self.path.with_suffix('.owner.json')
        self.stream = None
        self.owner = None

    def acquire(self, owner):
        if self.stream is not None:
            raise VmBusy('本控制器已有会话持有虚拟机')
        self.path.parent.mkdir(parents=True, exist_ok=True)
        stream = self.path.open('a+b')
        if stream.seek(0, 2) == 0:
            stream.write(b'0')
            stream.flush()
        stream.seek(0)
        try:
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            stream.close()
            raise VmBusy('虚拟机正被其他任务占用；未发送输入，请结束占用任务后重试') from None
        self.stream, self.owner = stream, owner
        try:
            temporary = self.metadata_path.with_name(self.metadata_path.name + '.' + uuid.uuid4().hex)
            try:
                temporary.write_text(json.dumps({'owner': owner, 'pid': os.getpid(), 'since': time.time()},
                                                ensure_ascii=False), encoding='utf-8')
                temporary.replace(self.metadata_path)
            finally:
                temporary.unlink(missing_ok=True)
        except BaseException:
            self.release()
            raise

    def release(self):
        if self.stream is None:
            return
        stream, self.stream = self.stream, None
        try:
            try:
                value = json.loads(self.metadata_path.read_text(encoding='utf-8'))
                if value.get('owner') == self.owner:
                    self.metadata_path.unlink(missing_ok=True)
            except (OSError, ValueError):
                pass
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
        finally:
            stream.close()
            self.owner = None

    def snapshot(self):
        occupied = self.stream is not None
        if not occupied and self.path.exists():
            try:
                with self.path.open('r+b') as stream:
                    stream.seek(0)
                    try:
                        msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                    except OSError:
                        occupied = True
                    else:
                        stream.seek(0)
                        msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            except FileNotFoundError:
                pass
        return {'held': self.stream is not None, 'occupied': occupied, 'owner': self.owner, 'path': str(self.path)}
