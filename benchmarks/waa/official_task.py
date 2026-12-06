"""使用 WAA 官方控制器和评分入口运行一局的初始化或评估。"""

from contextvars import ContextVar
import argparse
import gc
import hashlib
import io
import json
import logging
from lzma import LZMAError
import math
import os
from pathlib import Path, PureWindowsPath
import shutil
import sys
from tempfile import TemporaryDirectory
import time
from urllib.parse import unquote
import uuid


import task_diagnostics as diagnostic


ACTIVE_GETTER = ContextVar("waa_getter", default=None)

ASSET_PREFIX = "https://raw.githubusercontent.com/rogeriobonatti/winarenafiles/main/"
GUEST_PYTHON = r"C:\Users\bai_user\GA-Windows-MCP\python\python.exe"
GUEST_TASK_ROOT = PureWindowsPath(r"C:\Users\bai_user\WAA-20261201\eb220c4-2b8a27c\full-native")
GUEST_PACKAGES = str(GUEST_TASK_ROOT / "server-deps")
OFFICIAL_HOME = PureWindowsPath(r"C:\Users\Docker")
LIBREOFFICE = PureWindowsPath(r"C:\Program Files\LibreOffice\program")
CALC_EXTERNAL = {
    "1h9BRrJ7UwP3huncI0Qtv3rRYSWl-LfNI": "Employee_Age_By_Birthday.xlsx",
    "1Afd0Qze3iAdsFPKtzmPvtSg_GZiHT3DC": "Employee_Age_By_Birthday_gold.xlsx",
}


def asset_source(bundle, url):
    if url.startswith(ASSET_PREFIX):
        return bundle / "assets" / unquote(url.removeprefix(ASSET_PREFIX))
    prefix = "https://drive.google.com/uc?export=download&id="
    if url.startswith(prefix) and (name := CALC_EXTERNAL.get(url.removeprefix(prefix))):
        return bundle / "external/4e6fcf72-daf3-439f-a232-c434ce416af6-WOS" / name
    return None


def native_python_requests(guest_ip):
    import requests

    original = requests.Session.request

    def request(session, method, url, **kwargs):
        if url.startswith(f"http://{guest_ip}:5000/"):
            kwargs.setdefault("timeout", (5, 30))
            payload = kwargs.get("json")
            encoded = kwargs.get("data")
            if payload is None and isinstance(encoded, str) and encoded.startswith("{"):
                payload = json.loads(encoded)
            command = payload.get("command") if isinstance(payload, dict) else None
            if isinstance(command, list) and command[:2] in (["python", "-c"], ["python.exe", "-c"]):
                prefix = f"import site; site.addsitedir({GUEST_PACKAGES!r}); "
                payload = {**payload, "command": [GUEST_PYTHON, "-c", prefix + command[2], *command[3:]]}
                kwargs["json" if encoded is None else "data"] = payload if encoded is None else json.dumps(payload)
        response = original(session, method, url, **kwargs)
        event = ACTIVE_GETTER.get()
        if event is not None and url.startswith(f"http://{guest_ip}:5000/") and response.status_code >= 400:
            event.setdefault("http_errors", []).append({"endpoint": url.split(":5000/", 1)[1],
                                                       "status": response.status_code})
        if event is not None and url == f"http://{guest_ip}:5000/execute" and response.ok:
            result = response.json()
            if result.get("returncode") != 0 or result.get("output") is None:
                event["command_error"] = {"returncode": result.get("returncode"),
                                          "output_null": result.get("output") is None}
        return response

    requests.Session.request = request


def prepare_assets(task, cache, bundle):
    for setup in task.get("config", []) + task.get("evaluator", {}).get("postconfig", []):
        if setup["type"] != "download":
            continue
        for file in setup["parameters"]["files"]:
            url = file["url"]
            if source := asset_source(bundle, url):
                name = file["path"].replace("\\", "/").rsplit("/", 1)[-1]
                cached = cache / f"{uuid.uuid5(uuid.NAMESPACE_URL, url)}_{name}"
                shutil.copyfile(source, cached)

    expected = task["evaluator"].get("expected")
    for rule in expected if isinstance(expected, list) else [expected]:
        if not rule or rule["type"] != "cloud_file":
            continue
        urls, names = (rule["path"], rule["dest"]) if rule.get("multi") else ([rule["path"]], [rule["dest"]])
        for url, name in zip(urls, names):
            if source := asset_source(bundle, url):
                shutil.copyfile(source, cache / name)


