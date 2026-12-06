"""按明确的应用、版本和意图检索随插件分发的只读操作参考。"""
import json
import time
from functools import lru_cache
from pathlib import Path

from jsonschema import Draft202012Validator


TOOL = {
    'name': 'ga_recall',
    'description': '按应用、准确版本和简短操作意图（如画圆、移动顶点）查随包验证过的历史经验。未命中返回空；当前安装、窗口及控件状态另行核实。',
    'inputSchema': {
        'type': 'object',
        'properties': {field: {'type': 'string', 'minLength': 1, 'maxLength': 80}
                       for field in ('app', 'version', 'intent')},
        'required': ['app', 'version', 'intent'],
        'additionalProperties': False,
    },
}

VALIDATOR = Draft202012Validator(TOOL['inputSchema'])


@lru_cache(maxsize=1)
def catalog():
    path = Path(__file__).with_name('operations.json')
    return json.loads(path.read_text(encoding='utf-8'))


def name_key(text):
    return ' '.join(text.strip().casefold().replace('_', ' ').split())


def lookup(args):
    app = name_key(args['app'])
    version = args['version'].strip()
    intent = name_key(args['intent'])
    cards = []
    for record in catalog():
        if version != record['version'] or app not in map(name_key, record['apps']):
            continue
        if intent in map(name_key, record['intents']):
            cards.append(record['card'])
    # 每个完整键须唯一。资料冲突时保留空结果，不代替操作者选择一种行为。
    return {'source': 'bundled_application_reference', 'cards': cards if len(cards) == 1 else []}


def invoke(args, steps, save):
    began = time.perf_counter()
    if not VALIDATOR.is_valid(args):
        raise ValueError('请提供 app、version 和 intent 三个非空短字符串')
    payload = lookup(args)
    steps.append({'tool': 'ga_recall', 'time': time.time(),
                  'elapsed_s': time.perf_counter() - began,
                  'result': {'hit_count': len(payload['cards'])}})
    save()
    return {'content': [{'type': 'text', 'text': json.dumps(payload, ensure_ascii=False)}],
            'isError': False}
