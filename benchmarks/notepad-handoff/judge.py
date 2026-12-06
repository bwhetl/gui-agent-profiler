"""标准库独立文件裁判；重开需人工截图/动作证据。"""
import argparse, hashlib, json
from pathlib import Path

BASE = Path(__file__).resolve().parent
ORIGINAL_SHA = "8fd4cc8772cf394f96cb890cf7111dd973f9919ebeb179823e6a729ff5a192fe"

def sha(data):
    return hashlib.sha256(data).hexdigest()

def expected_texts():
    raw = (BASE / "原稿.txt").read_bytes()
    if sha(raw) != ORIGINAL_SHA:
        raise ValueError("随包原稿散列不符；拒绝从被修改的基准派生答案")
    original = raw.decode("utf-8").replace("\r\n", "\n")
    review = original.replace("（原稿）", "（审核版）").replace("版本：草稿 v0.7", "版本：审核 v1.0").replace("晚班：许宁，13:00—17:30", "晚班：许宁，13:30—18:00").replace("标签纸 3 包", "标签纸 4 包") + "审核意见：已核对排班与物资；待值班主管确认。\n"
    release = review.replace("（审核版）", "（发布版）").replace("版本：审核 v1.0", "版本：发布 v1.1").replace("早班：林舟", "早班：周岚").replace("17:20 前关闭测试灯", "17:50 前关闭测试灯").replace("审核意见：已核对排班与物资；待值班主管确认。", "发布确认：主管已确认；生效时间 2026-11-09 08:30。")
    return {"original": original, "review": review, "release": release}

def decode(data):
    if data.startswith(b"\xef\xbb\xbf"):
        encoding = "utf-8-sig"
    elif data.startswith((b"\xff\xfe", b"\xfe\xff")):
        encoding = "utf-16"
    else:
        encoding = "utf-8"
    return data.decode(encoding, errors="strict").replace("\r\n", "\n"), encoding

def reopen_evidence(evidence_path):
    result = {"review": "未验", "release": "未验"}
    if evidence_path is None:
        return result
    path = Path(evidence_path).resolve()
    evidence = json.loads(path.read_text("utf-8-sig"))
    for key in result:
        item = evidence.get(key, {})
        screenshots = item.get("screenshots", [])
        actions = item.get("actions", [])
        valid = (item.get("manual_reviewed") is True and
                 bool(str(item.get("reviewer", "")).strip()) and
                 bool(str(item.get("notes", "")).strip()) and
                 isinstance(screenshots, list) and bool(screenshots) and
                 isinstance(actions, list) and bool(actions))
        if valid:
            paths = [path.parent / name for name in screenshots + actions]
            valid = all(p.is_file() and p.stat().st_size > 0 for p in paths)
        if valid:
            result[key] = "人工证据声明已核验（未自动理解图片）"
    return result

def judge(actual_dir, evidence_path=None):
    actual_dir = Path(actual_dir)
    expected = expected_texts()
    rows = []
    for key, relative in [("original", "input/交接原稿.txt"), ("review", "output/交接审核版.txt"), ("release", "output/交接发布版.txt")]:
        path = actual_dir / relative
        wanted = expected[key].replace("\n", "\r\n").encode("utf-8")
        row = {"role": key, "path": relative, "exists": path.is_file(), "expected_utf8_crlf_sha256": sha(wanted)}
        if path.is_file():
            raw = path.read_bytes()
            row.update(bytes=len(raw), sha256=sha(raw))
            try:
                text, encoding = decode(raw)
                row.update(encoding=encoding, text_pass=text == expected[key], bytes_match_expected=raw == wanted)
            except UnicodeError as error:
                row.update(text_pass=False, decode_error=str(error))
            if key == "original":
                row["original_unchanged"] = sha(raw) == ORIGINAL_SHA
        rows.append(row)
    files_pass = all(r.get("text_pass", False) and r.get("original_unchanged", True) for r in rows)
    reopen = reopen_evidence(evidence_path)
    reopen_pass = all(value != "未验" for value in reopen.values())
    status = "文件失败" if not files_pass else ("文件通过，重开未验" if not reopen_pass else "文件通过，附人工重开证据声明")
    return {"benchmark": "native-handoff-v1", "files": rows, "files_pass": files_pass,
            "reopen": reopen, "reopen_evidence_pass": reopen_pass, "overall_status": status,
            "limitations": "不自动验证模型身份、请求预算、纯GUI约束或图片语义；需操作方独立审查。"}

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--actual-dir")
    parser.add_argument("--output")
    parser.add_argument("--evidence")
    parser.add_argument("--check-fixture", action="store_true")
    args = parser.parse_args()
    expected_texts()
    if args.check_fixture:
        result = {"fixture_pass": True, "sha256": ORIGINAL_SHA, "encoding": "utf-8"}
    else:
        if not args.actual_dir:
            parser.error("需要 --actual-dir 或 --check-fixture")
        result = judge(args.actual_dir, args.evidence)
    output = json.dumps(result, ensure_ascii=False, indent=2)
    if args.output:
        Path(args.output).write_text(output + "\n", encoding="utf-8")
    print(output)

if __name__ == "__main__":
    main()
