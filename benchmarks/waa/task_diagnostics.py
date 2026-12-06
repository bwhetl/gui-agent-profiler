"""针对已核实的 WAA 判据偏差，保存独立诊断及其输入。"""

from contextlib import ExitStack
import csv
import io
import json
import math
from pathlib import Path, PureWindowsPath
import re
from zipfile import BadZipFile


ANNUAL = "04d9aeaf-7bed-4024-bedb-e10e6f00eb7f-WOS"
PADDED = "0bf05a7d-b28b-44d2-955a-50b41e24012a-WOS"
ZIP = "5548314e-d807-4e9e-97e9-b3a4f9fd634f-WOS"
PHOTOS = "22e529ff-4199-4ffb-95b7-8e5be9b7a860-WOS"
DETAILS = "34a4fee9-e52e-4a4a-96d2-68d35091504a-WOS"
SORT = "7c70e16b-e14f-4baa-b046-3e022b2d0305-WOS"


def annual(actual, original, gold):
    from openpyxl import load_workbook

    with ExitStack() as stack:
        books = []
        for path in (actual, original, gold):
            book = load_workbook(path, data_only=True)
            stack.callback(book.close)
            books.append(book)
        result, source, reference = books
        added = sorted(set(result.sheetnames) - set(source.sheetnames))
        if len(added) != 1:
            return {"score": 0, "candidate_sheets": added}
        sheet = result[added[0]]
        expected = list(reference["Sheet2"].values)
        headers = [cell.value for cell in sheet[1]]
        while headers and headers[-1] is None:
            headers.pop()
        if headers != list(expected[0]):
            return {"score": 0, "headers": headers}
        expected_rows = {year: values for year, *values in expected[1:]}
        seen = set()
        errors = []
        for cells in sheet.iter_rows(min_row=2, max_col=4):
            if all(cell.value is None for cell in cells):
                continue
            year = cells[0].value
            if year not in expected_rows or year in seen:
                errors.append(cells[0].coordinate)
                continue
            seen.add(year)
            for cell, value in zip(cells[1:], expected_rows[year]):
                if (type(cell.value) not in (float, int) or not math.isclose(cell.value, value, abs_tol=1e-8)
                        or "%" not in re.sub(r'"[^"]*"|\\.', "", cell.number_format)):
                    errors.append(cell.coordinate)
        missing = sorted(expected_rows.keys() - seen)
        return {"score": int(not missing and not errors), "missing_years": missing, "incorrect_cells": errors}


def padded(display_csv, original):
    from openpyxl import load_workbook

    book = load_workbook(original, data_only=True)
    try:
        rows = list(book.worksheets[0].values)
    finally:
        book.close()
    actual = list(csv.reader(io.StringIO(display_csv)))
    if not actual or actual[0][1:4] != list(rows[0][1:4]):
        return {"score": 0, "reason": "column_headers"}
    expected = {row[1]: int(row[2]) for row in rows[1:] if row[2] is not None}
    errors = []
    seen = set()
    for index, row in enumerate(actual[1:], 2):
        if not any(row[1:4]):
            continue
        customer = row[1] if len(row) > 1 else ""
        old = expected.get(customer)
        if old is None or customer in seen or len(row) < 4 or row[3] != f"{old:07d}":
            errors.append(f"D{index}")
        seen.add(customer)
    missing = sorted(expected.keys() - seen)
    return {"score": int(not errors and not missing), "incorrect_cells": errors, "missing_customers": missing}


def guest_json(controller, script):
    reply = controller.execute_python_command(f"exec({script!r})")
    if not reply or reply.get("returncode") != 0 or not reply.get("output"):
        raise RuntimeError(f"来宾取证失败: {(reply or {}).get('error')}")
    return json.loads(reply["output"])


