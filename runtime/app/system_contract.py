"""纯执行桌面的通用动作协议；无模型、无 Windows API 副作用。"""
import math
from pathlib import PureWindowsPath
import re

VERSION = '0.1.1'
ACTIONS = ('click', 'hover', 'drag', 'type_text', 'fill_text', 'press_key', 'scroll', 'wait')
MODIFIERS = {'Ctrl': 0x11, 'Shift': 0x10, 'Alt': 0x12, 'Win': 0x5B}
NAMED_KEYS = {'Enter': 13, 'Tab': 9, 'Escape': 27, 'Backspace': 8, 'Delete': 46,
              'Insert': 45, 'Home': 36, 'End': 35, 'PageUp': 33, 'PageDown': 34,
              'Left': 37, 'Up': 38, 'Right': 39, 'Down': 40, 'Space': 32,
              'ArrowLeft': 37, 'ArrowUp': 38, 'ArrowRight': 39, 'ArrowDown': 40,
              **{f'F{i}': 111+i for i in range(1, 25)}}


def validate_window_selector(selector):
    if not isinstance(selector,dict) or set(selector)-{'app','title'}:
        raise ValueError('窗口选择器需要 app，可选 title 片段')
    app=selector.get('app')
    title=selector.get('title')
    if not isinstance(app,str) or not re.fullmatch(r'[^\\/:*?"<>|]+\.exe',app,re.IGNORECASE):
        raise ValueError('app 应为进程文件名，例如 notepad.exe')
    if 'title' in selector and (not isinstance(title,str) or not title.strip() or len(title)>160):
        raise ValueError('title 应为 1～160 字的非空标题片段')


def matches_window_selector(window, selector):
    return bool(window and PureWindowsPath(window.get('app','')).name.casefold()==selector['app'].casefold()
                and selector.get('title','').casefold() in window.get('title','').casefold())


def key_codes(chord):
    if not isinstance(chord, str):
        raise ValueError('key 必须为字符串')
    parts = chord.split('+')
    if not 1 <= len(parts) <= 5 or len(set(parts)) != len(parts):
        raise ValueError('组合键无效')
    if any(p not in MODIFIERS for p in parts[:-1]):
        raise ValueError('组合键前缀仅支持 Ctrl/Shift/Alt/Win')
    codes = []
    for part in parts:
        value = MODIFIERS.get(part, NAMED_KEYS.get(part))
        if value is None and len(part) == 1 and part.isascii() and part.isalnum():
            value = ord(part.upper())
        if value is None:
            raise ValueError('未知按键：'+part)
        codes.append(value)
    return codes


def validate_action(value):
    if not isinstance(value, dict) or value.get('action') not in ACTIONS:
        raise ValueError('不支持的动作')
    allowed = {'action', 'point', 'end_point', 'text', 'replace', 'key', 'direction',
               'steps', 'button', 'click_count', 'modifiers', 'duration_s', 'expect_window', 'watch_region'}
    if set(value)-allowed:
        raise ValueError('未知动作字段：'+','.join(sorted(set(value)-allowed)))
    result = dict(value)
    if 'expect_window' in result:
        expected = result['expect_window']
        if isinstance(expected,dict):
            validate_window_selector(expected)
        elif expected is not True and (not isinstance(expected, str) or not expected.strip() or len(expected)>160):
            raise ValueError('expect_window 需要 app 选择器、标题片段或 true')
    action = result['action']
    for name in ('point', 'end_point'):
        point = result.get(name)
        if point is not None and (not isinstance(point, list) or len(point) != 2
                or any(type(p) is not int or p < 0 for p in point)):
            raise ValueError('point/end_point 为整张截图的非负整数像素坐标')
    if action in ('click', 'hover', 'drag', 'fill_text', 'scroll') and result.get('point') is None:
        raise ValueError('此动作必须有 point')
    if action == 'drag' and result.get('end_point') is None:
        raise ValueError('drag 必须有 end_point')
    if action in ('type_text', 'fill_text'):
        text = result.get('text')
        if not isinstance(text, str) or not text or len(text) > 8000 or any(ord(p) < 32 and p not in '\n\t\r' for p in text):
            raise ValueError('文字最长 8000 字符，允许换行与 Tab')
    if 'replace' in result and type(result['replace']) is not bool:
        raise ValueError('replace 必须是布尔值')
    if action == 'press_key':
        key_codes(result.get('key'))
    modifiers = result.get('modifiers', [])
    if not isinstance(modifiers, list) or any(p not in MODIFIERS for p in modifiers) or len(set(modifiers)) != len(modifiers):
        raise ValueError('modifiers 仅支持不重复的 Ctrl/Shift/Alt/Win')
    if modifiers and action not in ('click', 'drag', 'scroll', 'hover'):
        raise ValueError('此动作不接受 modifiers')
    if result.get('button', 'left') not in ('left', 'right', 'middle'):
        raise ValueError('鼠标按钮无效')
    if type(result.get('click_count', 1)) is not int or result.get('click_count', 1) not in (1, 2):
        raise ValueError('click_count 必须为 1 或 2')
    if action == 'scroll' and (result.get('direction', 'down') not in ('up', 'down', 'left', 'right')
            or type(result.get('steps', 2)) is not int or not 1 <= result.get('steps', 2) <= 40):
        raise ValueError('滚动方向或刻度无效')
    duration = result.get('duration_s', .35 if action == 'wait' else .3)
    if type(duration) not in (int, float) or not math.isfinite(duration) or not 0 <= duration <= 10:
        raise ValueError('duration_s 必须在 0～10 秒内')
    return result
