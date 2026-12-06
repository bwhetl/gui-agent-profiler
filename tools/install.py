"""安装或按明确本地 Git 标签回退 GA 客户端；不配置、更新或重启 VM 服务。"""
import argparse
from contextlib import contextmanager, ExitStack
import ctypes
from ctypes import wintypes as w
import hashlib
import io
import json
import os
import re
from pathlib import Path, PurePosixPath
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import venv
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'runtime/app'))
from vm_lease import VmLease, VmBusy
MARKETPLACE = 'ga-windows-independent'
PLUGIN = 'ga-windows'
SELECTOR = PLUGIN + '@' + MARKETPLACE
DIRECTORIES = ('server', 'skills', '.codex-plugin', 'runtime', 'docs')
FILES = ('plugin.json', 'README.md', 'requirements.txt')
RUNNER = ['run', '--offline', '--active', '--no-project', 'python']


class InstallFailure(RuntimeError):
    def __init__(self, report):
        self.report = report
        super().__init__('客户端安装未完成；没有自动回退，请按阶段记录核实后恢复明确标签')


def cache_root(codex_home=None):
    home = Path(codex_home or os.environ.get('CODEX_HOME', str(Path.home() / '.codex'))).resolve()
    root = home / 'plugins/cache' / MARKETPLACE / PLUGIN
    for path in (root.parents[2], root.parents[1], root.parent, root):
        if path.is_symlink() or path.is_junction():
            raise ValueError('插件缓存父目录重定向，无法限定查询范围')
    return root


def probe_delete_sharing(path):
    """只开/关句柄，不删除或改名；DELETE访问用于检测不共享删除的占用。"""
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.CreateFileW.argtypes = [w.LPCWSTR, w.DWORD, w.DWORD, ctypes.c_void_p, w.DWORD, w.DWORD, w.HANDLE]
    kernel.CreateFileW.restype = w.HANDLE
    kernel.CloseHandle.argtypes = [w.HANDLE]
    handle = kernel.CreateFileW(str(path), 0x10000, 7, None, 3, 0x02000000, None)
    if handle in (None, ctypes.c_void_p(-1).value):
        return ctypes.get_last_error() or 1
    if not kernel.CloseHandle(handle):
        return ctypes.get_last_error() or 1
    return 0


def cache_tree_gate(codex_home=None, *, probe=probe_delete_sharing):
    """只检查本插件缓存树；这是瞬时门禁，不是对未来CLI清理的事务保证。"""
    result = {'scope': SELECTOR, 'status': 'ready', 'checked_entries': 0, 'snapshot_only': True}
    try:
        root = cache_root(codex_home)
    except (ValueError, OSError):
        return {**result, 'status': 'unknown', 'reason': 'cache_scope_unconfirmed'}
    try:
        root.stat()
    except FileNotFoundError:
        return result
    except OSError as error:
        return {**result, 'status': 'unknown', 'win32_error': getattr(error, 'winerror', None)}
    try:
        if root.is_symlink() or root.is_junction():
            return {**result, 'status': 'unknown', 'reason': 'cache_tree_redirected'}
        paths = [root]
        for parent, directories, files in os.walk(root, followlinks=False, onerror=lambda error: (_ for _ in ()).throw(error)):
            children = [Path(parent) / name for name in directories + files]
            if any(path.is_symlink() or path.is_junction() for path in children):
                return {**result, 'status': 'unknown', 'reason': 'cache_tree_redirected'}
            paths.extend(children)
            if len(paths) > 4096:
                return {**result, 'status': 'unknown', 'reason': 'cache_tree_budget_exceeded'}
        for path in paths:
            if path.is_symlink() or path.is_junction():
                return {**result, 'status': 'unknown', 'reason': 'cache_tree_redirected'}
            result['checked_entries'] += 1
            code = probe(path)
            if code:
                return {**result, 'status': 'occupied' if code in (32, 33) else 'unknown',
                    'entry': path.relative_to(root).as_posix(), 'win32_error': code}
    except OSError as error:
        return {**result, 'status': 'unknown', 'win32_error': getattr(error, 'winerror', None)}
    return result


