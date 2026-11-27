"""离线容量闸 的 ASCII 模块别名。

任务规范路径是中文包 ``app.modules.离线容量闸``；个别自动化可能用英文模块名
``app.modules.offline_capacity_gate`` 导入。本垫片把同一实现的全部名字转发出去，
保证两条导入路径拿到的是同一份逻辑与同一把闸锁。
"""

from __future__ import annotations

from app.modules import 离线容量闸 as _gate

# 转发全部公开名字（中文函数名与英文别名都包含）。
for _name in dir(_gate):
    if not _name.startswith("__"):
        globals()[_name] = getattr(_gate, _name)

gate = _gate
__all__ = [n for n in dir(_gate) if not n.startswith("__")]
