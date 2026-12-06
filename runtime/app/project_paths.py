"""项目路径统一入口，与启动时的当前工作目录无关。"""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "config"
STATE = ROOT / "state"
DATA = ROOT / "data"
LOGS = ROOT / "logs"
RESULTS = ROOT / "results"
