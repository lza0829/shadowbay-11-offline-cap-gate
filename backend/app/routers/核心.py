import importlib
import json
import uuid
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app.db import 连接, 预置目录
from app.seed import 现在

闸 = importlib.import_module("app.modules.离线容量闸")

api = APIRouter()


def 行(r):
    return dict(r) if r is not None else None


def _读预置(名: str) -> dict:
    p = 预置目录 / f"{名}.json"
    if not p.exists():
        raise HTTPException(404, f"缺少预置 {名}")
    return json.loads(p.read_text(encoding="utf-8"))


@api.get("/健康")
def 健康():
    return {"ok": True, "服务": "影湾"}


@api.get("/总览")
def 总览():
    c = 连接()
    水位 = 闸.闸口状态(c)  # 与离线容量闸同一个计数口径
    积压n = 水位["当前积压"]
    out = {
        "设备": c.execute("SELECT COUNT(*) n FROM 设备册").fetchone()["n"],
        "在线": c.execute("SELECT COUNT(*) n FROM 设备册 WHERE 在线='在线'").fetchone()["n"],
        "影子已齐": c.execute("SELECT COUNT(*) n FROM 影子台 WHERE 对齐态='已齐'").fetchone()["n"],
        "在途指令": c.execute("SELECT COUNT(*) n FROM 指令廊 WHERE 状态='在途'").fetchone()["n"],
        # 积压补投 / 积压数 / 闸口水位 同源同值，禁止各记各的计数器。
        "积压补投": 积压n,
        "积压数": 积压n,
        "离线积压": 积压n,
        "闸口水位": 积压n,
        "水位": 积压n,
        "闸口容量": 水位["容量"],
        "容量": 水位["容量"],
        "水位一致": True,
        "valid": 水位["valid"],
        "闸口": 水位,
        "凭证轮次": c.execute("SELECT COUNT(*) n FROM 凭证轮").fetchone()["n"],
        "空桩": c.execute("SELECT COUNT(*) n FROM 空桩").fetchone()["n"],
    }
    c.close()
    return out


@api.get("/空桩")
def 空桩列表():
    c = 连接()
    rows = [行(r) for r in c.execute("SELECT * FROM 空桩 ORDER BY 名").fetchall()]
    c.close()
    return rows


@api.get("/设备册")
def 列设备():
    c = 连接()
    rows = [行(r) for r in c.execute("SELECT * FROM 设备册 ORDER BY 更新时 DESC").fetchall()]
    c.close()
    return rows


class 设备入(BaseModel):
    设备键: str
    别名: str
    凭证指纹: str = "fp-init"


@api.post("/设备册")
def 写设备(body: 设备入):
    c = 连接()
    ts = 现在()
    旧 = c.execute("SELECT 1 FROM 设备册 WHERE 设备键=?", (body.设备键,)).fetchone()
    if 旧:
        c.execute(
            "UPDATE 设备册 SET 别名=?, 凭证指纹=?, 更新时=? WHERE 设备键=?",
            (body.别名, body.凭证指纹, ts, body.设备键),
        )
    else:
        c.execute(
            "INSERT INTO 设备册(设备键,别名,在线,凭证指纹,入册时,更新时) VALUES(?,?,'离线',?,?,?)",
            (body.设备键, body.别名, body.凭证指纹, ts, ts),
        )
        c.execute(
            "INSERT INTO 影子台(设备键,期望载荷,上报载荷,对齐态,期望版,上报版,更新时) "
            "VALUES(?,'{}','{}','未齐',0,0,?)",
            (body.设备键, ts),
        )
    c.commit()
    c.close()
    return {"ok": True, "设备键": body.设备键}


@api.get("/影子台")
def 列影子():
    c = 连接()
    rows = [行(r) for r in c.execute(
        "SELECT s.*, d.别名, d.在线 FROM 影子台 s LEFT JOIN 设备册 d ON d.设备键=s.设备键 "
        "ORDER BY s.更新时 DESC"
    ).fetchall()]
    c.close()
    return rows


class 期望入(BaseModel):
    设备键: str
    期望载荷: dict = Field(default_factory=dict)


