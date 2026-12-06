"""身份关系只在独立会话、账户 SID、进程/线程令牌全部一致时确证。"""
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'runtime/app'))
from capability_identity import context, IdentityUnavailable


class FakeIdentity:
    def __init__(self):
        self.process_session, self.target_session = 1, 1
        self.state, self.account_value = (0, 1), ('PrivateDomain', 'PrivateUser')
        self.target_sid, self.process_token = b'private-user-sid', (1, b'private-user-sid')
        self.thread_token = None
        self.fail_stage, self.race, self.session_reads = None, False, 0

    def sessions(self):
        self.session_reads += 1
        if self.fail_stage == 'sessions':
            raise IdentityUnavailable('session_query_failed', 5)
        return self.process_session, self.target_session + int(self.race and self.session_reads > 1)

    def session_state(self, session):
        if self.fail_stage == 'state':
            raise IdentityUnavailable('state_query_failed', 5)
        return self.state

    def account(self, session):
        return self.account_value

    def account_sid(self, domain, user):
        if self.fail_stage == 'translation':
            raise IdentityUnavailable('LookupAccountNameW', 1332)
        return self.target_sid

    def token(self, thread=False):
        if self.fail_stage == ('thread' if thread else 'process'):
            raise IdentityUnavailable('token_query_failed', 5)
        return self.thread_token if thread else self.process_token

    def equal(self, first, second):
        return first == second


class IdentityTests(unittest.TestCase):
    def test_positive_without_thread_token_and_same_identity_thread(self):
        for thread in (None, (1, b'private-user-sid')):
            api = FakeIdentity()
            api.thread_token = thread
            result = context(api)
            self.assertEqual(result['interactive_user_relation'], 'same_user_verified')
            self.assertTrue(result['checks']['stable_recheck'])
            text = json.dumps(result)
            for private in ('PrivateDomain', 'PrivateUser', 'private-user-sid'):
                self.assertNotIn(private, text)

    def test_matching_session_numbers_and_forged_names_do_not_substitute_for_sid(self):
        api = FakeIdentity()
        # 两个名字即使看似匹配，翻译出的身份与进程 TokenUser 不同仍必须 unknown。
        api.account_value = ('ForgedDomain', 'ForgedSameName')
        api.target_sid = b'forged-different-sid'
        value = context(api)
        self.assertEqual(value['interactive_user_relation'], 'unknown')
        self.assertEqual(value['reason'], 'session_account_does_not_match_process_token')
        self.assertNotIn('Forged', json.dumps(value))

    def test_disconnected_locked_missing_target_different_session_or_token(self):
        changes = [dict(state=(4, 1)), dict(state=(0, 0)), dict(target_session=0xFFFFFFFF),
            dict(target_session=3), dict(process_session=0), dict(process_token=(2, b'private-user-sid')),
            dict(thread_token=(1, b'different-sid')), dict(thread_token=(3, b'private-user-sid')),
            dict(account_value=('', 'PrivateUser')), dict(account_value=('domain', 'other\\user')),
            dict(race=True)]
        for change in changes:
            api = FakeIdentity()
            for key, value in change.items():
                setattr(api, key, value)
            with self.subTest(change=list(change)):
                self.assertEqual(context(api)['interactive_user_relation'], 'unknown')

    def test_any_required_api_failure_keeps_unknown(self):
        for stage in ('sessions', 'state', 'translation', 'process', 'thread'):
            api = FakeIdentity()
            api.fail_stage = stage
            with self.subTest(stage=stage):
                result = context(api)
                self.assertEqual(result['interactive_user_relation'], 'unknown')
                self.assertIn('win32_error', result)

    def test_real_native_context_does_not_trust_environment_account_names(self):
        with patch.dict('os.environ', {'USERNAME': 'ForgedPrivateUser', 'USERDOMAIN': 'ForgedPrivateDomain'}):
            value = context()
        self.assertIn(value['interactive_user_relation'], ('same_user_verified', 'unknown'))
        self.assertIn('LookupAccountNameW', value['source'])
        self.assertNotIn('ForgedPrivate', json.dumps(value))
        self.assertNotIn('S-1-', json.dumps(value))
        if value['interactive_user_relation'] == 'same_user_verified':
            self.assertTrue(value['checks']['target_account_matches_process_token_sid'])


if __name__ == '__main__':
    unittest.main()
