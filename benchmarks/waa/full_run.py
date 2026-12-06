"""在现有 GA 虚拟机上运行 WAA 官方任务清单。"""

import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import time
from urllib.request import ProxyHandler, build_opener
from uuid import uuid4

from budget import Budget
from review import Reviewer, write_json
from run import ROOT, VALID_ENDS, configure, load_harness, make_review, supervise
from trace import Trace


PROVIDERS = ("bailian", "volcano", "tencent")


def episodes(bundle, categories, selected_tasks):
    tasks = bundle / "official/src/win-arena-container/client/evaluation_examples_windows/test_all.json"
    for category, identifiers in json.loads(tasks.read_bytes()).items():
        if categories and category not in categories:
            continue
        for identifier in identifiers:
            if not selected_tasks or identifier in selected_tasks:
                yield category, identifier


def official(args, category, task, folder, phase):
    command = [str(args.official_python), "-B", "-X", "utf8", str(ROOT / "official_task.py"),
               str(args.bundle), category, task, args.guest_ip, str(folder), phase]
    # 评分子进程退出之后再清理，避免 Windows 上尚未释放的工作簿句柄锁住缓存。
    with TemporaryDirectory(prefix="waa-") as cache, (folder / f"{phase}.log").open("wb") as log:
        subprocess.run([*command, "--cache", cache], cwd=folder, stdout=log, stderr=subprocess.STDOUT,
                       timeout=240, check=True)


def reset_snapshot(args):
    if not args.snapshot:
        return
    subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                    "$ErrorActionPreference='Stop'; Restore-VMSnapshot -VMName $env:WAA_VM "
                    "-Name $env:WAA_SNAPSHOT -Confirm:$false; "
                    "if ((Get-VM -Name $env:WAA_VM).State -ne 'Running') { Start-VM -Name $env:WAA_VM }"],
                   env={**os.environ, "WAA_VM": args.vm_name, "WAA_SNAPSHOT": args.snapshot},
                   timeout=150, check=True)
    client = build_opener(ProxyHandler({}))
    for _ in range(25):
        try:
            with client.open(f"http://{args.guest_ip}:5000/probe", timeout=2) as response:
                if response.status == 200:
                    return
        except OSError:
            time.sleep(1)
    raise RuntimeError("还原 WAA 初始状态后官方服务未就绪")


def clear_task_folders(bench, category):
    if category == "notepad":
        bench.guest(r"""
          Get-Process Notepad -ErrorAction SilentlyContinue | Stop-Process -ErrorAction Stop
          $root = Join-Path $env:LOCALAPPDATA 'Packages/Microsoft.WindowsNotepad_8wekyb3d8bbwe/LocalState'
          foreach ($name in @('TabState','WindowState')) {
            $folder = Join-Path $root $name
            if (Test-Path -LiteralPath $folder -PathType Container) {
              Get-ChildItem -LiteralPath $folder -File -Force | Remove-Item -Force
            }
          }
          'notepad ready'
        """)
    bench.guest(r"""
        $work = Get-Item -LiteralPath 'C:/Users/bai_user/WAA-20261201/eb220c4-2b8a27c/full-native'
        foreach ($name in @('Desktop', 'Documents', 'Pictures', 'Downloads', 'OldDownloads')) {
          $folder = Get-Item -LiteralPath (Join-Path $work.FullName $name)
          if ($folder.Parent.FullName -ne $work.FullName -or ($folder.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            throw "Unexpected WAA task directory: $folder"
          }
          Get-ChildItem -LiteralPath $folder.FullName -Force | ForEach-Object {
            if ($_.Attributes -band [IO.FileAttributes]::ReparsePoint) {
              throw "Unexpected link in WAA task directory: $_"
            }
            Remove-Item -LiteralPath $_.FullName -Recurse -Force
          }
        }
    """)


REVIEW_TEXT = {
    "366de66e-cbae-4d72-b042-26390db2b145-WOS": r"C:\Users\Docker\Documents\draft.txt",
    "016c9a9d-f2b9-4428-8fdb-f74f4439ece6-WOS": r"C:\Users\Docker\Pictures\png_files.txt",
}


def read_review_text(ip, path):
    import requests
    try:
        with requests.Session() as client:
            client.trust_env = False
            with client.post(f"http://{ip}:5000/file", data={"file_path": path}, timeout=2, stream=True) as response:
                if response.status_code == 404:
                    return {"saved_outputs_status": "not_found", "saved_outputs": []}
                response.raise_for_status()
                content = response.raw.read(65537)
        item = {"path": path, "observed_at": time.time()}
        if len(content) <= 65536:
            item.update(bytes=len(content), sha256=hashlib.sha256(content).hexdigest())
        item["preview"] = content[:512].decode("utf-8-sig", errors="replace")
        return {"saved_outputs_status": "found", "saved_outputs": [item]}
    except (OSError, requests.RequestException) as error:
        return {"saved_outputs_status": "read_failed", "saved_outputs": [], "read_error": str(error)}