def windows_launches(task):
    """转换官方 task 配置中的容器程序别名。"""
    for setup in task.get("config", []) + task.get("evaluator", {}).get("postconfig", []):
        if setup["type"] not in {"launch", "command", "execute"}:
            continue
        args = setup["parameters"]
        command = args["command"]
        if isinstance(command, list) and command and command[0].casefold() == "socat":
            setup["type"] = "sleep"
            setup["parameters"] = {"seconds": 0.5}
        elif isinstance(command, list) and command and command[0].casefold() == "google-chrome":
            command[0] = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
            command += [r"--user-data-dir=C:\Users\Docker\AppData\Local\Google\Chrome\User Data", "--no-first-run"]
        elif isinstance(command, list) and len(command) >= 2 and command[:2] == ["start", "msedge"]:
            command[:2] = [r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"]
            command += [r"--user-data-dir=C:\Users\Docker\AppData\Local\Microsoft\Edge\User Data", "--no-first-run"]
        elif isinstance(command, list) and command and command[0].casefold() == "soffice":
            command[0] = str(LIBREOFFICE / "soffice.exe")


def native_open_command(category, path):
    suffix = PureWindowsPath(path).suffix.casefold()
    if suffix == ".txt":
        return ["notepad.exe", path]
    if category == "libreoffice_calc" and suffix in {".xlsx", ".xls", ".ods", ".csv"}:
        return [str(LIBREOFFICE / "scalc.exe"), "--norestore", path]
    if category == "libreoffice_writer" and suffix in {".docx", ".doc", ".odt", ".rtf"}:
        return [str(LIBREOFFICE / "swriter.exe"), "--norestore", path]
    return None


def windows_result_command(task):
    result = task["evaluator"].get("result")
    if isinstance(result, dict) and result.get("command") == ["cmd", "/c", "dir C:\\Users\\Docker\\Downloads\\"]:
        # 官方 metric 只检查目录项名称。ASCII JSON 避免来宾把含中文的 stdout 返回为 null。
        downloads = str(OFFICIAL_HOME / "Downloads")
        result["command"] = [
            "python", "-c", f"import json, os; print(json.dumps(os.listdir({downloads!r})))"
        ]


def encrypted_archive_contains_example(env, config):
    from py7zr import SevenZipFile
    from py7zr.exceptions import ArchiveError, PasswordRequired
    from py7zr.io import BytesIOFactory

    data = env.controller.get_file(config["filename"])
    if not data:
        return "false"
    member = "OldProjects/example.txt"
    factory = BytesIOFactory(limit=1024 * 1024)
    try:
        try:
            with SevenZipFile(io.BytesIO(data), mode="r") as archive:
                if not archive.needs_password():
                    return "false"
        except PasswordRequired:
            pass  # 加密文件头需要密码才能打开。
        with SevenZipFile(io.BytesIO(data), mode="r", password=config["password"]) as archive:
            if member not in archive.getnames():
                return "false"
            archive.extract(targets=[member], factory=factory)
    except (ArchiveError, PasswordRequired, EOFError, LZMAError, ValueError):
        return "false"
    return "true" if member in factory.products else "false"


def evaluate_with_evidence(env, folder):
    evidence = {"getters": [], "postconfig_errors": [], "completed": False}

    class SetupErrors(logging.Handler):
        def emit(self, record):
            evidence["postconfig_errors"].append(record.getMessage())

    def observe(getter):
        def capture(environment, config):
            event = {"type": config.get("type")}
            evidence["getters"].append(event)
            token = ACTIVE_GETTER.set(event)
            try:
                value = getter(environment, config)
            except FileNotFoundError as error:
                missing_remote = {"endpoint": "file", "status": 404} in event.get("http_errors", [])
                event.update(state="missing" if missing_remote else "error", reason=str(error))
                raise
            except Exception as error:
                event.update(state="error", reason=repr(error))
                raise
            finally:
                ACTIVE_GETTER.reset(token)
            failures = event.get("http_errors", [])
            if failures and all(item == {"endpoint": "file", "status": 404} for item in failures):
                event["state"] = "missing"
            elif event.get("command_error") or any(item["status"] >= 500 for item in failures):
                event["state"] = "error"
            else:
                event["state"] = "null" if value is None else "returned"
            return value
        return capture

    getter = getattr(env, "result_getter", None)
    if getter is not None:
        env.result_getter = [observe(item) for item in getter] if isinstance(getter, list) else observe(getter)
    logger = logging.getLogger("desktopenv.setup")
    handler = SetupErrors(logging.ERROR)
    logger.addHandler(handler)
    try:
        score = float(env.evaluate())
        if not math.isfinite(score) or not 0 <= score <= 1:
            raise ValueError(f"WAA 评分越界: {score}")
        evidence["completed"] = True
        evidence["official_score"] = score
        return score
    except Exception as error:
        evidence["reason"] = repr(error)
        raise
    finally:
        logger.removeHandler(handler)
        evidence["status"] = ("evaluation_error" if not evidence["completed"] or evidence["postconfig_errors"] or
                              any(item["state"] in {"null", "error"} for item in evidence["getters"]) else "scored")
        (folder / "evaluation.json").write_text(json.dumps(evidence, indent=2, ensure_ascii=False), encoding="utf8")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("bundle", type=Path)
    parser.add_argument("category")
    parser.add_argument("task")
    parser.add_argument("guest_ip")
    parser.add_argument("folder", type=Path)
    parser.add_argument("action", choices=("prepare", "evaluate"))
    parser.add_argument("--cache", type=Path)
    args = parser.parse_args()
    args.folder = args.folder.resolve()
    if args.cache is not None:
        run_official_task(args, str(args.cache.resolve()))
        return
    # 官方缓存文件名包含任务 ID 与素材名，缓存独立于长路径下的轨迹目录。
    with TemporaryDirectory(prefix="waa-") as cache:
        try:
            run_official_task(args, cache)
        finally:
            # WAA 的部分表格指标把工作簿留在闭包中，Windows 等句柄释放后才允许清理。
            gc.collect()


def run_official_task(args, cache):
    client = args.bundle / "official/src/win-arena-container/client"
    sys.path.insert(0, str(client))
    os.environ["NO_PROXY"] = ",".join(filter(None, [os.environ.get("NO_PROXY"), args.guest_ip, "localhost"]))
    native_python_requests(args.guest_ip)
    logging.basicConfig(level=logging.INFO)
    from desktop_env.envs.desktop_env import DesktopEnv
    from desktop_env.controllers.python import PythonController
    from desktop_env.controllers.setup import SetupController

    class NativeSetupController(SetupController):
        def _open_setup(self, path):
            if command := native_open_command(args.category, path):
                self._launch_setup(command)
                time.sleep(2)
                return
            super()._open_setup(path)

    class NativePythonController(PythonController):
        def get_vm_desktop_path(self):
            return str(OFFICIAL_HOME / "Desktop")

        def get_vm_documents_path(self):
            return str(OFFICIAL_HOME / "Documents")

        def get_vm_library_folders(self, library_name):
            folders = super().get_vm_library_folders(library_name)
            if folders is None:
                return None
            return [str(OFFICIAL_HOME / path.relative_to(GUEST_TASK_ROOT))
                    if path.is_relative_to(GUEST_TASK_ROOT) else str(path)
                    for path in map(PureWindowsPath, folders)]

        def execute_python_command(self, command):
            if command != "import pyautogui; print(pyautogui.getActiveWindowTitle())":
                return super().execute_python_command(command)
            response = super().execute_python_command(
                "import json, pyautogui; print(json.dumps(pyautogui.getActiveWindowTitle()))"
            )
            return {**response, "output": json.loads(response["output"])}

    source = client / "evaluation_examples_windows/examples" / args.category / f"{args.task}.json"
    task = json.loads(source.read_bytes())
    windows_launches(task)
    windows_result_command(task)
    # Hyper-V 中由 GA 执行，官方 evaluator 只需要 Windows 控制器。
    env = DesktopEnv.__new__(DesktopEnv)
    env.vm_ip = args.guest_ip
    env.cache_dir_base = cache
    env.controller = NativePythonController(args.guest_ip)
    env.setup_controller = NativeSetupController(args.guest_ip, env.cache_dir_base)
    env.action_history = []
    env._set_task_info(task)
    evaluator_result = task["evaluator"].get("result")
    if isinstance(evaluator_result, dict) and evaluator_result.get("type") == "zipped_folder_in_desktop":
        env.result_getter = encrypted_archive_contains_example
    env.setup_controller.reset_cache_dir(env.cache_dir)
    prepare_assets(task, Path(env.cache_dir), args.bundle)
    if args.action == "prepare":
        # WAA 部分 setup 路径只写日志。避免初始化失败后把这局计作模型失分。
        class SetupErrorLog(logging.Handler):
            def emit(self, record):
                if record.levelno >= logging.ERROR:
                    raise RuntimeError(record.getMessage())

        setup_logger = logging.getLogger("desktopenv.setup")
        setup_logger.addHandler(SetupErrorLog())
        env.setup_controller._close_all_setup()
        env.setup_controller._clean_up_files()
        env.setup_controller.setup(env.config)
        result = {"state": "verified", "instruction": env.instruction,
                  "definition_sha256": hashlib.sha256(source.read_bytes()).hexdigest()}
    else:
        screenshot = env.controller.get_screenshot()
        if screenshot:
            (args.folder / "final-screenshot.png").write_bytes(screenshot)
        try:
            score = evaluate_with_evidence(env, args.folder)
        finally:
            if task["id"] in {diagnostic.ANNUAL, diagnostic.PADDED, diagnostic.ZIP, diagnostic.SORT,
                              diagnostic.DETAILS, diagnostic.PHOTOS}:
                try:
                    report = diagnostic.diagnose(task, env, args.folder, args.bundle, asset_source)
                except Exception as error:
                    report = {"status": "diagnostic_error", "reason": repr(error)}
                (args.folder / "diagnostic.json").write_text(json.dumps(report, ensure_ascii=False, indent=2),
                                                            encoding="utf8")
        result = {"score": score}
    name = "setup.json" if args.action == "prepare" else "official-score.json"
    temporary = args.folder / (name + ".tmp")
    temporary.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
    temporary.replace(args.folder / name)


if __name__ == "__main__":
    main()
