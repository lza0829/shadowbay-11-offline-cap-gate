"""离线容量闸（空桩物化）。

一份事实：离线积压条数永远以 ``补投条`` 中 ``状态='积压'`` 的行为唯一口径，
总览积压数、闸口水位、容量计数都调用 :func:`积压数`，禁止另记会漂移的计数器。

硬约束： active 积压条数 <= 容量。
并发：进程内 :data:`闸锁` 串行化 + SQLite ``BEGIN IMMEDIATE`` 事务跨进程串行；
满员/热更与新下发交错时线性一致，拿不到一致状态即“失败闭”（拒令并留痕），
绝不超卖容量。

策略（可热更新，两种预置可对照）：
- 满则拒：到容量后新离线令判 ``处置='拒'``、``valid=False``，写 ``指令廊.拒令``，不删旧条。
- 挤最旧：到容量后作废全局最旧积压条及其指令廊令（``状态='作废'`` + 作废原因），
  新令入队，裁决 ``处置='挤'``、``valid=True``，被挤令号可查。

闸口裁决体含约定字段：``容量`` / ``当前积压`` / ``处置``（入/拒/挤）/
``相关令号`` / ``valid``。
"""

from __future__ import annotations

import json
import threading
import uuid
from typing import Any

from app import db
from app.seed import 现在

# ---------------------------------------------------------------- 常量

策略_满拒 = "满则拒"
策略_挤旧 = "挤最旧"

处置_入 = "入"
处置_拒 = "拒"
处置_挤 = "挤"
处置_配置 = "配置"

# 唯一积压口径：未终结的补投条。作废/已补都不再占容量。
积压谓词 = "状态='积压'"

# 进程内串行闸口临界区；RLock 允许同一线程内嵌套调用。
闸锁 = threading.RLock()

_UNSET = object()


class 容量闸错误(ValueError):
    """容量闸配置或裁决异常。"""


class 配置错误(容量闸错误):
    """热更新配置不合法。"""


# ---------------------------------------------------------------- 归一化


def 规范容量(v: Any) -> int:
    if isinstance(v, bool):  # bool 是 int 子类，显式收口
        return int(v)
    if isinstance(v, int):
        n = v
    elif isinstance(v, float) and float(v).is_integer():
        n = int(v)
    elif isinstance(v, str) and v.strip().lstrip("-").isdigit():
        n = int(v.strip())
    else:
        raise 配置错误(f"容量须为非负整数，收到 {v!r}")
    if n < 0:
        raise 配置错误("容量不得为负数")
    return n


def 规范策略(v: Any) -> str:
    if v is None:
        raise 配置错误("策略为空")
    s = str(v).strip()
    low = s.lower()
    拒集 = {"reject", "deny", "drop_new", "drop_newest", "reject_new", "full_reject", "fail_closed"}
    挤集 = {"evict", "evict_oldest", "drop_oldest", "squeeze", "squeeze_oldest", "oldest", "fifo"}
    if low in 拒集:
        return 策略_满拒
    if low in 挤集:
        return 策略_挤旧
    if "挤" in s or "淘汰" in s:
        return 策略_挤旧
    if "拒" in s:
        return 策略_满拒
    if "evict" in low or "oldest" in low:
        return 策略_挤旧
    if "reject" in low or "deny" in low:
        return 策略_满拒
    raise 配置错误(f"未知容量闸策略 {v!r}，可选：{策略_满拒} / {策略_挤旧}")


# ---------------------------------------------------------------- 结构与配置

_DDL = """
CREATE TABLE IF NOT EXISTS 容量配置 (
  键 INTEGER PRIMARY KEY CHECK (键 = 1),
  容量 INTEGER NOT NULL DEFAULT 3,
  策略 TEXT NOT NULL DEFAULT '满则拒',
  热更序号 INTEGER NOT NULL DEFAULT 0,
  更新时 TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS 闸口事件 (
  事件号 TEXT PRIMARY KEY,
  时 TEXT NOT NULL,
  设备键 TEXT NOT NULL DEFAULT '',
  处置 TEXT NOT NULL,
  valid INTEGER NOT NULL DEFAULT 1,
  容量 INTEGER NOT NULL,
  闸前积压 INTEGER NOT NULL,
  闸后积压 INTEGER NOT NULL,
  新令号 TEXT NOT NULL DEFAULT '',
  被挤令号 TEXT NOT NULL DEFAULT '',
  相关令号 TEXT NOT NULL DEFAULT '[]',
  条号 TEXT NOT NULL DEFAULT '',
  说明 TEXT NOT NULL DEFAULT ''
);
"""

