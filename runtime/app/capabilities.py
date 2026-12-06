"""按明确请求读取 Windows 能力事实；不采图、不取得输入权、不启动应用。"""
import ctypes
from ctypes import wintypes as w
import json
import ntpath
import os
import re
import time
import winreg
from capability_identity import context as identity_context

PROTOCOL = 1
EXTENSION = r'\.[A-Za-z0-9_+-]{1,64}'
APPLICATION = r'[\w .()+-]{1,120}\.[eE][xX][eE]'
SCHEMA = {'type': 'object', 'additionalProperties': False, 'minProperties': 1,
    'properties': {
        'extensions': {'type': 'array', 'minItems': 1, 'maxItems': 16,
            'items': {'type': 'string', 'pattern': '^' + EXTENSION + '$'}},
        'applications': {'type': 'array', 'minItems': 1, 'maxItems': 16,
            'items': {'type': 'string', 'pattern': '^' + APPLICATION + '$'}},
        'association_scope': {'enum': ['execution_user', 'machine']}}}
MISSING = {2, 3}
NO_ASSOCIATION = {0x80070002, 0x80070003, 0x80070483}
MAX_DIRECTORIES = 128


def validate_request(value):
    if not isinstance(value, dict) or set(value) - set(SCHEMA['properties']):
        raise ValueError('能力查询仅接受 extensions、applications、association_scope')
    if value.get('association_scope', 'execution_user') not in ('execution_user', 'machine'):
        raise ValueError('关联作用域仅支持 execution_user 或 machine')
    result = {'association_scope': value.get('association_scope', 'execution_user')}
    count = 0
    for key, pattern in (('extensions', EXTENSION), ('applications', APPLICATION)):
        items = value.get(key, [])
        if not isinstance(items, list) or (key in value and not items):
            raise ValueError('查询列表必须是非空数组')
        count += len(items)
        if count > 16:
            raise ValueError('单次能力查询最多16项')
        seen, clean = set(), []
        for item in items:
            if not isinstance(item, str) or not re.fullmatch(pattern, item, re.IGNORECASE):
                raise ValueError('仅支持单个文件扩展名或 .exe 程序名；不接受路径、通配符或命令行')
            if item.casefold() not in seen:
                seen.add(item.casefold())
                clean.append(item)
        if clean:
            result[key] = clean
    if not count:
        raise ValueError('必须明确给出至少一个扩展名或程序名')
    return result


class WindowsFacts:
    def __init__(self):
        self.kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        self.shell = ctypes.WinDLL('shlwapi', use_last_error=True)
        self.shell.AssocQueryStringW.argtypes = [w.DWORD, ctypes.c_int, w.LPCWSTR,
            w.LPCWSTR, w.LPWSTR, ctypes.POINTER(w.DWORD)]
        self.shell.AssocQueryStringW.restype = ctypes.c_long
        self.kernel.GetBinaryTypeW.argtypes = [w.LPCWSTR, ctypes.POINTER(w.DWORD)]
        self.kernel.GetBinaryTypeW.restype = w.BOOL

    def context(self):
        return identity_context()

    def association(self, extension, kind, scope):
        # 不修补注册表，不把未知扩展名回退到 Unknown 程序。
        flags = 0x100 | 0x400 | 0x20 | (0x8000 if scope == 'machine' else 0)
        size = w.DWORD()
        extra = 'open' if kind == 2 else None
        hr = self.shell.AssocQueryStringW(flags, kind, extension, extra, None, ctypes.byref(size)) & 0xFFFFFFFF
        if hr not in (0, 1, 0x80004003):
            return None, hr
        if not 0 < size.value <= 32768:
            return None, 0x8007000D
        output = ctypes.create_unicode_buffer(size.value)
        hr = self.shell.AssocQueryStringW(flags, kind, extension, extra, output, ctypes.byref(size)) & 0xFFFFFFFF
        return (output.value or None, 0) if hr == 0 else (None, hr)

    def app_path(self, name, hive, view):
        root = winreg.HKEY_CURRENT_USER if hive == 'user' else winreg.HKEY_LOCAL_MACHINE
        try:
            with winreg.OpenKey(root, 'Software\\Microsoft\\Windows\\CurrentVersion\\App Paths\\' + name,
                    0, winreg.KEY_READ | view) as key:
                path, kind = winreg.QueryValueEx(key, '')
            if kind not in (winreg.REG_SZ, winreg.REG_EXPAND_SZ) or not isinstance(path, str):
                return None, 13
            path = os.path.expandvars(path).strip().strip('"')
            if not ntpath.isabs(path) or path.startswith('\\\\'):
                return None, 'unsupported_registered_path'
            return path, 0
        except OSError as error:
            return None, error.winerror

    def directories(self):
        directories = []
        for name in ('GetSystemDirectoryW', 'GetWindowsDirectoryW'):
            api = getattr(self.kernel, name)
            api.argtypes, api.restype = [w.LPWSTR, w.UINT], w.UINT
            output = ctypes.create_unicode_buffer(32768)
            if not 0 < api(output, len(output)) < len(output):
                raise OSError('无法读取 Windows 目录')
            directories.append(output.value)
        directories += os.environ.get('PATH', '').split(os.pathsep)
        # 只检查确切文件名，不枚举目录；不使用当前目录或 UNC 网络目录。
        unique = {}
        for path in directories:
            path = path.strip('"')
            if path and ntpath.isabs(path) and not path.startswith('\\\\'):
                unique.setdefault(ntpath.normcase(path), path)
        return list(unique.values())[:MAX_DIRECTORIES], len(unique) > MAX_DIRECTORIES

    def binary(self, path):
        kind = w.DWORD()
        ctypes.set_last_error(0)
        ok = self.kernel.GetBinaryTypeW(path, ctypes.byref(kind))
        return (kind.value, 0) if ok else (None, ctypes.get_last_error())


