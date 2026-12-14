"""通用「粘贴凭据」登录框架（v0.12）：用户贴 cookie / token，插件解析并保存。

## 为什么需要它

9 个渠道（Accio / AStudio / AutoClaw×2 / MonkeyCode×2 / 百智云 / MagiCrew×2）都**没有
开放的 OAuth 登录接口**。它们在 DSH 那边走的是"粘贴凭据"——用户在浏览器里登录后，
从开发者工具复制 cookie 或 token 粘进来。

## 为什么做成通用的

每个站点要的字段都不一样（`sessionid` / `ssoSessionId` / `sid_tt`…），而且**字段名会变**。
硬编码字段名等于把"上游随时会改"变成"我们随时会坏"。

所以这里**不猜具体字段**：
- cookie 型：用户贴整段 `k=v; k2=v2`，原样存、原样用
- token 型：用户贴一段 token 字符串

插件只负责解析结构（是不是合法 cookie？有没有至少一个键值对？），不判断哪个字段"对"。
对不对由上游决定——**我们照原样转发，上游认就认，不认就有可读的错误**。

## 边界

- 🔴 **凭据只进 `state.json`（0600/ACL 收紧），永不回显**：`public_view` 只给"配没配"。
- 解析是**纯函数**，不联网——便于直接单测。
- 用户的粘贴内容可能有前后空白、多余引号、`Cookie:` 前缀（从 F12 复制常带），都要容错。
"""
from __future__ import annotations

import re
from typing import Any

#: 9 个走粘贴登录的渠道。`kind` 决定用户贴什么。
#:
#: `hint` 是给用户看的操作指引——**必须具体到"打开哪个页面、复制哪一段"**，
#: 否则用户只能瞎猜，比不给提示更糟。
PASTE_CHANNELS: dict[str, dict[str, str]] = {
    "accio": {
        "kind": "cookie",
        "label": "Accio",
        "login_page": "https://www.accio-ai.com",
        "hint": "在 Accio 网页登录后，按 F12 → Network → 刷新页面 → 点任意一条请求 → "
                "复制 Request Headers 里 Cookie 的整行值，粘贴到下面。",
    },
    "astudio": {
        "kind": "cookie",
        "label": "AStudio",
        "login_page": "https://agent.xfyun.cn",
        "hint": "在 AStudio 网页登录后，F12 → Network → 任一请求 → 复制 Cookie 整行值。",
    },
    "autoclaw": {
        "kind": "cookie",
        "label": "AutoClaw 国际",
        "login_page": "https://autoglm.ai",
        "hint": "在 AutoClaw 国际站登录后，F12 → Network → 任一请求 → 复制 Cookie 整行值。",
    },
    "autoclaw-cn": {
        "kind": "cookie",
        "label": "AutoClaw 国内",
        "login_page": "https://autoglm.zhipuai.cn",
        "hint": "在 AutoClaw 国内站登录后，F12 → Network → 任一请求 → 复制 Cookie 整行值。"
                "（国内站与国际站账号不互通，别贴错站点）",
    },
    "monkeycode": {
        "kind": "cookie",
        "label": "MonkeyCode",
        "login_page": "https://monkeycode.ai",
        "hint": "在 MonkeyCode 登录后，F12 → Network → 任一请求 → 复制 Cookie 整行值。",
    },
    "monkeycode-intl": {
        "kind": "cookie",
        "label": "MonkeyCode 国际",
        "login_page": "https://monkeycode.ai/global",
        "hint": "在 MonkeyCode 国际站登录后，F12 → Network → 任一请求 → 复制 Cookie 整行值。",
    },
    "baizhi": {
        "kind": "apikey",
        "label": "百智云",
        "login_page": "https://baizhi.cloud",
        "hint": "在百智云控制台创建 API Key（通常以 sk- 开头），把整串 key 粘贴到下面。",
    },
    "magicrew": {
        "kind": "cookie",
        "label": "超级麦吉",
        "login_page": "https://letsmagic.cn",
        "hint": "在超级麦吉网页登录后，F12 → Network → 任一请求 → 复制 Cookie 整行值。",
    },
    "magicrew-intl": {
        "kind": "cookie",
        "label": "MagiCrew 国际",
        "login_page": "https://magicrew.ai",
        "hint": "在 MagiCrew 国际站登录后，F12 → Network → 任一请求 → 复制 Cookie 整行值。"
                "（国际站需要组织码，若登录后仍报错请检查该账号是否已加入组织）",
    },
}

#: 从 F12 直接复制时常带的前缀/包裹，都要剥掉。
_PREFIXES = ("cookie:", "authorization:", "bearer ")
#: 单个 cookie 值允许的长度上限（防止误粘整个 HAR）。
MAX_LEN = 20000