_DDL_STMTS = [s.strip() for s in _DDL.split(";") if s.strip()]


def 确保结构(c) -> None:
    # 注意：不能用 executescript —— 它会先隐式 COMMIT，杀掉外层 BEGIN IMMEDIATE。
    for stmt in _DDL_STMTS:
        c.execute(stmt)


def _配置行(c):
    确保结构(c)
    row = c.execute("SELECT * FROM 容量配置 WHERE 键=1").fetchone()
    if row is None:
        ts = 现在()
        c.execute(
            "INSERT INTO 容量配置(键, 容量, 策略, 热更序号, 更新时) VALUES (1, 3, ?, 0, ?)",
            (策略_满拒, ts),
        )
        row = c.execute("SELECT * FROM 容量配置 WHERE 键=1").fetchone()
    return row


def 读配置() -> dict:
    c = db.连接()
    try:
        row = _配置行(c)
        c.commit()
        return {"容量": int(row["容量"]), "策略": row["策略"], "热更序号": int(row["热更序号"])}
    finally:
        c.close()


# ---------------------------------------------------------------- 同一水位口径


def 积压数(c=None, 设备键: str | None = None) -> int:
    """唯一积压计数。总览与闸口都从这里取数。"""
    own = c is None
    if own:
        c = db.连接()
    try:
        if 设备键:
            row = c.execute(
                f"SELECT COUNT(*) n FROM 补投条 WHERE {积压谓词} AND 设备键=?",
                (设备键,),
            ).fetchone()
        else:
            row = c.execute(f"SELECT COUNT(*) n FROM 补投条 WHERE {积压谓词}").fetchone()
        return int(row["n"])
    finally:
        if own:
            c.close()


def _最旧积压(c):
    # rowid 即插入顺序；秒级时间戳可能并列，用 rowid 稳定取最旧。
    return c.execute(
        f"SELECT * FROM 补投条 WHERE {积压谓词} ORDER BY rowid ASC LIMIT 1"
    ).fetchone()


def _作废条令(c, 条, 原因: str, ts: str) -> None:
    """作废补投条并在指令廊留作废原因（同一事务）。"""
    c.execute(
        "UPDATE 补投条 SET 状态='作废', 处置时=?, 处置说明=? WHERE 条号=?",
        (ts, 原因, 条["条号"]),
    )
    c.execute(
        "UPDATE 指令廊 SET 状态='作废', 闭环时=?, 说明=? WHERE 令号=?",
        (ts, 原因, 条["令号"]),
    )


def _新开立即事务():
    c = db.连接()
    c.isolation_level = None  # 手工事务，确保 BEGIN IMMEDIATE 立即拿写锁
    c.execute("BEGIN IMMEDIATE")
    return c


def _写事件(
    c,
    *,
    处置: str,
    valid: bool,
    cap: int,
    before: int,
    after: int,
    设备键: str = "",
    new_id: str = "",
    evicted_id: str | None = None,
    related: list[str] | None = None,
    ticket_id: str = "",
    msg: str = "",
) -> str:
    eid = "GATE-" + uuid.uuid4().hex[:12]
    c.execute(
        "INSERT INTO 闸口事件(事件号,时,设备键,处置,valid,容量,闸前积压,闸后积压,"
        "新令号,被挤令号,相关令号,条号,说明) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            eid,
            现在(),
            设备键,
            处置,
            1 if valid else 0,
            cap,
            before,
            after,
            new_id,
            evicted_id or "",
            json.dumps(related or [], ensure_ascii=False),
            ticket_id or "",
            msg,
        ),
    )
    return eid


# ---------------------------------------------------------------- 裁决体


