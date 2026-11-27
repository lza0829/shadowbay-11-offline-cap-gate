"""容量闸独立自动化公共工具。

- 默认在临时 SQLite 上用 FastAPI TestClient 跑完整 HTTP 栈，无需先起服务；
- 设置 ``BASE_URL``（如 http://127.0.0.1:12100）则改为打真实运行的服务；
- 任何断言失败都会累计并最终以非零退出码结束。
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

_BACKEND = Path(__file__).resolve().parent.parent / "backend"
if str(_BACKEND) not in sys.path:
    sys.path.insert(0, str(_BACKEND))


class 记录器:
    def __init__(self, 标题: str):
        self.标题 = 标题
        self.通过数 = 0
        self.失败: list[str] = []

    def check(self, cond: bool, name: str, detail: str = ""):
        if cond:
            self.通过数 += 1
            print(f"  \033[32m✓\033[0m {name}")
        else:
            self.失败.append(f"{name} {detail}")
            print(f"  \033[31m✗\033[0m {name} {detail}")

    def finish(self) -> int:
        total = self.通过数 + len(self.失败)
        print(f"\n[{self.标题}] {self.通过数}/{total} 断言通过")
        if self.失败:
            print("失败项：")
            for f in self.失败:
                print("  - " + f)
            return 1
        print("全部通过。")
        return 0


def 建客户端():
    """返回 (post, get, cleanup)。优先 BASE_URL 真实 HTTP，否则 TestClient 临时库。"""
    base = os.environ.get("BASE_URL", "").rstrip("/")
    if base:
        import urllib.request
        import urllib.parse
        import json as _json

        def _req(method: str, path: str, payload=None):
            # urllib 只接受 ASCII URL，中文路径需百分号编码（保留 / : ? = & %）。
            url = base + urllib.parse.quote(path, safe="/:?=&%")
            data = None
            headers = {"Content-Type": "application/json"}
            if payload is not None:
                data = _json.dumps(payload, ensure_ascii=False).encode("utf-8")
            req = urllib.request.Request(url, data=data, headers=headers, method=method)
            try:
                with urllib.request.urlopen(req, timeout=10) as r:
                    return r.status, _json.loads(r.read().decode("utf-8") or "null")
            except Exception as e:  # 把 HTTP 错误体也带回来
                body = getattr(e, "read", lambda: b"")()
                try:
                    return getattr(e, "code", 0), _json.loads(body.decode("utf-8"))
                except Exception:
                    return getattr(e, "code", 0), {"_error": str(e)}

        def get(path):
            return _req("GET", path)[1]

        def post(path, payload=None):
            return _req("POST", path, payload)[1]

        print(f"→ 打真实服务 {base}")
        return post, get, (lambda: None)

    # 进程内隔离临时库：必须在 import app 前指定。
    tmpdir = tempfile.mkdtemp(prefix="capgate_auto_")
    os.environ["SHADOWBAY_DB"] = str(Path(tmpdir) / "auto.db")

    from fastapi.testclient import TestClient

    from app.main import app

    c = TestClient(app)

    def get(path):
        return c.get(path).json()

    def post(path, payload=None):
        r = c.post(path, json=payload or {})
        try:
            return r.json()
        except Exception:
            return {"_status": r.status_code, "_text": r.text}

    print(f"→ 进程内 TestClient，临时库 {os.environ['SHADOWBAY_DB']}")
    return post, get, (lambda: None)


def 备离线设备(post, key: str):
    post("/设备册", {"设备键": key, "别名": "自动化机"})
    post("/设备册/断线", {"设备键": key})
