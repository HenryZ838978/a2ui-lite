"""token 账本门探针（GOAL 命名）。实现与报告见 token_ledger.py，这里只是
GOAL 验收表要求的 probe_token_ledger.py 入口（同一逻辑、同一报告目录）。
"""
import runpy
import sys
from pathlib import Path

sys.exit(runpy.run_path(
    str(Path(__file__).resolve().parent / "token_ledger.py"),
    run_name="__main__"))
