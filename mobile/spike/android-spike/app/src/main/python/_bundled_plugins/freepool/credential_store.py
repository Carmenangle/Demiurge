"""从 DSH 的 `.credentials.yaml` 读凭据（2026-12-01 用户要求「CodeArts 该怎么办」）。

## 为什么需要它

xdpool 有两份存储，我们之前只读了残缺那份：

| 文件 | 实测 | 内容 |
|---|---|---|
| `.xdpool/accounts.json` | 4 条 | 旧产物，只有 workbuddy/buddy |
| `channel-pack/state.json` | 13 条 | 元信息，含 codearts 2 个 |
| **`.credentials.yaml`** | 16 refs | **真正的凭据** |

`channel-pack` 只有 `credentialRef`（如 `CODEARTS_ACCOUNT_E76356C9`），
真身在 `.credentials.yaml` 的 `refs` 里。

## 文件结构（实测）

```yaml
version: 1
records:
  deepseek-account-platform/default: { kind, payload: {version, token, issuer} }
refs:
  CODEARTS_ACCOUNT_E76356C9: '{"access_key_id": "...", "secret_access_key": "...",
                               "security_token": "...", "refresh_token": "...",
                               "expires_at": "...", "code_verifier": "...",
                               "dpop_private_key_jwk": {...}}'
  QODER_ACCOUNT_D8B99949: '{"security_oauth_token": "...", ...}'
```

`refs` 的值是**单行 JSON 字符串**（被 YAML 引用包裹），
所以不需要完整 YAML 解析器 —— 按行 + `json.loads` 就够。

## 🔴 安全纪律

- **只读**：永不写回 `.credentials.yaml`（那是 DSH 的凭据库，两个进程写会互相破坏）；
- **不进日志、不进面板数据**：所有函数返回的都是内存对象，
  调用方负责别把它序列化进任何可展示的地方；
- 解析失败**不猜**：字段缺失就返回 `None`，让上层如实报"这个号读不出凭据"。
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

#: 凭据文件相对 `DSH_HOME` 的位置。
CREDENTIALS_RELATIVE = ".credentials.yaml"

#: `refs` 键前缀 → FreePool 渠道 id。
#:
#: 前缀来自 DSH 的命名约定（`CODEARTS_ACCOUNT_xxx`），
#: 比从 `channel-pack` 的 `provider` 字段推断更可靠 —— 后者可能变，
#: 而这里是我们唯一能看到凭据的地方。
REF_CHANNELS: dict[str, str] = {
    "CODEARTS_ACCOUNT": "codearts",
    "CLINE_ACCOUNT": "cline",
    "QODER_ACCOUNT": "qoder",
    "QODERCN_ACCOUNT": "qodercn",
    "TRAE_ACCOUNT": "trae",
    "BUDDY_ACCOUNT": "buddy",
    "WORKBUDDY_ACCOUNT": "workbuddy",
    # 2026-12-03 补：这两个前缀实测存在于 `.credentials.yaml`，但早先没登记，
    # 于是 `channel_of_ref` 返回空 → 导入时被静默跳过
    # （用户报「zcode 的号同步不过来」）。
    "ZCODE_ACCOUNT": "zcode",
    "GEMINI_ACCOUNT": "gemini",
    "RACCOON_ACCOUNT": "raccoon",
    "LOOMY_ACCOUNT": "loomy",
    "LOBSTERAI_ACCOUNT": "lobsterai",
    "MINIMAX_ACCOUNT": "minimax",
    "DOUBAO_ACCOUNT": "doubao",
    "ACCIO_ACCOUNT": "accio",
}


def _eac_dsh_homes() -> list[Path]:
    """EAC 桌面端的 DSH 环境目录（`%LOCALAPPDATA%/Deepseek Harness EAC/...`）。

    真实 DSH_HOME 在 `dpx/dsh-environments/<env>/dsh-home`，而不是 `~/.dsh`
    （2026-12-16 实测：插件进程没有 DSH_HOME 环境变量，默认 `~/.dsh` 下没有
    `.credentials.yaml`，导致从 xdpool 自动同步 TRAE 凭据一直读空）。
    """
    local = os.environ.get("LOCALAPPDATA", "").strip()
    if not local:
        return []
    root = Path(local) / "Deepseek Harness EAC" / "dpx" / "dsh-environments"
    if not root.is_dir():
        return []
    homes: list[Path] = []
    for home in root.glob("*/dsh-home"):
        if home.is_dir():
            homes.append(home)
    homes.sort(key=lambda p: p.stat().st_mtime if p.exists() else 0.0, reverse=True)
    return homes


def dsh_home() -> Path:
    """DSH 状态根：env `DSH_HOME` > EAC 真实环境（含凭据文件者优先）> `~/.dsh`。"""
    override = os.environ.get("DSH_HOME", "").strip()
    if override:
        return Path(override)
    candidates = _eac_dsh_homes()
    for home in candidates:
        if (home / CREDENTIALS_RELATIVE).is_file():
            return home
    fallback = Path.home() / ".dsh"
    if candidates and not fallback.is_dir():
        return candidates[0]
    return fallback


def credentials_path() -> Path:
    return dsh_home() / CREDENTIALS_RELATIVE


def channel_of_ref(ref: str) -> str:
    """按 ref 前缀认渠道。认不出返回空串（**不猜**）。"""
    name = str(ref or "").strip()
    for prefix, channel in REF_CHANNELS.items():
        if name.startswith(prefix + "_"):
            return channel
    return ""


def read_refs() -> dict[str, Any]:
    """读 `refs` 段，返回 `{ref名: 解析后的 dict}`。**不含**未解析的原始串。

    只做**这一种**格式的解析：`refs:` 之下，每行 `NAME: '<json>'`。
    刻意不引入 YAML 依赖 —— 插件是独立进程，不能假设宿主装了 PyYAML。

    ## 🔴 值可能**跨多行**（2026-12-03 修）

    早先按行独立解析，于是这种合法的 YAML 直接读坏：

    ```yaml
    refs:
      QODERCN_ACCOUNT_F24F32C2: '{"security_oauth_token":"dt-…","user_name":"Qoder
        国内版 CAjf","expires_at":"2027-01-02T05:05:17Z"}'
    ```

    JSON 里带中文昵称时上游会把行断开（YAML 折叠标量），续行**缩进更深**。
    按行切的后果：第一行解析成 `json.loads` 失败 → 整条被当成纯字符串丢弃；
    而续行 `国内版 CAjf","expires_at":"2027-01-02T05:05:17Z"}'` 里也有 `":"`，
    于是又被误当成一个新 ref 名 —— 实测多出来 5 条这种垃圾键
    （`Carmen","expires_at"` / `账号","source"` …）。

    正确做法：**先按"行首缩进"分组**，把同一 ref 的续行拼回去再解析。
    续行的判据：缩进比当前 ref 行**更深**，且不以 `名字:` 的形式重新开始。
    """
    path = credentials_path()
    if not path.is_file():
        return {}
    try:
        # 凭据文件可能很大（含长 token），读文本即可。
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return {}

    refs: dict[str, Any] = {}
    in_refs = False
    #: 当前正在累积的 (ref 名, 已拼起来的原始值, 该 ref 行的缩进)。
    pending_name = ""
    pending_value = ""
    pending_indent = -1

    def _flush() -> None:
        """把累积到的一条写进结果。"""
        nonlocal pending_name, pending_value, pending_indent
        if not pending_name:
            return
        value = pending_value.strip()
        # YAML 单引号 / 双引号包裹；内部 JSON 的引号可能被转义。
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        # YAML 单引号字符串里的 `''` 表示一个 `'`。
        value = value.replace("''", "'")
        try:
            refs[pending_name] = json.loads(value)
        except (ValueError, TypeError):
            # 不是 JSON（比如纯 API key）就原样留着，由调用方判断。
            refs[pending_name] = value
        pending_name = ""
        pending_value = ""
        pending_indent = -1

    for raw_line in text.splitlines():
        if not in_refs:
            # 顶层 `refs:`（顶格，不带缩进）才是我们要的那一段。
            if raw_line.rstrip() == "refs:":
                in_refs = True
            continue
        if not raw_line.strip():
            continue
        # 回到顶格的其它键 ⇒ refs 段结束。
        if not raw_line.startswith((" ", "\t")):
            break

        indent = len(raw_line) - len(raw_line.lstrip(" \t"))
        stripped = raw_line.strip()

        if pending_name and indent > pending_indent:
            # 🔴 续行：直接拼回当前值。
            #
            # 判据就是**缩进更深**这一条。早先我额外加了"看起来像 `NAME: ...`
            # 就当新 ref"的启发式，结果把 JSON 内部的 `,"expires_at":"2027-…"`
            # 误判成新 ref —— 因为续行里同样有 `键:"值"` 的形状。
            #
            # YAML 里同级映射键的缩进必然**相同**，所以"更深"的只可能是
            # 上一个标量的折叠续行。**不要用内容猜边界。**
            pending_value += stripped
            continue

        if ":" not in stripped:
            continue
        _flush()
        name, _, value = stripped.partition(":")
        pending_name = name.strip()
        pending_value = value.strip()
        pending_indent = indent

    _flush()
    return refs


def to_pool_credential(ref: str, payload: Any) -> dict[str, Any] | None:
    """把一条 ref 转成 FreePool 的凭据结构。转不了返回 None。

    ## 各渠道的字段差异（实测）

    - **codearts**：`access_key_id` / `secret_access_key` / `security_token`
      —— 华为云 AK/SK，与 `adapters/codearts.py` 期望的完全一致。
    - **qoder / qodercn**：`security_oauth_token` + `refresh_token` + `machine_id` + `uid`。
    - **trae**：`access_token`、`uid`，以及来源凭据中已有的设备信息。
    - **buddy / workbuddy**：`access_token` + `refresh_token`。
    - **cline**：`access_token` + `refresh_token` + `expire_time`。

    统一映射到我们认的名字，额外字段放在 `credential_meta` 里，
    将来要用不至于再翻一次文件。
    """
    if not isinstance(payload, dict):
        return None
    channel = channel_of_ref(ref)
    if not channel:
        return None

    # codearts 是唯一走 AK/SK 的，先单独处理。
    if channel == "codearts":
        access = str(payload.get("access_key_id") or "")
        secret = str(payload.get("secret_access_key") or "")
        token = str(payload.get("security_token") or "")
        if not (access and secret):
            return None
        return {
            "kind": "aksk",
            "api_key": token or access,
            "credential_meta": {
                "access_key_id": access,
                "secret_access_key": secret,
                "security_token": token,
                "refresh_token": str(payload.get("refresh_token") or ""),
                "expires_at": payload.get("expires_at") or "",
                "code_verifier": str(payload.get("code_verifier") or ""),
                "dpop_private_key_jwk": payload.get("dpop_private_key_jwk") or {},
                "xdpool_ref": ref,
            },
        }

    # 其余都是 bearer 型。
    token = (
        str(payload.get("security_oauth_token") or "")
        or str(payload.get("access_token") or "")
        # 🔴 ZCode 的令牌字段名是 **`zcode_jwt`**（实测），不是 `access_token`。
        # 早先没认它 → `to_pool_credential` 返回 None → 导入时静默跳过，
        # 用户看到的就是「zcode 的号同步不过来」。
        or str(payload.get("zcode_jwt") or "")
    )
    if not token:
        return None
    meta: dict[str, Any] = {
        "access_token": token,
        "refresh_token": str(payload.get("refresh_token") or ""),
        "uid": str(
            payload.get("uid")
            or payload.get("account_id")
            or payload.get("user_id")   # zcode 用 `user_id`
            or ""
        ),
        "machine_id": str(payload.get("machine_id") or payload.get("device_mid") or ""),
        "user_name": str(
            # 🔴 优先级不是随意排的（2026-12-03 实测）：
            # trae 的 `nickname` 是 `用户9768372159676`（一串数字，认不出是谁），
            # 而 `phone` 是 `153******84`（脱敏手机号，用户一眼认得）。
            # 号池里历史账号名也正是手机号，优先用 phone 才能对上、不堆重复。
            payload.get("phone")
            or payload.get("nickname")
            or payload.get("email")
            or payload.get("account_name")  # zcode 的显示名
            or channel
        ),
        "expires_at": payload.get("expire_time") or payload.get("expires_at") or "",
        "refresh_expires_at": payload.get("refresh_token_expire_time") or "",
        "xdpool_ref": ref,
    }
    device_id = payload.get("device_id")
    if channel == "trae" and isinstance(device_id, str) and device_id:
        meta["device_id"] = device_id
    return {"kind": "bearer", "api_key": token, "credential_meta": meta}


def import_candidates() -> list[dict[str, Any]]:
    """列出可导入的账号**元信息**（供预览，不含凭据）。

    返回 `[{ref, channel, name, kind, expires_at, has_token}]`。
    界面用它显示"能导入哪些号"，点了确认才真的搬凭据。

    ## 名字怎么取（重要）

    凭据里**没有**昵称/邮箱（codearts 只有 AK/SK + token）。
    好看的名字在 `channel-pack/state.json` 里，靠 `credentialRef` 关联。
    所以这里**回查那份元信息**：
    `ref → nickname`，取不到才退回 ref 尾号（`E76356C9` 这种）。

    不这么做的话，界面上会是 `DC320DFE` / `E76356C9` ——
    用户根本认不出哪个是自己的号。
    """
    # 先建 `ref → channel-pack 元信息` 的索引。
    from xdpool_sync import read_channel_pack

    meta_by_ref: dict[str, dict[str, Any]] = {}
    try:
        for row in read_channel_pack()["accounts"]:
            ref = str(row.get("credentialRef") or "")
            if ref:
                meta_by_ref[ref] = row
    except Exception:  # noqa: BLE001 元信息拿不到不该让导入整体失败
        meta_by_ref = {}

    out: list[dict[str, Any]] = []
    for ref, payload in read_refs().items():
        converted = to_pool_credential(ref, payload)
        if not converted:
            continue
        channel = channel_of_ref(ref)
        meta = converted["credential_meta"]
        pack = meta_by_ref.get(ref) or {}
        # 名字优先级：channel-pack 的 nickname > 凭据里的 > ref 尾号。
        name = str(
            pack.get("nickname")
            or meta.get("user_name")
            or payload.get("nickname")  # type: ignore[union-attr]
            or payload.get("email")     # type: ignore[union-attr]
            or ref.split("_")[-1]
        ).strip()
        out.append({
            "ref": ref,
            "channel": channel,
            "name": name,
            "kind": converted["kind"],
            # 元信息里的 expiresAt 比凭据里的更权威（凭据有时缺）。
            "expires_at": pack.get("expiresAt") or meta.get("expires_at") or "",
            "has_token": bool(converted.get("api_key")),
        })
    return sorted(out, key=lambda row: (row["channel"], row["name"]))


def load_credential(ref: str) -> dict[str, Any] | None:
    """按 ref 取一条**已转换**的凭据（真正要写入号池时用）。"""
    payload = read_refs().get(ref)
    if payload is None:
        return None
    return to_pool_credential(ref, payload)
    """把一条 ref 转成 FreePool 的 `credential_meta`。转不了返回 None。

    ## 各渠道的字段差异（实测）

    - **codearts**：`access_key_id` / `secret_access_key` / `security_token`
      —— 华为云 AK/SK，与 `adapters/codearts.py` 期望的完全一致。
    - **qoder / qodercn**：`security_oauth_token` + `refresh_token` + `machine_id` + `uid`。
    - **trae**：`access_token` + `uid`（签到要用 uid 派生设备头）。
    - **buddy / workbuddy**：`access_token` + `refresh_token`。
    - **cline**：`access_token` + `refresh_token` + `expire_time`。

    统一映射到我们认的名字（`access_token` / `refresh_token` / …），
    额外字段原样保留在 `raw` 里，将来要用不至于再翻一次文件。
    """
    if not isinstance(payload, dict):
        return None
    channel = channel_of_ref(ref)
    if not channel:
        return None

    # codearts 是唯一走 AK/SK 的，先单独处理。
    if channel == "codearts":
        access = str(payload.get("access_key_id") or "")
        secret = str(payload.get("secret_access_key") or "")
        token = str(payload.get("security_token") or "")
        if not (access and secret):
            return None
        return {
            "kind": "aksk",
            "api_key": token or access,
            "credential_meta": {
                "access_key_id": access,
                "secret_access_key": secret,
                "security_token": token,
                "refresh_token": str(payload.get("refresh_token") or ""),
                "expires_at": payload.get("expires_at") or "",
                "code_verifier": str(payload.get("code_verifier") or ""),
                "dpop_private_key_jwk": payload.get("dpop_private_key_jwk") or {},
                "xdpool_ref": ref,
            },
        }

    # 其余都是 bearer 型。
    token = (
        str(payload.get("security_oauth_token") or "")
        or str(payload.get("access_token") or "")
    )
    if not token:
        return None
    meta: dict[str, Any] = {
        "access_token": token,
        "refresh_token": str(payload.get("refresh_token") or ""),
        "uid": str(payload.get("uid") or payload.get("account_id") or ""),
        "machine_id": str(payload.get("machine_id") or ""),
        "user_name": str(
            payload.get("nickname") or payload.get("email") or channel
        ),
        "expires_at": payload.get("expire_time") or payload.get("expires_at") or "",
        "refresh_expires_at": payload.get("refresh_token_expire_time") or "",
        "xdpool_ref": ref,
    }
    return {"kind": "bearer", "api_key": token, "credential_meta": meta}
