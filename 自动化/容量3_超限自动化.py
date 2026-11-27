#!/usr/bin/env python3
"""容量 = 3 超限自动化。

连发 5 条离线令（超过容量 3）：
- 满则拒处置序列应为 [入, 入, 入, 拒, 拒]，恰 3 条在途积压、2 条拒令留痕；
- 挤最旧序列应为 [入, 入, 入, 挤, 挤]，积压始终 3，两条被挤旧令均在指令廊
  为“作废”且带作废原因、可经详情接口查询。

退出码 0 表示全部断言通过。

直接运行：
  /tmp/sbvenv/bin/python 自动化/容量3_超限自动化.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from 闸自动化公共 import 记录器, 建客户端, 备离线设备  # noqa: E402


def main() -> int:
    post, get, cleanup = 建客户端()
    log = 记录器("容量=3 超限")
    KEY = "auto-cap3"

    try:
        # ------------------------------------------------------------ A 满则拒
        post("/重置", {})
        备离线设备(post, KEY)
        post("/容量配置", {"容量": 3, "策略": "满则拒"})

        rej = [post("/指令廊/下发", {"设备键": KEY, "动作": f"令{i}"}) for i in range(1, 6)]
        seq_r = [v.get("处置") for v in rej]
        log.check(seq_r == ["入", "入", "入", "拒", "拒"],
                  "满拒·处置序列 = 入入入拒拒", str(seq_r))
        log.check([v.get("valid") for v in rej] == [True, True, True, False, False],
                  "满拒·valid 序列正确（后两条 False）")

        gate = get("/离线容量闸")
        log.check(gate.get("当前积压") == 3 and gate.get("容量") == 3,
                  "满拒·当前积压恰为容量 3", f"积压={gate.get('当前积压')}")
        rejected_ids = [v["令号"] for v in rej if v.get("处置") == "拒"]
        log.check(len(rejected_ids) == 2, "满拒·恰 2 条拒令")
        for no in rejected_ids:
            d = get(f"/指令廊/{no}")
            log.check(d.get("状态") == "拒令" and "满" in (d.get("说明") or ""),
                      f"拒令 {no} 廊里可查且说明队列满")

        ov = get("/总览")
        log.check(ov.get("积压数") == ov.get("闸口水位") == 3,
                  "总览积压数与闸口水位同为 3（同源）")

        # ------------------------------------------------------------ B 挤最旧
        post("/重置", {})
        备离线设备(post, KEY)
        post("/容量配置", {"容量": 3, "策略": "挤最旧"})

        ev = [post("/指令廊/下发", {"设备键": KEY, "动作": f"令{i}"}) for i in range(1, 6)]
        seq_e = [v.get("处置") for v in ev]
        log.check(seq_e == ["入", "入", "入", "挤", "挤"],
                  "挤旧·处置序列 = 入入入挤挤", str(seq_e))

        evicted_ids = [v.get("被挤令号") for v in ev if v.get("处置") == "挤"]
        log.check(len(evicted_ids) == 2 and len(set(evicted_ids)) == 2,
                  "挤旧·恰 2 个不同的被挤令号", str(evicted_ids))
        log.check(all(v.get("valid") is True for v in ev if v.get("处置") == "挤"),
                  "挤旧·挤处置新令均 valid=True")
        log.check(get("/离线容量闸").get("当前积压") == 3, "挤旧·最终积压恰为 3")

        for no in evicted_ids:
            d = get(f"/指令廊/{no}")
            log.check(d.get("状态") == "作废", f"被挤令 {no} 状态=作废可查")
            log.check(bool((d.get("说明") or "").strip()) and "挤" in d["说明"],
                      f"被挤令 {no} 带作废原因", (d.get("说明") or "")[:100])

        # 最新三条仍在途（令4、令5 挤掉令1、令2；令3/4/5 活跃）
        active_rows = [r for r in get("/补投条") if r.get("状态") == "积压"]
        active_cmds = {r.get("令号") for r in active_rows}
        log.check(len(active_cmds) == 3, "补投条同票：恰 3 条积压")
        log.check(ev[2]["令号"] in active_cmds and ev[3]["令号"] in active_cmds
                  and ev[4]["令号"] in active_cmds,
                  "挤旧·活跃的是最新三条（最旧两条被挤）")

        # ------------------------------------------------- 内置报告交叉核对
        rep = post("/演示/容量闸/容量3", {"策略": "满则拒"})
        rep2 = post("/演示/容量闸/容量3", {"策略": "挤最旧"})
        log.check(rep.get("全部通过") is True, "内置容量3·满拒自动化全绿",
                  str([a for a in rep.get("断言", []) if not a["通过"]]))
        log.check(rep2.get("全部通过") is True, "内置容量3·挤旧自动化全绿",
                  str([a for a in rep2.get("断言", []) if not a["通过"]]))

        return log.finish()
    finally:
        cleanup()


if __name__ == "__main__":
    raise SystemExit(main())
