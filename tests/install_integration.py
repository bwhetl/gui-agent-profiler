"""显式真实集成层；仅通过 python -m tests.install_integration 开启。

前提：Windows、仓库独立 .venv、uv、支持插件管理的 Codex CLI、Git，
并且旧/新发布标签均已保存在本地。默认不写证据；--evidence-dir 只接受新目录。
"""
import argparse
import asyncio
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
import uuid
from unittest.mock import patch

from tools import install

ROOT = Path(__file__).resolve().parents[1]
PYTHON = ROOT / '.venv/Scripts/python.exe'


def write_evidence(directory, name, value):
    if directory is None:
        return
    if Path(name).name != name:
        raise ValueError('证据文件名不得包含目录')
    with (Path(directory) / name).open('x', encoding='utf-8') as stream:
        stream.write(json.dumps(value, ensure_ascii=False, indent=2) + '\n')


def new_evidence_directory(directory):
    if directory is None:
        return None
    directory = Path(directory).absolute()
    if directory.exists() or directory.is_symlink():
        raise ValueError('证据输出必须使用尚不存在的新目录，拒绝覆盖旧记录')
    directory.mkdir(parents=True, exist_ok=False)
    return directory


class InstallRoundTripTests(unittest.IsolatedAsyncioTestCase):
    enabled = False
    evidence_dir = None
    old_tag = 'v0.3.2'
    new_tag = 'v0.3.3-rc.6'
    old_version = '0.3.2'
    new_version = '0.3.3-rc.4'

    @classmethod
    def setUpClass(cls):
        if not cls.enabled:
            raise unittest.SkipTest('真实集成需显式运行 python -m tests.install_integration；普通单测不调用CLI/发布标签')

    def write_evidence(self, name, value):
        write_evidence(self.evidence_dir, name, value)

    def cache_server(self, cache, profile):
        from mcp import StdioServerParameters
        value = json.loads((cache / 'mcp.json').read_text(encoding='utf-8'))['mcpServers']['ga-windows']
        return StdioServerParameters(command=value['command'],
            args=[argument.replace('${PLUGIN_ROOT}', str(cache)) for argument in value['args']],
            cwd=str(cache), env={**install.cli_environment(profile), **value['env']})
    async def tools_from_cache(self, cache, profile):
        from mcp import ClientSession
        from mcp.client.stdio import stdio_client
        server = self.cache_server(cache, profile)
        async with stdio_client(server) as (reader, writer), ClientSession(reader, writer) as client:
            await client.initialize()
            return sorted(tool.name for tool in (await client.list_tools()).tools)

    async def cli(self, profile, *arguments):
        command = shutil.which('codex.cmd') or shutil.which('codex.exe')
        return await asyncio.to_thread(subprocess.run, [command, *arguments], env=install.cli_environment(profile),
            cwd=profile, capture_output=True, text=True, encoding='utf-8', stdin=subprocess.DEVNULL, timeout=30)

    async def test_running_clients_and_low_permissions_defer_then_idle_upgrade_and_rollback(self):
        from mcp import ClientSession
        from mcp.client.stdio import stdio_client
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        profile, market, runtime = root / 'profile', root / 'market', root / 'runtime.json'
        runtime.write_text(json.dumps({'vm_id': str(uuid.uuid4()), 'service_id': str(uuid.uuid4()),
            'controller_url': 'http://127.0.0.1:9', 'controller_token': 't' * 64,
            'lease_root': str(root / 'vm-locks'), 'records_root': str(root / 'records')}), encoding='utf-8')
        install.prepare(market, runtime, PYTHON, tag=self.old_tag)
        initial = install.install(market, codex_home=profile)
        cache = Path(initial['installed_path'])
        before_cache, before_source = install.fingerprint(cache), install.fingerprint(market)
        release = root / 'release-cwd'
        script = 'import pathlib,sys,time; p=pathlib.Path(sys.argv[1]); e=time.monotonic()+50\nwhile not p.exists() and time.monotonic()<e: time.sleep(.02)'
        child = subprocess.Popen([str(PYTHON), '-B', '-c', script, str(release)], cwd=cache / 'runtime/app',
            env=install.cli_environment(profile), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
        args = ['--marketplace-root', str(market), '--runtime-config', str(runtime), '--codex-home', str(profile)]

        async def normal(tag):
            return await asyncio.to_thread(subprocess.run, [str(PYTHON), '-B', '-X', 'utf8',
                str(ROOT / 'tools/install.py'), *args, '--tag', tag], env=install.cli_environment(profile),
                cwd=profile, capture_output=True, text=True, encoding='utf-8', timeout=30)

        result = {}
        try:
            async with stdio_client(self.cache_server(cache, profile)) as (reader, writer), ClientSession(reader, writer) as client:
                await client.initialize()
                reused = await normal(self.old_tag)
                self.assertEqual(reused.returncode, 0, reused.stdout + reused.stderr)
                self.assertTrue(json.loads(reused.stdout)['reused_existing'])
                self.assertEqual(install.fingerprint(cache), before_cache)
                before_source = install.fingerprint(market)
                result['identical_active_cache_reused_without_add'] = True
                blocked = await normal(self.new_tag)
                self.assertEqual(blocked.returncode, 1)
                failure = json.loads(blocked.stdout)['failure']
                self.assertEqual(failure['cache_state'], 'deferred')
                self.assertEqual(failure['gate']['status'], 'occupied')
                self.assertEqual(install.fingerprint(cache), before_cache)
                self.assertEqual(install.fingerprint(market), before_source)
                self.assertNotIn('ga_recall', [tool.name for tool in (await client.list_tools()).tools])
                result['running_mcp_gate'] = failure['gate']
            result['nested_cwd_gate'] = install.cache_tree_gate(profile)
            self.assertEqual(result['nested_cwd_gate']['status'], 'occupied')
            self.assertTrue(result['nested_cwd_gate']['entry'].endswith('runtime/app'))
            blocked = await normal(self.new_tag)
            self.assertEqual(blocked.returncode, 1)
            self.assertEqual(install.fingerprint(cache), before_cache)
            self.assertEqual(install.fingerprint(market), before_source)
        finally:
            release.write_text('exit normally', encoding='utf-8')
            await asyncio.to_thread(child.wait, timeout=10)
        result['idle_gate'] = install.cache_tree_gate(profile)
        self.assertEqual(result['idle_gate']['status'], 'ready')
        with (cache / 'server/server.py').open('rb'):
            result['open_file_gate'] = install.cache_tree_gate(profile)
            self.assertEqual(result['open_file_gate']['status'], 'occupied')
        upgraded = await normal(self.new_tag)
        self.assertEqual(upgraded.returncode, 0, upgraded.stdout + upgraded.stderr)
        upgraded_value = json.loads(upgraded.stdout)
        self.assertEqual(upgraded_value['active_version'], self.new_version)
        self.assertIn('ga_recall', await self.tools_from_cache(Path(upgraded_value['installed_path']), profile))
        restored = await normal(self.old_tag)
        self.assertEqual(restored.returncode, 0, restored.stdout + restored.stderr)
        restored_value = json.loads(restored.stdout)
        self.assertEqual(restored_value['active_version'], self.old_version)
        self.assertNotIn('ga_recall', await self.tools_from_cache(Path(restored_value['installed_path']), profile))
        result['idle_upgrade_verified'], result['idle_rollback_verified'] = True, True
        # 受限DACL只作用于合成缓存布局夹具，不改真实CLI缓存或任何账户配置。
        denied_profile = root / 'denied-fixture'
        denied = install.cache_root(denied_profile) / 'fixture/sub/file.txt'
        denied.parent.mkdir(parents=True)
        denied.write_text('unchanged', encoding='utf-8')
        icacls = shutil.which('icacls.exe')
        self.assertIsNotNone(icacls)
        changed = subprocess.run([icacls, str(denied), '/deny', '*S-1-1-0:(D)'], capture_output=True)
        self.assertEqual(changed.returncode, 0)
        try:
            result['limited_acl_gate'] = install.cache_tree_gate(denied_profile)
            self.assertEqual(result['limited_acl_gate']['status'], 'unknown')
            self.assertEqual(result['limited_acl_gate']['win32_error'], 5)
        finally:
            reset = subprocess.run([icacls, str(denied), '/remove:d', '*S-1-1-0'], capture_output=True)
            self.assertEqual(reset.returncode, 0)
        self.assertEqual(denied.read_text(encoding='utf-8'), 'unchanged')
        self.assertFalse((root / 'vm-locks').exists())
        print(json.dumps(result, ensure_ascii=False))
        self.write_evidence('cache-gate.json', result)

    async def test_same_version_and_local_prefix_changes_preserve_existing_active_package(self):
        from types import SimpleNamespace
        from mcp import ClientSession
        from mcp.client.stdio import stdio_client
        evidence = []
        for local_fixture in (False, True):
            root = Path(self.enterContext(tempfile.TemporaryDirectory()))
            market, profile, runtime = root / 'market', root / 'profile', root / 'runtime.json'
            runtime.write_text(json.dumps({'vm_id': str(uuid.uuid4()), 'service_id': str(uuid.uuid4()),
                'controller_url': 'http://127.0.0.1:9', 'controller_token': 't' * 64,
                'lease_root': str(root / 'vm-locks'), 'records_root': str(root / 'records')}), encoding='utf-8')
            install.prepare(market, runtime, PYTHON, tag=self.old_tag)

            def local_headers(destination):
                if local_fixture:
                    for name in ('plugin.json', '.codex-plugin/plugin.json'):
                        path = destination / name
                        value = json.loads(path.read_text(encoding='utf-8'))
                        value['version'] = 'local'
                        path.write_text(json.dumps(value), encoding='utf-8')

            local_headers(market / 'plugins/ga-windows')
            initial = install.install(market, codex_home=profile)
            cache = Path(initial['installed_path'])
            self.assertEqual(cache.name, 'local' if local_fixture else self.old_version)
            before_cache, before_source = install.fingerprint(cache), install.fingerprint(market)
            original_copy = install.copy_source

            def changed_source(source, destination, tag=None):
                value = original_copy(source, destination, tag)
                local_headers(destination)
                (destination / 'same-version-changed-fixture.txt').write_text('仅改变临时候选源', encoding='utf-8')
                return value

            args = SimpleNamespace(marketplace_root=market, runtime_config=runtime, codex_home=profile,
                tag=self.old_tag, recovery_tag=None)
            async with stdio_client(self.cache_server(cache, profile)) as (reader, writer), ClientSession(reader, writer) as client:
                await client.initialize()
                with patch('tools.install.copy_source', side_effect=changed_source), \
                        patch('tools.install.cli_json', side_effect=AssertionError('不得覆盖同版本有效包')):
                    with self.assertRaises(install.InstallFailure) as failed:
                        await asyncio.to_thread(install.selected_install, args, PYTHON)
                self.assertEqual(failed.exception.report['cache_state'], 'same_version_content_conflict')
                self.assertEqual(install.fingerprint(cache), before_cache)
                self.assertEqual(install.fingerprint(market), before_source)
                self.assertNotIn('ga_recall', [tool.name for tool in (await client.list_tools()).tools])
            evidence.append({'local_version_fixture': local_fixture, 'default_action': 'refuse_before_cli',
                'active_cache_intact': True, 'published_source_intact': True, 'old_mcp_still_responded': True})
        self.write_evidence('same-version.json', evidence)

    async def test_current_old_new_tag_round_trip_real_cli_and_stdio(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        root = Path(directory)
        profile, marketplace = root / 'profile', root / 'marketplace'
        calls = []

        class NoController(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_GET(self):
                calls.append(self.path)
                self.send_response(403)
                self.end_headers()

            do_POST = do_GET

        controller = ThreadingHTTPServer(('127.0.0.1', 0), NoController)
        self.addCleanup(controller.server_close)
        worker = threading.Thread(target=controller.serve_forever, daemon=True)
        worker.start()
        self.addCleanup(controller.shutdown)
        runtime = root / 'runtime.json'
        runtime.write_text(json.dumps({'vm_id': str(uuid.uuid4()), 'service_id': str(uuid.uuid4()),
            'controller_url': f'http://127.0.0.1:{controller.server_port}', 'controller_token': 't' * 64,
            'lease_root': str(root / 'vm-locks'), 'records_root': str(root / 'records')}), encoding='utf-8')
        original_config = runtime.read_bytes()
        venv_config = ROOT / '.venv/pyvenv.cfg'
        original_venv = venv_config.read_bytes()
        steps = []
        command = shutil.which('codex.cmd') or shutil.which('codex.exe')
        for tag in (None, self.old_tag, self.new_tag):
            prepared = await asyncio.to_thread(install.prepare, marketplace, runtime, PYTHON, tag=tag)
            installed = await asyncio.to_thread(install.install, marketplace, codex_home=profile)
            cache = Path(installed['installed_path'])
            stage = marketplace / 'plugins/ga-windows'
            self.assertFalse((stage / 'later-version-leftover.txt').exists())
            self.assertFalse((cache / 'later-version-leftover.txt').exists())
            self.assertEqual(install.fingerprint(cache), install.fingerprint(stage))
            self.assertTrue(cache.resolve().is_relative_to(profile.resolve()))
            wiring = json.loads((cache / 'mcp.json').read_text(encoding='utf-8'))['mcpServers']['ga-windows']
            self.assertEqual(wiring['args'][-1], str(runtime.absolute()))
            self.assertEqual(wiring['env']['VIRTUAL_ENV'], str(PYTHON.parents[1]))
            tools = await self.tools_from_cache(cache, profile)
            self.assertEqual('ga_recall' in tools, tag != self.old_tag)
            self.assertEqual('ga_capabilities' in tools, tag != self.old_tag)
            old_specific_absence = not (cache / 'runtime/app/application_reference').exists()
            if tag == self.old_tag:
                self.assertTrue(old_specific_absence)
                self.assertFalse((cache / 'runtime/app/capabilities.py').exists())
            env = install.cli_environment(profile)
            listed = subprocess.run([command, 'plugin', 'marketplace', 'list', '--json'], env=env,
                cwd=profile, capture_output=True, text=True, encoding='utf-8', check=True, timeout=30)
            markets = json.loads(listed.stdout)['marketplaces']
            selected = next(item for item in markets if item['name'] == install.MARKETPLACE)
            self.assertEqual(Path(selected['root']).resolve(), marketplace.resolve())
            self.assertEqual(runtime.read_bytes(), original_config)
            self.assertEqual(venv_config.read_bytes(), original_venv)
            self.assertEqual(calls, [])
            self.assertFalse((root / 'vm-locks').exists())
            steps.append({'tag': tag or 'current_working_tree', 'version': prepared['version'],
                'commit': prepared['commit'], 'package': prepared['package'],
                'cache_matches_stage': installed['cache_matches_stage'], 'tool_names': tools,
                'cache_version_directory': cache.name,
                'marketplace_target_verified': True, 'runtime_and_venv_preserved': True,
                'vm_requests': len(calls), 'vm_lock_created': False})
            # 模拟旧安装器留下的后续版本残余；只写测试暂存区，绝不修改 CLI 安装缓存。
            (stage / 'later-version-leftover.txt').write_text('仅作干净替换负对照', encoding='utf-8')
        self.write_evidence('roundtrip.json', {'profile': '临时、未登录、退出后删除',
            'marketplace_identity': install.MARKETPLACE, 'plugin_identity': install.PLUGIN,
            'steps': steps})

    async def test_add_failure_is_audited_then_recovers_only_by_explicit_command(self):
        from types import SimpleNamespace
        evidence = []
        for failed_phase in ('plugin_add', 'verify_cache'):
            root = Path(self.enterContext(tempfile.TemporaryDirectory()))
            marketplace, profile, runtime = root / 'marketplace', root / 'profile', root / 'runtime.json'
            runtime.write_text(json.dumps({'vm_id': str(uuid.uuid4()), 'service_id': str(uuid.uuid4()),
                'controller_url': 'http://127.0.0.1:9', 'controller_token': 't' * 64,
                'lease_root': str(root / 'locks'), 'records_root': str(root / 'records')}), encoding='utf-8')
            before_config = runtime.read_bytes()
            install.prepare(marketplace, runtime, PYTHON, tag=self.old_tag)
            old = install.install(marketplace, codex_home=profile)
            cache = Path(old['installed_path'])
            before_cache = install.fingerprint(cache)
            real_cli, real_fingerprint = install.cli_json, install.fingerprint
            args = SimpleNamespace(marketplace_root=marketplace, runtime_config=runtime,
                codex_home=profile, tag=self.new_tag, recovery_tag=self.old_tag)

            def cli(market, home, parts):
                if parts[:2] == ['plugin', 'add']:
                    error = RuntimeError('controlled add failure')
                    error.returncode = 23
                    raise error
                return real_cli(market, home, parts)

            def fingerprint(path):
                if Path(path).resolve() == (cache.parent / self.new_version).resolve():
                    return {'sha256': 'controlled-verification-failure', 'files': -1}
                return real_fingerprint(path)

            patcher = patch('tools.install.cli_json', side_effect=cli) if failed_phase == 'plugin_add' else \
                patch('tools.install.fingerprint', side_effect=fingerprint)
            with patcher, self.assertRaises(install.InstallFailure) as failed:
                await asyncio.to_thread(install.selected_install, args, PYTHON)
            report = failed.exception.report
            self.assertEqual(report['failed_phase'], failed_phase)
            self.assertTrue(report['outcome_unknown'])
            self.assertFalse(report['automatic_rollback'])
            if failed_phase == 'plugin_add':
                self.assertEqual(install.fingerprint(cache), before_cache)
                self.assertTrue(report['previous_usable_verified'])
                self.assertTrue(report['previous_source_restored'])
            else:
                self.assertFalse(report['previous_usable_verified'])
                self.assertIn('previous_source_backup', report)
            recovered = await asyncio.to_thread(subprocess.run, report['recovery_argv'],
                capture_output=True, text=True, encoding='utf-8', check=True, timeout=60,
                env=install.cli_environment(profile), cwd=profile)
            restored = json.loads(recovered.stdout)
            self.assertEqual(restored['active_version'], self.old_version)
            self.assertTrue(restored['cache_matches_stage'])
            self.assertNotIn('ga_recall', await self.tools_from_cache(Path(restored['installed_path']), profile))
            self.assertEqual(runtime.read_bytes(), before_config)
            self.assertFalse((root / 'locks').exists())
            evidence.append({'controlled_failure': failed_phase, 'outcome_unknown': report['outcome_unknown'],
                'previous_usable_verified': report['previous_usable_verified'], 'automatic_rollback': False,
                'explicit_recovery_tag': self.old_tag, 'explicit_recovery_verified': True})
        self.write_evidence('failure-recovery.json', evidence)

    async def test_normal_commands_reject_concurrent_install_and_prepare_only_without_changes(self):
        evidence = []
        for prepare_only in (False, True):
            root = Path(self.enterContext(tempfile.TemporaryDirectory()))
            marketplace, profile, runtime = root / 'marketplace', root / 'profile', root / 'runtime.json'
            runtime.write_text(json.dumps({'vm_id': str(uuid.uuid4()), 'service_id': str(uuid.uuid4()),
                'controller_url': 'http://127.0.0.1:9', 'controller_token': 't' * 64,
                'lease_root': str(root / 'vm-locks'), 'records_root': str(root / 'records')}), encoding='utf-8')
            await asyncio.to_thread(install.prepare, marketplace, runtime, PYTHON, tag=self.old_tag)
            await asyncio.to_thread(install.install, marketplace, codex_home=profile)
            ready, release = root / 'ready', root / 'release'
            boot = '''import pathlib,sys,time
repo,ready,release=pathlib.Path(sys.argv[1]),pathlib.Path(sys.argv[2]),pathlib.Path(sys.argv[3])
args=sys.argv[4:];sys.path.insert(0,str(repo))
from tools import install
original=install.prepare
def pause(*args,**kwargs):
 ready.write_text('lock held before real prepare',encoding='utf-8')
 deadline=time.monotonic()+30
 while not release.exists():
  if time.monotonic()>deadline: raise RuntimeError('test release timed out')
  time.sleep(.02)
 return original(*args,**kwargs)
install.prepare=pause
sys.argv=[str(repo/'tools/install.py'),*args]
install.main()
'''
            args = ['--marketplace-root', str(marketplace), '--runtime-config', str(runtime), '--codex-home', str(profile)]
            process = subprocess.Popen([str(PYTHON), '-B', '-X', 'utf8', '-c', boot, str(ROOT),
                str(ready), str(release), *args, '--tag', self.new_tag],
                env=install.cli_environment(profile), cwd=profile, stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding='utf-8',
                creationflags=subprocess.CREATE_NO_WINDOW)
            try:
                for _ in range(1000):
                    if ready.exists() or process.poll() is not None:
                        break
                    await asyncio.sleep(.02)
                self.assertTrue(ready.exists(), '首进程未到达持锁的真实准备入口')

                def profile_snapshot():
                    return {path.relative_to(profile).as_posix(): path.read_bytes()
                        for path in profile.rglob('*') if path.is_file()
                        and '.ga-client-install-locks' not in path.relative_to(profile).parts}

                before = (install.fingerprint(marketplace), profile_snapshot(), runtime.read_bytes())
                second_args = [str(PYTHON), '-B', '-X', 'utf8', str(ROOT / 'tools/install.py'),
                    *args, '--tag', self.old_tag]
                if prepare_only:
                    second_args.append('--prepare-only')
                second = await asyncio.to_thread(subprocess.run, second_args, env=install.cli_environment(profile),
                    cwd=profile, capture_output=True, text=True, encoding='utf-8', timeout=15)
                self.assertEqual(second.returncode, 2)
                self.assertEqual(json.loads(second.stdout)['status'], 'busy')
                self.assertEqual(before, (install.fingerprint(marketplace), profile_snapshot(), runtime.read_bytes()))
                release.write_text('continue', encoding='utf-8')
                stdout, stderr = await asyncio.to_thread(process.communicate, timeout=30)
                self.assertEqual(process.returncode, 0, stderr)
                result = json.loads(stdout)
                self.assertEqual(result['tag'], self.new_tag)
                self.assertTrue(result['cache_matches_stage'])
                self.assertIn('ga_recall', await self.tools_from_cache(Path(result['installed_path']), profile))
                self.assertFalse((root / 'vm-locks').exists())
                evidence.append({'second_command': 'prepare_only' if prepare_only else 'install',
                    'second_status': 'busy', 'second_exit_code': 2, 'stage_profile_config_unchanged': True,
                    'client_lock_bookkeeping_excluded': True,
                    'first_completed_tag': result['tag'], 'first_cache_verified': True, 'vm_lock_created': False})
            finally:
                release.write_text('continue', encoding='utf-8')
                if process.poll() is None:
                    process.terminate()
                    process.wait(10)
                if process.stdout:
                    process.stdout.close()
                if process.stderr:
                    process.stderr.close()
        self.write_evidence('concurrency.json', evidence)


def prerequisites(old_tag, new_tag):
    if sys.platform != 'win32' or not PYTHON.is_file() or not (ROOT / '.venv/pyvenv.cfg').is_file():
        raise ValueError('需要Windows及本仓库已准备好的独立.venv；本测试不会安装依赖')
    if not shutil.which('git') or not shutil.which('uv'):
        raise ValueError('需要本机Git和uv；不会自动安装或拉取标签')
    command = shutil.which('codex.cmd') or shutil.which('codex.exe')
    if not command or importlib.util.find_spec('mcp') is None:
        raise ValueError('需要支持插件管理的Codex CLI，并使用已安装MCP依赖的项目Python运行')
    tags = {}
    for name in (old_tag, new_tag):
        try:
            commit = install.local_tag_commit(ROOT, name)
        except ValueError as error:
            raise ValueError('集成前提不满足：' + str(error)) from None
        value = subprocess.run(['git', '-C', str(ROOT), 'show', commit + ':.codex-plugin/plugin.json'],
            capture_output=True, text=True, encoding='utf-8', check=True)
        tags[name] = {'commit': commit, 'version': json.loads(value.stdout)['version']}
    with tempfile.TemporaryDirectory() as temporary:
        env = install.cli_environment(Path(temporary))
        for arguments in (['plugin', 'marketplace', 'add', '--help'], ['plugin', 'add', '--help'], ['plugin', 'list', '--help']):
            checked = subprocess.run([command, *arguments], env=env, cwd=temporary,
                capture_output=True, text=True, encoding='utf-8', stdin=subprocess.DEVNULL, timeout=20)
            if checked.returncode or '--json' not in checked.stdout:
                raise ValueError('当前Codex CLI不支持所需本地marketplace/插件JSON接口')
    return tags


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--old-tag', default=InstallRoundTripTests.old_tag)
    parser.add_argument('--new-tag', default=InstallRoundTripTests.new_tag)
    parser.add_argument('--case', choices=['all', 'roundtrip', 'recovery', 'concurrency', 'catalog_probe', 'same_version'], default='all')
    parser.add_argument('--evidence-dir', type=Path, help='显式保存证据；必须是尚不存在的新目录，默认不写文件')
    args = parser.parse_args()
    try:
        tags = prerequisites(args.old_tag, args.new_tag)
        directory = new_evidence_directory(args.evidence_dir)
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        parser.error(str(error))
    cls = InstallRoundTripTests
    cls.enabled, cls.evidence_dir = True, directory
    cls.old_tag, cls.new_tag = args.old_tag, args.new_tag
    cls.old_version, cls.new_version = tags[args.old_tag]['version'], tags[args.new_tag]['version']
    write_evidence(directory, 'prerequisites.json', tags)
    cases = {'roundtrip': 'test_current_old_new_tag_round_trip_real_cli_and_stdio',
        'recovery': 'test_add_failure_is_audited_then_recovers_only_by_explicit_command',
        'concurrency': 'test_normal_commands_reject_concurrent_install_and_prepare_only_without_changes',
        'catalog_probe': 'test_running_clients_and_low_permissions_defer_then_idle_upgrade_and_rollback',
        'same_version': 'test_same_version_and_local_prefix_changes_preserve_existing_active_package'}
    selected = list(cases.values()) if args.case == 'all' else [cases[args.case]]
    suite = unittest.TestSuite(cls(name) for name in selected)
    output = io.StringIO()
    result = unittest.TextTestRunner(stream=output, verbosity=2).run(suite)
    failed = {test._testMethodName for test, _ in result.failures + result.errors}
    write_evidence(directory, 'run.json', {'success': result.wasSuccessful(), 'tests_run': result.testsRun,
        'cases': {name: 'failed' if name in failed else 'passed' for name in selected},
        'real_profile_written': False, 'evidence_mode': 'explicit_new_directory'})
    print(output.getvalue())
    if directory is not None:
        with (directory / 'tests.txt').open('x', encoding='utf-8') as stream:
            stream.write(output.getvalue())
    raise SystemExit(not result.wasSuccessful())


if __name__ == '__main__':
    main()