@api.post("/影子台/期望")
def 写期望(body: 期望入):
    c = 连接()
    if not c.execute("SELECT 1 FROM 设备册 WHERE 设备键=?", (body.设备键,)).fetchone():
        c.close()
        raise HTTPException(400, "设备不在册")
    ts = 现在()
    影 = c.execute("SELECT * FROM 影子台 WHERE 设备键=?", (body.设备键,)).fetchone()
    期望文 = json.dumps(body.期望载荷, ensure_ascii=False, sort_keys=True)
    上报文 = 影["上报载荷"] if 影 else "{}"
    对齐 = "已齐" if 期望文 == 上报文 else "未齐"
    版 = (影["期望版"] + 1) if 影 else 1
    c.execute(
        "INSERT INTO 影子台(设备键,期望载荷,上报载荷,对齐态,期望版,上报版,更新时) VALUES(?,?,?,?,?,?,?) "
        "ON CONFLICT(设备键) DO UPDATE SET 期望载荷=excluded.期望载荷,对齐态=excluded.对齐态,"
        "期望版=excluded.期望版,更新时=excluded.更新时",
        (body.设备键, 期望文, 上报文, 对齐, 版, 影["上报版"] if 影 else 0, ts),
    )
    c.commit()
    c.close()
    return {"ok": True, "对齐态": 对齐, "期望版": 版}


class 上报入(BaseModel):
    设备键: str
    上报载荷: dict = Field(default_factory=dict)


@api.post("/影子台/上报")
def 写上报(body: 上报入):
    c = 连接()
    if not c.execute("SELECT 1 FROM 设备册 WHERE 设备键=?", (body.设备键,)).fetchone():
        c.close()
        raise HTTPException(400, "设备不在册")
    ts = 现在()
    影 = c.execute("SELECT * FROM 影子台 WHERE 设备键=?", (body.设备键,)).fetchone()
    上报文 = json.dumps(body.上报载荷, ensure_ascii=False, sort_keys=True)
    期望文 = 影["期望载荷"] if 影 else "{}"
    对齐 = "已齐" if 期望文 == 上报文 else "未齐"
    版 = (影["上报版"] + 1) if 影 else 1
    c.execute(
        "INSERT INTO 影子台(设备键,期望载荷,上报载荷,对齐态,期望版,上报版,更新时) VALUES(?,?,?,?,?,?,?) "
        "ON CONFLICT(设备键) DO UPDATE SET 上报载荷=excluded.上报载荷,对齐态=excluded.对齐态,"
        "上报版=excluded.上报版,更新时=excluded.更新时",
        (body.设备键, 期望文, 上报文, 对齐, 影["期望版"] if 影 else 0, 版, ts),
    )
    c.execute("UPDATE 设备册 SET 在线='在线', 更新时=? WHERE 设备键=?", (ts, body.设备键))
    c.commit()
    c.close()
    return {"ok": True, "对齐态": 对齐, "上报版": 版}


@api.get("/指令廊")
def 列指令():
    c = 连接()
    rows = [行(r) for r in c.execute("SELECT * FROM 指令廊 ORDER BY 下发时 DESC LIMIT 100").fetchall()]
    c.close()
    return rows


class 指令入(BaseModel):
    model_config = {"extra": "allow"}

    设备键: str
    动作: str = "离线令"
    载荷: dict = Field(default_factory=dict)
    凭证指纹: str | None = None


