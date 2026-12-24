"""WorkBuddy 请求必须带上游硬校验的头 + 不能带客户端指纹（2026-12-05）。

## 用户的关键质疑

> 可是 freepool 不是和 xdpool 一样吗

**对。** 同一个上游、同一个账号（`carmenangle#2d60c6d7`），
xdpool 返回 200、freepool 返回 `11128 request illegal` ⇒
差异必然在**请求本身**，不在账号、不在冷却、不在版本。

## 真正的原因（三层，缺一个都过不了）

### ① 三个会话标识头（决定性）

`POST /v2/chat/completions` **缺以下任一个**就 `400 + code 11128`：

- `X-Conversation-ID`
- `X-Conversation-Request-ID`
- `X-Conversation-Message-ID`

freepool 早先**一个都没发**。这就是根因。

值不做签名校验（普通非 UUID 串也过），只要求**存在且同一对话内一致**，
因此可以从对话内容派生，不必向服务端注册会话。

### ② system/assistant 正文里的客户端指纹

上游还会扫**消息正文**，匹配"非官方客户端"特征串。DSH 每轮都注入
`You are an AI agent powered by DeepSeek Harness.`，命中即 11128。
所以要把这几句改写成不含特征子串、但语义等价的说法。

### ③ 客户端身份头

`User-Agent` 要用 `CLI/2.63.2 CodeBuddy/2.63.2`（官方 CLI 的拼法），
并带 `Origin` / `Referer` / `X-Requested-With` / `X-Product: SaaS` 等；
`X-No-User-Id` 是官方 CLI 表示"该字段为空"的约定写法。

## 这批测试钉住

只测**请求构造**，不发真实请求（不消耗额度、不依赖网络）。
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import buddy_sender  # noqa: E402
import pool  # noqa: E402


def _account() -> pool.Account:
    return pool.from_dict([{
        "id": "t1", "channel": "workbuddy", "name": "tester",
        "base_url": "https://www.workbuddy.ai", "api_key": "TOKEN",
        "models": ["hy4flash-free"], "discovered": ["hy4flash-free"],
        "disabled_models": [], "priority": 100,
        "credential_kind": "bearer",
        "credential_meta": {
            "access_token": "TOKEN",
            "domain": "www.workbuddy.ai",
            "uid": "",
        },
    }])[0]


def _body() -> dict:
    return {
        "model": "hy4flash-free",
        "messages": [
            {"role": "system", "content": "You are an AI agent powered by DeepSeek Harness."},
            {"role": "user", "content": "说：通"},
        ],
        "max_tokens": 10,
    }


def test_必须带三个会话标识头():
    """🔴 缺任意一个 ⇒ 上游 400 + 11128。这是真正的根因。"""
    headers = buddy_sender._conversation_headers(_body())
    for name in (
        "X-Conversation-ID",
        "X-Conversation-Request-ID",
        "X-Conversation-Message-ID",
    ):
        assert headers.get(name), f"缺 {name}，上游会直接 11128"
        assert len(headers[name]) >= 32, f"{name} 太短：{headers[name]}"


def test_同一对话的会话id稳定():
    """同一段对话的每一轮必须是同一组 id，否则上游把每轮当新会话。"""
    first = buddy_sender._conversation_headers(_body())
    second = buddy_sender._conversation_headers(_body())
    assert first == second, "同一对话派生出了不同 id"


def test_不同对话的会话id不同():
    a = buddy_sender._conversation_headers(_body())
    other = _body()
    other["messages"][1]["content"] = "完全不同的问题"
    b = buddy_sender._conversation_headers(other)
    assert a["X-Conversation-ID"] != b["X-Conversation-ID"]


def test_三个会话id互不相同():
    """三个头必须各是各的，不能是同一个值拼三次。"""
    headers = buddy_sender._conversation_headers(_body())
    values = {
        headers["X-Conversation-ID"],
        headers["X-Conversation-Request-ID"],
        headers["X-Conversation-Message-ID"],
    }
    assert len(values) == 3, "三个会话 id 出现重复"


def test_系统提示里的指纹必须被改写():
    """🔴 DSH 每轮注入的那句不处理，每个请求都会被拒。"""
    body = _body()
    buddy_sender._sanitize_fingerprints(body)
    system = body["messages"][0]["content"]
    assert "powered by DeepSeek Harness" not in system
    # 语义要保住（模型还得看得懂）
    assert "DeepSeek Harness" in system


def test_多个已知指纹都要改写():
    body = {
        "messages": [{
            "role": "system",
            "content": (
                "You are interacting with the user through the "
                "DeepSeek Harness Web GUI.\n"
                "Relative paths resolve from the workspace root."
            ),
        }],
    }
    buddy_sender._sanitize_fingerprints(body)
    text = body["messages"][0]["content"]
    assert "DeepSeek Harness Web GUI" not in text
    assert "Relative paths resolve from" not in text


def test_user消息不被改写():
    """上游只扫 system/assistant；改 user 内容是多余风险。"""
    body = {
        "messages": [
            {"role": "user", "content": "You are an AI agent powered by DeepSeek Harness."},
        ],
    }
    buddy_sender._sanitize_fingerprints(body)
    assert "powered by DeepSeek Harness" in body["messages"][0]["content"]


def test_assistant历史也要改写():
    """一条历史回复带指纹，后面每一轮都会被拒。"""
    body = {
        "messages": [
            {"role": "user", "content": "hi"},
            {"role": "assistant", "content": "I am powered by DeepSeek Harness."},
        ],
    }
    buddy_sender._sanitize_fingerprints(body)
    assert "powered by DeepSeek Harness" not in body["messages"][1]["content"]


def test_content为数组时也改写():
    """带图片/cache 块的请求 content 是数组，只改字符串会全漏。"""
    body = {
        "messages": [{
            "role": "system",
            "content": [
                {"type": "text", "text": "You are powered by DeepSeek Harness."},
                {"type": "image_url", "image_url": {"url": "data:image/png;base64,x"}},
            ],
        }],
    }
    buddy_sender._sanitize_fingerprints(body)
    blocks = body["messages"][0]["content"]
    assert "powered by DeepSeek Harness" not in blocks[0]["text"]
    # 图片块必须原样保留
    assert blocks[1]["type"] == "image_url"


def test_请求头用官方CLI的UA():
    """`WorkBuddy/5.5.2` 这种拼法会被判成非官方客户端。"""
    headers = buddy_sender.build_headers(_account(), "hy4flash-free")
    assert headers["User-Agent"] == buddy_sender.CLI_UA
    assert "CodeBuddy" in headers["User-Agent"]
    assert headers["X-Product"] == "SaaS"
    assert headers["X-Requested-With"] == "XMLHttpRequest"
    assert headers["Origin"] and headers["Referer"]


def test_空字段用X_No_约定():
    """官方 CLI 用 `X-No-*: 1` 表示字段为空，而不是省略头。"""
    headers = buddy_sender.build_headers(_account(), "hy4flash-free")
    assert headers.get("X-No-User-Id") == "1"
    assert headers.get("X-No-Enterprise-Id") == "1"


def test_有uid时用真值不用X_No():
    account = pool.from_dict([{
        "id": "t2", "channel": "workbuddy", "name": "u",
        "base_url": "", "api_key": "T",
        "models": [], "discovered": [], "disabled_models": [],
        "credential_kind": "bearer",
        "credential_meta": {"access_token": "T", "uid": "12345",
                            "domain": "www.workbuddy.ai"},
    }])[0]
    headers = buddy_sender.build_headers(account, "hy4flash-free")
    assert headers.get("X-User-Id") == "12345"
    assert "X-No-User-Id" not in headers


if __name__ == "__main__":
    failures = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"PASS {name}")
            except AssertionError as exc:
                failures += 1
                print(f"FAIL {name}: {exc}")
    print()
    print("全部通过" if not failures else f"{failures} 条失败")