@contextmanager
def client_install_lock(marketplace, *, codex_home=None, prepare_only=False):
    """复用 OS 锁协议，客户端锁域不使用 VM UUID 或 VM 占用目录。"""
    market = Path(marketplace).resolve()
    resources = [(market.parent / '.ga-client-install-locks', 'stage:' + str(market).casefold())]
    home = Path(codex_home or os.environ.get('CODEX_HOME', str(Path.home() / '.codex'))).resolve()
    resources.append((home / '.ga-client-install-locks', 'profile:' + SELECTOR))
    with ExitStack() as cleanup:
        for root, key in resources:
            lease = VmLease(root, str(uuid.uuid5(uuid.NAMESPACE_URL, 'ga-client-install:' + key)))
            lease.acquire(('client-prepare-' if prepare_only else 'client-install-') + uuid.uuid4().hex)
            cleanup.callback(lease.release)
        yield


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


def rename_source(source, target):
    """仅限安装器自有源目录；扫描器的短暂共享锁不触发CLI或缓存重试。"""
    for attempt in range(10):
        try:
            return source.rename(target)
        except PermissionError as error:
            if (getattr(error, 'winerror', None) not in (5, 32) or attempt == 9
                    or not source.exists() or target.exists()):
                raise
            time.sleep(min(.02 * (attempt + 1), .1))


def no_redirects(path):
    if path.is_symlink() or path.is_junction():
        raise ValueError('客户端源目录或暂存目录不得使用链接/联接')
    if path.is_dir():
        for parent, directories, files in os.walk(path, followlinks=False):
            for name in directories + files:
                item = Path(parent) / name
                if item.is_symlink() or item.is_junction():
                    raise ValueError('客户端包不得包含链接/联接')


def local_tag_commit(source, tag):
    ref = 'refs/tags/' + tag
    check = subprocess.run(['git', '-C', str(source), 'check-ref-format', ref], capture_output=True)
    if check.returncode:
        raise ValueError('必须给出有效、完整的本地 Git 标签名')
    result = subprocess.run(['git', '-C', str(source), 'rev-parse', '--verify', '--end-of-options',
        ref + '^{commit}'], capture_output=True, text=True, encoding='utf-8')
    if result.returncode:
        raise ValueError('本地标签不存在或未指向提交；不会使用分支、远端或工作目录替代')
    commit = result.stdout.strip()
    if len(commit) not in (40, 64) or any(c not in '0123456789abcdef' for c in commit):
        raise ValueError('无法确认本地标签的提交身份')
    return commit