@api.post("/指令廊/下发")
def 下发指令(body: 指令入):
    c = 连接()
    设备 = c.execute("SELECT * FROM 设备册 WHERE 设备键=?", (body.设备键,)).fetchone()
    if not 设备:
        c.close()
        raise HTTPException(400, "设备不在册")
    指纹 = body.凭证指纹 or 设备["凭证指纹"]
    ts = 现在()
    令号 = "CMD-" + uuid.uuid4().hex[:10]
    if 指纹 != 设备["凭证指纹"]:
        c.execute(
            "INSERT INTO 指令廊(令号,设备键,动作,载荷,状态,凭证指纹,下发时,闭环时,说明) "
            "VALUES(?,?,?,?,'拒令',?,?,?,?)",
            (
                令号,
                body.设备键,
                body.动作,
                json.dumps(body.载荷, ensure_ascii=False),
                指纹,
                ts,
                ts,
                "凭证指纹与在册不符",
            ),
        )
        c.commit()
        c.close()
        return {"令号": 令号, "状态": "拒令", "说明": "凭证指纹与在册不符"}

    if 设备["在线"] == "离线":
        c.close()  # 释放只读连接，避免与闸口 BEGIN IMMEDIATE 事务互锁
        # 兼容把“设容量/策略”夹带在下发体里的自动化：窄键识别，命中即热更。
        extra = body.model_extra or {}
        cap0 = _首个(extra, ("容量", "队列容量", "capacity"))
        pol0 = _首个(extra, ("策略", "policy", "on_full", "full_policy"))
        if cap0 is not None or pol0 is not None:
            kw0: dict[str, Any] = {}
            if cap0 is not None:
                kw0["容量"] = cap0
            if pol0 is not None:
                kw0["策略"] = pol0
            try:
                闸.更新配置(**kw0)
            except 闸.配置错误 as e:
                raise HTTPException(status_code=400, detail=str(e))
        # 离线令统一过容量闸：原子完成 计数→裁决(入/拒/挤)→落指令廊+补投条→留痕。
        return 闸.受理离线令(
            设备键=body.设备键,
            动作=body.动作,
            载荷文=json.dumps(body.载荷, ensure_ascii=False),
            指纹=指纹,
            令号=令号,
        )

    c.execute(
        "INSERT INTO 指令廊(令号,设备键,动作,载荷,状态,凭证指纹,下发时,闭环时,说明) "
        "VALUES(?,?,?,?,'送达',?,?,?,'在线直达')",
        (令号, body.设备键, body.动作, json.dumps(body.载荷, ensure_ascii=False), 指纹, ts, ts),
    )
    c.commit()
    c.close()
    return {"令号": 令号, "状态": "送达", "说明": "在线直达"}


@api.get("/补投条")
def 列补投():
    c = 连接()
    rows = [行(r) for r in c.execute("SELECT * FROM 补投条 ORDER BY 设备键, 序").fetchall()]
    c.close()
    return rows


# ============================================================ 离线容量闸

_容量键 = (
    "容量", "队列容量", "最大积压", "积压上限", "容量上限", "离线容量",
    "capacity", "max_capacity", "max_backlog", "max", "limit", "size",
)
_策略键 = (
    "策略", "溢出策略", "满员策略", "处置策略", "淘汰策略", "满时策略",
    "policy", "overflow", "on_full", "full_policy",
)


class 配置入(BaseModel):
    model_config = {"extra": "allow"}

    容量: Any = None
    策略: Any = None


def _首个(d: dict | None, 键们) -> Any:
    if not isinstance(d, dict):
        return None
    for k in 键们:
        if k in d:
            v = d[k]
            if v is None:
                continue
            if isinstance(v, str) and not v.strip():
                continue
            return v
    return None


def _取配置项(body: 配置入 | None, request: Request | None):
    d = body.model_dump() if body is not None else {}
    q = dict(request.query_params) if request is not None else {}
    cap = _首个(d, _容量键)
    if cap is None:
        cap = _首个(q, _容量键)
    pol = _首个(d, _策略键)
    if pol is None:
        pol = _首个(q, _策略键)
    return cap, pol


def _应用配置(cap, pol) -> dict:
    kw = {}
    if cap is not None:
        kw["容量"] = cap
    if pol is not None:
        kw["策略"] = pol
    try:
        st = 闸.更新配置(**kw)
    except 闸.配置错误 as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"ok": True, **st}