def displayed_csv(controller, path):
    # 单独 profile 和临时目录可排除已打开文档和上一局的 CSV。
    script = r"""
import json, subprocess, tempfile
from pathlib import Path
with tempfile.TemporaryDirectory() as tmp:
    folder = Path(tmp)
    subprocess.run([r'C:\Program Files\LibreOffice\program\soffice.com',
        '-env:UserInstallation=' + (folder / 'profile').as_uri(), '--headless', '--convert-to',
        'csv:Text - txt - csv (StarCalc):44,34,76,1,,0,false,true,true,false,false,1',
        '--outdir', tmp, filename], check=True, capture_output=True, timeout=40)
    exported, = folder.glob('*.csv')
    print(json.dumps(exported.read_text(encoding='utf-8-sig')))
"""
    return guest_json(controller, f"filename = {path!r}\n" + script)


def downloads(task):
    return [file for step in task["config"] if step["type"] == "download"
            for file in step["parameters"]["files"]]


def shell_evidence(controller, task):
    identifier = task["id"]
    config = task["evaluator"]["result"]
    directory = config.get("directory", r"C:\Users\Docker\Documents")
    prelude = f"directory={directory!r}\n" + """
import json, os
from win32com.client import Dispatch
shell = Dispatch('Shell.Application')
"""
    names = [PureWindowsPath(file["path"]).name for file in downloads(task)]
    if identifier == PHOTOS:
        script = """
folder = shell.NameSpace(directory)
if folder is None: raise RuntimeError('目标目录不可读')
items = {}
for item in folder.Items():
    if not item.IsFolder and item.Path.lower().endswith(('.jpg','.jpeg','.tiff')):
        tags = item.ExtendedProperty('System.Keywords')
        items[os.path.basename(item.Path)] = [tags] if isinstance(tags,str) else list(tags or [])
print(json.dumps(items))
"""
        tags = guest_json(controller, prelude + script)
        ok = set(names) <= tags.keys() and all(config["tag"] in values for values in tags.values())
        return {"score": int(ok), "keywords": tags, "expected_files": names}
    script = """
import ctypes
hwnd = ctypes.windll.user32.GetForegroundWindow()
window = next(w for w in shell.Windows() if w.HWND == hwnd)
view = window.Document
path = view.Folder.Self.Path
if not os.path.samefile(path, directory): raise ValueError('前台路径不匹配')
print(json.dumps(dict(path=path, mode=view.CurrentViewMode, sort=view.SortColumns,
                      files=[os.path.basename(i.Path) for i in view.Folder.Items()])))
"""
    state = guest_json(controller, prelude + script)
    if identifier == DETAILS:
        ok = state["mode"] == 4
    else:
        if not set(names) <= set(state["files"]):
            raise ValueError("排序素材不全")
        primary = state["sort"].removeprefix("prop:").split(";")[0].lstrip("+-")
        ok = primary.casefold() == "system.datemodified"
    return {"score": int(ok), **state}


def diagnose(task, env, folder, bundle, asset_source):
    identifier = task["id"]
    result = task["evaluator"]["result"]
    if identifier in (DETAILS, SORT, PHOTOS):
        return shell_evidence(env.controller, task)
    path = PureWindowsPath(result["path"])
    if identifier == ZIP:
        path = path.with_name("DownloadsBackup.zip")
    import requests
    response = requests.post(env.controller.http_server + "/file", data={"file_path": str(path)}, timeout=30)
    if response.status_code == 404:
        return {"score": 0, "missing": str(path)}
    response.raise_for_status()
    actual = folder / path.name
    actual.write_bytes(response.content)
    gold = asset_source(bundle, task["evaluator"]["expected"]["path"])
    if identifier == ZIP:
        try:
            return {"score": env.metric(str(actual), str(gold))}
        except BadZipFile:
            return {"score": 0, "reason": "invalid_zip"}
    original = asset_source(bundle, downloads(task)[0]["url"])
    if identifier == ANNUAL:
        return annual(actual, original, gold)
    display = displayed_csv(env.controller, str(path))
    (folder / "calc-display.csv").write_text(display, encoding="utf8")
    return padded(display, original)