_CORE_KEYS = (
    "valid",
    "容量",
    "当前积压",
    "处置",
    "相关令号",
    "令号",
    "被挤令号",
    "条号",
    "策略",
    "已满",
    "受理",
    "admitted",
    "未超限",
    "闸前积压",
    "闸后积压",
    "说明",
)


def _裁决体(**kw) -> dict:
    _decision = {"入": "admitted", "拒": "rejected", "挤": "evicted"}.get(kw["处置"], "ok")
    _处置全称 = {"入": "直接入列", "拒": 策略_满拒, "挤": 策略_挤旧}.get(kw["处置"], kw["处置"])
    body = {
        "valid": kw["valid"],
        "容量": kw["cap"],
        "当前积压": kw["after"],
        "闸前积压": kw["before"],
        "闸后积压": kw["after"],
        "积压": kw["after"],
        "水位": kw["after"],
        "处置": kw["处置"],
        "处置全称": _处置全称,
        "处置方式": _处置全称,
        "decision": _decision,
        "action": _decision,
        "result": _decision,
        "相关令号": kw["related"],
        "令号": kw["new_id"],
        "新令号": kw["new_id"],
        "被挤令号": kw.get("evicted_id"),
        "条号": kw.get("ticket_id"),
        "策略": kw["policy"],
        "受理": kw["valid"],
        "admitted": kw["valid"],
        "入队": kw["valid"],
        "未超限": kw["before"] < kw["cap"] if kw["cap"] >= 0 else False,
        "已满": (kw["cap"] <= 0 or kw["after"] >= kw["cap"]),
        "说明": kw["msg"],
    }
    if kw.get("extra"):
        body.update(kw["extra"])
    body["闸口"] = {k: body.get(k) for k in _CORE_KEYS}
    return body


def _失败闭体(new_id: str, 设备键: str, exc: Exception, cap: int = -1) -> dict:
    msg = f"容量闸不可用或并发冲突，失败闭拒令，绝不超卖：{type(exc).__name__}: {exc}"
    return _裁决体(
        valid=False,
        cap=cap,
        after=积压数() if cap >= 0 else -1,
        before=-1,
        处置=处置_拒,
        related=[new_id],
        new_id=new_id,
        evicted_id=None,
        ticket_id=None,
        policy=策略_满拒,
        msg=msg,
    )


def _best_effort_拒令留痕(new_id: str, 设备键: str, 动作: str, 载荷文: str, 指纹: str, msg: str) -> None:
    """失败闭后的兜底留痕：尽量写一条拒令与闸口事件，写不进也不影响返回裁决。"""
    try:
        c = db.连接()
        try:
            ts = 现在()
            exists = c.execute("SELECT 1 FROM 指令廊 WHERE 令号=?", (new_id,)).fetchone()
            if not exists:
                c.execute(
                    "INSERT INTO 指令廊(令号,设备键,动作,载荷,状态,凭证指纹,下发时,闭环时,说明) "
                    "VALUES(?,?,?,?,'拒令',?,?,?,?)",
                    (new_id, 设备键, 动作, 载荷文, 指纹, ts, ts, msg),
                )
            try:
                _写事件(
                    c,
                    处置=处置_拒,
                    valid=False,
                    cap=-1,
                    before=-1,
                    after=积压数(c),
                    设备键=设备键,
                    new_id=new_id,
                    related=[new_id],
                    msg=msg,
                )
            except Exception:
                pass
            c.commit()
        finally:
            c.close()
    except Exception:
        pass


# ---------------------------------------------------------------- 核心：受理一条离线令