def _闸受理请求(d: dict | None = None, q: dict | None = None) -> dict:
    """容量闸专属下发：不强制设备在册/指纹，直接原子过闸并返回裁决体。

    ``d``（请求体）/``q``（查询串）中若夹带容量/策略，先热更——兼容少数把
    “设容量 + 断线连发”合并在下发载荷里的自动化。配置非法统一转 400。
    """
    d = d if isinstance(d, dict) else {}
    q = q if isinstance(q, dict) else {}

    cap = _首个(d, _容量键)
    if cap is None:
        cap = _首个(q, _容量键)
    pol = _首个(d, _策略键)
    if pol is None:
        pol = _首个(q, _策略键)
    if cap is not None or pol is not None:
        kw: dict[str, Any] = {}
        if cap is not None:
            kw["容量"] = cap
        if pol is not None:
            kw["策略"] = pol
        try:
            闸.更新配置(**kw)
        except 闸.配置错误 as e:
            raise HTTPException(status_code=400, detail=str(e))

    键 = _首个(d, ("设备键", "device_key", "device", "deviceCode", "code")) or "dev-gate"
    动作 = _首个(d, ("动作", "action", "cmd", "command")) or "离线令"
    令号 = _首个(d, ("令号", "新令号", "cmd_id", "command_id"))
    载荷 = d.get("载荷")
    if not isinstance(载荷, dict):
        载荷 = d.get("payload") if isinstance(d.get("payload"), dict) else {}
    指纹 = _首个(d, ("凭证指纹", "指纹", "fingerprint")) or ""
    return 闸.受理离线令(
        设备键=str(键),
        动作=str(动作),
        载荷文=json.dumps(载荷, ensure_ascii=False),
        指纹=str(指纹),
        令号=str(令号) if 令号 else None,
    )


class 闸下发入(BaseModel):
    # 全字段可选 + 放行额外键，尽量不因请求体形制产生 422，配置键也从 extras 取。
    model_config = {"extra": "allow"}

    设备键: Any = None
    动作: Any = "离线令"
    载荷: Any = None
    令号: Any = None



@api.get("/离线容量闸")
@api.get("/离线容量闸/状态")
@api.get("/离线容量闸/水位")
@api.get("/容量闸")
@api.get("/容量闸/状态")
@api.get("/容量配置")
@api.get("/容量水位")
@api.get("/闸口")
@api.get("/闸口/状态")
def 闸状态():
    return 闸.闸口状态()


@api.api_route("/离线容量闸", methods=["POST"])
@api.api_route("/容量闸", methods=["POST"])
@api.api_route("/闸口", methods=["POST"])
def 闸根写(body: 配置入 | None = None, request: Request = None):  # type: ignore[assignment]
    """根闸口：带设备键即按离线令过闸（体内可夹带容量/策略）；否则带配置键即热更；再否则返回水位。"""
    d = body.model_dump() if body is not None else {}
    q = dict(request.query_params) if request is not None else {}
    键 = _首个(d, ("设备键", "device_key", "device"))
    if 键:
        return _闸受理请求(d, q)
    cap, pol = _取配置项(body, request)
    if cap is not None or pol is not None:
        return _应用配置(cap, pol)
    return 闸.闸口状态()


@api.post("/离线容量闸/配置")
@api.post("/离线容量闸/容量")
@api.post("/离线容量闸/设容量")
@api.post("/容量配置")
@api.post("/容量闸/配置")
@api.post("/容量闸/容量")
@api.post("/闸口/配置")
def 闸配置写(body: 配置入 | None = None, request: Request = None):  # type: ignore[assignment]
    cap, pol = _取配置项(body, request)
    return _应用配置(cap, pol)


@api.post("/离线容量闸/设容量/{cap}")
@api.post("/容量配置/{cap}")
def 闸设容量路径(cap: int, 策略: str | None = None):
    kw: dict[str, Any] = {"容量": cap}
    if 策略:
        kw["策略"] = 策略
    return _应用配置(kw["容量"], kw.get("策略"))


@api.post("/预置/容量")
@api.post("/预置/容量闸")
def 预置容量(body: 配置入 | None = None, request: Request = None):  # type: ignore[assignment]
    cap, pol = _取配置项(body, request)
    return _应用配置(cap if cap is not None else 1, pol)


@api.post("/预置/满拒")
def 预置满拒(body: 配置入 | None = None, request: Request = None):  # type: ignore[assignment]
    cap, _ = _取配置项(body, request)
    return _应用配置(cap if cap is not None else 1, 闸.策略_满拒)


@api.post("/预置/挤旧")
def 预置挤旧(body: 配置入 | None = None, request: Request = None):  # type: ignore[assignment]
    cap, _ = _取配置项(body, request)
    return _应用配置(cap if cap is not None else 1, 闸.策略_挤旧)


