"""ZCode（智谱）登录适配器：CLI OAuth init + 轮询（v0.11）。

**协议来源**：照 DSH 的 `dsh-xdpool`（`vendor/channel-pack/pack.js` 的 `zcode.ts`：
`startZcodeLogin` / `pollZcodeLogin`）。

```
1. POST https://zcode.z.ai/api/v1/oauth/cli/init
     Authorization: Bearer <flowSecret>      ← 我们自己生成的会话密钥，不是用户凭据
     X-ZCode-App-Version: 3.14.3, X-Platform: win32
     body: {"provider": "bigmodel"}
   → { data: { flow_id, authorize_url, expires_at, poll_interval_sec, poll_token } }

2. 让用户打开 authorize_url 完成登录

3. GET https://zcode.z.ai/api/v1/oauth/cli/poll/<flow_id>
     Authorization: Bearer <同一个 flowSecret>
   → 凭据
```

## 一个容易看错的地方

`Authorization: Bearer ...` 里的值**不是用户凭据**，而是客户端自己生成的会话密钥——
两端（init 与 poll）必须用**同一个**。换了就查不到自己的 flow。

## 状态码语义

- `4xx`（除 408/429）⇒ **失败**（flow 无效/关掉了）
- 其它非 2xx（含 5xx、408、429）⇒ **继续等**（上游抖动不等于用户没登）
"""
from __future__ import annotations

import logging
import secrets
import threading
import time
import uuid
from typing import Any
from urllib.parse import quote

import requests

#: 登录流程日志。授权失败时这是唯一的现场证据
#: （壳的日志可能根本没写，浏览器那边也不给看）。
_LOG = logging.getLogger("freepool.zcode")

ORIGIN = "https://zcode.z.ai"
INIT_URL = f"{ORIGIN}/api/v1/oauth/cli/init"
LOGIN_PROVIDER = "zai_cn"
APP_VERSION = "3.14.3"

#: 可用的 provider 及其授权站点。**服务端按 provider 返回不同的 authorize_url**，
#: 客户端不能自己拼授权地址（拼出来必然 404 或授权失败）。
#:
#: 实测（2026-12-01，逐个试过）：
#: - `zai_cn` → `https://zchat.z.ai/api/oauth/authorize?...`   ← 国内站，推荐默认
#: - `zai`    → `https://chat.z.ai/api/oauth/authorize?...`     ← 国际站
#: - `bigmodel` → `https://bigmodel.cn/login?appId=zcode&...`   ← 智谱开放平台
#: - 其余取值（`zhipu`/`zcode`/`intl`…）服务端直接 500，空串 400。
#:
#: 🔴 早先硬编码 `bigmodel`，用户点登录会跳到 bigmodel.cn 而他的账号在
#: zchat.z.ai——两边是**不同的账号体系**，登成功也拿不到能用的凭据。
PROVIDERS: dict[str, str] = {
    "zai_cn": "国内站（zchat.z.ai）",
    "zai": "国际站（chat.z.ai）",
    "bigmodel": "智谱开放平台（bigmodel.cn）",
}

#: 默认轮询间隔（服务端会给，没给就用这个）。
DEFAULT_INTERVAL = 2.0

REQUEST_TIMEOUT = 30
#: 兜底上限。
MAX_TIMEOUT = 600


class LoginError(Exception):
    """登录失败。`message` 直接给用户看。"""


def generate_flow_secret() -> str:
    return secrets.token_hex(32)


def generate_device_mid() -> str:
    return str(uuid.uuid4())


def _headers(flow_secret: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {flow_secret}",
        "Content-Type": "application/json",
        "User-Agent": f"ZCode/{APP_VERSION}",
        "HTTP-Referer": ORIGIN,
        "X-ZCode-App-Version": APP_VERSION,
        "X-Platform": "win32",
    }


def _state_of(authorize_url: str) -> str:
    """从授权地址里取 `state`（诊断用，不是凭据）。"""
    from urllib.parse import parse_qs, urlparse

    try:
        values = parse_qs(urlparse(authorize_url).query).get("state") or []
    except ValueError:
        return ""
    return values[0] if values else ""


