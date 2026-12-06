"""本机多进程共享的会话绑定与 FIFO 预约；实际输入仍由原执行器锁保护。"""
from contextlib import contextmanager
import json
from pathlib import Path
import sqlite3
import time
import uuid

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DB = ROOT / 'state' / 'routing.sqlite'


class RoutingStore:
    def __init__(self, path=DEFAULT_DB):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connection() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS machines (
                    id TEXT PRIMARY KEY, label TEXT NOT NULL, kind TEXT NOT NULL,
                    config TEXT NOT NULL, resource TEXT NOT NULL UNIQUE);
                CREATE TABLE IF NOT EXISTS sessions (
                    id TEXT PRIMARY KEY, gateway TEXT NOT NULL, client TEXT NOT NULL,
                    label TEXT NOT NULL, machine TEXT REFERENCES machines(id),
                    state TEXT NOT NULL, heartbeat REAL NOT NULL, created REAL NOT NULL,
                    ticket INTEGER, detail TEXT NOT NULL DEFAULT '');
                CREATE TABLE IF NOT EXISTS sequence (id INTEGER PRIMARY KEY AUTOINCREMENT);
            ''')

    @contextmanager
    def connection(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA foreign_keys=ON')
        try:
            with db:
                yield db
        finally:
            db.close()

    def register(self, machine_id, label, kind, config):
        if kind not in ('vm', 'host') or not machine_id or len(machine_id) > 80:
            raise ValueError('机器标识或类型无效')
        config = Path(config).resolve(strict=True)
        value = json.loads(config.read_text('utf-8'))
        resource = 'vm:' + str(uuid.UUID(value['vm_id'])) if kind == 'vm' else 'host:local'
        with self.connection() as db:
            db.execute('BEGIN IMMEDIATE')
            if db.execute("SELECT 1 FROM sessions WHERE machine=? AND state NOT IN ('closed','cancelled','expired')", (machine_id,)).fetchone():
                raise ValueError('机器仍有关联会话，请结束后再修改配置')
            db.execute('INSERT INTO machines VALUES(?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET label=excluded.label, kind=excluded.kind, config=excluded.config, resource=excluded.resource',
                       (machine_id, label[:120], kind, str(config), resource))

    def create(self, gateway, client, label, machine):
        sid = uuid.uuid4().hex
        now = time.time()
        with self.connection() as db:
            if not db.execute('SELECT 1 FROM machines WHERE id=?', (machine,)).fetchone():
                raise ValueError('未知机器；请调用 ga_session(action="machines") 查询已登记设备')
            db.execute('INSERT INTO sessions(id,gateway,client,label,machine,state,heartbeat,created) VALUES(?,?,?,?,?,?,?,?)',
                       (sid, gateway, client, label[:160], machine, 'idle', now, now))
        return sid

    def owned(self, sid, gateway):
        with self.connection() as db:
            row = db.execute('SELECT * FROM sessions WHERE id=? AND gateway=?', (sid, gateway)).fetchone()
            if not row:
                raise ValueError('会话不属于当前 GA 连接')
            return dict(row)

    def heartbeat(self, gateway):
        with self.connection() as db:
            db.execute('UPDATE sessions SET heartbeat=? WHERE gateway=?', (time.time(), gateway))

    def enqueue(self, sid, gateway):
        self.owned(sid, gateway)
        with self.connection() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT * FROM sessions WHERE id=?', (sid,)).fetchone()
            if row['state'] == 'idle':
                ticket = db.execute('INSERT INTO sequence DEFAULT VALUES').lastrowid
                db.execute("UPDATE sessions SET state='waiting',ticket=? WHERE id=?", (ticket, sid))
            elif row['state'] not in ('unbound', 'waiting', 'reserved', 'active'):
                raise ValueError('会话已结束或取消，请创建新会话')

    def reserve(self, sid, gateway):
        self.owned(sid, gateway)
        with self.connection() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute("UPDATE sessions SET state='expired',detail='GA连接失联' WHERE heartbeat<? AND state NOT IN ('closed','cancelled','expired')", (time.time() - 30,))
            row = db.execute('SELECT * FROM sessions WHERE id=?', (sid,)).fetchone()
            if row['state'] in ('active', 'reserved'):
                return True
            if row['state'] != 'waiting':
                return False
            first = db.execute("SELECT id FROM sessions WHERE machine=? AND state IN ('waiting','reserved','active') ORDER BY ticket LIMIT 1", (row['machine'],)).fetchone()
            if first and first['id'] == sid:
                db.execute("UPDATE sessions SET state='reserved' WHERE id=?", (sid,))
                return True
            return False

    def state(self, sid, gateway, state, detail=''):
        self.owned(sid, gateway)
        with self.connection() as db:
            db.execute('UPDATE sessions SET state=?,detail=? WHERE id=?', (state, detail[:240], sid))

    def activate(self, sid, gateway):
        with self.connection() as db:
            return db.execute("UPDATE sessions SET state='active' WHERE id=? AND gateway=? AND state IN ('reserved','active')",
                              (sid,gateway)).rowcount == 1

    def cancel(self, sid):
        with self.connection() as db:
            result = db.execute("UPDATE sessions SET state='cancelled' WHERE id=? AND state IN ('unbound','idle','waiting','reserved')", (sid,))
            if not result.rowcount:
                raise ValueError('当前会话不在等待；正在使用的机器请由所属 agent 交还')

    def machine(self, machine_id):
        with self.connection() as db:
            row = db.execute('SELECT * FROM machines WHERE id=?', (machine_id,)).fetchone()
            if not row:
                raise ValueError('机器未配置')
            machine = dict(row)
        if machine['kind'] == 'vm':
            config = json.loads(Path(machine['config']).read_text('utf8'))
            if 'vm:' + str(uuid.UUID(config['vm_id'])) != machine['resource']:
                raise ValueError('机器配置的目标已改变，请结束相关会话后重新登记')
        return machine

    def machines(self):
        with self.connection() as db:
            return [dict(row) for row in db.execute('SELECT id,label,kind FROM machines ORDER BY label,id')]

    def snapshot(self):
        machines = self.machines()
        with self.connection() as db:
            sessions = [dict(row) for row in db.execute('SELECT id,client,label,machine,state,heartbeat,created,ticket,detail FROM sessions ORDER BY created DESC LIMIT 200')]
            for row in sessions:
                row['connected'] = row['heartbeat'] >= time.time() - 30
                row['position'] = None
                if row['state'] in ('waiting', 'reserved'):
                    row['position'] = db.execute("SELECT count(*) FROM sessions WHERE machine=? AND state IN ('waiting','reserved','active') AND ticket<=? AND heartbeat>=?", (row['machine'],row['ticket'],time.time()-30)).fetchone()[0]
            return {'machines': machines, 'sessions': sessions}