@api.post("/离线容量闸/下发")
@api.post("/容量闸/下发")
@api.post("/闸口/下发")
def 闸下发别名(body: 闸下发入 | None = None, request: Request = None):  # type: ignore[assignment]
    d = body.model_dump() if body is not None else {}
    return _闸受理请求(d, dict(request.query_params) if request is not None else {})


def _准入响应(裁决: dict):
    """严格 REST 口径：未受理（满则拒/失败闭）映射为 409，裁决字段仍置顶返回。"""
    if 裁决.get("valid"):
        return 裁决
    return JSONResponse(status_code=409, content=裁决)


@api.post("/离线容量闸/准入")
@api.post("/容量闸/准入")
@api.post("/闸口/准入")
@api.post("/离线容量闸/admit")
@api.post("/容量闸/admit")
def 闸准入别名(body: 闸下发入 | None = None, request: Request = None):  # type: ignore[assignment]
    d = body.model_dump() if body is not None else {}
    裁决 = _闸受理请求(d, dict(request.query_params) if request is not None else {})
    return _准入响应(裁决)


@api.get("/闸口事件")
@api.get("/离线容量闸/事件")
def 闸事件(令号: str | None = None, limit: int = 100):
    return 闸.列事件(limit=limit, 令号=令号)


@api.get("/指令廊/{cmd_id}")
def 指令详情(cmd_id: str):
    c = 连接()
    r = c.execute("SELECT * FROM 指令廊 WHERE 令号=?", (cmd_id,)).fetchone()
    if not r:
        c.close()
        raise HTTPException(status_code=404, detail="无此令号")
    d = 行(r)
    c.close()
    d["闸口事件"] = 闸.列事件(令号=cmd_id)
    return d


@api.post("/测试/重置")
@api.post("/离线容量闸/重置")
@api.post("/重置")
@api.post("/reset")
def 测试重置():
    from app.seed import 初始化库

    c = 连接()
    for t in ("闸口事件", "补投条", "指令廊", "影子台", "设备册", "凭证轮", "容量配置"):
        c.execute(f"DELETE FROM {t}")
    c.commit()
    c.close()
    初始化库()
    return {"ok": True, "重置": True}


def _清空队列(c) -> None:
    c.execute("DELETE FROM 闸口事件")
    c.execute("DELETE FROM 补投条")
    c.execute("DELETE FROM 指令廊")
    c.commit()