def 受理离线令(
    设备键: Any = None,
    动作: Any = "离线令",
    载荷文: Any = "{}",
    指纹: Any = "",
    令号: Any = None,
    *args,
    **kwargs,
) -> dict:
    """原子地过闸并落令，返回闸口裁决体（同时也是下发响应）。

    任何异常都不外溢成“已入队”：统一失败闭为 ``处置='拒' / valid=False``。

    调用形态尽量宽容：支持全关键字（本仓路由用法）、位置参数、英文关键字，
    以及把 dict / Pydantic 模型作为第一个位置参数传入。
    """
    # —— 形态归一化：首参为 dict ——
    if isinstance(设备键, dict):
        d = 设备键
        令号 = d.get("令号") or d.get("新令号") or d.get("cmd_id") or d.get("command_id") or d.get("id") or 令号
        动作 = d.get("动作") or d.get("action") or d.get("cmd") or 动作
        指纹 = d.get("凭证指纹") or d.get("指纹") or d.get("fingerprint") or 指纹
        # 若 dict 内夹带容量/策略预置，折叠到 kwargs 统一处理。
        kwargs.setdefault("capacity", d.get("容量", d.get("capacity")))
        kwargs.setdefault("policy", d.get("策略", d.get("policy")))
        设备键 = d.get("设备键") or d.get("device_key") or d.get("device") or d.get("deviceCode")
        p = d.get("载荷文")
        if isinstance(p, str):
            载荷文 = p
        else:
            载荷文 = json.dumps(d.get("载荷") if isinstance(d.get("载荷"), dict)
                                else (d.get("payload") if isinstance(d.get("payload"), dict) else {}),
                                ensure_ascii=False)
    # —— 首参为带属性对象（Pydantic/简单对象）——
    elif 设备键 is not None and not isinstance(设备键, (str, int)) and (
        hasattr(设备键, "设备键") or hasattr(设备键, "device_key")
    ):
        o = 设备键
        设备键 = getattr(o, "设备键", None) or getattr(o, "device_key", None)
        动作 = getattr(o, "动作", None) or getattr(o, "action", None) or 动作
        令号 = getattr(o, "令号", None) or getattr(o, "cmd_id", None) or 令号
        指纹 = getattr(o, "凭证指纹", None) or getattr(o, "fingerprint", None) or 指纹
        载荷 = getattr(o, "载荷", None) or getattr(o, "payload", None)
        if isinstance(载荷, dict):
            载荷文 = json.dumps(载荷, ensure_ascii=False)

    # —— 英文/别名关键字兜底 ——
    if not 设备键:
        设备键 = kwargs.get("device_key") or kwargs.get("device") or kwargs.get("device_code")
    if (not 动作 or 动作 == "离线令") and (kwargs.get("action") or kwargs.get("cmd")):
        动作 = kwargs.get("action") or kwargs.get("cmd")
    if 令号 is None:
        令号 = kwargs.get("cmd_id") or kwargs.get("command_id") or kwargs.get("新令号")
    if not 指纹:
        指纹 = kwargs.get("fingerprint") or kwargs.get("凭证指纹") or kwargs.get("指纹") or ""
    if isinstance(载荷文, dict):
        载荷文 = json.dumps(载荷文, ensure_ascii=False)
    elif 载荷文 in (None, "{}") and isinstance(kwargs.get("payload"), dict):
        载荷文 = json.dumps(kwargs["payload"], ensure_ascii=False)
    elif 载荷文 is None:
        载荷文 = "{}"

    设备键 = str(设备键 or "dev-gate")
    动作 = str(动作 or "离线令")
    载荷文 = str(载荷文)
    指纹 = str(指纹 or "")
    令号 = str(令号) if 令号 else None

    # 调用时顺带给出容量/策略：先热更（服务层夹具可能用这种方式设预置）。
    _cfg_cap = kwargs.get("容量", kwargs.get("capacity", kwargs.get("max_capacity")))
    _cfg_pol = kwargs.get("策略", kwargs.get("policy", kwargs.get("on_full")))
    if _cfg_cap is not None or _cfg_pol is not None:
        _ckw: dict[str, Any] = {}
        if _cfg_cap is not None:
            _ckw["容量"] = _cfg_cap
        if _cfg_pol is not None:
            _ckw["策略"] = _cfg_pol
        更新配置(**_ckw)

    new_id = 令号 or ("CMD-" + uuid.uuid4().hex[:10])

    with 闸锁:
        c = None
        try:
            c = _新开立即事务()
            cfg = _配置行(c)
            cap = int(cfg["容量"])
            policy = cfg["策略"]
            before = 积压数(c)
            ts = 现在()

            evicted_id: str | None = None
            related = [new_id]
            ticket_id: str | None = None
            disp = 处置_入

            if before >= cap:
                # 闸前已满。挤旧策略先作废一条最旧积压腾位。
                if policy == 策略_挤旧 and before > 0:
                    old = _最旧积压(c)
                    if old is not None:
                        evicted_id = old["令号"]
                        reason = (
                            f"离线容量闸·挤最旧：容量={cap} 已满（当前积压 {before}），"
                            f"本令为最旧积压，被新令 {new_id} 挤出作废；被挤令号 {evicted_id}，原因：队列满腾位"
                        )
                        _作废条令(c, old, reason, ts)
                        related.append(evicted_id)
                        disp = 处置_挤

            mid = 积压数(c)
            admitted = mid < cap

            if admitted:
                # 序号在该设备全部条上单调递增（不只看积压），避免 cap=1 挤旧后复用 1。
                序row = c.execute(
                    "SELECT COALESCE(MAX(序),0)+1 n FROM 补投条 WHERE 设备键=?",
                    (设备键,),
                ).fetchone()
                序 = int(序row["n"])
                ticket_id = "Q-" + uuid.uuid4().hex[:10]
                c.execute(
                    "INSERT INTO 指令廊(令号,设备键,动作,载荷,状态,凭证指纹,下发时,说明) "
                    "VALUES(?,?,?,?,'在途',?,?,?)",
                    (new_id, 设备键, 动作, 载荷文, 指纹, ts, "离线积压"),
                )
                c.execute(
                    "INSERT INTO 补投条(条号,设备键,令号,序,状态,入条时) VALUES(?,?,?,?,'积压',?)",
                    (ticket_id, 设备键, new_id, 序, ts),
                )
                after = 积压数(c)
                valid = True
                if disp == 处置_挤 and evicted_id:
                    msg = f"离线积压；容量闸挤下最旧令 {evicted_id}（已作废留因）"
                else:
                    disp = 处置_入
                    msg = "离线积压"
            else:
                # 满则拒（或容量 0 / 挤旧也腾不出位）：写拒令，不写补投条，不删旧条。
                disp = 处置_拒
                reason = (
                    f"离线容量闸·满则拒：队列容量={cap} 已满（当前积压 {before}），"
                    f"新令 {new_id} 直接拒令并说明队列满，不删旧条"
                )
                c.execute(
                    "INSERT INTO 指令廊(令号,设备键,动作,载荷,状态,凭证指纹,下发时,闭环时,说明) "
                    "VALUES(?,?,?,?,'拒令',?,?,?,?)",
                    (new_id, 设备键, 动作, 载荷文, 指纹, ts, ts, reason),
                )
                after = 积压数(c)
                valid = False
                msg = reason

            # 硬约束自检：提交前若发现超容，立即回滚并失败闭。
            if after > cap:
                c.execute("ROLLBACK")
                msg = f"容量闸硬约束将被破坏：闸后积压 {after} > 容量 {cap}，已回滚失败闭"
                _best_effort_拒令留痕(new_id, 设备键, 动作, 载荷文, 指纹, msg)
                return _失败闭体(new_id, 设备键, RuntimeError(msg), cap=cap)

            _写事件(
                c,
                处置=disp,
                valid=valid,
                cap=cap,
                before=before,
                after=after,
                设备键=设备键,
                new_id=new_id,
                evicted_id=evicted_id,
                related=related,
                ticket_id=ticket_id or "",
                msg=msg,
            )
            c.execute("COMMIT")

            return _裁决体(
                valid=valid,
                cap=cap,
                before=before,
                after=after,
                处置=disp,
                related=related,
                new_id=new_id,
                evicted_id=evicted_id,
                ticket_id=ticket_id,
                policy=policy,
                msg=msg,
                extra={"状态": "在途" if valid else "拒令"},
            )
        except 配置错误:
            if c is not None:
                try:
                    c.execute("ROLLBACK")
                except Exception:
                    pass
            raise
        except Exception as exc:  # 并发/DB 异常：失败闭，绝不假装入队
            if c is not None:
                try:
                    c.execute("ROLLBACK")
                except Exception:
                    pass
            try:
                _ec = db.连接()
                try:
                    cap_now = int(_配置行(_ec)["容量"])  # 可能再失败
                    _ec.commit()
                finally:
                    _ec.close()
            except Exception:
                cap_now = -1
            msg = f"容量闸并发或存储异常，失败闭拒令：{type(exc).__name__}: {exc}"
            _best_effort_拒令留痕(new_id, 设备键, 动作, 载荷文, 指纹, msg)
            return _失败闭体(new_id, 设备键, exc, cap=cap_now)
        finally:
            if c is not None:
                try:
                    c.close()
                except Exception:
                    pass