def copy_source(source, destination, tag=None):
    if tag is None:
        for name in DIRECTORIES + FILES:
            no_redirects(source / name)
        for name in DIRECTORIES:
            shutil.copytree(source / name, destination / name,
                ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
        for name in FILES:
            shutil.copyfile(source / name, destination / name)
        return {'kind': 'working_tree', 'tag': None, 'commit': None}
    commit = local_tag_commit(source, tag)
    archive = subprocess.run(['git', '-C', str(source), 'archive', '--format=tar', commit,
        '--', *DIRECTORIES, *FILES], capture_output=True)
    if archive.returncode:
        raise RuntimeError('无法读取该标签的客户端文件')
    with tarfile.open(fileobj=io.BytesIO(archive.stdout), mode='r:') as stream:
        seen = set()
        for member in stream:
            path = PurePosixPath(member.name)
            if (path.is_absolute() or '..' in path.parts or any(':' in part or '\\' in part
                    or part.endswith((' ', '.')) for part in path.parts)
                    or not (member.isdir() or member.isfile())):
                raise ValueError('标签包包含不安全路径、链接或特殊文件')
            key = member.name.rstrip('/').casefold()
            if key in seen:
                raise ValueError('标签包包含 Windows 下冲突的文件名')
            seen.add(key)
            if '__pycache__' in path.parts or path.suffix == '.pyc':
                continue
            target = destination.joinpath(*path.parts)
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                with stream.extractfile(member) as data:
                    target.write_bytes(data.read())
    return {'kind': 'local_git_tag', 'tag': tag, 'commit': commit}


def copy_plugin_files(stage):
    """供现有离线打包验收使用；只接受新目录，禁止覆盖混入其他版本。"""
    stage = Path(stage)
    no_redirects(stage)
    if stage.exists() and any(stage.iterdir()):
        raise ValueError('离线打包需要空目录；安装/切换请使用完整 prepare 流程')
    stage.mkdir(parents=True, exist_ok=True)
    copy_source(ROOT, stage)


def fingerprint(root):
    digest = hashlib.sha256()
    count = 0
    for path in sorted(root.rglob('*')):
        if path.is_file() and '__pycache__' not in path.parts and path.suffix != '.pyc':
            digest.update(path.relative_to(root).as_posix().encode('utf-8') + b'\0')
            digest.update(hashlib.sha256(path.read_bytes()).digest())
            count += 1
    return {'sha256': digest.hexdigest(), 'files': count}


def package_identity(stage):
    paths = [stage / name for name in ('plugin.json', '.codex-plugin/plugin.json')]
    values = [json.loads(path.read_text(encoding='utf-8')) for path in paths if path.is_file()]
    if not values or any(value.get('name') != PLUGIN for value in values):
        raise ValueError('客户端包身份不是 ga-windows')
    versions = {value.get('version') for value in values}
    if len(versions) != 1 or not isinstance(next(iter(versions)), str):
        raise ValueError('客户端包版本缺失或两个清单不一致')
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._+-]{0,127}', next(iter(versions))):
        raise ValueError('客户端包版本不能作为安全的缓存目录名')
    if not (stage / 'server/server.py').is_file() or not (stage / 'runtime/app').is_dir():
        raise ValueError('所选版本缺少正常客户端入口或共享客户端模块')
    return next(iter(versions))


def prepare(marketplace, runtime, python, *, tag=None, source=ROOT):
    """只检查现行配置的存在性，原内容和当前独立 venv 均不改变。"""
    source, marketplace = Path(source).resolve(), Path(marketplace).absolute()
    runtime, python = Path(runtime).absolute(), Path(python).absolute()
    if not runtime.is_file() or not python.is_file():
        raise ValueError('请先准备当前仓库的运行配置与独立 .venv；客户端回退不会创建或改写它们')
    if marketplace.is_symlink() or marketplace.is_junction():
        raise ValueError('marketplace 目录不得重定向')
    if any(marketplace.resolve().is_relative_to((source / name).resolve()) for name in DIRECTORIES):
        raise ValueError('marketplace 不能放进客户端源码目录')
    marketplace.mkdir(parents=True, exist_ok=True)
    manifest = marketplace / '.agents/plugins/marketplace.json'
    for item in (marketplace / '.agents', manifest.parent, manifest):
        if item.is_symlink() or item.is_junction() or not item.resolve().is_relative_to(marketplace.resolve()):
            raise ValueError('marketplace 清单路径不得重定向或越界')
    if manifest.exists():
        previous = json.loads(manifest.read_text(encoding='utf-8'))
        if previous.get('name') != MARKETPLACE or any(p.get('name') != PLUGIN for p in previous.get('plugins', [])):
            raise ValueError('目标 marketplace 不是本安装器专用目录，拒绝覆盖')
    parent = marketplace / 'plugins'
    parent.mkdir(exist_ok=True)
    if parent.is_symlink() or parent.is_junction():
        raise ValueError('插件暂存父目录不得重定向')
    stage = parent / PLUGIN
    if not stage.resolve().is_relative_to(marketplace.resolve()):
        raise ValueError('客户端暂存路径越界')
    if stage.exists():
        no_redirects(stage)
        package_identity(stage)
    with tempfile.TemporaryDirectory(prefix='.ga-client-', dir=parent) as directory:
        if not Path(directory).resolve().is_relative_to(marketplace.resolve()):
            raise ValueError('临时客户端包路径越界')
        pending = Path(directory) / PLUGIN
        pending.mkdir()
        selection = copy_source(source, pending, tag)
        version = package_identity(pending)
        save(pending / 'mcp.json', {'$schema': 'https://agent-plugins.org/schemas/1.0.0/mcp.schema.json',
            'mcpServers': {PLUGIN: {'type': 'stdio', 'command': 'uv', 'cwd': '${PLUGIN_ROOT}',
                'args': [*RUNNER, '-B', '-X', 'utf8', '${PLUGIN_ROOT}/server/server.py', '--config', str(runtime)],
                'env': {'VIRTUAL_ENV': str(python.parents[1])}}}})
        backup = Path(directory) / 'previous'
        if stage.exists():
            rename_source(stage, backup)
        try:
            rename_source(pending, stage)
        except BaseException:
            if backup.exists():
                rename_source(backup, stage)
            raise
    save(manifest, {'name': MARKETPLACE, 'interface': {'displayName': 'GA Windows 独立开发'},
        'plugins': [{'name': PLUGIN, 'source': {'source': 'local', 'path': './plugins/' + PLUGIN},
            'category': 'Productivity', 'policy': {'installation': 'AVAILABLE', 'authentication': 'ON_INSTALL'}}]})
    result = {**selection, 'version': version, 'package': fingerprint(stage), 'prepared': str(stage),
        'runtime_config': str(runtime), 'virtual_env': str(python.parents[1]), 'prepared_unix': time.time()}
    save(marketplace / '.ga-client-selection.json', result)
    return result