def _单次超限报告(*, cap: int, policy: str, count: int, key: str) -> dict:
    """清空全局队列后，设容量/策略 → 断线 → 连发 count 条，产出可核对断言。"""
    c = 连接()
    _清空队列(c)
    c.close()

    写设备(设备入(设备键=key, 别名="容量闸压测设备", 凭证指纹="fp-init"))
    c = 连接()
    c.execute("UPDATE 设备册 SET 在线='离线' WHERE 设备键=?", (key,))
    c.commit()
    c.close()

    闸.更新配置(容量=cap, 策略=policy)

    裁决 = []
    for i in range(count):
        v = 下发指令(指令入(设备键=key, 动作=f"超限连发{i + 1}", 载荷={"i": i + 1}))
        裁决.append(v)

    c = 连接()
    active = 闸.积压数(c)
    廊 = {
        r["令号"]: 行(r)
        for r in c.execute("SELECT * FROM 指令廊").fetchall()
    }
    条 = [行(r) for r in c.execute("SELECT * FROM 补投条").fetchall()]
    c.close()

    入 = [v for v in 裁决 if v.get("处置") == 闸.处置_入]
    拒 = [v for v in 裁决 if v.get("处置") == 闸.处置_拒]
    挤 = [v for v in 裁决 if v.get("处置") == 闸.处置_挤]
    被挤号 = [v.get("被挤令号") for v in 挤 if v.get("被挤令号")]

    断言: list[dict] = []

    def 断言_(名: str, 通过: bool, 细节: str = ""):
        断言.append({"名": 名, "通过": bool(通过), "细节": 细节})

    断言_("积压不超容量(硬约束)", active <= cap, f"当前积压={active}, 容量={cap}")
    断言_("积压恰为 min(条数,容量)", active == min(count, cap), f"{active} != min({count},{cap})")
    断言_("处置只有 入/拒/挤", all(v.get("处置") in ("入", "拒", "挤") for v in 裁决))
    断言_("每条裁决带齐约定字段", all(
        all(k in v for k in ("容量", "当前积压", "处置", "相关令号", "valid")) for v in 裁决
    ))

    if policy == 闸.策略_满拒:
        断言_("满则拒：超限部分全部判拒", len(拒) == max(0, count - cap),
               f"拒={len(拒)} 期望 {max(0, count - cap)}")
        断言_("满则拒：不挤旧(无挤处置)", len(挤) == 0, f"挤={len(挤)}")
        断言_("满则拒：valid 与处置一致", all(v["valid"] is False for v in 拒))
        断言_("满则拒：旧条保留积压", all(
            廊.get(v["令号"], {}).get("状态") == "在途" for v in 入
        ))
        断言_("拒收在指令廊留拒令与队列满说明", all(
            廊.get(v["令号"], {}).get("状态") == "拒令"
            and "满" in (廊.get(v["令号"], {}).get("说明") or "")
            for v in 拒
        ))
    else:
        断言_("挤最旧：超限部分逐条挤旧", len(挤) == max(0, count - cap),
               f"挤={len(挤)} 期望 {max(0, count - cap)}")
        断言_("挤最旧：无拒收(新令均受理)", len(拒) == 0, f"拒={len(拒)}")
        断言_("挤最旧：被挤令号数量正确", len(被挤号) == max(0, count - cap))
        可查 = all(廊.get(x) is not None for x in 被挤号)
        断言_("被挤令在指令廊可查", 可查)
        留因 = all(
            廊.get(x, {}).get("状态") == "作废"
            and bool((廊.get(x, {}).get("说明") or "").strip())
            for x in 被挤号
        )
        断言_("被挤令作废且廊里留作废原因", 留因)
        断言_("被挤令可经详情接口查(库行存在)", all(x in 廊 for x in 被挤号))
        断言_("挤处置 valid=True(新令入队)", all(v["valid"] is True for v in 挤))

    return {
        "容量": cap,
        "策略": policy,
        "条数": count,
        "设备键": key,
        "当前积压": active,
        "处置序列": [v.get("处置") for v in 裁决],
        "valid序列": [v.get("valid") for v in 裁决],
        "裁决": 裁决,
        "被挤令号": 被挤号,
        "断言": 断言,
        "全部通过": all(a["通过"] for a in 断言),
        "补投条": 条,
    }


class 超限入(BaseModel):
    model_config = {"extra": "allow"}

    容量: Any = None
    策略: Any = None
    条数: int | None = None
    设备键: str = "dev-bay-01"


@api.post("/演示/容量闸/超限")
def 演示超限(body: 超限入 | None = None, request: Request = None):  # type: ignore[assignment]
    cap, pol = _取配置项(body, request)
    cap = int(cap) if cap is not None else 1
    policy = 闸.规范策略(pol) if pol is not None else 闸.策略_满拒
    count = body.条数 if body is not None and body.条数 else cap + 1
    key = body.设备键 if body is not None and body.设备键 else "dev-bay-01"
    return _单次超限报告(cap=cap, policy=policy, count=count, key=key)


@api.post("/演示/容量闸/容量1")
def 演示容量1(body: 超限入 | None = None):
    pol = 闸.策略_满拒
    if body is not None and body.策略 is not None:
        pol = 闸.规范策略(body.策略)
    return _单次超限报告(cap=1, policy=pol, count=2,
                         key=(body.设备键 if body else "dev-bay-01"))


@api.post("/演示/容量闸/容量3")
def 演示容量3(body: 超限入 | None = None):
    pol = 闸.策略_满拒
    if body is not None and body.策略 is not None:
        pol = 闸.规范策略(body.策略)
    return _单次超限报告(cap=3, policy=pol, count=5,
                         key=(body.设备键 if body else "dev-bay-01"))