def extension_fact(api, extension, scope):
    progid, pe = api.association(extension, 20, scope)
    executable, ee = api.association(extension, 2, scope)
    status = ('association_found' if progid or executable else
        'no_association_in_scope' if pe in NO_ASSOCIATION and ee in NO_ASSOCIATION else 'unknown')
    return {'kind': 'extension', 'query': extension, 'scope': scope, 'source': 'AssocQueryStringW',
        'status': status, 'progid': progid,
        'open_executable': ntpath.basename(executable) if executable else None,
        'errors': [f'0x{code:08X}' for code in (pe, ee) if code], 'launch_verified': False}


def application_fact(api, name):
    candidates, errors = [], []
    for hive in ('user', 'machine'):
        for label, view in (('64', winreg.KEY_WOW64_64KEY), ('32', winreg.KEY_WOW64_32KEY)):
            path, error = api.app_path(name, hive, view)
            source = f'app_paths_{hive}_{label}'
            if path:
                candidates.append((path, source))
            elif error not in MISSING:
                errors.append({'source': source, 'code': error})
    try:
        directories, truncated = api.directories()
        candidates += [(ntpath.join(directory, name), 'system_or_execution_process_path') for directory in directories]
        if truncated:
            errors.append({'source': 'execution_process_path', 'code': 'query_budget_exceeded'})
    except OSError:
        errors.append({'source': 'windows_directories', 'code': 'query_failed'})
    checked, found = set(), None
    for path, source in candidates:
        if ntpath.normcase(path) in checked:
            continue
        checked.add(ntpath.normcase(path))
        kind, error = api.binary(path)
        if kind in (0, 6):
            found = {'executable': ntpath.basename(path), 'source': source, 'binary_type': kind}
            break
        if error not in MISSING:
            errors.append({'source': source, 'code': error or 'unsupported_binary_type'})
    return {'kind': 'application', 'query': name,
        'scope': 'exact_app_paths_hkcu_hklm_32_64_and_absolute_non_unc_system_process_path_max128',
        'status': 'executable_resolved' if found else 'unknown' if errors else 'not_found_in_scope',
        'resolved': found, 'candidate_count_checked': len(checked), 'errors': errors, 'launch_verified': False}


def collect(arguments, *, target, api=None):
    request = validate_request(arguments)
    if target not in ('host', 'vm'):
        raise ValueError('能力查询目标无效')
    api = api or WindowsFacts()
    facts = [extension_fact(api, item, request['association_scope']) for item in request.get('extensions', [])]
    facts += [application_fact(api, item) for item in request.get('applications', [])]
    context = api.context()
    return {'protocol': PROTOCOL, 'target': target,
        'runtime_kind': 'ga-windows-host' if target == 'host' else 'ga-windows-independent',
        'status': 'ok', 'source': 'execution_process_win32_read_only',
        'observed_unix': time.time(), 'execution_context': context, 'facts': facts, 'launch_verified': False}


def unsupported():
    return {'protocol': PROTOCOL, 'target': 'vm', 'status': 'unsupported',
        'reason': '配置客体的专用只读查询协议未确认，需要更新控制器/客体运行时；未查询本机作为替代',
        'source': 'configured_vm_protocol_negotiation', 'observed_unix': time.time(),
        'execution_context': {'windows_session_id': None, 'interactive_user_relation': 'unknown',
            'reason': '未执行客体事实查询，执行用户与交互用户关系未确认'},
        'facts': [], 'launch_verified': False}


def invoke(arguments, steps, save, query):
    """独立于桌面生命周期；错误也不能触发控制/清理或重置空闲计时。"""
    began = time.perf_counter()
    entry = {'tool': 'ga_capabilities', 'arguments': {'rejected': True}}
    try:
        request = validate_request(arguments)
        entry['arguments'] = request
        value = query(request)
        entry['result'] = value
        return {'content': [{'type': 'text', 'text': json.dumps(value, ensure_ascii=False)}], 'isError': False}
    except Exception as error:
        entry['error'] = str(error) if isinstance(error, ValueError) else type(error).__name__
        raise
    finally:
        entry['time'] = time.time()
        entry['elapsed_s'] = time.perf_counter() - began
        steps.append(entry)
        save()