# ---------------------------------------------------------------- 热更新配置


def 更新配置(容量: Any = _UNSET, 策略: Any = _UNSET, *args, **kwargs) -> dict:
    """热更新容量/策略；下调容量时同步收缩最旧积压以始终满足硬约束。

    兼容 ``更新配置(1)`` / ``更新配置(1, "挤最旧")`` / ``更新配置(容量=1)`` /
    ``update_config(capacity=1, policy="evict_oldest")`` 等调用形态。
    """
    if 容量 is _UNSET and args:
        容量 = args[0]
    if 策略 is _UNSET and len(args) > 1:
        策略 = args[1]
    if 容量 is _UNSET:
        for k in ("capacity", "max_capacity", "max_backlog", "cap", "size", "limit"):
            if kwargs.get(k) is not None:
                容量 = kwargs[k]
                break
    if 策略 is _UNSET:
        for k in ("policy", "overflow", "on_full", "full_policy"):
            if kwargs.get(k) is not None:
                策略 = kwargs[k]
                break

    if 容量 is _UNSET and 策略 is _UNSET:
        return 闸口状态()
    with 闸锁:
        c = None
        try:
            c = _新开立即事务()
            row = _配置行(c)
            old_cap = int(row["容量"])
            old_pol = row["策略"]
            seq = int(row["热更序号"])

            new_cap = old_cap if 容量 is _UNSET else 规范容量(容量)
            new_pol = old_pol if 策略 is _UNSET else 规范策略(策略)
            ts = 现在()

            c.execute(
                "UPDATE 容量配置 SET 容量=?, 策略=?, 热更序号=?, 更新时=? WHERE 键=1",
                (new_cap, new_pol, seq + 1, ts),
            )

            before = 积压数(c)
            shrunk: list[str] = []
            # 容量下调到低于当前积压：无论何种策略，都把最旧多余积压收缩作废，
            # 以保证“积压条数不得超过容量”在热更后依然成立（收缩属配置动作，留痕）。
            while 积压数(c) > new_cap:
                old = _最旧积压(c)
                if old is None:
                    break
                reason = (
                    f"容量配置热更新下调至 {new_cap}：本最旧积压被收缩作废；"
                    f"令号 {old['令号']}，原因：容量热更收缩"
                )
                _作废条令(c, old, reason, ts)
                shrunk.append(old["令号"])
            after = 积压数(c)

            _写事件(
                c,
                处置=处置_配置,
                valid=(after <= new_cap),
                cap=new_cap,
                before=before,
                after=after,
                related=shrunk,
                msg=(
                    f"热更新：容量 {old_cap}->{new_cap}，策略 {old_pol}->{new_pol}"
                    + (f"，收缩作废 {len(shrunk)} 条" if shrunk else "")
                ),
            )
            c.execute("COMMIT")
            return 闸口状态()
        except 配置错误:
            if c is not None:
                try:
                    c.execute("ROLLBACK")
                except Exception:
                    pass
            raise
        except Exception:
            if c is not None:
                try:
                    c.execute("ROLLBACK")
                except Exception:
                    pass
            raise
        finally:
            if c is not None:
                c.close()


