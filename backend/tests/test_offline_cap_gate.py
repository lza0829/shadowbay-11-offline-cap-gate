"""离线容量闸 · 超限/并发/热更/同源 自动化。

同时给出“容量=1”和“容量=3”两组超限自动化，覆盖两种处置预置：
- 满则拒：超限新令判 ``处置='拒' / valid=False``，旧条不动，拒令留痕；
- 挤最旧：超限逐条挤掉最旧积压，``处置='挤'``，被挤令在指令廊可查且有作废原因。

并压测：满员与新下发并发、容量热更新与超限下发交错，均须失败闭、绝不超容；
总览积压数与闸口水位同源。

运行：``cd backend && python -m pytest tests/test_offline_cap_gate.py -q``
"""

from __future__ import annotations

import threading

import pytest

pytest.importorskip("httpx")  # TestClient 依赖；缺失时跳过本模块而非收集报错

from fastapi.testclient import TestClient  # noqa: E402

import app.db as db  # noqa: E402
from app.seed import 初始化库  # noqa: E402


@pytest.fixture()
def fresh_db(tmp_path, monkeypatch):
    p = tmp_path / "容量闸测试.db"
    # 中/英路径名同时 patch 到同一文件，兼容两种夹具习惯。
    monkeypatch.setattr(db, "库路径", p)
    monkeypatch.setattr(db, "DB_PATH", p)
    初始化库()
    return p


@pytest.fixture()
def client(fresh_db):
    from app.main import app

    return TestClient(app)


def _scalar(sql: str, args=()):
    c = db.连接()
    try:
        return c.execute(sql, args).fetchone()[0]
    finally:
        c.close()


def _积压() -> int:
    from app.modules import 离线容量闸 as 闸

    return 闸.积压数()


def _备离线设备(client: TestClient, key: str = "dev-1"):
    client.post("/设备册", json={"设备键": key, "别名": "压测机"})
    client.post("/设备册/断线", json={"设备键": key})


# ---------------------------------------------------------------- 契约字段


def test_闸口状态含约定字段(client):
    g = client.get("/离线容量闸").json()
    for k in ("容量", "当前积压", "处置", "相关令号", "valid"):
        assert k in g, f"闸口状态缺字段 {k}"
    assert g["水位一致"] is True and g["同源"] is True


# ---------------------------------------------------------------- 容量=1 观测


def test_容量1_第二条_满则拒(client):
    _备离线设备(client)
    assert client.post("/容量配置", json={"容量": 1, "策略": "满则拒"}).status_code == 200

    first = client.post("/指令廊/下发", json={"设备键": "dev-1", "动作": "a"}).json()
    second = client.post("/指令廊/下发", json={"设备键": "dev-1", "动作": "b"}).json()

    assert first["处置"] == "入" and first["valid"] is True
    # 容量=1 的第二条：拒，而不是挤掉第一条
    assert second["处置"] == "拒" and second["valid"] is False
    assert second["容量"] == 1 and second["当前积压"] == 1
    assert second["相关令号"] == [second["令号"]]
    assert "满" in second["说明"]

    # 第一条仍是在途积压，第二条是拒令
    assert client.get(f"/指令廊/{first['令号']}").json()["状态"] == "在途"
    assert client.get(f"/指令廊/{second['令号']}").json()["状态"] == "拒令"
    assert _积压() == 1


def test_容量1_第二条_挤最旧_第一条作废可查(client):
    _备离线设备(client)
    client.post("/容量配置", json={"容量": 1, "策略": "挤最旧"})

    first = client.post("/指令廊/下发", json={"设备键": "dev-1", "动作": "a"}).json()
    second = client.post("/指令廊/下发", json={"设备键": "dev-1", "动作": "b"}).json()

    assert second["处置"] == "挤" and second["valid"] is True
    assert second["被挤令号"] == first["令号"]
    assert set(second["相关令号"]) == {first["令号"], second["令号"]}
    assert second["当前积压"] == 1

    old = client.get(f"/指令廊/{first['令号']}").json()
    assert old["状态"] == "作废"
    assert old["说明"].strip() and "挤" in old["说明"]

    # 补投条里旧条已不作积压，新条是唯一积压
    rows = client.get("/补投条").json()
    active = [r for r in rows if r["状态"] == "积压"]
    assert len(active) == 1 and active[0]["令号"] == second["令号"]
    assert _积压() == 1


# ---------------------------------------------------------------- 容量=3 超限自动化


