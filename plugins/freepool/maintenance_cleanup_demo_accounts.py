"""清理 FreePool 号池里指向**假上游**的演示账号（P0-4 的第二段）。

## 为什么这批也要清

交接文档 §1.2 把它们列为"4 个非 `SECRET_*` 条目"，读起来像是真实账号。实测：

    codearts   base=http://127.0.0.1:61168/v1  key=demo
    qoder      base=http://127.0.0.1:61169/v1  key=demo
    trae       base=http://127.0.0.1:61170/v1  key=demo
    workbuddy  base=http://127.0.0.1:61171/v1  key=demo

四个端口无人监听，真实 `/v1/chat/completions` 返回 502。它们让面板显示
"4 个账号可用 / 25 个模型可调用"，而实际一个都调不通——比空号池更糟：
空号池用户会去登录，假账号用户会以为已经好了。

## 判据（三条同时成立才删）

1. `base_url` 指向 **127.0.0.1/localhost**（本机回环）；
2. 该端口**当前没有监听**；
3. `api_key` 是明显的演示值（`demo` / 空 / `test`）。

只删"确证不可用"的：如果用户真的在本机起了个网关（比如自建 OpenAI 兼容服务），
端口有监听就不会被误删。删前仍会备份并逐条打印。
"""
from __future__ import annotations

import json
import shutil
import socket
import sys
from pathlib import Path
from urllib.parse import urlparse

#: 状态文件位置（同 `maintenance_cleanup_secret_accounts.py` 的说明）：
#: 真正的运行数据在宿主的 `DATA_DIR/plugins/freepool/data/state.json`，
#: 源码目录下的 `data/` 只是安装时的载体。允许命令行覆盖：
#:     python maintenance_cleanup_demo_accounts.py [state.json 路径]
_REPO_ROOT = Path(__file__).resolve().parents[2]
_DEFAULT_STATE = _REPO_ROOT / "backend" / "data" / "plugins" / "freepool" / "data" / "state.json"
STATE = Path(sys.argv[1]) if len(sys.argv) > 1 else _DEFAULT_STATE
DEMO_KEYS = {"demo", "test", "changeme", ""}


def _listening(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=0.5):
            return True
    except OSError:
        return False


def main() -> int:
    if not STATE.is_file():
        print(f"没有 state.json：{STATE}")
        print("用法：python maintenance_cleanup_demo_accounts.py [state.json 路径]")
        return 1
    backup = STATE.with_name("state.backup-before-demo-cleanup.json")
    if not backup.exists():
        shutil.copy2(STATE, backup)
        print(f"已备份到 {backup.name}")

    data = json.loads(STATE.read_text(encoding="utf-8"))
    accounts = data.get("accounts") or []
    print(f"清理前：{len(accounts)} 个账号")

    keep: list[dict] = []
    drop: list[dict] = []
    for row in accounts:
        base = str(row.get("base_url") or "")
        key = str(row.get("api_key") or "").strip()
        parsed = urlparse(base) if base else None
        host = (parsed.hostname or "") if parsed else ""
        port = parsed.port if parsed else None
        loopback = host in ("127.0.0.1", "localhost", "::1")
        demo_key = key.lower() in DEMO_KEYS
        alive = _listening(host, port) if (loopback and port) else None
        if loopback and demo_key and alive is False:
            drop.append(row)
        else:
            keep.append(row)

    print(f"\n将删除 {len(drop)} 个指向不可达本机演示上游的账号：")
    for row in drop:
        print(f"  - {row.get('channel'):<12} base={row.get('base_url')!r} key={row.get('api_key')!r}")
    print(f"\n保留 {len(keep)} 个：")
    for row in keep:
        print(f"  - {row.get('channel'):<12} base={row.get('base_url')!r} key={row.get('api_key')!r}")

    if not drop:
        print("\n没有需要删除的条目。")
        return 0

    data["accounts"] = keep
    tmp = STATE.with_suffix(".cleanup.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(STATE)

    again = json.loads(STATE.read_text(encoding="utf-8"))
    assert len(again.get("accounts") or []) == len(keep)
    assert again.get("gw_key") == data.get("gw_key")
    print(f"\n完成：{len(drop)} 个已删除，{len(keep)} 个保留，gw_key 未变。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
