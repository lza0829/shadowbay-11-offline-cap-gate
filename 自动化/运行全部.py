#!/usr/bin/env python3
"""依次运行容量1、容量3、满拒/挤旧对照与热更交错压测。

用法：
  /tmp/sbvenv/bin/python 自动化/运行全部.py
  BASE_URL=http://127.0.0.1:12100 python 自动化/运行全部.py   # 打真实服务
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPTS = [
    "容量1_超限自动化.py",
    "容量3_超限自动化.py",
    "热更交错压测.py",
]


def main() -> int:
    worst = 0
    for name in SCRIPTS:
        print("=" * 72)
        print(f"运行 {name}")
        print("=" * 72)
        rc = subprocess.call([sys.executable, str(HERE / name)])
        worst |= rc
        print()
    print("=" * 72)
    print("总结果：", "全部通过 ✅" if worst == 0 else f"存在失败（exit={worst}）❌")
    return worst


if __name__ == "__main__":
    raise SystemExit(main())
