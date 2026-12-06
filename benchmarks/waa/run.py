"""运行默认三道阈值的 WAA GUI 任务。"""

import argparse
from dataclasses import asdict
from hashlib import sha256
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from uuid import uuid4

from budget import Budget, DEFAULT_LIMITS, Limit
from process import process_job
from review import Reviewer, artifact_evidence, write_json
from trace import Journal, Trace


ROOT = Path(__file__).resolve().parent
DEFAULT_REVIEW_SECONDS = 20
MODEL_TIMEOUT_SECONDS = 120
WINDOWS_TASKS = ("draft", "count", "writer-font")
PROVIDERS = ("bailian", "volcano", "tencent", "selfhosted")
VALID_ENDS = {"finished", "time_limit", "step_limit", "review_complete", "review_stalled"}


def load_harness(dsh_root):
    path = dsh_root / "runs/gui-budget-waa-20261201/waa-thinking-off/run_waa.py"
    spec = importlib.util.spec_from_file_location("waa_task_harness", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def configure(harness, provider, folder, deployment_path, deadline):
    bench = harness.bench
    _, home, binary = bench.runtime()
    env = {key: value for key, value in os.environ.items()
           if key.lower() not in {"http_proxy", "https_proxy", "all_proxy", "node_tls_reject_unauthorized"}}
    env.update(NODE_USE_SYSTEM_CA="1", NODE_EXTRA_CA_CERTS=str(bench.DSH / "enterprise-ca.pem"),
               DSH_HOME=str(home), NODE_OPTIONS="--import=" + (ROOT / "gate.mjs").as_uri(),
               WAA_WIRE_DIR=str(folder), WAA_WIRE_HOOK=(harness.ROOT / "wire.mjs").as_uri(),
               WAA_DEADLINE_MS=str(round((time.time() + deadline - time.monotonic()) * 1000)),
               WAA_DEADLINE_MONOTONIC=str(deadline), WAA_MODEL_TIMEOUT_MS=str(MODEL_TIMEOUT_SECONDS * 1000))
    deployment = None
    if provider == "selfhosted":
        deployment = json.loads(deployment_path.read_text(encoding="utf8"))
        env.update(DSH_SELF_HOSTED_API_KEY="local-service", NO_PROXY="127.0.0.1,localhost")
        model = deployment["served_model_name"]
    else:
        from account_config import crypt
        env.update(json.loads(crypt((bench.DSH / "account.dpapi").read_bytes(), False)))
        model = bench.MODELS[provider]
    overlay = bench.model_overlay(provider, home, folder, deployment)
    sections = bench.yaml.safe_load(overlay.read_text(encoding="utf8"))
    profile = bench.yaml.safe_load((home / "profiles/headless/cordis.patch.yml").read_text(encoding="utf8"))
    insert = next(section["insert"] for section in profile if "insert" in section)
    router = next(plugin["config"] for plugin in insert if plugin["id"] == "mcp-ga-session")
    router["args"] = ["-B", "-X", "utf8", str(ROOT / "router.py"), str(bench.GA)]
    sections.append({"id": "mcp-ga-session", "config": router})
    sections.extend({"id": key, "disabled": True} for key in harness.DISABLED)
    overlay.write_text(bench.yaml.safe_dump(sections, allow_unicode=True, sort_keys=False), encoding="utf8")
    command = [shutil.which("node"), str(binary), "--profile", "headless", "--patch", str(overlay), "--json", "-"]
    return command, env, model


def make_review(reviewer, capture, folder, trace, task_prompt, number, reason, previous, deadline, start, output_probe=None):
    review_dir = folder / f"review-{number}"
    review_dir.mkdir()
    begin = time.monotonic()
    data = {"review": number, "trigger": reason, "step": trace.completed,
            "elapsed_s": begin - start if reason != "replay" else None,
            "task": task_prompt, "recent_steps": list(trace.recent), "previous_review": previous}
    try:
        review_deadline = min(deadline, begin + DEFAULT_REVIEW_SECONDS)
        checkpoint = None
        if capture is not None:
            path = capture.request(f"review-{number}", False, data["elapsed_s"])
            meta = capture.wait(path, min(3, max(0, review_deadline - time.monotonic())))
            if meta["state"] == "captured":
                checkpoint = path
        images = list(trace.frames)
        if checkpoint is not None and (checkpoint / "screenshot.png").is_file():
            images.append(checkpoint / "screenshot.png")
        data["saved_outputs"] = artifact_evidence(checkpoint)
        data["saved_outputs_status"] = ("not_configured" if capture is None else "capture_failed" if checkpoint is None
                                        else "found" if data["saved_outputs"] else "not_found")
        if output_probe is not None:
            data.update(output_probe())
        verdict = reviewer(review_dir, data, images, review_deadline)
        result = {"status": "decided", **verdict}
    except (OSError, ValueError, KeyError, StopIteration, subprocess.SubprocessError) as error:
        status = "timeout" if isinstance(error, subprocess.TimeoutExpired) else "error"
        result = {"status": status, "decision": "continue", "error": type(error).__name__}
    result.update(review=number, trigger=reason, step=trace.completed, elapsed_s=data["elapsed_s"],
                  review_s=time.monotonic() - begin)
    write_json(review_dir / "result.json", result)
    return result


def supervise(command, env, cwd, folder, trace, budget, review, mode, start, deadline):
    markers = Journal(folder / "gate.jsonl")
    events = Journal(folder / "events.jsonl")
    completed = 0
    reviews = []
    state = None
    hook_installed = False
    next_boundary = 0
    with process_job(command, cwd=cwd, env=env, stdin=folder / "prompt.txt",
                     stdout=events.path, stderr=folder / "stderr.log") as process:
        # 先将进程加入 Job，再让 Node 导入实际 CLI。
        (folder / "boot").touch()
        while state is None:
            elapsed = time.monotonic() - start
            state = budget.terminal(elapsed, completed)
            if state:
                break
            for item in events.read():
                trace.add(item)
            boundary = None
            for marker in markers.read():
                if marker["event"] == "hook_installed":
                    hook_installed = True
                elif marker["event"] == "boundary":
                    boundary = marker["step"]
            if process.poll() is not None:
                state = "finished" if process.returncode == 0 and hook_installed else "error"
                break
            if boundary is None:
                time.sleep(min(.02, max(0, deadline - time.monotonic())))
                continue
            if boundary != next_boundary:
                raise RuntimeError(f"不连续的 DSH 决策步: 预期 {next_boundary}，收到 {boundary}")
            next_boundary += 1
            completed = boundary
            for item in events.read():
                trace.add(item)
            elapsed = time.monotonic() - start
            state = budget.terminal(elapsed, completed)
            if state:
                break
            trigger = budget.next_review(elapsed, completed, trace.loop_period())
            if trigger is not None:
                number, reason = trigger
                result = review(number, reason, reviews[-1] if reviews else None)
                reviews.append(result)
                state = budget.terminal(time.monotonic() - start, completed)
                if state is None and mode == "enforce" and result["decision"] in {"complete", "stalled"}:
                    state = "review_" + result["decision"]
                if state:
                    break
            (folder / "permit").touch()
        if state in VALID_ENDS - {"finished"}:
            (folder / "stop").touch()
            # 审核和步数停止发生在静止的步边界，可让路由主动交还控制。
            if state != "time_limit":
                try:
                    process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    pass
    for item in events.read():
        trace.add(item)
    completed = max(completed, trace.completed)
    return {"state": state, "code": process.returncode, "hook_installed": hook_installed,
            "completed_steps": completed, "trace_step_ends": trace.completed, "gui_actions": trace.actions,
            "elapsed": time.monotonic() - start, "reviews": reviews}


def run_one(harness, transfer, provider, task, settings, reviewer):
    bench = harness.bench
    attempt = uuid4().hex[:12]
    folder = settings.output / task / provider / attempt
    folder.mkdir(parents=True)
    remote = f"C:/Users/bai_user/AppData/Local/Temp/WAA-GB/{task}/{provider}/{attempt}"
    write_json(folder / "attempt.json", {"task": task, "provider": provider, "guest_dir": remote,
                                         "policy": settings.mode, "limits": [asdict(limit) for limit in settings.limits]})
    harness.log("setup_started", task=task, provider=provider, attempt=attempt, folder=str(folder))
    setup = None
    try:
        if provider == "selfhosted":
            bench.check_endpoint(settings.deployment)
        setup = harness.prepare(task, remote)
        write_json(folder / "setup.json", setup)
        if setup["baseline"]["score"] != 0:
            raise RuntimeError("起始状态已通过评分")
        capture = harness.Evidence(folder, transfer, task, remote)
        prompt = ("WindowsAgentArena task. Open GA ga_session with machine windows, client dsh and label "
                  "waa-budget-review, then use ga_status and ga_observe. Close the GA session at the end. "
                  "Work only in the desktop GUI with mouse, keyboard and screenshots. Do not use shell, "
                  "scripts, COM, macros, clipboard read APIs, accessibility APIs or direct file editing. "
                  f"Task folder: {remote}. Time budget {settings.limits[-1].seconds:g} seconds. "
                  "Save the requested result before finishing. Stop on human takeover.\n\n"
                  + setup["instruction"])
        (folder / "prompt.txt").write_text(prompt, encoding="utf8")
        trace = Trace(bench.GA / "data/runs")
        budget = Budget(settings.limits)
        start = time.monotonic()
        deadline = start + budget.limits[-1].seconds
        try:
            command, env, model = configure(harness, provider, folder, settings.deployment, deadline)
            harness.log("model_started", task=task, provider=provider, attempt=attempt)

            def review(number, trigger, previous):
                return make_review(reviewer, capture, folder, trace, setup["instruction"], number, trigger,
                                   previous, deadline, start)

            result = supervise(command, env, bench.DSH / "tasks", folder, trace, budget, review,
                               settings.mode, start, deadline)
            result["model"] = model
            write_json(folder / "run.json", result)
        finally:
            returned = capture.finish(time.monotonic() - start)
        tools, interaction = bench.model_events(folder, provider)
        score = harness.run_smoke("evaluate", task, returned)
        output = returned / harness.OUTPUTS[task]
        if task == "draft":
            score["components"] = {"file_exists_exact_match": float(score["file_exists"]),
                                   "compare_text_file": score["score"]}
        if task == "writer-font":
            try:
                score["document_integrity"] = harness.writer_integrity(output)
            except (OSError, ValueError, KeyError, harness.BadZipFile, harness.ElementTree.ParseError) as error:
                score["document_integrity"] = {"error": repr(error)}
        image = harness.first_model_image(folder, provider)
        outcome = {**score, **result, "baseline": setup["baseline"]["score"], "interaction_status": interaction,
                   "task": task, "provider": provider, "attempt": attempt, "tools": tools,
                   "model_first_observation": image, "model_wire_input": harness.input_summary(folder, image),
                   "output_sha256": sha256(output.read_bytes()).hexdigest() if output.is_file() else None}
        write_json(folder / "score.json", outcome)
        harness.log("scored", task=task, provider=provider, attempt=attempt, state=result["state"],
                    score=score["score"], steps=result["completed_steps"])
        return result["state"] in VALID_ENDS and interaction != "infrastructure_failure"
    finally:
        if setup is not None:
            if task == "writer-font":
                window = setup["window"]
                cleanup = harness.close_owned_windows([window["id"]], window["executable"].lower())
            else:
                isolation = setup["notepad_isolation"]
                cleanup = harness.close_owned_windows([isolation["fresh_foreground"]["id"]],
                                                      "notepad.exe", isolation["before"])
            write_json(folder / "cleanup.json", cleanup)


def parse_limits(value):
    try:
        limits = tuple(Limit(float(seconds), int(steps))
                       for seconds, steps in (item.split("/") for item in value.split(",")))
        Budget(limits)
        if limits[-1].seconds > 1400:
            raise ValueError("末档时间须给当前 WAA 取证进程留出收尾时间，请设为 1400 秒以内")
        return limits
    except ValueError as error:
        raise argparse.ArgumentTypeError(str(error)) from error


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsh-root", type=Path, required=True)
    parser.add_argument("--address", required=True)
    parser.add_argument("--task", choices=WINDOWS_TASKS, action="append", required=True)
    parser.add_argument("--provider", choices=PROVIDERS, action="append", required=True)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--deployment", type=Path)
    parser.add_argument("--reviewer", type=Path, help="审核用 Codex CLI 路径")
    parser.add_argument("--mode", choices=("enforce", "shadow"), default="enforce")
    parser.add_argument("--limits", type=parse_limits, default=DEFAULT_LIMITS,
                        help="第一档、第二档和硬截止，格式为 秒/步,秒/步,秒/步")
    settings = parser.parse_args()
    if "selfhosted" in settings.provider and settings.deployment is None:
        parser.error("selfhosted 需要 --deployment")
    settings.dsh_root = settings.dsh_root.resolve()
    default_output = settings.dsh_root / "runs" / ("waa-budget-" + time.strftime("%Y%m%d-%H%M%S"))
    settings.output = (settings.output or default_output).resolve()
    if settings.reviewer is None:
        cli_path = settings.dsh_root / "runs/osworld-extended-20261201/deploy/sol-executable.txt"
        settings.reviewer = Path(cli_path.read_text(encoding="utf8").strip())
    reviewer = Reviewer(settings.reviewer)
    harness = load_harness(settings.dsh_root)
    transfer = harness.bench.Transfer(settings.address)
    try:
        valid = True
        for task in dict.fromkeys(settings.task):
            for provider in dict.fromkeys(settings.provider):
                valid = run_one(harness, transfer, provider, task, settings, reviewer) and valid
        return 0 if valid else 1
    finally:
        transfer.close()


if __name__ == "__main__":
    raise SystemExit(main())
