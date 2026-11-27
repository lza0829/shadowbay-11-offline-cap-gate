#!/usr/bin/env python3
"""容量热更新 × 超限下发 交错压测（失败闭 / 绝不超容）。

两种模式：
- 默认（进程内）：多线程直接并发调用闸 service，同时一个线程不断热更新容量与策略，
  压测“满员/热更与新下发并发”的线性一致与失败闭；
- 设置 BASE_URL 后：改为多线程打真实 HTTP 下发/配置接口。

终态固定收缩到容量 3，断言：全程无外溢异常、任一裁决闸后积压 <= 当时容量、
终态积压 <= 3 且闸口 valid。退出码 0 表示通过。
"""

from __future__ import annotations

import os
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from 闸自动化公共 import 记录器  # noqa: E402

_BACKEND = Path(__file__).resolve().parent.parent / "backend"
sys.path.insert(0, str(_BACKEND))


def run_inprocess(log: 记录器) -> int:
    os.environ.setdefault("SHADOWBAY_DB",
                          f"/tmp/capgate_stress_{os.getpid()}.db")
    from app.seed import 初始化库
    初始化库()
    from app.modules import 离线容量闸 as 闸

    闸.更新配置(容量=6, 策略=闸.策略_满拒)
    stop = threading.Event()
    errors: list[Exception] = []
    verdicts: list[dict] = []
    vlock = threading.Lock()

    def dispatcher(i0: int):
        i = i0
        while not stop.is_set():
            try:
                v = 闸.受理离线令(设备键="dev-stress", 动作=f"d{i}")
                with vlock:
                    verdicts.append(v)
            except Exception as e:  # 任何外溢异常都视为未失败闭
                errors.append(e)
            i += 1

    def configurer():
        caps = [1, 2, 3, 6, 8, 0, 4, 5]
        k = 0
        while not stop.is_set():
            try:
                闸.更新配置(容量=caps[k % len(caps)],
                           策略=闸.策略_挤旧 if k % 2 else 闸.策略_满拒)
            except Exception as e:
                errors.append(e)
            k += 1
            time.sleep(0.002)  # 拟真运维热更节奏，也避免独占事务预算

    nd = 8
    ts = [threading.Thread(target=dispatcher, args=(i * 100000,)) for i in range(nd)]
    tc = threading.Thread(target=configurer)
    t0 = time.time()
    for t in ts:
        t.start()
    tc.start()
    time.sleep(2.5)
    stop.set()
    for t in ts:
        t.join()
    tc.join()
    elapsed = time.time() - t0

    log.check(not errors, "全程无外溢异常（失败闭在闸内消化）",
              str(errors[:3]))
    # 吞吐量随磁盘 fsync 差异很大，只做“确实在并发下发”的宽松下限，不做性能门槛。
    log.check(len(verdicts) >= 16,
              f"压测产生足量裁决（{len(verdicts)} 条 / {elapsed:.1f}s，仅作并发证据）")

    violated = [v for v in verdicts
                if isinstance(v.get("容量"), int) and v["容量"] >= 0
                and v.get("当前积压", 0) > v["容量"]]
    log.check(not violated, "每条裁决闸后积压均 <= 当时容量（硬约束未被破坏）",
              f"{len(violated)} 条越界，例：{violated[0] if violated else ''}")

    st = 闸.更新配置(容量=3, 策略=闸.策略_满拒)
    n = 闸.积压数()
    log.check(n <= 3 and st["当前积压"] == n, "终态收缩后积压 <= 3 且状态口径一致",
              f"积压={n}")
    log.check(st["valid"] is True, "终态闸口 valid=True")

    # 并发满拒的确定性核对（独立一轮：先清空队列，保证闸前积压为 0）
    from app import db as _db
    _c = _db.连接()
    for _t in ("闸口事件", "补投条", "指令廊"):
        _c.execute(f"DELETE FROM {_t}")
    _c.commit()
    _c.close()
    闸.更新配置(容量=5, 策略=闸.策略_满拒)
    rs: list[str] = []
    lk = threading.Lock()

    def w(i):
        d = 闸.受理离线令(设备键="dev-fj", 动作=f"f{i}")
        with lk:
            rs.append(d["处置"])

    tt = [threading.Thread(target=w, args=(i,)) for i in range(50)]
    for t in tt:
        t.start()
    for t in tt:
        t.join()
    log.check(rs.count("入") == 5 and rs.count("拒") == 45 and 闸.积压数() == 5,
              "满员×50 并发满拒：恰 5 入 / 45 拒 / 积压=5",
              f"入={rs.count('入')} 拒={rs.count('拒')} 积压={闸.积压数()}")
    return 0 if not log.失败 else 1