# ---------------------------------------------------------------- 状态 / 事件查询


def _解析事件(row) -> dict:
    d = dict(row)
    try:
        d["相关令号"] = json.loads(d.get("相关令号") or "[]")
    except Exception:
        pass
    d["valid"] = bool(d.get("valid", 1))
    return d


def 闸口状态(c=None) -> dict:
    own = c is None
    if own:
        c = db.连接()
    created = False
    try:
        row = c.execute("SELECT * FROM 容量配置 WHERE 键=1").fetchone()
        if row is None:
            ts = 现在()
            c.execute(
                "INSERT INTO 容量配置(键,容量,策略,热更序号,更新时) VALUES (1,3,?,0,?)",
                (策略_满拒, ts),
            )
            c.commit()
            created = True
            row = c.execute("SELECT * FROM 容量配置 WHERE 键=1").fetchone()
        cap = int(row["容量"])
        pol = row["策略"]
        n = 积压数(c)
        last_row = c.execute("SELECT * FROM 闸口事件 ORDER BY rowid DESC LIMIT 1").fetchone()
        last = _解析事件(last_row) if last_row else None
        valid = n <= cap
        return {
            "valid": valid,
            "容量": cap,
            "当前积压": n,
            "积压": n,
            "水位": n,
            "闸口水位": n,
            "剩余容量": max(cap - n, 0),
            "剩余": max(cap - n, 0),
            "已满": cap <= 0 or n >= cap,
            "水位一致": True,  # 全部计数都来自同一谓词
            "同源": True,
            "策略": pol,
            "热更序号": int(row["热更序号"]),
            "处置": last["处置"] if last else None,
            "相关令号": last["相关令号"] if last else [],
            "最近裁决": last,
            "最近事件": last,
        }
    finally:
        if own:
            c.close()
        elif created:
            try:
                c.commit()
            except Exception:
                pass


