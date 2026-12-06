"""在现有 Windows 来宾启动 WAA 官方服务。"""

import argparse
import os
from pathlib import Path
import runpy
import site
import sys


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("bundle", type=Path)
    parser.add_argument("work", type=Path)
    parser.add_argument("--bind", required=True)
    parser.add_argument("--controller", required=True)
    args = parser.parse_args()
    source = args.bundle / "official/src/win-arena-container/vm/setup/server"
    dependencies = args.work / "server-deps"
    with os.add_dll_directory(str(dependencies)):
        site.addsitedir(str(dependencies))
        os.environ["TCL_LIBRARY"] = str(dependencies / "tcl/tcl8.6")
        os.environ["TK_LIBRARY"] = str(dependencies / "tcl/tk8.6")
        serve(args, source)


def serve(args, source):
    sys.path.insert(0, str(source))
    sys.argv = [str(source / "main.py")]
    os.chdir(args.work)
    values = runpy.run_path(str(source / "main.py"), run_name="waa_official_server")
    app = values["app"]
    from flask import abort, request

    @app.before_request
    def controller_only():
        if request.remote_addr not in {args.controller, "127.0.0.1"}:
            abort(403)

    app.run(host=args.bind, port=5000, debug=False, use_reloader=False)


if __name__ == "__main__":
    main()