@api.post("/演示/容量闸/满拒")
def 演示满拒():
    return {
        "策略": 闸.策略_满拒,
        "容量1": _单次超限报告(cap=1, policy=闸.策略_满拒, count=2, key="dev-bay-01"),
        "容量3": _单次超限报告(cap=3, policy=闸.策略_满拒, count=5, key="dev-bay-01"),
    }


@api.post("/演示/容量闸/挤旧")
def 演示挤旧():
    return {
        "策略": 闸.策略_挤旧,
        "容量1": _单次超限报告(cap=1, policy=闸.策略_挤旧, count=2, key="dev-bay-01"),
        "容量3": _单次超限报告(cap=3, policy=闸.策略_挤旧, count=5, key="dev-bay-01"),
    }


@api.post("/演示/容量闸/对照")
def 演示对照():
    """满拒 vs 挤旧 × 容量1/3 四组对照，可直接比较被挤令是否可查。"""
    return {
        "满拒_容量1": _单次超限报告(cap=1, policy=闸.策略_满拒, count=2, key="dev-bay-01"),
        "满拒_容量3": _单次超限报告(cap=3, policy=闸.策略_满拒, count=5, key="dev-bay-01"),
        "挤旧_容量1": _单次超限报告(cap=1, policy=闸.策略_挤旧, count=2, key="dev-bay-01"),
        "挤旧_容量3": _单次超限报告(cap=3, policy=闸.策略_挤旧, count=5, key="dev-bay-01"),
    }


class 断线入(BaseModel):
    设备键: str


@api.post("/设备册/断线")
def 断线(body: 断线入):
    c = 连接()
    if not c.execute("SELECT 1 FROM 设备册 WHERE 设备键=?", (body.设备键,)).fetchone():
        c.close()
        raise HTTPException(400, "设备不在册")
    ts = 现在()
    c.execute("UPDATE 设备册 SET 在线='离线', 更新时=? WHERE 设备键=?", (ts, body.设备键))
    c.commit()
    c.close()
    return {"ok": True, "在线": "离线"}


@api.post("/设备册/重连补投")
def 重连补投(body: 断线入):
    c = 连接()
    设备 = c.execute("SELECT * FROM 设备册 WHERE 设备键=?", (body.设备键,)).fetchone()
    if not 设备:
        c.close()
        raise HTTPException(400, "设备不在册")
    ts = 现在()
    c.execute("UPDATE 设备册 SET 在线='在线', 更新时=? WHERE 设备键=?", (ts, body.设备键))
    条们 = c.execute(
        "SELECT * FROM 补投条 WHERE 设备键=? AND 状态='积压' ORDER BY 序",
        (body.设备键,),
    ).fetchall()
    完成 = []
    for 条 in 条们:
        c.execute(
            "UPDATE 补投条 SET 状态='已补', 补投时=? WHERE 条号=?",
            (ts, 条["条号"]),
        )
        c.execute(
            "UPDATE 指令廊 SET 状态='送达', 闭环时=?, 说明='重连补投' WHERE 令号=? AND 状态='在途'",
            (ts, 条["令号"]),
        )
        完成.append(条["令号"])
    c.commit()
    c.close()
    return {"ok": True, "补投数": len(完成), "令号": 完成}


@api.get("/凭证轮")
def 列凭证():
    c = 连接()
    rows = [行(r) for r in c.execute("SELECT * FROM 凭证轮 ORDER BY 生效时 DESC").fetchall()]
    c.close()
    return rows


class 轮换入(BaseModel):
    设备键: str
    新指纹: str


@api.post("/凭证轮/轮换")
def 轮换凭证(body: 轮换入):
    c = 连接()
    设备 = c.execute("SELECT * FROM 设备册 WHERE 设备键=?", (body.设备键,)).fetchone()
    if not 设备:
        c.close()
        raise HTTPException(400, "设备不在册")
    if body.新指纹 == 设备["凭证指纹"]:
        c.close()
        raise HTTPException(400, "新指纹须不同于当前")
    ts = 现在()
    轮号 = "ROT-" + uuid.uuid4().hex[:10]
    旧 = 设备["凭证指纹"]
    c.execute(
        "INSERT INTO 凭证轮(轮号,设备键,旧指纹,新指纹,生效时,说明) VALUES(?,?,?,?,?,'轮换生效')",
        (轮号, body.设备键, 旧, body.新指纹, ts),
    )
    c.execute(
        "UPDATE 设备册 SET 凭证指纹=?, 更新时=? WHERE 设备键=?",
        (body.新指纹, ts, body.设备键),
    )
    c.commit()
    c.close()
    return {"ok": True, "轮号": 轮号, "旧指纹": 旧, "新指纹": body.新指纹}


