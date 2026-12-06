"""只验证裁判，不构成GUI任务成绩。"""
import json, tempfile, sys
sys.dont_write_bytecode = True
from pathlib import Path
from judge import BASE, expected_texts, judge

def main():
    with tempfile.TemporaryDirectory(prefix="native-handoff-selftest-") as directory:
        root = Path(directory)
        (root / "input").mkdir()
        (root / "output").mkdir()
        original = root / "input/交接原稿.txt"
        original.write_bytes((BASE / "原稿.txt").read_bytes())
        expected = expected_texts()
        for role, filename in [("review", "交接审核版.txt"), ("release", "交接发布版.txt")]:
            (root / "output" / filename).write_bytes(expected[role].replace("\n", "\r\n").encode("utf-8"))
        positive = judge(root)
        assert positive["files_pass"] and not positive["reopen_evidence_pass"]
        assert positive["overall_status"] == "文件通过，重开未验"
        release = root / "output/交接发布版.txt"
        correct = release.read_bytes()
        release.write_bytes(correct[:-15])
        truncated = judge(root)
        assert not truncated["files_pass"]
        release.write_bytes(correct)
        original.write_bytes(original.read_bytes() + b"changed")
        modified = judge(root)
        assert not modified["files_pass"]
        assert modified["files"][0]["original_unchanged"] is False
    print(json.dumps({"selftest_pass": True, "checks": {"positive_files_only_reopen_unverified": True, "truncated_release_rejected": True, "changed_original_rejected": True}}, ensure_ascii=True, indent=2))

if __name__ == "__main__":
    main()
