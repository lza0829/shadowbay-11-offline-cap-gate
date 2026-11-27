from datetime import datetime, timezone

from app.db import 连接

STUBS = [
    "影子冲突仲裁",
    "指令幂等键",
    "在途超时作废",
    "补投序缺口",
    "凭证宽限期",
    "期望版本钉",
    "上报晚到",
    "多端共册",
    "网关代理转发",
    "指令优先级插队",
    "离线容量闸",
    "影子部分对齐",
    "轮换双持窗",
    "补投失败隔离",
    "设备吊销涟漪",
    "遥测旁路",
    "指令回执分叉",
    "期望回滚",
    "指纹吊销清单",
    "边缘缓冲溢出",
]

# 已在本快照物化的空桩：初始化时标记为“已实”，其余仍为空桩。
已实现 = {"离线容量闸": "已实"}

建表 = """
CREATE TABLE IF NOT EXISTS 设备册 (
  设备键 TEXT PRIMARY KEY,
  别名 TEXT NOT NULL,
  在线 TEXT NOT NULL DEFAULT '离线',
  凭证指纹 TEXT NOT NULL,
  入册时 TEXT NOT NULL,
  更新时 TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS 影子台 (
  设备键 TEXT PRIMARY KEY,
  期望载荷 TEXT NOT NULL DEFAULT '{}',
  上报载荷 TEXT NOT NULL DEFAULT '{}',
  对齐态 TEXT NOT NULL DEFAULT '未齐',
  期望版 INTEGER NOT NULL DEFAULT 0,
  上报版 INTEGER NOT NULL DEFAULT 0,
  更新时 TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS 指令廊 (
  令号 TEXT PRIMARY KEY,
  设备键 TEXT NOT NULL,
  动作 TEXT NOT NULL,
  载荷 TEXT NOT NULL DEFAULT '{}',
  状态 TEXT NOT NULL DEFAULT '在途',
  凭证指纹 TEXT NOT NULL DEFAULT '',
  下发时 TEXT NOT NULL,
  闭环时 TEXT NOT NULL DEFAULT '',
  说明 TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS 补投条 (
  条号 TEXT PRIMARY KEY,
  设备键 TEXT NOT NULL,
  令号 TEXT NOT NULL,
  序 INTEGER NOT NULL,
  状态 TEXT NOT NULL DEFAULT '积压',
  入条时 TEXT NOT NULL,
  补投时 TEXT NOT NULL DEFAULT '',
  处置时 TEXT NOT NULL DEFAULT '',
  处置说明 TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS 凭证轮 (
  轮号 TEXT PRIMARY KEY,
  设备键 TEXT NOT NULL,
  旧指纹 TEXT NOT NULL,
  新指纹 TEXT NOT NULL,
  生效时 TEXT NOT NULL,
  说明 TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS 空桩 (
  名 TEXT PRIMARY KEY,
  状态 TEXT NOT NULL DEFAULT '空桩'
);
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
CREATE INDEX IF NOT EXISTS idx_补投条_状态 ON 补投条(状态);
CREATE INDEX IF NOT EXISTS idx_闸口事件_时 ON 闸口事件(时);
"""

# 旧库补列（幂等）：补投条的处置留痕。
_补列 = [
    ("补投条", "处置时", "TEXT NOT NULL DEFAULT ''"),
    ("补投条", "处置说明", "TEXT NOT NULL DEFAULT ''"),
]


def 现在() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _迁移(c) -> None:
    for 表, 列, 型 in _补列:
        有 = c.execute(f"PRAGMA table_info({表})").fetchall()
        列名 = {r["name"] for r in 有}
        if 列 not in 列名:
            c.execute(f"ALTER TABLE {表} ADD COLUMN {列} {型}")


def 初始化库() -> None:
    c = 连接()
    try:
        c.executescript(建表)
        _迁移(c)
        c.execute("DELETE FROM 空桩")
        c.executemany(
            "INSERT INTO 空桩(名, 状态) VALUES (?, ?)",
            [(s, 已实现.get(s, "空桩")) for s in STUBS],
        )
        ts = 现在()
        行 = c.execute("SELECT 键 FROM 容量配置 WHERE 键=1").fetchone()
        if not 行:
            c.execute(
                "INSERT INTO 容量配置(键, 容量, 策略, 热更序号, 更新时) VALUES (1, 3, '满则拒', 0, ?)",
                (ts,),
            )
        c.commit()
    finally:
        c.close()


# 英文别名，兼容 init_db() 风格的测试夹具。
init_db = 初始化库
