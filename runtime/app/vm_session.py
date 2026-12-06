"""只读查询执行器所在的 Windows 会话，区分 RDP 断连和控制台桌面。"""
from __future__ import annotations

import ctypes
from ctypes import wintypes as w


class SessionLevel1(ctypes.Structure):
    _fields_ = [('session_id', w.DWORD), ('state', ctypes.c_int), ('flags', w.LONG),
                ('station', w.WCHAR * 33), ('user', w.WCHAR * 21), ('domain', w.WCHAR * 18),
                ('logon', ctypes.c_int64), ('connect', ctypes.c_int64), ('disconnect', ctypes.c_int64),
                ('last_input', ctypes.c_int64), ('current', ctypes.c_int64),
                ('incoming_bytes', w.DWORD), ('outgoing_bytes', w.DWORD),
                ('incoming_frames', w.DWORD), ('outgoing_frames', w.DWORD),
                ('incoming_compressed', w.DWORD), ('outgoing_compressed', w.DWORD)]


class SessionInfo(ctypes.Structure):
    _fields_ = [('level', w.DWORD), ('data', SessionLevel1)]


def session_details(session_id):
    terminal = ctypes.WinDLL('wtsapi32', use_last_error=True)
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    query = terminal.WTSQuerySessionInformationW
    query.argtypes = [w.HANDLE, w.DWORD, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(w.DWORD)]
    query.restype = w.BOOL
    terminal.WTSFreeMemory.argtypes = [ctypes.c_void_p]
    terminal.WTSFreeMemory.restype = None
    kernel.WTSGetActiveConsoleSessionId.restype = w.DWORD

    def read(kind, value_type=None):
        address, size = ctypes.c_void_p(), w.DWORD()
        if not query(None, session_id, kind, ctypes.byref(address), ctypes.byref(size)):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            if value_type is None:
                return ctypes.wstring_at(address)
            if size.value < ctypes.sizeof(value_type):
                raise RuntimeError('Windows 会话字段长度不符')
            value = ctypes.cast(address, ctypes.POINTER(value_type)).contents
            if value_type is SessionInfo:
                if value.level != 1 or value.data.session_id != session_id:
                    raise RuntimeError('Windows 会话信息级别或身份不符')
                return int(value.data.flags)
            return value.value
        finally:
            terminal.WTSFreeMemory(address)

    state, protocol, flags = read(8, w.DWORD), read(16, w.USHORT), read(25, SessionInfo)
    states = {0: 'active', 1: 'connected', 2: 'connect_query', 3: 'shadow', 4: 'disconnected',
              5: 'idle', 6: 'listen', 7: 'reset', 8: 'down', 9: 'init'}
    return {'session_id': session_id, 'station': read(6), 'connect_state': states.get(state, str(state)),
            'protocol': {0: 'console', 1: 'legacy', 2: 'rdp'}.get(protocol, str(protocol)),
            'lock_state': {0: 'locked', 1: 'unlocked'}.get(flags, 'unknown'),
            'active_console_session_id': kernel.WTSGetActiveConsoleSessionId()}
