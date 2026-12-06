"""只读核验执行身份是否为活动物理控制台用户；账号与 SID 仅留在调用栈。"""
import ctypes
from ctypes import wintypes as w
import os
import time


class IdentityUnavailable(Exception):
    def __init__(self, stage, code=None):
        self.stage, self.code = stage, code
        super().__init__(stage)


class SessionLevel(ctypes.Structure):
    _fields_ = [('session_id', w.DWORD), ('state', ctypes.c_int), ('flags', w.LONG),
        ('station', w.WCHAR * 33), ('user', w.WCHAR * 21), ('domain', w.WCHAR * 18),
        ('logon', ctypes.c_int64), ('connect', ctypes.c_int64), ('disconnect', ctypes.c_int64),
        ('last_input', ctypes.c_int64), ('current', ctypes.c_int64),
        ('incoming_bytes', w.DWORD), ('outgoing_bytes', w.DWORD),
        ('incoming_frames', w.DWORD), ('outgoing_frames', w.DWORD),
        ('incoming_compressed', w.DWORD), ('outgoing_compressed', w.DWORD)]


class SessionInfo(ctypes.Structure):
    _fields_ = [('level', w.DWORD), ('data', SessionLevel)]


class NativeIdentity:
    def __init__(self):
        self.kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        self.security = ctypes.WinDLL('advapi32', use_last_error=True)
        self.terminal = ctypes.WinDLL('wtsapi32', use_last_error=True)
        for name in ('GetCurrentProcess', 'GetCurrentThread'):
            getattr(self.kernel, name).restype = w.HANDLE
        self.kernel.ProcessIdToSessionId.argtypes = [w.DWORD, ctypes.POINTER(w.DWORD)]
        self.kernel.WTSGetActiveConsoleSessionId.restype = w.DWORD
        self.kernel.CloseHandle.argtypes = [w.HANDLE]
        self.security.OpenProcessToken.argtypes = [w.HANDLE, w.DWORD, ctypes.POINTER(w.HANDLE)]
        self.security.OpenThreadToken.argtypes = [w.HANDLE, w.DWORD, w.BOOL, ctypes.POINTER(w.HANDLE)]
        self.security.GetTokenInformation.argtypes = [w.HANDLE, ctypes.c_int, ctypes.c_void_p,
            w.DWORD, ctypes.POINTER(w.DWORD)]
        self.security.IsValidSid.argtypes = [ctypes.c_void_p]
        self.security.GetLengthSid.argtypes = [ctypes.c_void_p]
        self.security.GetLengthSid.restype = w.DWORD
        self.security.EqualSid.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        self.security.LookupAccountNameW.argtypes = [w.LPCWSTR, w.LPCWSTR, ctypes.c_void_p,
            ctypes.POINTER(w.DWORD), w.LPWSTR, ctypes.POINTER(w.DWORD), ctypes.POINTER(ctypes.c_int)]
        self.terminal.WTSQuerySessionInformationW.argtypes = [w.HANDLE, w.DWORD, ctypes.c_int,
            ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(w.DWORD)]
        self.terminal.WTSFreeMemory.argtypes = [ctypes.c_void_p]

    def fail(self, stage):
        raise IdentityUnavailable(stage, ctypes.get_last_error())

    def sessions(self):
        process = w.DWORD()
        if not self.kernel.ProcessIdToSessionId(os.getpid(), ctypes.byref(process)):
            self.fail('ProcessIdToSessionId')
        return process.value, self.kernel.WTSGetActiveConsoleSessionId()

    def session_field(self, session, kind, value_type=None):
        address, size = ctypes.c_void_p(), w.DWORD()
        if not self.terminal.WTSQuerySessionInformationW(None, session, kind,
                ctypes.byref(address), ctypes.byref(size)):
            self.fail('WTSQuerySessionInformationW')
        try:
            if not address.value:
                raise IdentityUnavailable('invalid_wts_buffer')
            if value_type is None:
                if size.value > 65536 or size.value < 2 or size.value % 2:
                    raise IdentityUnavailable('invalid_wts_string')
                return ctypes.wstring_at(address, size.value // 2).rstrip('\0')
            if size.value < ctypes.sizeof(value_type):
                raise IdentityUnavailable('invalid_wts_structure')
            return value_type.from_buffer_copy(ctypes.string_at(address, ctypes.sizeof(value_type)))
        finally:
            self.terminal.WTSFreeMemory(address)

    def session_state(self, session):
        state = self.session_field(session, 8, w.DWORD).value
        info = self.session_field(session, 25, SessionInfo)
        if info.level != 1 or info.data.session_id != session or info.data.state != state:
            raise IdentityUnavailable('wts_state_inconsistent')
        return state, info.data.flags

    def account(self, session):
        return self.session_field(session, 7), self.session_field(session, 5)

    def copy_sid(self, pointer):
        if not pointer or not self.security.IsValidSid(pointer):
            raise IdentityUnavailable('invalid_sid')
        length = self.security.GetLengthSid(pointer)
        if not 0 < length <= 1024:
            raise IdentityUnavailable('invalid_sid_length')
        return ctypes.string_at(pointer, length)

    def account_sid(self, domain, user):
        size, domain_size, use = w.DWORD(), w.DWORD(), ctypes.c_int()
        name = domain + '\\' + user
        self.security.LookupAccountNameW(None, name, None, ctypes.byref(size), None,
            ctypes.byref(domain_size), ctypes.byref(use))
        if ctypes.get_last_error() != 122 or not 0 < size.value <= 1024 or not 0 < domain_size.value <= 32768:
            self.fail('LookupAccountNameW_size')
        sid, resolved_domain = ctypes.create_string_buffer(size.value), ctypes.create_unicode_buffer(domain_size.value)
        if not self.security.LookupAccountNameW(None, name, sid, ctypes.byref(size), resolved_domain,
                ctypes.byref(domain_size), ctypes.byref(use)):
            self.fail('LookupAccountNameW')
        if use.value != 1 or resolved_domain.value.casefold() != domain.casefold():
            raise IdentityUnavailable('account_translation_ambiguous')
        return self.copy_sid(sid)

    def token(self, thread=False):
        handle = w.HANDLE()
        if thread:
            ok = self.security.OpenThreadToken(self.kernel.GetCurrentThread(), 8, True, ctypes.byref(handle))
            if not ok and ctypes.get_last_error() == 1008:
                return None
        else:
            ok = self.security.OpenProcessToken(self.kernel.GetCurrentProcess(), 8, ctypes.byref(handle))
        if not ok:
            self.fail('OpenThreadToken' if thread else 'OpenProcessToken')
        try:
            size = w.DWORD()
            self.security.GetTokenInformation(handle, 1, None, 0, ctypes.byref(size))
            if ctypes.get_last_error() != 122 or not ctypes.sizeof(ctypes.c_void_p) <= size.value <= 65536:
                self.fail('GetTokenInformation_user_size')
            output = ctypes.create_string_buffer(size.value)
            if not self.security.GetTokenInformation(handle, 1, output, len(output), ctypes.byref(size)):
                self.fail('GetTokenInformation_user')
            sid = self.copy_sid(ctypes.cast(output, ctypes.POINTER(ctypes.c_void_p)).contents.value)
            session = w.DWORD()
            if not self.security.GetTokenInformation(handle, 12, ctypes.byref(session), ctypes.sizeof(session), ctypes.byref(size)):
                self.fail('GetTokenInformation_session')
            return session.value, sid
        finally:
            self.kernel.CloseHandle(handle)

    def equal(self, first, second):
        left, right = ctypes.create_string_buffer(first), ctypes.create_string_buffer(second)
        if not self.security.IsValidSid(left) or not self.security.IsValidSid(right):
            raise IdentityUnavailable('invalid_sid_comparison')
        return bool(self.security.EqualSid(left, right))


def context(api=None):
    value = {'windows_session_id': None, 'active_console_session_id': None,
        'process_bits': ctypes.sizeof(ctypes.c_void_p) * 8, 'user_scope': 'execution_process_token_hkcu',
        'interactive_target': 'active_physical_console', 'interactive_user_relation': 'unknown',
        'source': 'WTSGetActiveConsoleSessionId/WTSQuerySessionInformationW/LookupAccountNameW/GetTokenInformation/OpenThreadToken/EqualSid',
        'checks': {}, 'verified_at_unix': time.time()}
    try:
        api = api or NativeIdentity()
        process, target = api.sessions()
        value.update(windows_session_id=process,
            active_console_session_id=None if target == 0xFFFFFFFF else target)
        if target == 0xFFFFFFFF or process == 0 or process != target:
            raise IdentityUnavailable('execution_session_is_not_active_console')
        if api.session_state(target) != (0, 1):
            raise IdentityUnavailable('target_not_active_and_unlocked')
        value['checks']['target_active_unlocked'] = True
        domain, user = api.account(target)
        if not domain or not user or any(c in domain + user for c in ('\\', '/', '\0')):
            raise IdentityUnavailable('session_account_not_fully_qualified')
        target_sid = api.account_sid(domain, user)
        process_token = api.token()
        if process_token is None or process_token[0] != process or not api.equal(target_sid, process_token[1]):
            raise IdentityUnavailable('session_account_does_not_match_process_token')
        value['checks']['target_account_matches_process_token_sid'] = True
        thread = api.token(thread=True)
        if thread is not None and (thread[0] != process or not api.equal(thread[1], process_token[1])):
            raise IdentityUnavailable('different_thread_identity')
        value['checks']['thread_identity'] = 'no_thread_token' if thread is None else 'same_user_and_session'
        # 不依赖缓存；复读会话、账户及令牌，变化中的快照不能升级成正证。
        again = api.token()
        thread_again = api.token(thread=True)
        if (api.sessions() != (process, target) or api.session_state(target) != (0, 1)
                or api.account(target) != (domain, user) or again is None or again[0] != process
                or not api.equal(again[1], process_token[1]) or (thread is None) != (thread_again is None)
                or (thread is not None and (thread_again[0] != thread[0] or not api.equal(thread_again[1], thread[1])))):
            raise IdentityUnavailable('identity_changed_during_query')
        value['checks']['stable_recheck'] = True
        value['interactive_user_relation'] = 'same_user_verified'
        value['reason'] = '活动物理控制台登录账户SID、进程/线程身份及会话一致；仅为本次只读快照'
    except IdentityUnavailable as error:
        value['reason'] = error.stage
        if error.code is not None:
            value['win32_error'] = error.code
    except (OSError, ValueError):
        value['reason'] = 'identity_api_unavailable'
    value['verified_at_unix'] = time.time()
    return value