def normalize_authorize_url(raw: str) -> str:
    """把服务端下发的授权地址里的 query 参数**规范化编码**。

    ## 为什么必须做（2026-12-01 用户实锤）

    服务端下发的 `redirect_uri` 值**没有做 percent-encoding**：

    ```
    https://zchat.z.ai/api/oauth/authorize?client_id=...
      &redirect_uri=https://zcode.z.ai/api/v1/oauth/cli/callback/zai_cn
      &state=XXX
    ```

    `redirect_uri` 里含 `://`，浏览器/授权页在某些路径下会把其中的结构当成
    自己的 query 延续，回跳时拼出：

    ```
    https://zcode.z.ai/api/v1/oauth/cli/callback/zai_cn&state=XXX   ← 缺 `?`
    ```

    于是 callback 路由把 `zai_cn&state=XXX` 当作**路径**，匹配不上 →
    `404 page not found`（实测：带 `?` 返回 400 授权失败，缺 `?` 才是 404）。

    规范化编码之后，`redirect_uri` 的值是单个不透明字符串，
    不会再有"它的 `&` 是我的参数分隔符吗"这种歧义。

    解析失败时**原样返回**——宁可让用户看到原始地址去手动排查，
    也不要因为本地改写弄坏一个本来能用的链接。
    """
    from urllib.parse import parse_qsl, quote, urlencode, urlsplit, urlunsplit

    try:
        parts = urlsplit(raw)
    except ValueError:
        return raw
    if not parts.query:
        return raw
    try:
        params = parse_qsl(parts.query, keep_blank_values=True)
    except ValueError:
        return raw
    if not params:
        return raw
    # `quote` 只保留字母数字与 `-._~`，于是 `://` 与 `&` 都会被转义成
    # 单值不透明串——这就消除了"它的 `&` 是不是我的分隔符"的歧义。
    encoded = urlencode(params, safe="", quote_via=quote)
    return urlunsplit((parts.scheme, parts.netloc, parts.path, encoded, parts.fragment))


def parse_init(payload: Any) -> dict[str, Any]:
    """解析 init 响应的 data 段。缺 flow_id 或 authorize_url 就抛。"""
    if not isinstance(payload, dict):
        raise LoginError(f"init 响应不是对象：{payload!r}"[:200])
    data = payload.get("data")
    if not isinstance(data, dict):
        message = payload.get("msg") or ""
        raise LoginError(f"授权初始化响应缺 data：{str(payload)[:200]}{' - ' + str(message) if message else ''}")
    flow_id = str(data.get("flow_id") or "")
    if not flow_id:
        raise LoginError(f"授权初始化响应缺 flow_id：{str(data)[:200]}")
    authorize_url = str(data.get("authorize_url") or "")
    if not authorize_url.startswith("https://"):
        raise LoginError(f"授权初始化响应缺合法的 authorize_url：{authorize_url[:120]!r}")
    # 🔴 规范化 query 编码：服务端下发的 `redirect_uri` 未编码，
    # 回跳时会产生 `callback/zai_cn&state=...`（缺 `?`）→ 404。
    # 见 `normalize_authorize_url` 的详细说明。
    authorize_url = normalize_authorize_url(authorize_url)
    raw_interval = data.get("poll_interval_sec")
    try:
        interval = float(raw_interval) if raw_interval is not None else DEFAULT_INTERVAL
    except (TypeError, ValueError):
        interval = DEFAULT_INTERVAL
    expires_raw = data.get("expires_at")
    expires_at = float(expires_raw) if isinstance(expires_raw, (int, float)) else 0.0
    return {
        "flow_id": flow_id,
        "authorize_url": authorize_url,
        "poll_interval": max(1.0, interval),
        "expires_at": expires_at,
    }


def parse_poll(payload: Any) -> dict[str, Any] | None:
    """从轮询响应里取凭据。拿不到返回 None（继续等）。"""
    if not isinstance(payload, dict):
        return None
    data = payload.get("data")
    record = data if isinstance(data, dict) else payload
    token = ""
    for key in ("access_token", "accessToken", "token"):
        value = record.get(key)
        if isinstance(value, str) and value:
            token = value
            break
    if not token:
        return None
    return {
        "access_token": token,
        "refresh_token": str(record.get("refresh_token") or record.get("refreshToken") or ""),
        "user_name": str(record.get("nickname") or record.get("userName") or ""),
    }


_SESSIONS: dict[str, dict[str, Any]] = {}
_LOCK = threading.Lock()


def _set(session_id: str, status: str, *, credential: dict | None = None,
         error: str = "") -> None:
    with _LOCK:
        entry = _SESSIONS.get(session_id)
        if entry is not None:
            entry["status"] = status
            entry["credential"] = credential
            entry["error"] = error