def cli_environment(codex_home=None):
    if codex_home is None:
        return dict(os.environ)
    else:
        # 测试 profile 只继承启动所需的系统环境，不带入真实账户/API 认证变量。
        allowed = ('PATH', 'PATHEXT', 'SYSTEMROOT', 'WINDIR', 'COMSPEC', 'OS',
            'PROCESSOR_ARCHITECTURE', 'NUMBER_OF_PROCESSORS', 'PROGRAMFILES',
            'PROGRAMFILES(X86)', 'PROGRAMDATA', 'ALLUSERSPROFILE', 'PYTHONUTF8', 'PYTHONIOENCODING')
        env = {name: os.environ[name] for name in allowed if name in os.environ}
        root = Path(codex_home).absolute()
        values = {'CODEX_HOME': root, 'HOME': root / '_user', 'USERPROFILE': root / '_user',
            'APPDATA': root / '_user/AppData/Roaming', 'LOCALAPPDATA': root / '_user/AppData/Local',
            'TEMP': root / '_temp', 'TMP': root / '_temp'}
        for name, path in values.items():
            path.mkdir(parents=True, exist_ok=True)
            env[name] = str(path)
    return env


def ensure_runtime(runtime, python, *, tag=None, codex_home=None):
    runtime = Path(runtime).absolute()
    if runtime.is_file():
        return False
    if runtime.exists() or tag is not None or runtime != (ROOT / 'state/runtime.json').absolute():
        raise ValueError('回退或外部配置必须已经存在；不会生成或改写运行配置')
    if not (ROOT / 'config/connection.json').is_file():
        raise ValueError('请先填写 config/connection.json，再运行首次默认安装')
    # 仅首次默认安装复用既有 prepare 入口；不调用 start/register/stop，也不输出配置内容。
    result = subprocess.run([str(python), '-B', '-X', 'utf8', str(ROOT / 'tools/runtime.py'), 'prepare'],
        env=cli_environment(codex_home), cwd=ROOT, capture_output=True, stdin=subprocess.DEVNULL, timeout=30)
    if result.returncode or not runtime.is_file():
        raise RuntimeError('首次独立运行配置准备失败，未启动任何服务')
    return True


def cli_json(marketplace, codex_home, parts):
    command = shutil.which('codex.cmd') or shutil.which('codex.exe')
    if not command:
        raise RuntimeError('没有找到 Codex CLI')
    result = subprocess.run([command, *parts], capture_output=True, text=True, encoding='utf-8',
        env=cli_environment(codex_home), cwd=codex_home or marketplace, stdin=subprocess.DEVNULL, timeout=60)
    if result.returncode:
        error = RuntimeError('正常 CLI 命令失败')
        error.returncode = result.returncode
        raise error
    return json.loads(result.stdout)