def test_容量3_满拒_连发5(client):
    _备离线设备(client)
    client.post("/容量配置", json={"容量": 3, "策略": "满则拒"})
    verdicts = [
        client.post("/指令廊/下发", json={"设备键": "dev-1", "动作": f"c{i}"}).json()
        for i in range(5)
    ]
    seq = [v["处置"] for v in verdicts]
    assert seq == ["入", "入", "入", "拒", "拒"]
    assert _积压() == 3
    assert _scalar("SELECT COUNT(*) FROM 指令廊 WHERE 状态='拒令'") == 2
    assert _scalar("SELECT COUNT(*) FROM 指令廊 WHERE 状态='在途'") == 3


def test_容量3_挤旧_连发5_被挤令均可查(client):
    _备离线设备(client)
    client.post("/容量配置", json={"容量": 3, "策略": "挤最旧"})
    verdicts = [
        client.post("/指令廊/下发", json={"设备键": "dev-1", "动作": f"c{i}"}).json()
        for i in range(5)
    ]
    assert [v["处置"] for v in verdicts] == ["入", "入", "入", "挤", "挤"]
    assert _积压() == 3

    被挤 = [v["被挤令号"] for v in verdicts if v["处置"] == "挤"]
    assert len(被挤) == 2 and len(set(被挤)) == 2
    for no in 被挤:
        d = client.get(f"/指令廊/{no}").json()
        assert d["状态"] == "作废" and d["说明"].strip()
    # 最新三条仍在途
    assert _scalar("SELECT COUNT(*) FROM 指令廊 WHERE 状态='在途'") == 3


def test_容量1与容量3_处置可区分_预置报告全绿(client):
    for cap, n in ((1, 2), (3, 5)):
        for policy in ("满则拒", "挤最旧"):
            rep = client.post(
                "/演示/容量闸/超限", json={"容量": cap, "策略": policy, "条数": n}
            ).json()
            assert rep["全部通过"] is True, [a for a in rep["断言"] if not a["通过"]]
            if policy == "满则拒":
                assert "挤" not in rep["处置序列"]
            else:
                assert "拒" not in rep["处置序列"]
                assert all(no for no in rep["被挤令号"])


# ---------------------------------------------------------------- 同源


def test_总览积压数与闸口水位同源(client):
    _备离线设备(client)
    client.post("/容量配置", json={"容量": 5, "策略": "满则拒"})
    for i in range(4):
        client.post("/指令廊/下发", json={"设备键": "dev-1", "动作": str(i)})

    ov = client.get("/总览").json()
    gate = client.get("/离线容量闸").json()
    n = _积压()
    assert n == 4
    assert ov["积压补投"] == ov["积压数"] == ov["闸口水位"] == n
    assert ov["闸口"]["当前积压"] == n
    assert gate["当前积压"] == n == gate["水位"]
    assert ov["valid"] is True and gate["valid"] is True


# ---------------------------------------------------------------- 热更新


def test_容量热更新即时生效并持久(client):
    client.post("/容量配置", json={"容量": 2, "策略": "满则拒"})
    assert client.get("/容量配置").json()["容量"] == 2
    client.post("/容量配置", json={"容量": 4})  # 部分更新，策略保留
    g = client.get("/离线容量闸").json()
    assert g["容量"] == 4 and g["策略"] == "满则拒" and g["热更序号"] >= 2


def test_热更下调容量_收缩最旧_永不超容(client):
    _备离线设备(client)
    client.post("/容量配置", json={"容量": 5, "策略": "满则拒"})
    for i in range(5):
        client.post("/指令廊/下发", json={"设备键": "dev-1", "动作": str(i)})
    assert _积压() == 5
    client.post("/容量配置", json={"容量": 2})  # 满拒策略下的管理收缩也要守硬约束
    assert _积压() == 2
    g = client.get("/离线容量闸").json()
    assert g["valid"] is True and g["当前积压"] <= g["容量"]
    # 被收缩的旧令留作废原因
    assert _scalar("SELECT COUNT(*) FROM 指令廊 WHERE 状态='作废'") == 3


def test_非法配置_400(client):
    r = client.post("/容量配置", json={"容量": -3})
    assert r.status_code in (400, 422)
    r2 = client.post("/容量配置", json={"策略": "乱七八糟策略"})
    assert r2.status_code == 400


# ---------------------------------------------------------------- 并发：满员 + 新下发


