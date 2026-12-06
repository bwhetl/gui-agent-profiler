"""读取与更新工作台反馈，供开发 agent 使用；不会发送桌面输入。"""
import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from workbench.store import Store, read_json


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['list', 'show', 'update'])
    parser.add_argument('id', nargs='?')
    parser.add_argument('--status', choices=['待处理', '处理中', '待验收', '已完成'])
    parser.add_argument('--message', default='')
    parser.add_argument('--evidence-session')
    parser.add_argument('--item', type=int, help='只更新此编号的意见；省略时更新整组')
    args = parser.parse_args()
    config = read_json(ROOT / 'state/workbench.json')
    store = Store(config['records_root'], config['data_root'])
    if args.action == 'list':
        result = store.feedback_list()
    elif args.action == 'show':
        result = store.feedback(args.id)
        result['capture_file'] = str(store.feedback_path(args.id).parent / 'capture.png')
        result['annotated_file'] = str(store.feedback_path(args.id).parent / 'annotated.png')
        result['document_file'] = str(store.feedback_path(args.id).parent / 'feedback.md')
        result['region_files'] = [str(p) for p in store.feedback_path(args.id).parent.glob('region-*.png')]
        result['sketch_files'] = [str(p) for p in store.feedback_path(args.id).parent.glob('sketch-*.png')]
    else:
        body = {'message': args.message, 'evidence_session': args.evidence_session, 'item_id': args.item}
        if args.status:
            body['status'] = args.status
        from workbench.app import build_id
        body['build'] = build_id()
        result = store.update_feedback(args.id, body)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