class PasteError(Exception):
    """粘贴内容不可用。`message` 直接给用户看。"""


def normalize(raw: str) -> str:
    """剥掉常见前缀、引号与多余空白。

    从浏览器复制时经常拿到 `Cookie: a=b; c=d` 或 `"a=b"`，用户不该因为这种细节失败。
    """
    text = (raw or "").strip()
    if not text:
        raise PasteError("没有粘贴任何内容")
    lowered = text.lower()
    for prefix in _PREFIXES:
        if lowered.startswith(prefix):
            text = text[len(prefix):].strip()
            lowered = text.lower()
            break
    # 整段被引号包住（复制 JSON 字段值时常见）
    if len(text) >= 2 and text[0] == text[-1] and text[0] in ("'", '"'):
        text = text[1:-1].strip()
    if len(text) > MAX_LEN:
        raise PasteError(f"内容过长（{len(text)} 字符，上限 {MAX_LEN}）；请只粘贴 Cookie 那一行")
    return text


def parse_cookie(raw: str) -> dict[str, str]:
    """把 `k=v; k2=v2` 解析成字典。

    容错：多余分号、空段、只有键没有值、值里含 `=`（cookie 值常含 base64 的 `=`）。
    """
    text = normalize(raw)
    pairs: dict[str, str] = {}
    for segment in text.split(";"):
        piece = segment.strip()
        if not piece or "=" not in piece:
            continue
        key, _, value = piece.partition("=")
        key = key.strip()
        value = value.strip()
        if not key or not value:
            continue
        pairs[key] = value
    if not pairs:
        # 用户常把 token 当 cookie 贴（`Authorization: Bearer xxx` 里没有 `=`）。
        # 与其说"格式不对"，不如直接告诉他这里要的是什么。
        if "=" not in text:
            raise PasteError(
                "这看起来是一段 token，但当前渠道要的是 Cookie。"
                "请到 F12 → Network → 任一请求 → Request Headers → 复制 Cookie 那一行的整段值"
                "（形如 name=value; name2=value2）。"
            )
        raise PasteError("没解析出任何 Cookie（格式应形如 name=value; name2=value2）")
    return pairs


def parse_apikey(raw: str) -> str:
    text = normalize(raw)
    # 多了空格/换行会让上游 401，这里去掉所有空白。
    cleaned = re.sub(r"\s+", "", text)
    if not cleaned:
        raise PasteError("没有粘贴 API Key")
    if len(cleaned) < 8:
        raise PasteError(f"API Key 太短（{len(cleaned)} 字符），像是没复制全")
    return cleaned


def build_credential(channel: str, raw: str) -> dict[str, Any]:
    """按渠道类型解析用户粘贴的内容，返回可存进号池的凭据。

    🔴 返回的东西会**原样**存进 `state.json`，所以这里只放必要字段。
    """
    spec = PASTE_CHANNELS.get(channel)
    if spec is None:
        raise PasteError(f"这个渠道不支持粘贴登录：{channel}")
    kind = spec["kind"]
    if kind == "cookie":
        cookies = parse_cookie(raw)
        return {
            "kind": "cookie",
            "cookies": cookies,
            # 调用上游时原样带上；字段名不在我们这边判断。
            "cookie_header": "; ".join(f"{k}={v}" for k, v in cookies.items()),
            "user_name": f"{spec['label']} 账号",
        }
    if kind == "apikey":
        key = parse_apikey(raw)
        return {
            "kind": "apikey",
            "api_key": key,
            "user_name": f"{spec['label']} API Key",
        }
    raise PasteError(f"未知的凭据类型：{kind}")


def public_credential(channel: str, credential: dict[str, Any] | None) -> dict[str, Any]:
    """对外的凭据视图：**只说配没配、配了几个字段**，绝不回显内容。"""
    spec = PASTE_CHANNELS.get(channel) or {}
    if not credential:
        return {"configured": False, "kind": spec.get("kind", ""), "field_count": 0}
    cookies = credential.get("cookies") or {}
    return {
        "configured": True,
        "kind": str(credential.get("kind") or spec.get("kind", "")),
        # 只报数量，不报名字——名字本身也可能泄露信息（比如带用户 id 的键）。
        "field_count": len(cookies) if isinstance(cookies, dict) else 1,
    }


def channel_specs() -> list[dict[str, Any]]:
    """给面板用的清单：哪些渠道可以粘贴、要粘什么。"""
    return [
        {
            "id": cid,
            "label": spec["label"],
            "kind": spec["kind"],
            "login_page": spec["login_page"],
            "hint": spec["hint"],
        }
        for cid, spec in PASTE_CHANNELS.items()
    ]
