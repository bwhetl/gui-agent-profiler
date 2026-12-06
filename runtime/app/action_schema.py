"""MCP 动作参数说明与无副作用预检；供虚拟机、本机客户端共同使用。"""
import math

from jsonschema import Draft7Validator
from system_contract import MODIFIERS, NAMED_KEYS, validate_action
import pixel_window
from frame_coordinates import executor_action


def obj(properties, required):
    return {'type': 'object', 'properties': properties, 'required': required, 'additionalProperties': False}


POINT = {'type': 'array', 'minItems': 2, 'maxItems': 2,
         'items': {'type': 'integer', 'minimum': 0},
         'description': '回传整图的像素 [x,y]，左上角为 [0,0]。'}
FIELDS = {
    'point_px': POINT, 'end_point_px': POINT,
    'text': {'type': 'string', 'minLength': 1, 'maxLength': 8000},
    'replace': {'type': 'boolean', 'description': '输入前用 Ctrl+A 替换当前控件内容。'},
    'key': {'type': 'string', 'minLength': 1,
            'pattern': r'^(?:(?:Ctrl|Shift|Alt|Win)\+){0,4}(?:[A-Za-z0-9]|' + '|'.join([*MODIFIERS, *NAMED_KEYS]) + ')$',
            'description': '区分大小写。例：Enter、Escape、Ctrl+L、Win+r、Ctrl+Shift+Tab。组合键写在 key 中，不传 modifiers。'},
    'button': {'enum': ['left', 'right', 'middle']},
    'click_count': {'type': 'integer', 'minimum': 1, 'maximum': 2,
                    'description': '默认单击；桌面图标通常用 2 双击启动。'},
    'modifiers': {'type': 'array', 'items': {'enum': ['Ctrl', 'Shift', 'Alt', 'Win']}, 'uniqueItems': True},
    'direction': {'enum': ['up', 'down', 'left', 'right']},
    'steps': {'type': 'integer', 'minimum': 1, 'maximum': 40},
    'duration_s': {'type': 'number', 'minimum': 0, 'maximum': 10},
}
LAYOUT = {
    'click': (['point_px', 'button', 'click_count', 'modifiers'], ['point_px']),
    'hover': (['point_px', 'modifiers', 'duration_s'], ['point_px']),
    'drag': (['point_px', 'end_point_px', 'modifiers', 'duration_s'], ['point_px', 'end_point_px']),
    'scroll': (['point_px', 'direction', 'steps', 'modifiers'], ['point_px']),
    'fill_text': (['point_px', 'text', 'replace'], ['point_px', 'text']),
    'type_text': (['text', 'replace'], ['text']),
    'press_key': (['key'], ['key']),
    'wait': (['duration_s'], []),
}
WINDOW_SELECTOR = obj({'app':{'type':'string','pattern':r'^[^\\/:*?"<>|]+\.[Ee][Xx][Ee]$'},
                       'title':{'type':'string','minLength':1,'maxLength':160}}, ['app'])
EXPECT_WINDOW = {'oneOf':[{'type':'string','minLength':1,'maxLength':160},{'const':True},WINDOW_SELECTOR],
                 'description':'动作后等目标前台并确认画面稳定，再继续本批。启动程序传 {"app":"mspaint.exe"}；对话框传标题片段如“另存为”；true 匹配任意新前台。未就绪时停止后续输入并回图。'}
ACTION_SCHEMAS = {name: obj({'action': {'const': name}, 'expect_window':EXPECT_WINDOW,
                            'watch_region': {**pixel_window.SCHEMA['properties']['box_px'],
                                'description':'按该动作引用的回传整图给出结果区 [左,上,右,下)，等待区域变化并稳定。'}, **{key: FIELDS[key] for key in fields}},
                            ['action', *required]) for name, (fields, required) in LAYOUT.items()}
ACT_SCHEMA = obj({
    'evidence_window': pixel_window.SCHEMA,
    'frame_id': {'type': 'string', 'minLength': 1},
    'target_window': {**WINDOW_SELECTOR,
                      'description':'可选。切到唯一匹配的可见窗口，校验身份后执行纯键盘动作。app 为进程文件名，可用 title 片段进一步限定。同一应用有多个匹配时不执行。'},
    'actions': {'type': 'array', 'minItems': 1, 'maxItems': 8,
                'items': {'oneOf': list(ACTION_SCHEMAS.values())}},
    'settle_s': {'type': 'number', 'minimum': 0, 'maximum': 3,
                 'description': '省略时短时连续采样并返回视觉变化摘要；显式指定则固定等待该秒数后截图。'},
}, ['frame_id', 'actions'])


def schema_error(error, prefix=''):
    path = prefix
    for key in error.absolute_path:
        path += f'[{key}]' if isinstance(key, int) else ('.' if path else '') + key
    if path == 'frame_id':
        return 'frame_id: 请复制最近一次截图的 frame_id；需要新截图时调用 ga_observe'
    if path.endswith('.expect_window'):
        return f'{path}: 标题匹配可直接传标题字符串；对象需包含 app'
    if error.validator == 'required':
        key = error.message.split("'")[1]
        hint = "，例：[120, 80]（回传整图像素）" if key == "point_px" else ""
        return f'{path + "." if path else ""}{key}: 缺少必填字段{hint}'
    if error.validator == 'pattern' and path.endswith('.key'):
        return f'{path}: 按键格式无效；例：Enter、Escape、Ctrl+L、Win+r，不传 modifiers'
    return f'{path or "arguments"}: {error.message}'


def validate_act_arguments(arguments):
    """收集整批参数错误；调用前不申请控制权、不消费 frame、不发送输入。"""
    shallow = {**ACT_SCHEMA, 'properties': {**ACT_SCHEMA['properties'],
               'actions': {key: value for key, value in ACT_SCHEMA['properties']['actions'].items() if key != 'items'}}}
    errors = [schema_error(error) for error in Draft7Validator(shallow).iter_errors(arguments)]
    if isinstance(arguments, dict):
        try:
            pixel_window.validate_request(arguments)
        except ValueError as error:
            errors.append(str(error))
        actions = arguments.get('actions')
        if isinstance(actions, list):
            if 'target_window' in arguments and any(isinstance(a,dict) and a.get('action') not in ('type_text','press_key') for a in actions):
                errors.append('target_window：跨窗口批次仅支持 press_key 和 type_text；坐标动作请先激活并看图')
            for index, value in enumerate(actions):
                prefix = f'actions[{index}]'
                name = value.get('action') if isinstance(value, dict) else None
                if not isinstance(name, str) or name not in ACTION_SCHEMAS:
                    errors.append(f'{prefix}.action: 必须为 ' + '/'.join(ACTION_SCHEMAS))
                    continue
                if 'watch_region' in value and ('settle_s' in arguments or 'expect_window' in value):
                    errors.append(f'{prefix}.watch_region 与固定等待或窗口等待不能同时指定')
                problems = list(Draft7Validator(ACTION_SCHEMAS[name]).iter_errors(value))
                errors.extend(schema_error(error, prefix) for error in problems)
                if not problems:
                    try:
                        validate_action(executor_action(value))
                    except ValueError as error:
                        field = '.key' if name == 'press_key' else ''
                        errors.append(f'{prefix}{field}: {error}')
        settle = arguments.get('settle_s', .35)
        if type(settle) in (int, float) and not math.isfinite(settle):
            errors.append('settle_s: 必须为有限数值')
    if errors:
        raise ValueError('参数预检失败，未发送输入；当前有效 frame 保留。动作序号从 0 开始。\n' + '\n'.join(errors))
