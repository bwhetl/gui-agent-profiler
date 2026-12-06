"""快速隔离回归：不需要 Codex CLI、发布标签、MCP 或真实用户配置。"""
import json
from pathlib import Path
import subprocess
import shutil
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from tools import install

ROOT = Path(__file__).resolve().parents[1]
PYTHON = ROOT / '.venv/Scripts/python.exe'


class InstallUnitTests(unittest.TestCase):
    def test_only_private_source_rename_retries_known_short_locks(self):
        with tempfile.TemporaryDirectory() as directory:
            source, target = Path(directory) / 'source', Path(directory) / 'target'
            source.mkdir()
            (source / 'content.txt').write_bytes(b'unchanged')
            original, calls = Path.rename, []

            def rename(path, destination):
                calls.append((path, destination))
                if len(calls) < 3:
                    error = PermissionError('temporary source sharing fixture')
                    error.winerror = 5
                    raise error
                return original(path, destination)

            with patch.object(Path, 'rename', new=rename), patch('tools.install.time.sleep'):
                install.rename_source(source, target)
            self.assertEqual(len(calls), 3)
            self.assertFalse(source.exists())
            self.assertEqual((target / 'content.txt').read_bytes(), b'unchanged')

    def package_fixture(self, root, version='1.0.0'):
        source = root / 'source'
        for name in install.DIRECTORIES:
            (source / name).mkdir(parents=True)
        (source / 'runtime/app').mkdir()
        (source / 'server/server.py').write_text('pass\n', encoding='utf-8')
        for name in ('plugin.json', '.codex-plugin/plugin.json'):
            (source / name).write_text(json.dumps({'name': 'ga-windows', 'version': version}), encoding='utf-8')
        for name in ('README.md', 'requirements.txt'):
            (source / name).write_text('隔离测试\n', encoding='utf-8')
        runtime, python = root / 'runtime.json', root / '.venv/Scripts/python.exe'
        runtime.write_bytes(b'not-json-must-not-be-read')
        python.parent.mkdir(parents=True)
        python.write_bytes(b'not-an-executable-fixture')
        market, profile = root / 'marketplace', root / 'profile'
        install.prepare(market, runtime, python, source=source)
        cached = install.cache_root(profile) / version
        shutil.copytree(market / 'plugins/ga-windows', cached)
        return market, profile, runtime, python, cached

    def test_cache_gate_checks_open_files_nested_directories_and_denial_without_mutation(self):
        with tempfile.TemporaryDirectory() as directory:
            market, profile, runtime, python, cached = self.package_fixture(Path(directory))
            before = install.fingerprint(cached)
            self.assertEqual(install.cache_tree_gate(profile)['status'], 'ready')
            with (cached / 'server/server.py').open('rb'):
                blocked = install.cache_tree_gate(profile)
                self.assertEqual(blocked['status'], 'occupied')
                self.assertTrue(blocked['entry'].endswith('server.py'))
            kernel = install.ctypes.WinDLL('kernel32', use_last_error=True)
            kernel.CreateFileW.argtypes = [install.w.LPCWSTR, install.w.DWORD, install.w.DWORD,
                install.ctypes.c_void_p, install.w.DWORD, install.w.DWORD, install.w.HANDLE]
            kernel.CreateFileW.restype = install.w.HANDLE
            kernel.CloseHandle.argtypes = [install.w.HANDLE]
            handle = kernel.CreateFileW(str(cached / 'runtime/app'), 0x80000000, 3, None, 3, 0x02000000, None)
            self.assertNotEqual(handle, install.ctypes.c_void_p(-1).value)
            try:
                self.assertEqual(install.cache_tree_gate(profile)['status'], 'occupied')
            finally:
                kernel.CloseHandle(handle)
            self.assertEqual(install.cache_tree_gate(profile, probe=lambda path: 5)['status'], 'unknown')
            self.assertEqual(install.fingerprint(cached), before)
            self.assertEqual(install.cache_tree_gate(profile)['status'], 'ready')

    def test_busy_or_unknown_gate_prevents_cli_and_source_publication(self):
        for state in ('occupied', 'unknown'):
            with tempfile.TemporaryDirectory() as directory:
                market, profile, runtime, python, cached = self.package_fixture(Path(directory))
                before = install.fingerprint(market), install.fingerprint(cached)
                args = SimpleNamespace(marketplace_root=market, runtime_config=runtime, codex_home=profile,
                    tag=None, recovery_tag=None)
                with patch('tools.install.cache_tree_gate', return_value={'status': state}), \
                        patch('tools.install.cli_json', side_effect=AssertionError('不能调用CLI')):
                    with self.assertRaises(install.InstallFailure) as failed:
                        install.selected_install(args, python)
                self.assertEqual(failed.exception.report['cache_state'], 'deferred')
                self.assertEqual(before, (install.fingerprint(market), install.fingerprint(cached)))

    def test_same_version_different_complete_content_refuses_without_cli(self):
        with tempfile.TemporaryDirectory() as directory:
            version = install.package_identity(ROOT)
            market, profile, runtime, python, cached = self.package_fixture(Path(directory), version)
            args = SimpleNamespace(marketplace_root=market, runtime_config=runtime, codex_home=profile,
                tag=None, recovery_tag=None)
            before = install.fingerprint(market), install.fingerprint(cached)
            with patch('tools.install.cli_json', side_effect=AssertionError('不能覆盖同版本缓存')):
                with self.assertRaises(install.InstallFailure) as failed:
                    install.selected_install(args, python)
            self.assertEqual(failed.exception.report['cache_state'], 'same_version_content_conflict')
            self.assertEqual(before, (install.fingerprint(market), install.fingerprint(cached)))

    def test_guarded_add_verifies_activation_and_never_calls_remove(self):
        with tempfile.TemporaryDirectory() as directory:
            market, profile, runtime, python, old = self.package_fixture(Path(directory))
            args = SimpleNamespace(marketplace_root=market, runtime_config=runtime, codex_home=profile,
                tag=None, recovery_tag=None)
            active, calls = ['1.0.0'], []

            def cli(market, home, parts):
                calls.append(parts)
                if parts[:2] == ['plugin', 'list']:
                    self.assertEqual(parts[2:4], ['--marketplace', install.MARKETPLACE])
                    return {'installed': [{'pluginId': install.SELECTOR, 'version': active[0], 'installed': True,
                        'enabled': True, 'source': {'path': str(market / 'plugins/ga-windows')}}]}
                if parts[:2] == ['plugin', 'add']:
                    version = install.package_identity(market / 'plugins/ga-windows')
                    cached = install.cache_root(home) / version
                    shutil.copytree(market / 'plugins/ga-windows', cached)
                    active[0] = version
                    return {'installedPath': str(cached)}
                return {}

            with patch('tools.install.cli_json', side_effect=cli):
                result = install.selected_install(args, python)
            self.assertTrue(result['cache_matches_stage'])
            self.assertEqual(result['active_version'], install.package_identity(ROOT))
            self.assertFalse(any(parts[:2] == ['plugin', 'remove'] for parts in calls))

    def test_cli_failure_with_partial_cache_damage_is_unknown_not_reported_intact(self):
        with tempfile.TemporaryDirectory() as directory:
            market, profile, runtime, python, old = self.package_fixture(Path(directory))
            args = SimpleNamespace(marketplace_root=market, runtime_config=runtime, codex_home=profile,
                tag=None, recovery_tag=None)

            def cli(market, home, parts):
                if parts[:2] == ['plugin', 'list']:
                    return {'installed': [{'pluginId': install.SELECTOR, 'version': '1.0.0', 'installed': True,
                        'enabled': True, 'source': {'path': str(market / 'plugins/ga-windows')}}]}
                if parts[:2] == ['plugin', 'add']:
                    # 故意模拟CLI部分清理，仅限本测试创建的合成缓存夹具。
                    (old / 'server/server.py').unlink()
                    raise RuntimeError('合成CLI失败')
                return {}

            with patch('tools.install.cli_json', side_effect=cli), self.assertRaises(install.InstallFailure) as failed:
                install.selected_install(args, python)
            report = failed.exception.report
            self.assertTrue(report['outcome_unknown'])
            self.assertFalse(report['previous_version_integrity']['1.0.0'])
            self.assertFalse(report['previous_usable_verified'])
            self.assertFalse(report['automatic_rollback'])
            self.assertTrue(Path(report['previous_source_backup']).is_dir())
    def test_stage_and_profile_locks_are_independent_of_vm_and_cover_both_shared_resources(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with install.client_install_lock(root / 'a', codex_home=root / 'profile-a'):
                for marketplace, profile in ((root / 'a', root / 'profile-b'), (root / 'b', root / 'profile-a')):
                    for prepare_only in (False, True):
                        with self.assertRaises(install.VmBusy):
                            with install.client_install_lock(marketplace, codex_home=profile, prepare_only=prepare_only):
                                self.fail('不能交叉修改同一暂存包或同一 profile')
                with install.client_install_lock(root / 'b', codex_home=root / 'profile-b'):
                    pass
            self.assertFalse((root / 'vm-locks').exists())

    def test_first_default_install_prepares_once_but_rollback_and_external_never_generate(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            runtime = root / 'state/runtime.json'
            connection = root / 'config/connection.json'
            connection.parent.mkdir()
            connection.write_text('测试入口存在性，不读取内容', encoding='utf-8')

            def prepare_once(argv, **kwargs):
                self.assertEqual(argv[-1], 'prepare')
                self.assertEqual(Path(argv[-2]), root / 'tools/runtime.py')
                runtime.parent.mkdir()
                runtime.write_bytes(b'unchanged-existing-runtime')
                return subprocess.CompletedProcess(argv, 0, b'', b'')

            with patch.object(install, 'ROOT', root), patch('tools.install.subprocess.run', side_effect=prepare_once) as run:
                self.assertTrue(install.ensure_runtime(runtime, PYTHON))
                self.assertFalse(install.ensure_runtime(runtime, PYTHON))
                self.assertEqual(runtime.read_bytes(), b'unchanged-existing-runtime')
                run.assert_called_once()
                runtime.unlink()
                with self.assertRaises(ValueError):
                    install.ensure_runtime(runtime, PYTHON, tag='v0.3.2')
                with self.assertRaises(ValueError):
                    install.ensure_runtime(root / 'external.json', PYTHON)
                run.assert_called_once()

    def test_exact_local_tag_not_branch_rev_expression_or_unknown(self):
        ok = subprocess.CompletedProcess([], 0, stdout='a' * 40, stderr='')
        bad = subprocess.CompletedProcess([], 1, stdout='', stderr='')
        with patch('tools.install.subprocess.run', side_effect=[ok, ok]) as run:
            self.assertEqual(install.local_tag_commit(ROOT, 'fixture-tag'), 'a' * 40)
            self.assertEqual(run.call_args_list[0].args[0][-1], 'refs/tags/fixture-tag')
            self.assertEqual(run.call_args_list[1].args[0][-1], 'refs/tags/fixture-tag^{commit}')
        for responses in ([bad], [ok, bad]):
            with patch('tools.install.subprocess.run', side_effect=responses), self.assertRaises(ValueError):
                install.local_tag_commit(ROOT, 'missing-or-invalid-fixture')

    def test_synthetic_package_is_replaced_cleanly_without_reading_runtime_contents(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, market = root / 'source', root / 'marketplace'
            for name in install.DIRECTORIES:
                (source / name).mkdir(parents=True)
            (source / 'runtime/app').mkdir()
            (source / 'server/server.py').write_text('pass\n', encoding='utf-8')
            for name in ('plugin.json', '.codex-plugin/plugin.json'):
                (source / name).write_text(json.dumps({'name': 'ga-windows', 'version': '1.0.0'}), encoding='utf-8')
            for name in ('README.md', 'requirements.txt'):
                (source / name).write_text('隔离测试\n', encoding='utf-8')
            runtime, python = root / 'runtime.json', root / '.venv/Scripts/python.exe'
            runtime.write_bytes(b'not-json-must-not-be-read')
            python.parent.mkdir(parents=True)
            python.write_bytes(b'not-an-executable-fixture')
            install.prepare(market, runtime, python, source=source)
            stage = market / 'plugins/ga-windows'
            (stage / 'stale.txt').write_text('旧残留', encoding='utf-8')
            install.prepare(market, runtime, python, source=source)
            self.assertFalse((stage / 'stale.txt').exists())
            self.assertEqual(runtime.read_bytes(), b'not-json-must-not-be-read')
            self.assertEqual(python.read_bytes(), b'not-an-executable-fixture')

    def test_optional_evidence_requires_explicit_new_directory_and_never_overwrites(self):
        from tests.install_integration import new_evidence_directory, write_evidence
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write_evidence(None, 'unused.json', {'ignored': True})
            self.assertEqual(list(root.iterdir()), [])
            output = new_evidence_directory(root / 'new-run')
            write_evidence(output, 'result.json', {'first': True})
            original = (output / 'result.json').read_bytes()
            with self.assertRaises(FileExistsError):
                write_evidence(output, 'result.json', {'second': True})
            with self.assertRaises(ValueError):
                new_evidence_directory(output)
            self.assertEqual((output / 'result.json').read_bytes(), original)

    def test_isolated_cli_environment_and_missing_runtime_never_prepares_source(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            profile = root / 'profile'
            env = install.cli_environment(profile)
            for key in ('CODEX_HOME', 'HOME', 'USERPROFILE', 'APPDATA', 'LOCALAPPDATA', 'TEMP', 'TMP'):
                self.assertTrue(Path(env[key]).is_relative_to(profile))
            with patch.dict('os.environ', {'OPENAI_API_KEY': 'fake-do-not-copy'}):
                self.assertNotIn('OPENAI_API_KEY', install.cli_environment(profile))
            with self.assertRaises(ValueError):
                install.prepare(root / 'market', root / 'absent.json', PYTHON)
            self.assertFalse((root / 'market').exists())

    def test_source_and_stage_junctions_are_rejected(self):
        import _winapi
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            outside = root / 'outside'
            outside.mkdir()
            link = root / 'redirect'
            _winapi.CreateJunction(str(outside), str(link))
            with self.assertRaises(ValueError):
                install.no_redirects(link)


if __name__ == '__main__':
    unittest.main()