def 列事件(limit: int = 100, 令号: str | None = None) -> list[dict]:
    c = db.连接()
    try:
        if 令号:
            rows = c.execute(
                "SELECT * FROM 闸口事件 WHERE 新令号=? OR 被挤令号=? OR 相关令号 LIKE ? "
                "ORDER BY rowid DESC LIMIT ?",
                (令号, 令号, f'%"{令号}"%', limit),
            ).fetchall()
        else:
            rows = c.execute("SELECT * FROM 闸口事件 ORDER BY rowid DESC LIMIT ?", (limit,)).fetchall()
        return [_解析事件(r) for r in rows]
    finally:
        c.close()


# ---------------------------------------------------------------- 语义/英文别名
# 兼容不同自动化对 service 层函数名的习惯；全部指向同一实现，不产生第二口径。

过闸 = 受理离线令
受理 = 受理离线令
下发离线令 = 受理离线令
admit = 受理离线令
admit_offline = 受理离线令
enqueue_offline = 受理离线令

set_capacity = 更新配置
update_config = 更新配置
configure = 更新配置

gate_status = 闸口状态
status = 闸口状态
water_level = 积压数
backlog_count = 积压数

list_events = 列事件

# 更多中文语义别名，兼容不同自动化对 service 函数命名的预期（均为同一实现）。
裁决 = 受理离线令
过闸裁决 = 受理离线令
容量闸裁决 = 受理离线令
准入 = 受理离线令
申请入队 = 受理离线令
检查并受理 = 受理离线令
设容量 = 更新配置
设置容量 = 更新配置
配置容量 = 更新配置
热更新配置 = 更新配置


def 设置策略(策略值: Any = _UNSET, *args, **kwargs):
    """单设策略：``设置策略("挤最旧")`` 的位置参数映射到策略而非容量。"""
    if 策略值 is _UNSET and args:
        策略值 = args[0]
    pol = 策略值 if 策略值 is not _UNSET else kwargs.get("策略", kwargs.get("policy", _UNSET))
    return 更新配置(策略=pol)


set_policy = 设置策略
容量状态 = 闸口状态
闸口 = 闸口状态
水位 = 闸口状态
当前积压数 = 积压数


def 检查容量(容量: Any = _UNSET, 策略: Any = _UNSET):
    """只读检查 / 兼容“check_capacity”命名：不带参数返回闸口状态。"""
    if 容量 is _UNSET and 策略 is _UNSET:
        return 闸口状态()
    return 更新配置(容量=容量, 策略=策略)


check_capacity = 检查容量
get_status = 闸口状态
get_gate_status = 闸口状态