def installed_row(marketplace, codex_home):
    rows = cli_json(marketplace, codex_home, ['plugin', 'list', '--marketplace', MARKETPLACE, '--json'])['installed']
    selected = [row for row in rows if row.get('pluginId') == SELECTOR]
    if len(selected) > 1:
        raise ValueError('无法唯一确认插件激活状态')
    if selected and selected[0].get('installed') is not True:
        raise ValueError('CLI未确认插件已经安装')
    return selected[0] if selected else None


def cache_snapshot(codex_home):
    root = cache_root(codex_home)
    return {path.name: fingerprint(path) for path in root.iterdir() if path.is_dir()} if root.is_dir() else {}


def _install_plan(stage, marketplace, codex_home):
    version, wanted = package_identity(stage), fingerprint(stage)
    target, row = cache_root(codex_home) / version, None
    if target.exists():
        no_redirects(target)
        actual = fingerprint(target)
        try:
            complete = package_identity(target) == version
        except ValueError:
            complete = False
        if complete and actual != wanted:
            raise InstallFailure({'failed_phase': 'cache_preflight', 'cache_state': 'same_version_content_conflict',
                'outcome_unknown': False, 'automatic_rollback': False,
                'reason': '同版本已有完整包内容不同；请使用唯一新版本，不覆盖或清理现有缓存'})
        if actual == wanted:
            row = installed_row(marketplace, codex_home)
            if row and row.get('version') == version and row.get('enabled') is True:
                return {'mode': 'reuse', 'version': version, 'wanted': wanted, 'previous': row, 'gate': None}
    gate = cache_tree_gate(codex_home)
    if gate['status'] != 'ready':
        raise InstallFailure({'failed_phase': 'cache_preflight', 'cache_state': 'deferred', 'gate': gate,
            'outcome_unknown': False, 'automatic_rollback': False,
            'reason': '缓存被占用或权限/状态不能确认；等待现有客户端自然退出后核验，不杀进程、不重试清理'})
    if row is None and cache_root(codex_home).is_dir() and any(cache_root(codex_home).iterdir()):
        row = installed_row(marketplace, codex_home)
    return {'mode': 'add', 'version': version, 'wanted': wanted, 'previous': row, 'gate': gate}


def install_plan(stage, marketplace, codex_home):
    try:
        return _install_plan(stage, marketplace, codex_home)
    except InstallFailure:
        raise
    except (OSError, RuntimeError, ValueError, KeyError, subprocess.SubprocessError) as error:
        raise InstallFailure({'failed_phase': 'cache_preflight', 'cache_state': 'deferred_unknown',
            'outcome_unknown': False, 'automatic_rollback': False, 'error_type': type(error).__name__,
            'reason': '无法独立核验现有缓存/激活状态，未执行可能清理缓存的CLI动作'}) from None