def start_login(channel: str = "zcode", provider: str = "") -> dict[str, Any]:
    """第一步：init 拿 flow 与授权地址，立即返回。

    `provider` 决定跳到哪个站（见 `PROVIDERS`）。空则用默认 `zai_cn`。

    🔴 **`authorize_url` 必须用服务端返回的那个**，不能自己拼：
    授权地址里带 `client_id` / `redirect_uri` / `state`，三者由服务端生成。
    自己拼出来的地址访问就是 404 或「参数无效」——
    用户看到的截图正是这个形态（`callback/bigmodel&state` 却打不开）。
    """
    chosen = provider.strip() if provider.strip() in PROVIDERS else LOGIN_PROVIDER
    flow_secret = generate_flow_secret()
    session_http = requests.Session()
    session_http.trust_env = True
    try:
        response = session_http.post(
            INIT_URL,
            headers=_headers(flow_secret),
            json={"provider": chosen},
            timeout=REQUEST_TIMEOUT,
        )
    except requests.RequestException as exc:
        return {"session": "", "status": "failed", "url": "",
                "error": f"无法连接 ZCode 授权服务：{str(exc)[:200]}"}
    finally:
        session_http.close()
    if response.status_code >= 400:
        return {"session": "", "status": "failed", "url": "",
                "error": f"授权初始化失败（HTTP {response.status_code}）：{response.text[:200]}"}
    try:
        flow = parse_init(response.json())
    except (ValueError, LoginError) as exc:
        return {"session": "", "status": "failed", "url": "", "error": str(exc)[:220]}

    session_id = secrets.token_hex(12)
    with _LOCK:
        _SESSIONS[session_id] = {
            "status": "pending", "error": "", "credential": None, "url": flow["authorize_url"],
            # 诊断用：授权失败时能对上"浏览器用的是哪个 flow 的 state"。
            # 不含凭据，只是 flow 标识与 state。
            "flow_id": flow["flow_id"],
            "state": _state_of(flow["authorize_url"]),
            "started_at": int(time.time()),
        }
    _LOG.info(
        "zcode 登录流程已建：session=%s flow_id=%s state=%s（有效期 %s 秒）",
        session_id, flow["flow_id"], _state_of(flow["authorize_url"]),
        int(flow["expires_at"] - time.time()) if flow.get("expires_at") else 0,
    )

    def _poll() -> None:
        deadline = time.time() + (
            min(flow["expires_at"] - time.time(), MAX_TIMEOUT) if flow["expires_at"] else MAX_TIMEOUT
        )
        poll_url = f"{ORIGIN}/api/v1/oauth/cli/poll/{quote(flow['flow_id'], safe='')}"
        headers = _headers(flow_secret)
        session = requests.Session()
        session.trust_env = True
        last = ""
        try:
            while time.time() < deadline:
                time.sleep(flow["poll_interval"])
                try:
                    response = session.get(poll_url, headers=headers, timeout=REQUEST_TIMEOUT)
                except requests.RequestException as exc:
                    last = f"网络错误：{exc}"
                    continue
                status = response.status_code
                if 400 <= status < 500 and status not in (408, 429):
                    # 4xx 是"这个 flow 没了"，继续等没有意义。
                    raise LoginError(f"轮询被拒（HTTP {status}）：{response.text[:200]}")
                if status >= 400:
                    last = f"HTTP {status}（继续等）"
                    continue
                try:
                    payload = response.json()
                except ValueError:
                    last = "响应不是 JSON"
                    continue
                granted = parse_poll(payload)
                if granted is None:
                    continue
                granted["user_name"] = granted["user_name"] or "ZCode 账号"
                _set(session_id, "done", credential=granted)
                return
            raise LoginError(f"等待授权超时。最后状态：{last or '无响应'}")
        except Exception as exc:  # noqa: BLE001 [EXC-留痕] 失败要如实回给前端
            _set(session_id, "failed", error=str(exc)[:300])
        finally:
            session.close()

    threading.Thread(target=_poll, daemon=True).start()
    return {
        "session": session_id, "status": "pending",
        "url": flow["authorize_url"], "error": "",
        # 诊断：让用户在"授权失败"时能对上浏览器地址栏里的 state。
        # 不含任何凭据。
        "state": _state_of(flow["authorize_url"]),
        "expires_in": (int(flow["expires_at"] - time.time())
                       if flow.get("expires_at") else 0),
    }


def login_status(session_id: str) -> dict[str, Any]:
    with _LOCK:
        entry = _SESSIONS.get(session_id)
        if entry is None:
            return {"status": "unknown", "error": "没有这个登录会话（可能已过期）"}
        return {
            "status": entry["status"],
            "error": entry["error"],
            "account": entry["credential"],
            "url": entry["url"],
        }


def drop_session(session_id: str) -> None:
    with _LOCK:
        _SESSIONS.pop(session_id, None)
