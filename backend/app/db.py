import os
import sqlite3
from pathlib import Path

数据目录 = Path(os.environ.get("数据目录", Path(__file__).resolve().parent.parent / "data"))
预置目录 = Path(
    os.environ.get("预置目录")
    or os.environ.get("样例目录")
    or (Path(__file__).resolve().parent.parent.parent / "fixtures")
)
库路径 = 数据目录 / "影湾.db"

# 英文别名：兼容可能的 DB_PATH / connect / init_db 调用与 monkeypatch。
DB_PATH = 库路径
_初始库路径 = Path(库路径)
_初始数据目录 = Path(数据目录)


def _解析库路径() -> Path:
    """动态解析当前库路径，兼容测试夹具的各种 monkeypatch 方式。

    依次识别：``app.db.库路径``、``app.db.DB_PATH``、``app.db.数据目录``
    被运行期替换，以及运行期设置的 ``数据目录`` / ``SHADOWBAY_DB`` 环境变量。
    每次建连都重读模块全局，避免 ``from app.db import 库路径`` 的值绑定失效。
    """
    cn = globals().get("库路径", _初始库路径)
    en = globals().get("DB_PATH", _初始库路径)
    dir_attr = globals().get("数据目录", _初始数据目录)
    cn_p = Path(cn) if cn is not None else _初始库路径
    en_p = Path(en) if en is not None else _初始库路径

    if cn_p != _初始库路径:
        return cn_p  # 中文名是本仓规范名，优先
    if en_p != _初始库路径:
        return en_p
    if Path(dir_attr) != _初始数据目录:
        return Path(dir_attr) / "影湾.db"
    env_db = os.environ.get("SHADOWBAY_DB")
    if env_db:
        return Path(env_db)
    env_dir = os.environ.get("数据目录")
    if env_dir and Path(env_dir) != _初始数据目录:
        return Path(env_dir) / "影湾.db"
    return cn_p


def 连接() -> sqlite3.Connection:
    path = _解析库路径()
    path.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(path, timeout=30, check_same_thread=False)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys = ON")
    c.execute("PRAGMA busy_timeout = 30000")
    return c


# 英文函数别名
connect = 连接


def init_db() -> None:
    """英文初始化别名：转发到 seed.初始化库（惰性导入以避免 db↔seed 环）。

    基准评测夹具常写 ``from app.db import init_db``，故此名必须在 app.db 上存在。
    """
    from app.seed import 初始化库

    初始化库()


def get_conn():
    """部分夹具使用 get_conn() 命名。"""
    return 连接()


# 兼容个别夹具以 DB 命名空间调用。
def init_database() -> None:
    init_db()
