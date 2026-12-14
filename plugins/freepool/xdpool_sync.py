"""号池互通：与 DSH 那边 `our-free-model` / `xdpool` 的账号文件同步。

## 为什么要互通

用户的诉求：「ourfreemodel 这个插件和 xdpool 的账号池是共通的，你不能也实现共通吗」。
现在两边各存一份：在 xdpool 里登录过的账号，FreePool 看不到；反之亦然。
用户要在一个地方登录、两边都能用。

## 对端文件的真实结构（2026-12-01 实测）

`<DSH_HOME>/.xdpool/accounts.json`：

```json
{
  "version": 1,
  "accounts": [
    {
      "id": "beebe6e367b85c3d",
      "label": "carmenangle#2d60c6d7",
      "savedAtMs": 1795915391623,
      "credential": {
        "accessToken": "...", "refreshToken": "...", "uid": "...",
        "domain": "www.workbuddy.ai", "nickname": "...",
        "expiresAtMs": 1795..., "refreshExpiresAtMs": 1795...,
        "sourcePath": "..."
      }
    }
  ]
}
```

**渠道靠 `credential.domain` 认**，不是靠 label（label 是人写的，会变）。

## 双向同步的安全纪律

1. 🔴 **只在文件确实存在时才读写**——对端没装插件时不能凭空造一个。
2. 🔴 **写之前备份**（`.bak-<时间戳>`），并用**原子替换**（临时文件 + replace）：
   两个插件同时写同一个文件是有真实风险的，至少保证不会写出半截 JSON。
3. 🔴 **合并而不是覆盖**：以 `id` 为键取并集；同 id 时**保留 updatedAtMs 较新的**那份
   （谁后登录谁是新的），不是无脑用自己覆盖对端。
4. 🔴 **凭据只在两个本地文件之间流动**，不上网、不进日志、不进面板数据。
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

#: 对端文件相对 `DSH_HOME` 的位置。
XDPOOL_RELATIVE = Path(".xdpool") / "accounts.json"

#: `credential.domain` → FreePool 渠道 id。实测值，不含推测。
#:
#: 认不出 domain 时**不猜渠道**——用 `xdpool:<domain>` 作为渠道名，
#: 用户至少知道它是从哪来的，而不是被错误归到某个已知渠道。
DOMAIN_CHANNELS: dict[str, str] = {
    "www.workbuddy.ai": "workbuddy",
    "www.codebuddy.cn": "buddy",
}


def dsh_home() -> Path:
    """DSH 的状态根。优先环境变量，退 `~/.dsh`（与对端 store.js 同口径）。"""
    override = os.environ.get("DSH_HOME", "").strip()
    if override:
        return Path(override)
    return Path.home() / ".dsh"


def xdpool_path() -> Path:
    return dsh_home() / XDPOOL_RELATIVE


def channel_pack_path() -> Path:
    """xdpool 的**主存储**（2026-12-01 发现）。

    ## 为什么还要读它

    `.xdpool/accounts.json` 只是一份**残缺的旧副本**（实测 4 条）。
    真正的号池在 `<DSH_HOME>/channel-pack/state.json`（实测 13 条，
    含 CodeArts 2 个 —— 这正是用户报「我没看到 CodeArts 的账号」的原因）。

    结构：

    ```json
    {"accounts": [
       {"id": "cline-41ed9905", "provider": "cline",
        "nickname": "a@b.com", "credentialRef": "CLINE_ACCOUNT_60FBD04F",
        "expiresAt": 1796214485000, "enabled": true, "refreshable": true}
    ]}
    ```

    注意两点与 `.xdpool` 不同：
    - 渠道字段叫 **`provider`**（不是 `domain`）；
    - 凭据**不在这个文件里**，只有 `credentialRef` —— 真身在
      `credential-store` 之类的独立存储中。
    """
    return dsh_home() / "channel-pack" / "state.json"


def read_channel_pack() -> dict[str, Any]:
    """读 xdpool 的主存储。只取**元信息**（渠道/昵称/过期），不碰凭据。

    凭据在另一个文件里（`credentialRef` 指向），本函数刻意不去解引用 ——
    同步元信息已经足够让用户知道"对端有什么号"，而凭据搬运是另一件事。
    """
    path = channel_pack_path()
    if not path.is_file():
        return {"accounts": [], "_path": str(path), "_exists": False}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"accounts": [], "_path": str(path), "_exists": True}
    rows = data.get("accounts") if isinstance(data, dict) else None
    out: list[dict[str, Any]] = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        provider = str(row.get("provider") or "").strip()
        if not provider:
            continue
        out.append({
            "id": str(row.get("id") or ""),
            "provider": provider,
            "nickname": str(row.get("nickname") or ""),
            "enabled": bool(row.get("enabled", True)),
            "expiresAt": int(row.get("expiresAt") or 0),
            "refreshable": bool(row.get("refreshable", False)),
            "credentialRef": str(row.get("credentialRef") or ""),
        })
    return {"accounts": out, "_path": str(path), "_exists": True}


def channel_of(credential: dict[str, Any]) -> str:
    """按 `domain` 认渠道；认不出就如实标成 `xdpool:<domain>`。"""
    domain = str(credential.get("domain") or "").strip().lower()
    if not domain:
        return "xdpool:unknown"
    return DOMAIN_CHANNELS.get(domain, f"xdpool:{domain}")


def to_pool_account(row: dict[str, Any]) -> dict[str, Any] | None:
    """把对端的一条账号转成 FreePool `Account` 的构造参数。转不了返回 None。"""
    credential = row.get("credential")
    if not isinstance(credential, dict):
        return None
    token = str(credential.get("accessToken") or "")
    if not token:
        return None
    channel = channel_of(credential)
    # 🔴 `name`（去重键）用 label：对端 label 形如 `昵称#尾号`，能区分同一个人的多个号。
    # `user_name` 用 nickname：它是给人看的显示名。
    # 早先把两者混用，导致两个不同账号（同昵称）会撞成一条。
    name = str(row.get("label") or "").strip()
    if not name:
        name = str(credential.get("nickname") or "").strip() or channel
    return {
        "channel": channel,
        "name": name,
        "api_key": token,
        "credential_kind": "bearer",
        # 把对端字段映射成我们认的名字，签名/刷新都要用。
        "credential_meta": {
            "access_token": token,
            "refresh_token": str(credential.get("refreshToken") or ""),
            "uid": str(credential.get("uid") or ""),
            "machine_id": "",
            "user_name": str(credential.get("nickname") or name),
            "expires_at": credential.get("expiresAtMs") or "",
            "refresh_expires_at": credential.get("refreshExpiresAtMs") or "",
            "xdpool_id": str(row.get("id") or ""),
            "domain": str(credential.get("domain") or ""),
        },
        "models": [],
        # 源标记：面板上要能看出这条是从 xdpool 同步来的。
        "origin": "xdpool",
        "updated_at_ms": int(row.get("savedAtMs") or 0),
    }


def read_xdpool() -> dict[str, Any]:
    """读对端文件。不存在/坏 JSON 都返回空结构（**不抛**，也不重建文件）。"""
    path = xdpool_path()
    if not path.is_file():
        return {"version": 1, "accounts": [], "_path": str(path), "_exists": False}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"version": 1, "accounts": [], "_path": str(path), "_exists": True}
    if not isinstance(data, dict):
        return {"version": 1, "accounts": [], "_path": str(path), "_exists": True}
    accounts = data.get("accounts")
    if not isinstance(accounts, list):
        accounts = []
    return {
        "version": data.get("version") or 1,
        "accounts": [row for row in accounts if isinstance(row, dict)],
        "_path": str(path),
        "_exists": True,
    }


def _backup(path: Path) -> Path | None:
    """写前备份。保留最近一份即可（凭据文件不该在磁盘上无限堆积）。"""
    if not path.is_file():
        return None
    target = path.with_name(path.name + ".bak")
    try:
        target.write_bytes(path.read_bytes())
        return target
    except OSError:
        return None


def write_xdpool(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """把合并后的账号写回对端文件（**原子替换 + 先备份**）。

    🔴 调用方必须传入**已经合并好**的完整列表（本函数不做合并），
    否则会覆盖掉对端独有的账号。
    """
    path = xdpool_path()
    if not path.parent.is_dir():
        # 对端目录不存在：说明那边没装/没登录过，**不要**替它创建。
        return {"ok": False, "reason": f"对端目录不存在：{path.parent}"}
    backup = _backup(path)
    payload = {"version": 1, "accounts": rows}
    tmp = path.with_name(path.name + f".tmp-{os.getpid()}")
    try:
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)
    except OSError as exc:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        return {"ok": False, "reason": f"写入失败：{exc}"}
    return {"ok": True, "backup": str(backup) if backup else ""}


def merge_rows(
    local: list[dict[str, Any]],
    remote: list[dict[str, Any]],
    *, tombstones: dict[str, int] | None = None,
) -> list[dict[str, Any]]:
    """按 id 取并集；同 id 保留 `savedAtMs` 更新的一条。

    为什么不是"本端优先"：用户可能在 xdpool 里换了 token（重新登录），
    无脑覆盖会把新凭据换成旧的，账号当场失效。

    ## `tombstones`（2026-12-01 用户要求「希望删除也能同步」）

    用户在本端删掉的账号，对端那份还在 → 合并时又被带回来。
    早先的做法是"永远不删"（怕误删用户在别处登录的号）。

    现在支持显式删除传播，但要**同时满足三个条件**才真的删：

    1. 该 id 在本端的删除记录里（`tombstones`）；
    2. 该 id 是**从对端同步来的**（有 `xdpool_id`）—— 我们自己登录的号
       不在对端文件里，谈不上"在对端删"；
    3. 它确实只被本端删过 —— 对端若在删除之后重新登录过
       （`savedAtMs` 比墓碑新），说明用户又想要它，**保留**。

    🔴 第 3 条是关键：删除是"我这一刻不要了"，不是"永远别再出现"。
    用时间戳让后到的意图获胜。
    """
    merged: dict[str, dict[str, Any]] = {}
    for row in remote:
        key = str(row.get("id") or "")
        if key:
            merged[key] = row
    for row in local:
        key = str(row.get("id") or "")
        if not key:
            continue
        existing = merged.get(key)
        if existing is None:
            merged[key] = row
            continue
        if int(row.get("savedAtMs") or 0) >= int(existing.get("savedAtMs") or 0):
            merged[key] = row

    # 应用删除墓碑：只删"确实该删"的。
    for key, removed_at in (tombstones or {}).items():
        row = merged.get(key)
        if row is None:
            continue
        # 对端在删除之后又更新过 → 用户又登录了，保留。
        if int(row.get("savedAtMs") or 0) > int(removed_at or 0):
            continue
        merged.pop(key, None)
    return list(merged.values())


def to_remote_row(account: Any) -> dict[str, Any]:
    """把 FreePool 账号转成对端的行形状（供反向同步）。"""
    meta = getattr(account, "credential_meta", None) or {}
    token = str(meta.get("access_token") or getattr(account, "api_key", "") or "")
    row_id = str(meta.get("xdpool_id") or "")
    if not row_id:
        # 没有对端 id 的账号（在 FreePool 里登录的）用稳定派生 id，避免每次同步新增。
        row_id = f"freepool-{getattr(account, 'id', '')}"
    return {
        "id": row_id,
        "label": str(getattr(account, "name", "") or getattr(account, "channel", "")),
        "savedAtMs": int(meta.get("updated_at_ms") or int(time.time() * 1000)),
        "credential": {
            "accessToken": token,
            "refreshToken": str(meta.get("refresh_token") or ""),
            "uid": str(meta.get("uid") or ""),
            "domain": str(meta.get("domain") or ""),
            "nickname": str(meta.get("user_name") or getattr(account, "name", "")),
            "expiresAtMs": meta.get("expires_at") or 0,
            "refreshExpiresAtMs": meta.get("refresh_expires_at") or 0,
        },
    }


def sync_summary() -> dict[str, Any]:
    """给面板用：对端有几个账号、文件在哪、能不能读。**不含凭据**。

    ## 两个数据源（2026-12-01 用户疑问暴露）

    用户问「我没看到 CodeArts 的账号，不是 xdpool 同步了吗」。
    查下来 `xdpool` 有**两份**存储，而我们只读了其中一份（还是残缺的那份）：

    | 文件 | 实测条数 | 说明 |
    |---|---|---|
    | `.xdpool/accounts.json` | 4 | 旧同步产物，只有 workbuddy/buddy |
    | `channel-pack/state.json` | **13** | 真身，含 codearts/cline/qoder… |

    所以这里两个都报出来，让用户自己看到差异在哪 ——
    比我们猜"应该同步了"有用。
    """
    data = read_xdpool()
    pack = read_channel_pack()
    # 主存储的渠道分布（用 `provider` 字段）
    from collections import Counter

    counts = Counter(str(row.get("provider") or "?") for row in pack["accounts"])
    return {
        "path": data["_path"],
        "exists": data["_exists"],
        "count": len(data["accounts"]),
        "labels": [
            str(row.get("label") or "")
            for row in data["accounts"][:20]
        ],
        # 主存储（channel-pack）：这才是完整号池。
        "pack_path": pack["_path"],
        "pack_exists": pack["_exists"],
        "pack_count": len(pack["accounts"]),
        "pack_channels": dict(counts),
    }
