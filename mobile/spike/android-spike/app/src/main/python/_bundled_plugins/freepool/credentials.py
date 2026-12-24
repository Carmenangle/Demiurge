"""登录凭据的**持久化适配**（P0-1）：把各适配器五花八门的返回归一成号池账号。

## 为什么需要这一层

2026-12-01 交接实测到的数据丢失级缺陷：

    适配器 done → serve._login_status 走 upsert_pool_account()
    → 那个函数只认 {access_key_id, secret_access_key, security_token}（CodeArts 的 AK/SK 形态）
    → 其余 11 个渠道返回 access_token / session / cookies，一个字段都匹配不上
    → 函数静默 return，账号没进号池
    → 但前端照样显示"账号已加入号池"

后果比"登录失败"更糟：用户以为号有了，实际什么都没有，还无从发现。

## 设计边界

1. **按渠道声明凭据形态**，而不是把 CodeArts 的字段当通用合同。
   形态决定三件事：主 key 取哪个字段、`Authorization` 怎么带、能不能真的发请求。
2. 🔴 **绝不虚报"可聊天"**。只有 `base_url` 与请求协议都明确的渠道才给 `chat_ready=True`；
   其余一律如实标"凭据已保存，上游协议未实现"。这是交接文档 §8 的红线。
3. **纯函数 + 显式入参**：不读环境、不联网、不碰 STORE，便于直接单测。
4. **永不回显凭据**：返回值只描述"存了哪种、能不能用"，`public_view` 那一侧还要再抹一次。

## 与 `adapters/paste.py` 的分工

`paste.py` 管"用户粘进来的一段文本怎么解析"（Cookie 字符串 → 字典）；
本模块管"解析完/登录完的凭据怎么变成号池里的一个账号"。两者都产出 `kind`，
口径必须一致，`test_credentials.py` 有断言锁住。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

#: 凭据形态 → 该形态"主 key"的字段优先级。
#:
#: 顺序有意义：`session` 类渠道同时带 session 与 userid 时，主 key 必须是 session。
_PRIMARY_FIELDS: dict[str, tuple[str, ...]] = {
    "bearer": ("access_token", "refresh_token"),
    "aksk": ("access_key_id",),
    "cookie": ("cookie_header",),
    "session": ("session",),
    # 手工加的通用上游（`/admin/accounts`）：key 由用户自己填，形态未知。
    "apikey": ("api_key",),
}


@dataclass(frozen=True)
class CredentialSpec:
    """一个渠道"登录成功后会得到什么"的声明。"""

    #: 凭据形态：bearer / aksk / cookie / session / apikey。
    kind: str
    #: 该形态**能不能**直接发 OpenAI 兼容请求。
    #: 🔴 只有 bearer/apikey 能；cookie/session/aksk 都要各自的专有协议（本插件未实现）。
    chat_capable: bool
    #: 给用户看的下一步说明。`chat_capable=False` 时必须解释**为什么不能用**。
    note: str = ""


#: 渠道 → 凭据形态。**只登记真实现过登录器或粘贴器的渠道**。
#:
#: 没登记的渠道走 `_default_spec()`：按凭据里出现的字段推断，推断不出就如实报"未知形态"，
#: 绝不默认成"能聊天"——那正是 P0-1 的同类错误换了个位置复发。
CHANNEL_SPECS: dict[str, CredentialSpec] = {
    # ── AK/SK 签名类（CodeArts）：华为云 Signature V4，不是 Bearer ──
    "codearts": CredentialSpec(
        kind="aksk", chat_capable=False,
        note="CodeArts 凭据是华为云 AK/SK/ST 签名凭据，需按 Signature V4 签名调用；本插件尚未实现该上游协议",
    ),
    # ── 标准 Bearer token 类（OAuth/设备码换到的 access_token） ──
    "trae": CredentialSpec(kind="bearer", chat_capable=False,
                           note="已保存授权 token；TRAE 上游是私有协议，尚未实现对话调用"),
    "qoder": CredentialSpec(kind="bearer", chat_capable=False,
                            note="已保存授权 token；Qoder 上游是私有协议，尚未实现对话调用"),
    "qodercn": CredentialSpec(kind="bearer", chat_capable=False,
                              note="已保存授权 token；Qoder 国内站上游是私有协议，尚未实现对话调用"),
    "minimax": CredentialSpec(kind="bearer", chat_capable=False,
                              note="已保存授权 token；MiniMax Code 上游尚未实现对话调用"),
    "cline": CredentialSpec(kind="bearer", chat_capable=False,
                            note="已保存授权 token；Cline 上游尚未实现对话调用"),
    "zcode": CredentialSpec(kind="bearer", chat_capable=False,
                            note="已保存会话 token；ZCode 上游尚未实现对话调用"),
    "lobsterai": CredentialSpec(kind="bearer", chat_capable=False,
                                note="已保存授权 token；LobsterAI 上游尚未实现对话调用"),
    "buddy": CredentialSpec(kind="bearer", chat_capable=False,
                            note="已保存授权 token；WorkBuddy 上游尚未实现对话调用"),
    "workbuddy": CredentialSpec(kind="bearer", chat_capable=False,
                                note="已保存授权 token；WorkBuddy 上游尚未实现对话调用"),
    "doubao": CredentialSpec(kind="cookie", chat_capable=False,
                             note="已保存浏览器 Cookie；豆包上游是私有协议（需完整 cookie 集与签名），尚未实现"),
    "raccoon": CredentialSpec(kind="bearer", chat_capable=False,
                              note="已保存短信登录得到的 token；Raccoon 上游尚未实现对话调用"),
    "loomy": CredentialSpec(kind="session", chat_capable=False,
                            note="已保存 Loomy 绑定 session；上游尚未实现对话调用"),
    # ── 粘贴凭据类 ──
    **{
        cid: CredentialSpec(kind="cookie", chat_capable=False,
                            note="已保存，但 Cookie 不能当 Bearer 用；该渠道上游协议尚未实现")
        for cid in ("accio", "astudio", "autoclaw", "autoclaw-cn",
                    "monkeycode", "monkeycode-intl", "magicrew", "magicrew-intl")
    },
    "baizhi": CredentialSpec(kind="apikey", chat_capable=False,
                             note="已保存 API Key；请在「模型」页填写 base_url 与模型后刷新目录才可聊天"),
}


#: 渠道显示名（账号名兜底用）。**不要**用 `CredentialSpec.kind` 兜底——
#: `bearer` / `cookie` 是凭据形态，不是账号名（2026-12-01 用户实锤）。
CHANNEL_LABELS: dict[str, str] = {
    "codearts": "CodeArts", "trae": "TRAE", "qoder": "Qoder 国际版",
    "qodercn": "Qoder 国内版", "minimax": "MiniMax Code", "cline": "Cline",
    "zcode": "ZCode", "lobsterai": "LobsterAI", "buddy": "WorkBuddy 国内版",
    "workbuddy": "WorkBuddy 国际版", "doubao": "豆包", "raccoon": "Raccoon",
    "loomy": "Loomy", "accio": "Accio", "astudio": "AStudio",
    "autoclaw": "AutoClaw 国际", "autoclaw-cn": "AutoClaw 国内",
    "monkeycode": "MonkeyCode", "monkeycode-intl": "MonkeyCode 国际",
    "magicrew": "超级麦吉", "magicrew-intl": "MagiCrew 国际", "baizhi": "百智云",
}


def _default_spec(credential: dict[str, Any]) -> CredentialSpec:
    """未登记渠道的兜底推断：按**实际字段**判断形态，不猜"应该是什么"。

    CodeArts 的字段名曾在没有登记时被当成通用合同（P0-1 的成因），所以这里宁可
    报"未知形态、不可聊天"，也不做乐观假设。
    """
    if credential.get("access_key_id") and credential.get("security_token"):
        return CHANNEL_SPECS["codearts"]
    if credential.get("access_token"):
        return CredentialSpec(kind="bearer", chat_capable=False,
                              note="已保存授权 token；该渠道上游协议尚未实现")
    if credential.get("cookie_header") or credential.get("cookies"):
        return CredentialSpec(kind="cookie", chat_capable=False,
                              note="已保存 Cookie；该渠道上游协议尚未实现")
    if credential.get("session"):
        return CredentialSpec(kind="session", chat_capable=False,
                              note="已保存会话凭据；该渠道上游协议尚未实现")
    if credential.get("api_key"):
        return CredentialSpec(kind="apikey", chat_capable=False,
                              note="已保存 API Key；需要 base_url 与模型才能对接上游")
    return CredentialSpec(kind="", chat_capable=False,
                          note="没认出来这是什么凭据形态，未入池")


def spec_for(channel: str, credential: dict[str, Any] | None = None) -> CredentialSpec:
    """渠道的凭据声明；未登记时按凭据字段兜底推断。"""
    known = CHANNEL_SPECS.get(channel)
    if known is not None:
        return known
    return _default_spec(credential or {})


def primary_key(kind: str, credential: dict[str, Any]) -> str:
    """按形态取"主 key"（塞进 `Account.api_key` 的那一串）。

    AK/SK 例外：CodeArts 需要 AK/SK/ST **三段**，用换行拼起来（既有格式，别改——
    老数据与新数据要能被同一个读取方解析）。
    """
    if kind == "aksk":
        access = str(credential.get("access_key_id") or "")
        secret = str(credential.get("secret_access_key") or "")
        token = str(credential.get("security_token") or "")
        if not access or not token:
            return ""
        return f"{access}\n{secret}\n{token}"
    for key in _PRIMARY_FIELDS.get(kind, ()):
        value = credential.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    # 形态没登记到主字段：按通用优先级兜一次，仍取不到就空（调用方据此判失败）。
    for key in ("access_token", "api_key", "cookie_header", "session",
                "access_key_id", "refresh_token"):
        value = credential.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def build_account_fields(channel: str, credential: dict[str, Any] | None) -> dict[str, Any]:
    """把一次登录/粘贴的凭据转成**写号池需要的字段**。

    返回 `{}` 表示"这次凭据不可用"——调用方必须据此**拒绝报成功**，
    而不是像 P0-1 那样静默 return 却让前端显示加入成功。
    """
    if not isinstance(credential, dict) or not credential:
        return {}
    spec = spec_for(channel, credential)
    key = primary_key(spec.kind, credential)
    if not key:
        return {}
    user = str(credential.get("user_name") or credential.get("nickname") or "").strip()
    return {
        # 🔴 账号名优先用真实用户名；**退回时用渠道显示名，不能用 `kind`**。
        # 早先写 `spec.kind` 兜底，结果界面上出现一个叫 "bearer" 的账号
        # （2026-12-01 用户实锤："bearer 0 个模型"）。
        "name": user or CHANNEL_LABELS.get(channel) or channel,
        "api_key": key,
        "credential_kind": spec.kind,
        # 快照保留 refresh_token 等（public_view 会整块抹掉，不会外泄）。
        "credential_meta": dict(credential),
        "chat_ready": spec.chat_capable,
        "note": spec.note,
    }


def describe(channel: str, credential: dict[str, Any] | None) -> dict[str, Any]:
    """对外（HTTP 响应 / UI）的凭据描述：**只讲形态与能力，不含任何凭据内容**。"""
    spec = spec_for(channel, credential)
    meta = credential if isinstance(credential, dict) else {}
    return {
        "channel": channel,
        "kind": spec.kind,
        "chat_ready": spec.chat_capable,
        "note": spec.note,
        "user_name": str(meta.get("user_name") or meta.get("nickname") or ""),
        "expires_at": str(meta.get("expires_at") or ""),
        # 只给"有没有"，不给值。
        "has_refresh": bool(meta.get("refresh_token")),
        "persisted": False,
    }