def run_one(args, harness, reviewer, category, task, provider, folder):
    reset_snapshot(args)
    clear_task_folders(harness.bench, category)
    official(args, category, task, folder, "prepare")
    setup = json.loads((folder / "setup.json").read_bytes())
    prompt = (
        "WindowsAgentArena task. Use GA Windows screenshots and desktop mouse and keyboard only. "
        "Open ga_session with machine windows and client dsh, use ga_status and ga_observe, "
        "and close the GA session at the end. Do not use shell, scripts, macros, clipboard APIs, "
        "accessibility APIs, or direct file editing. The benchmark's Documents, Downloads, Pictures and Desktop "
        "are the corresponding folders under C:\\Users\\bai_user\\WAA-20261201\\eb220c4-2b8a27c\\full-native. "
        "Save requested results before finishing. Stop on human takeover.\n\n" + setup["instruction"]
    )
    (folder / "prompt.txt").write_text(prompt, encoding="utf8")
    trace = Trace(harness.bench.GA / "data/runs")
    budget = Budget()
    start = time.monotonic()
    deadline = start + budget.limits[-1].seconds
    command, env, model = configure(harness, provider, folder, None, deadline)

    def review(number, trigger, previous):
        probe = (lambda: read_review_text(args.guest_ip, REVIEW_TEXT[task])) if task in REVIEW_TEXT else None
        return make_review(reviewer, None, folder, trace, setup["instruction"], number, trigger, previous,
                           deadline, start, output_probe=probe)

    run = supervise(command, env, harness.bench.DSH / "tasks", folder, trace, budget, review,
                    "enforce", start, deadline)
    run.update(model=model, task=task, category=category, provider=provider)
    write_json(folder / "run.json", run)
    _, interaction = harness.bench.model_events(folder, provider)
    if run["state"] not in VALID_ENDS or interaction == "infrastructure_failure":
        raise RuntimeError(f"执行未形成有效 WAA 结果: {run['state']}, {interaction}")
    official(args, category, task, folder, "evaluate")
    assessment = json.loads((folder / "evaluation.json").read_bytes())
    if assessment["status"] == "evaluation_error":
        raise RuntimeError("官方分已归档，评分取证异常，见 evaluation.json")
    result = {**run, **json.loads((folder / "official-score.json").read_bytes()), "interaction_status": interaction}
    diagnostic_file = folder / "diagnostic.json"
    if diagnostic_file.is_file():
        diagnostic = json.loads(diagnostic_file.read_bytes())
        result["diagnostic_score"] = diagnostic.get("score")
        result["diagnostic_status"] = diagnostic.get("status", "scored")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsh-root", type=Path, required=True)
    parser.add_argument("--official-python", type=Path, required=True)
    parser.add_argument("--guest-ip", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--pause-file", type=Path, help="跨批次共享的暂停标记，默认在输出目录内")
    parser.add_argument("--vm-name")
    parser.add_argument("--snapshot", help="每局的 WAA 初始状态")
    parser.add_argument("--category", action="append")
    parser.add_argument("--task-id", action="append")
    parser.add_argument("--provider", choices=PROVIDERS, action="append")
    args = parser.parse_args()
    if args.snapshot and not args.vm_name:
        parser.error("--snapshot 需要同时提供 --vm-name")
    args.dsh_root = args.dsh_root.resolve()
    args.official_python = args.official_python.resolve()
    args.output = args.output.resolve()
    pause = args.pause_file or args.output / "pause-after-current"
    if pause.exists():
        print(f"任务队列已暂停: {pause}", flush=True)
        return 0
    args.bundle = args.dsh_root / "runs/osworld-extended-20261201/waa"
    cli = args.bundle.parent / "deploy/sol-executable.txt"
    reviewer = Reviewer(cli.read_text(encoding="utf8").strip())
    harness = load_harness(args.dsh_root)
    rows = list(episodes(args.bundle, args.category, args.task_id))
    if not rows:
        parser.error("筛选后没有任务")
    rows.sort(key=lambda row: row[0] != "notepad")
    failures = 0
    for category, identifier in rows:
        for provider in dict.fromkeys(args.provider or PROVIDERS):
            case = args.output / category / identifier / provider
            if (case / "score.json").is_file():
                continue
            if pause.exists():
                print(f"本局已结束，队列暂停: {pause}", flush=True)
                return 0
            folder = case / uuid4().hex[:12]
            folder.mkdir(parents=True)
            print(f"start {category} {identifier} {provider} {folder.name}", flush=True)
            try:
                result = run_one(args, harness, reviewer, category, identifier, provider, folder)
                write_json(case / "score.json", {**result, "attempt": folder.name})
                print(f"scored {category} {identifier} {provider} {result['score']}", flush=True)
                failures = 0
            except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
                write_json(folder / "error.json", {"error": repr(error)})
                print(f"error {category} {identifier} {provider} {error}", flush=True)
                failures += 1
                if failures >= 5:
                    return 1
    cases = [args.output / category / identifier / provider for category, identifier in rows
             for provider in dict.fromkeys(args.provider or PROVIDERS)]
    scored = sum((case / "score.json").is_file() for case in cases)
    print(f"有效评分覆盖 {scored}/{len(cases)}（已有历史分沿用原记录）", flush=True)
    return int(scored != len(cases))


if __name__ == "__main__":
    raise SystemExit(main())