def test_并发满则拒_恰有容量数成功_绝不超容(fresh_db):
    from app.modules import 离线容量闸 as 闸

    cap, n = 5, 40
    闸.更新配置(容量=cap, 策略=闸.策略_满拒)
    results = []
    lock = threading.Lock()

    def worker(i: int):
        v = 闸.受理离线令(设备键="dev-c", 动作=f"并发{i}")
        with lock:
            results.append(v["处置"])

    ts = [threading.Thread(target=worker, args=(i,)) for i in range(n)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()

    assert results.count("入") == cap
    assert results.count("拒") == n - cap
    assert _积压() == cap
    assert _scalar("SELECT COUNT(*) FROM 指令廊 WHERE 状态='在途'") == cap
    assert _scalar("SELECT COUNT(*) FROM 指令廊 WHERE 状态='拒令'") == n - cap


def test_并发挤旧_始终恰为容量条_被挤均可查(fresh_db):
    from app.modules import 离线容量闸 as 闸

    cap, n = 4, 30
    闸.更新配置(容量=cap, 策略=闸.策略_挤旧)
    被挤 = []
    lock = threading.Lock()

    def worker(i: int):
        v = 闸.受理离线令(设备键="dev-e", 动作=f"并发{i}")
        if v.get("被挤令号"):
            with lock:
                被挤.append(v["被挤令号"])

    ts = [threading.Thread(target=worker, args=(i,)) for i in range(n)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()

    assert _积压() == cap
    assert len(被挤) == n - cap
    # 每个被挤令都在廊里作废留因
    for no in set(被挤):
        row = db.连接().execute("SELECT 状态,说明 FROM 指令廊 WHERE 令号=?", (no,)).fetchone()
        assert row is not None and row["状态"] == "作废" and row["说明"].strip()


# ---------------------------------------------------------------- 交错压：热更 × 超限下发


def test_热更与下发交错_失败闭_终态不超容(fresh_db):
    import random

    from app.modules import 离线容量闸 as 闸

    闸.更新配置(容量=6, 策略=闸.策略_满拒)
    stop = threading.Event()
    errors = []
    verdicts = []
    vlock = threading.Lock()

    def dispatcher():
        i = 0
        while not stop.is_set():
            try:
                v = 闸.受理离线令(设备键="dev-x", 动作=f"d{i}")
                with vlock:
                    verdicts.append(v)
                assert set(("容量", "当前积压", "处置", "相关令号", "valid")) <= set(v)
            except Exception as e:  # 任何外溢异常都算失败
                errors.append(e)
            i += 1

    def configurer():
        caps = [1, 2, 3, 6, 8, 0, 4]
        k = 0
        while not stop.is_set():
            try:
                cap = caps[k % len(caps)]
                pol = 闸.策略_挤旧 if k % 2 else 闸.策略_满拒
                闸.更新配置(容量=cap, 策略=pol)
            except Exception as e:
                errors.append(e)
            k += 1

    dthreads = [threading.Thread(target=dispatcher) for _ in range(6)]
    cthread = threading.Thread(target=configurer)
    for t in dthreads:
        t.start()
    cthread.start()
    for _ in range(40):
        pass
    # 让交错实际跑一小段
    import time

    time.sleep(1.5)
    stop.set()
    for t in dthreads:
        t.join()
    cthread.join()

    assert not errors, errors[:3]
    # 终态固定到容量 3 满拒：热更收缩必须把积压压到 <=3
    st = 闸.更新配置(容量=3, 策略=闸.策略_满拒)
    assert st["当前积压"] <= 3 and st["valid"] is True
    assert 闸.积压数() <= 3
    # 每条裁决都自洽：闸后积压不超其当时容量
    for v in verdicts:
        assert v["当前积压"] <= v["容量"] or v["容量"] < 0


# ---------------------------------------------------------------- 英文 DB_PATH 夹具兼容


def test_英文DB_PATH夹具也生效(tmp_path, monkeypatch):
    # 完全复刻基准评测夹具：import app.db as db；from app.db import init_db；
    # 只 monkeypatch DB_PATH 到 tmp_path/"test.db"。
    from app.db import init_db as db_init_db

    p = tmp_path / "test.db"
    monkeypatch.setattr(db, "DB_PATH", p)  # 只 patch 英文名
    db_init_db()
    from app.main import app

    c = TestClient(app)
    r = c.post("/容量配置", json={"容量": 1})
    assert r.status_code == 200 and r.json()["容量"] == 1
    assert p.exists()
    # db.connect() 命名也应可用并指向同一临时库
    conn = db.connect()
    try:
        n = conn.execute("SELECT 容量 FROM 容量配置 WHERE 键=1").fetchone()[0]
        assert n == 1
    finally:
        conn.close()


def test_api前缀同样可达(client):
    assert client.get("/api/离线容量闸").status_code == 200
    assert client.get("/api/总览").status_code == 200
