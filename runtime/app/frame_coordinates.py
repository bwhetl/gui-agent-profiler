"""回传图片的像素几何；点取最近的源像素，矩形左上包含、右下不含。"""


def point_on_source(point, view, source):
    if (len(point) != 2 or any(type(n) is not int or not 0 <= n < v for n, v in zip(point, view))):
        raise ValueError(f'坐标 {point} 超出截图 {view}；未发送输入')
    return [round(n * (s - 1) / max(v - 1, 1)) for n, v, s in zip(point, view, source)]


def box_on_source(box, view, source):
    if (not isinstance(box, (tuple, list)) or len(box) != 4 or any(type(n) is not int for n in box)
            or not (0 <= box[0] < box[2] <= view[0] and 0 <= box[1] < box[3] <= view[1])):
        raise ValueError(f'区域 {box} 超出截图 {view} 或为空；未发送输入')
    return [n * s // v if i < 2 else (n * s + v - 1) // v
            for i, (n, s, v) in enumerate(zip(box, list(source) * 2, list(view) * 2))]


def source_actions(args, view, source):
    actions = []
    for index, action in enumerate(args['actions']):
        item = dict(action)
        for key in ('point', 'end_point'):
            if key in item:
                try:
                    item[key] = point_on_source(item[key], view, source)
                except ValueError as error:
                    raise ValueError(f'actions[{index}].{key}: {error}') from error
        if 'watch_region' in item:
            item['watch_region'] = box_on_source(item['watch_region'], view, source)
        actions.append(item)
    result = dict(args, actions=actions)
    if 'evidence_window' in args:
        evidence = args['evidence_window']
        result['evidence_window'] = dict(evidence, box_px=box_on_source(evidence['box_px'], view, source))
    return result

def executor_action(action):
    """公开协议的单位写入字段名，旧路由转发的归一化动作会在 MCP 预检被拒绝。"""
    item = dict(action)
    for name in ('point', 'end_point'):
        key = name + '_px'
        if key in item:
            item[name] = item.pop(key)
    return item