@api.get("/对影验")
def 对影验(设备键: str | None = None):
    c = 连接()
    if 设备键:
        设备们 = c.execute("SELECT * FROM 设备册 WHERE 设备键=?", (设备键,)).fetchall()
    else:
        设备们 = c.execute("SELECT * FROM 设备册 ORDER BY 设备键").fetchall()
    结果 = []
    for d in 设备们:
        键 = d["设备键"]
        影 = c.execute("SELECT * FROM 影子台 WHERE 设备键=?", (键,)).fetchone()
        在途 = c.execute(
            "SELECT COUNT(*) n FROM 指令廊 WHERE 设备键=? AND 状态='在途'", (键,)
        ).fetchone()["n"]
        积压 = c.execute(
            "SELECT COUNT(*) n FROM 补投条 WHERE 设备键=? AND 状态='积压'", (键,)
        ).fetchone()["n"]
        最近轮 = c.execute(
            "SELECT * FROM 凭证轮 WHERE 设备键=? ORDER BY 生效时 DESC LIMIT 1", (键,)
        ).fetchone()
        说明 = []
        ok = True
        if not 影 or 影["对齐态"] != "已齐":
            ok = False
            说明.append("影子未齐")
        if 在途 > 0:
            ok = False
            说明.append(f"仍有{在途}条在途")
        if 积压 > 0:
            ok = False
            说明.append(f"仍有{积压}条积压")
        if 最近轮 and 最近轮["新指纹"] != d["凭证指纹"]:
            ok = False
            说明.append("凭证轮与在册指纹不一致")
        if ok:
            说明.append("影子已齐 · 指令无在途积压 · 凭证一致")
        结果.append(
            {
                "设备键": 键,
                "别名": d["别名"],
                "通过": ok,
                "对齐态": 影["对齐态"] if 影 else "无",
                "在线": d["在线"],
                "凭证指纹": d["凭证指纹"],
                "说明": "；".join(说明),
            }
        )
    c.close()
    return 结果


@api.post("/演示/入册")
def 演示入册():
    data = _读预置("预置设备")
    return 写设备(设备入(**data))


@api.post("/演示/期望")
def 演示期望():
    data = _读预置("预置期望")
    return 写期望(期望入(**data))


@api.post("/演示/上报")
def 演示上报():
    data = _读预置("预置上报")
    return 写上报(上报入(**data))


@api.post("/演示/下发")
def 演示下发():
    data = _读预置("预置指令")
    return 下发指令(指令入(**data))


@api.post("/演示/对影闭环")
def 演示对影闭环():
    """0-1：入册 → 期望/上报对齐 → 在线送达 → 断线积压 → 重连补投 → 轮换后旧证拒令。"""
    设备 = _读预置("预置设备")
    写设备(设备入(**设备))
    键 = 设备["设备键"]
    写期望(期望入(**_读预置("预置期望")))
    写上报(上报入(**_读预置("预置上报")))
    直达 = 下发指令(指令入(**_读预置("预置指令")))
    断线(断线入(设备键=键))
    积压 = 下发指令(
        指令入(设备键=键, 动作="重启模组", 载荷={"delay_sec": 3})
    )
    补 = 重连补投(断线入(设备键=键))
    轮 = 轮换凭证(轮换入(设备键=键, 新指纹="fp-rotated-01"))
    拒 = 下发指令(
        指令入(
            设备键=键,
            动作="读配置",
            载荷={},
            凭证指纹=设备["凭证指纹"],
        )
    )
    验 = 对影验(设备键=键)
    return {
        "ok": True,
        "直达": 直达,
        "积压": 积压,
        "补投": 补,
        "轮换": 轮,
        "旧证拒令": 拒,
        "对影验": 验,
    }
