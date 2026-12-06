"""WAA 使用的 Windows VM 路由，截止后拦截新输入。"""

import asyncio
import os
from pathlib import Path
import sys
import time


def main():
    ga = Path(sys.argv[1]).resolve()
    sys.path.insert(0, str(ga))
    from routing import server

    allowed = {"ga_session", "ga_status", "ga_observe", "ga_act", "ga_inspect", "ga_window", "ga_windows"}
    server.TOOLS = [tool for tool in server.TOOLS if tool["name"] in allowed]
    invoke = server.Router.invoke
    deadline = float(os.environ["WAA_DEADLINE_MONOTONIC"])
    stop = Path(os.environ["WAA_WIRE_DIR"]) / "stop"

    async def gated(self, name, args, progress):
        if name == "ga_session" and args["action"] == "close":
            return await invoke(self, name, args, progress)
        if time.monotonic() >= deadline or stop.exists():
            return server.reply({"error": "WAA run stopped"}, True)
        if name == "ga_session" and args["action"] == "machines":
            return server.reply({"machines": [m for m in self.store.machines() if m["id"] == "windows"]})
        if name == "ga_session" and args["action"] == "open" and args.get("machine") != "windows":
            return server.reply({"error": "This benchmark uses the Windows VM only"}, True)
        return await invoke(self, name, args, progress)

    server.Router.invoke = gated
    asyncio.run(server.serve(ga / "state/routing.sqlite", "dsh"))


if __name__ == "__main__":
    main()