def run_http(base: str, log: 记录器) -> int:
    import json
    import urllib.request
    import urllib.parse
    import urllib.error

    def call(method, path, payload=None):
        data = json.dumps(payload or {}, ensure_ascii=False).encode()
        url = base + urllib.parse.quote(path, safe="/:?=&%")
        req = urllib.request.Request(url, data=data,
                                     headers={"Content-Type": "application/json"},
                                     method=method)
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return json.loads(r.read().decode())
        except urllib.error.HTTPError as e:  # 带上 422/4xx 的响应体，便于定位
            body = e.read().decode("utf-8", "replace")
            raise RuntimeError(f"{method} {path} -> HTTP {e.code}: {body[:300]}") from e

    call("POST", "/重置")
    call("POST", "/设备册", {"设备键": "stress-http", "别名": "HTTP压测机"})
    call("POST", "/设备册/断线", {"设备键": "stress-http"})
    call("POST", "/容量配置", {"容量": 6, "策略": "满则拒"})

    stop = threading.Event()
    errors, verdicts = [], []
    lk = threading.Lock()

    def disp():
        i = 0
        while not stop.is_set():
            try:
                v = call("POST", "/指令廊/下发",
                         {"设备键": "stress-http", "动作": f"h{i}"})
                with lk:
                    verdicts.append(v)
            except Exception as e:
                errors.append(e)
            i += 1

    def cfg():
        caps = [1, 2, 4, 8, 0, 3]
        k = 0
        while not stop.is_set():
            try:
                call("POST", "/容量配置",
                     {"容量": caps[k % len(caps)],
                      "策略": "挤最旧" if k % 2 else "满则拒"})
            except Exception as e:
                errors.append(e)
            k += 1

    ts = [threading.Thread(target=disp) for _ in range(8)]
    tc = threading.Thread(target=cfg)
    for t in ts:
        t.start()
    tc.start()
    time.sleep(3.0)
    stop.set()
    for t in ts:
        t.join()
    tc.join()

    log.check(not errors, "HTTP 交错压测无请求异常", str(errors[:3]))
    bad = [v for v in verdicts if v.get("当前积压", 0) > v.get("容量", 1 << 30)]
    log.check(not bad, "HTTP 每条裁决均不超容", f"{len(bad)} 条越界")
    st = call("POST", "/容量配置", {"容量": 3, "策略": "满则拒"})
    g = call("GET", "/离线容量闸")
    log.check(g.get("当前积压", 99) <= 3 and g.get("valid") is True,
              "HTTP 终态积压 <= 3 且 valid", str(g)[:200])
    return 0 if not log.失败 else 1


def main() -> int:
    log = 记录器("热更×下发 交错压测")
    base = os.environ.get("BASE_URL", "").rstrip("/")
    if base:
        print(f"→ HTTP 模式 {base}")
        run_http(base, log)
    else:
        print("→ 进程内并发模式（设 BASE_URL 可改打真实服务）")
        run_inprocess(log)
    print()
    return log.finish()


if __name__ == "__main__":
    raise SystemExit(main())
