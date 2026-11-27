#!/usr/bin/env python3
"""容量 = 1 超限自动化。

观测契约：容量为 1 时，第二条离线令必须能看出是
  (A) 满则拒 —— 第二条 处置='拒' / valid=False，第一条仍在途；还是
  (B) 挤最旧 —— 第二条 处置='挤'，第一条被作废且在指令廊可查、有作废原因。

两种预置各跑一遍并相互对照，退出码 0 表示全部断言通过。

直接运行：
  /tmp/sbvenv/bin/python 自动化/容量1_超限自动化.py
打真实服务：
  BASE_URL=http://127.0.0.1:12100 python 自动化/容量1_超限自动化.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from 闸自动化公共 import 记录器, 建客户端, 备离线设备  # noqa: E402


def main() -> int:
    post, get, cleanup = 建客户端()
    log = 记录器("容量=1 超限")
    KEY = "auto-cap1"

    try:
        # ------------------------------------------------------------ A 满则拒
        post("/重置", {})
        备离线设备(post, KEY)
        cfg = post("/容量配置", {"容量": 1, "策略": "满则拒"})
        log.check(cfg.get("容量") == 1 and cfg.get("策略") == "满则拒",
                  "预置：容量=1 / 满则拒 已热更生效", str(cfg)[:200])

        a1 = post("/指令廊/下发", {"设备键": KEY, "动作": "第一条"})
        a2 = post("/指令廊/下发", {"设备键": KEY, "动作": "第二条"})

        log.check(a1.get("处置") == "入" and a1.get("valid") is True,
                  "满拒·第一条正常入队", f"处置={a1.get('处置')} valid={a1.get('valid')}")
        log.check(a2.get("处置") == "拒" and a2.get("valid") is False,
                  "满拒·第二条判拒且 valid=False",
                  f"处置={a2.get('处置')} valid={a2.get('valid')}")
        log.check(a2.get("容量") == 1 and a2.get("当前积压") == 1,
                  "裁决返回容量=1 与当前积压=1", str({k: a2.get(k) for k in ('容量', '当前积压')}))
        log.check(isinstance(a2.get("相关令号"), list) and a2["令号"] in a2["相关令号"],
                  "裁决含相关令号且指向新令")
        log.check("满" in (a2.get("说明") or ""), "拒收说明写明队列满")

        old1 = get(f"/指令廊/{a1['令号']}")
        new2 = get(f"/指令廊/{a2['令号']}")
        log.check(old1.get("状态") == "在途", "满拒·第一条旧条保留仍在途")
        log.check(new2.get("状态") == "拒令", "满拒·第二条在指令廊为拒令留痕")

        gate = get("/离线容量闸")
        ov = get("/总览")
        log.check(gate.get("当前积压") == 1, "闸口当前积压=1（未超容）")
        log.check(ov.get("闸口水位") == gate.get("当前积压") == ov.get("积压数"),
                  "总览积压数与闸口水位同源",
                  f"总览={ov.get('积压数')} 闸={gate.get('当前积压')}")

        # ------------------------------------------------------------ B 挤最旧
        post("/重置", {})
        备离线设备(post, KEY)
        post("/容量配置", {"容量": 1, "策略": "挤最旧"})

        b1 = post("/指令廊/下发", {"设备键": KEY, "动作": "第一条"})
        b2 = post("/指令廊/下发", {"设备键": KEY, "动作": "第二条"})

        log.check(b2.get("处置") == "挤", "挤旧·第二条处置=挤（与‘拒’可区分）",
                  f"处置={b2.get('处置')}")
        log.check(b2.get("valid") is True, "挤旧·新令已受理 valid=True")
        log.check(b2.get("被挤令号") == b1["令号"], "挤旧·被挤令号正是第一条",
                  f"{b2.get('被挤令号')} != {b1['令号']}")
        log.check(set(b2.get("相关令号", [])) == {b1["令号"], b2["令号"]},
                  "挤旧·相关令号同时含新旧两令")
        log.check(b2.get("当前积压") == 1, "挤旧·挤后积压仍恰为 1")

        evicted = get(f"/指令廊/{b1['令号']}")
        log.check(evicted.get("状态") == "作废", "被挤第一条在指令廊状态=作废（可查）",
                  f"状态={evicted.get('状态')}")
        log.check(bool((evicted.get("说明") or "").strip()) and "挤" in evicted["说明"],
                  "被挤令廊里留作废原因（含‘挤’）", (evicted.get("说明") or "")[:120])

        rows = get("/补投条")
        active = [r for r in rows if r.get("状态") == "积压"]
        log.check(len(active) == 1 and active[0].get("令号") == b2["令号"],
                  "补投条同票：仅第二条为积压，第一条已作废")

        # ------------------------------------------------- 对照：被挤令是否可查
        rep_rej = post("/演示/容量闸/容量1", {"策略": "满则拒"})
        rep_ev = post("/演示/容量闸/容量1", {"策略": "挤最旧"})
        log.check(rep_rej.get("全部通过") is True, "内置容量1·满拒自动化全绿")
        log.check(rep_ev.get("全部通过") is True, "内置容量1·挤旧自动化全绿")
        log.check(len(rep_rej.get("被挤令号", [])) == 0, "对照·满拒没有被挤令（无可查对象）")
        log.check(len(rep_ev.get("被挤令号", [])) == 1, "对照·挤旧恰有 1 条被挤令可查")

        return log.finish()
    finally:
        cleanup()


if __name__ == "__main__":
    raise SystemExit(main())