def install(marketplace, *, codex_home=None, recovery_tag=None):
    marketplace = Path(marketplace).absolute()
    selection = json.loads((marketplace / '.ga-client-selection.json').read_text(encoding='utf-8'))
    recovery = None
    if recovery_tag is not None:
        local_tag_commit(ROOT, recovery_tag)
        recovery = [str(ROOT / '.venv/Scripts/python.exe'), '-B', '-X', 'utf8', str(ROOT / 'tools/install.py'),
            '--tag', recovery_tag, '--marketplace-root', str(marketplace),
            '--runtime-config', selection['runtime_config']]
        if codex_home is not None:
            recovery += ['--codex-home', str(Path(codex_home).absolute())]
    completed, phase, destructive_started, before, previous = [], 'cache_preflight', False, {}, None
    try:
        plan = install_plan(marketplace / 'plugins' / PLUGIN, marketplace, codex_home)
        before, previous = cache_snapshot(codex_home), plan['previous']
        phase = 'marketplace_register'
        cli_json(marketplace, codex_home, ['plugin', 'marketplace', 'add', str(marketplace), '--json'])
        completed.append(phase)
        installed = cache_root(codex_home) / plan['version']
        if plan['mode'] == 'add':
            phase = 'cache_gate_before_add'
            gate = cache_tree_gate(codex_home)
            if gate['status'] != 'ready':
                raise InstallFailure({'failed_phase': phase, 'cache_state': 'deferred', 'gate': gate,
                    'outcome_unknown': False, 'automatic_rollback': False})
            phase, destructive_started = 'plugin_add', True
            reply = cli_json(marketplace, codex_home, ['plugin', 'add', SELECTOR, '--json'])
            installed = Path(reply['installedPath'])
            if installed.resolve() != (cache_root(codex_home) / plan['version']).resolve():
                raise ValueError('CLI 返回的缓存路径或版本不符')
            completed.append(phase)
        phase = 'verify_cache'
        if fingerprint(installed) != plan['wanted']:
            raise RuntimeError('安装缓存与完整暂存包不一致')
        phase = 'verify_activation'
        active = installed_row(marketplace, codex_home)
        if (not active or active.get('version') != plan['version'] or active.get('enabled') is not True
                or Path(active.get('source', {}).get('path', '')).resolve() != (marketplace / 'plugins' / PLUGIN).resolve()):
            raise ValueError('实际激活版本、启用状态或marketplace来源不符')
        completed.append(phase)
    except InstallFailure:
        raise
    except (OSError, RuntimeError, ValueError, KeyError, subprocess.TimeoutExpired) as error:
        intact, previous_usable = None, False
        try:
            after = cache_snapshot(codex_home)
            intact = {version: after.get(version) == value for version, value in before.items()}
            active = installed_row(marketplace, codex_home) if previous else None
            previous_usable = bool(previous and intact.get(previous.get('version')) and active
                and active.get('version') == previous.get('version') and active.get('enabled') == previous.get('enabled'))
        except (OSError, RuntimeError, ValueError, KeyError, subprocess.SubprocessError):
            pass
        raise InstallFailure({'last_completed_phase': completed[-1] if completed else None,
            'failed_phase': phase, 'completed_phases': completed, 'cache_state': 'unknown_verify_before_retry',
            'outcome_unknown': destructive_started or isinstance(error, subprocess.TimeoutExpired),
            'previous_version_integrity': intact, 'previous_usable_verified': previous_usable,
            'automatic_rollback': False, 'error_type': type(error).__name__, 'cli_returncode': getattr(error, 'returncode', None),
            'reason': 'CLI可能部分清理目录；先核验实际缓存与激活状态，不重复remove或盲目重试',
            'recovery_tag': recovery_tag, 'recovery_argv': recovery,
            'recovery_command': subprocess.list2cmdline(recovery) if recovery else None,
            'recovery_requires_explicit_local_tag': recovery is None}) from None
    return {'installed': True, 'installed_path': str(installed), 'cache_matches_stage': True,
        'active_version': active['version'], 'reused_existing': plan['mode'] == 'reuse',
        'gate': plan['gate'], 'gate_snapshot_has_race_window': True}


def selected_install(args, python):
    """候选包和缓存门禁先于发布源；仅在旧版本仍被核实时恢复自身源目录。"""
    market = Path(args.marketplace_root).absolute()
    market.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.ga-client-candidate-', dir=market.parent) as directory:
        private = Path(directory)
        if not private.resolve().is_relative_to(market.parent.resolve()):
            raise ValueError('客户端候选目录越界')
        try:
            candidate = prepare(private / 'candidate', args.runtime_config, python, tag=args.tag)
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
            raise InstallFailure({'failed_phase': 'candidate_prepare', 'cache_state': 'not_modified_by_installer',
                'outcome_unknown': False, 'automatic_rollback': False, 'error_type': type(error).__name__,
                'win32_error': getattr(error, 'winerror', None)}) from None
        install_plan(Path(candidate['prepared']), market, args.codex_home)
        # 只备份本安装器的公开源文件，不读取或改写Codex配置/DB/缓存。
        previous = private / 'previous'
        names = ('plugins/' + PLUGIN, '.agents/plugins/marketplace.json', '.ga-client-selection.json')
        for name in names:
            source, target = market / name, previous / name
            if source.exists():
                no_redirects(source)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copytree(source, target) if source.is_dir() else shutil.copyfile(source, target)
        try:
            result = prepare(market, args.runtime_config, python, tag=args.tag)
            if result['package'] != candidate['package']:
                raise InstallFailure({'failed_phase': 'publish_source', 'outcome_unknown': False,
                    'cache_state': 'not_modified', 'automatic_rollback': False, 'reason': '准备期间源码变化，未调用安装CLI'})
            result.update(install(market, codex_home=args.codex_home, recovery_tag=args.recovery_tag))
            return result
        except (InstallFailure, OSError, ValueError, RuntimeError, subprocess.SubprocessError) as caught:
            error = caught if isinstance(caught, InstallFailure) else InstallFailure({
                'failed_phase': 'publish_source', 'cache_state': 'not_modified_by_installer',
                'outcome_unknown': False, 'automatic_rollback': False, 'error_type': type(caught).__name__})
            if not error.report.get('outcome_unknown') or error.report.get('previous_usable_verified'):
                for index, name in enumerate(names):
                    target, source = market / name, previous / name
                    if target.is_dir():
                        rename_source(target, private / ('discard-' + str(index)))
                    elif target.exists():
                        target.unlink()
                    if source.exists():
                        target.parent.mkdir(parents=True, exist_ok=True)
                        rename_source(source, target)
                error.report['previous_source_restored'] = True
            elif previous.exists():
                retained = market.parent / ('.ga-client-source-backup-' + uuid.uuid4().hex)
                rename_source(previous, retained)
                error.report['previous_source_backup'] = str(retained)
                error.report['previous_source_restored'] = False
            raise error from None


def execute(args):
    if args.recovery_tag is not None:
        local_tag_commit(ROOT, args.recovery_tag)
    python = ROOT / '.venv/Scripts/python.exe'
    if not python.is_file():
        if args.tag is not None:
            raise ValueError('客户端回退要求现有独立 .venv；不会创建或修改它')
        venv.EnvBuilder(with_pip=True).create(ROOT / '.venv')
        subprocess.run([str(python), '-m', 'pip', 'install', '-r', str(ROOT / 'requirements.txt')], check=True)
    if not shutil.which('uv'):
        subprocess.run([sys._base_executable, '-m', 'pip', 'install', 'uv'], check=True)
    if not shutil.which('uv'):
        raise RuntimeError('uv 已安装，请将其 Scripts 目录加入 PATH 后重新打开入口')
    subprocess.run(['uv', *RUNNER, '-B', '-c',
        'import pathlib,sys,mcp,jsonschema,PIL,requests; assert pathlib.Path(sys.executable).resolve()==pathlib.Path(sys.argv[1]).resolve()',
        str(python)], env={**cli_environment(args.codex_home), 'VIRTUAL_ENV': str(python.parents[1])}, check=True)
    initialized = ensure_runtime(args.runtime_config, python, tag=args.tag, codex_home=args.codex_home)
    try:
        if args.prepare_only:
            result = {**prepare(args.marketplace_root, args.runtime_config, python, tag=args.tag), 'installed': False}
        else:
            result = selected_install(args, python)
        result['runtime_initialized'] = initialized
    except InstallFailure as error:
        print(json.dumps({'installed': False, 'runtime_initialized': initialized, 'failure': error.report}, ensure_ascii=False))
        raise SystemExit(1)
    print(json.dumps(result, ensure_ascii=False))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--prepare-only', action='store_true')
    parser.add_argument('--tag', help='完整、已保存的本地 Git 标签名；省略时安装当前工作目录')
    parser.add_argument('--recovery-tag', help='仅用于失败报告的明确恢复标签；不会自动执行回退')
    parser.add_argument('--marketplace-root', type=Path, default=ROOT / 'state/marketplace')
    parser.add_argument('--runtime-config', type=Path, default=ROOT / 'state/runtime.json')
    parser.add_argument('--codex-home', type=Path, help='显式隔离的测试 profile，同时隔离子进程用户目录')
    args = parser.parse_args()
    try:
        with client_install_lock(args.marketplace_root, codex_home=args.codex_home, prepare_only=args.prepare_only):
            execute(args)
    except VmBusy:
        print(json.dumps({'installed': False, 'status': 'busy',
            'reason': '客户端安装或准备正在进行；未准备目录、改配置或调用安装CLI'}, ensure_ascii=False))
        raise SystemExit(2)


if __name__ == '__main__':
    main()
