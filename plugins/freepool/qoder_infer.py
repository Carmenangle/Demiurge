"""Qoder 加密推理：用 WASM 生成带签名的请求（url / headers / body）。

## 它在整条链路里的位置

```
登录 → access_token + machine_id
  ↓
QoderEncryptedClient.build_request(...)   ← 本模块
  ↓  （WASM 算出 Authorization: Bearer COSY.<载荷>.<签名>）
POST <url>  → SSE 流
```

## 为什么不能自己拼 Authorization

Qoder 的推理端点要 `Bearer COSY.<加密载荷>.<签名>`，签名由官方
`qoder-auth-wasm.wasm` 产出。用普通 `Bearer <access_token>` 会得到
`403 Signature invalid`（xdpool 源码原话）。

## 参数顺序的坑（已踩）

`requestresult_url(stack, ptr)` —— **栈指针在前、结果指针在后**，与直觉相反。
xdpool 源码里专门标了 `⚠️ 参数顺序：(栈指针, ptr)`。
"""
from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any

from qoder_wasm import COSY_VERSION, WasmGlueError, load_glue

#: 官方客户端的 metadata（`clientMetadata`）。它参与签名，不能省字段。
CLIENT_METADATA: dict[str, str] = {
    "client_type": "5",
    "business_product": "cli",
    "business_type": "agent",
    "scene": "assistant",
}

#: 推理端点（xdpool 的 `encryptedInferBase`）。
ENCRYPTED_INFER_HOSTS: dict[str, str] = {
    "qoder": "https://api2.qoder.sh",
    "qodercn": "https://gateway.qoder.com.cn",
}


class EncryptedInferError(RuntimeError):
    """生成加密请求失败。"""


def _compact(payload: Any) -> str:
    """紧凑 JSON：WASM 会对**字节**做签名，空白差异会改签名（但两端都是自算的，
    所以真正要紧的是与上游一致——用紧凑形式最稳）。"""
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


class QoderEncryptedClient:
    """一次推理请求的签名器。用完即可丢弃（context 是每次构造的）。"""

    def __init__(self, glue: Any, context: int, host: str):
        self._glue = glue
        self._context = context
        self._host = host

    @classmethod
    def create(
        cls,
        *,
        wasm_path: Path,
        channel: str,
        uid: str,
        access_token: str,
        machine_id: str,
        organization_id: str = "",
        organization_tags: list[str] | None = None,
        data_policy_agreed: bool = False,
    ) -> "QoderEncryptedClient":
        """起一个签名器。`uid` 缺失时用 machine_id 兜底（上游只当标识用）。"""
        host = ENCRYPTED_INFER_HOSTS.get(channel)
        if host is None:
            raise EncryptedInferError(f"该渠道没有加密推理端点：{channel}")
        glue = load_glue(wasm_path)

        # 第一步：让 WASM 算出运行时鉴权字段（encrypt_user_info / key）。
        runtime_payload = _compact({
            "uid": uid,
            "security_oauth_token": access_token,
            "organization_id": organization_id,
            "organization_tags": organization_tags or [],
            "data_policy_agreed": data_policy_agreed,
        })
        raw = glue.call_string(lambda stack: glue.exports["generate_runtime_auth_fields"](
            glue.store, stack, glue.write_string(runtime_payload), glue.last_length))
        fields = json.loads(raw)

        # 第二步：用这些字段构造 QoderContext。
        user_info = _compact({
            "uid": uid,
            "encrypt_user_info": fields.get("encrypt_user_info", ""),
            "key": fields.get("key", ""),
            "organization_id": organization_id,
            "organization_tags": organization_tags or [],
            "data_policy_agreed": data_policy_agreed,
        })
        context = glue.call_pointer(lambda stack: glue.exports["qodercontext_new"](
            glue.store, stack,
            glue.write_string(machine_id), glue.last_length,
            glue.write_string(COSY_VERSION), glue.last_length,
            glue.write_string(user_info), glue.last_length,
            glue.write_string(_compact(CLIENT_METADATA)), glue.last_length,
        ))
        return cls(glue, context, host)

    def build_request(
        self,
        *,
        model_key: str,
        messages: list[dict[str, Any]],
        user_text: str = "",
        system_text: str = "",
        tools: list[dict[str, Any]] | None = None,
        max_tokens: int | None = None,
        reasoning_effort: str | None = None,
        display_name: str = "",
        context_window: int | None = None,
        supports_image: bool = True,
        supports_thinking: bool = False,
        model_source: str = "system",
    ) -> dict[str, Any]:
        """生成 `{url, headers, body}`。`headers` 必须**原样透传**。

        🔴 其中 `Authorization` 是 WASM 生成的 `Bearer COSY.<载荷>.<签名>`；
        用 token 覆盖会 `403 Signature invalid`。
        """
        request_id = str(uuid.uuid4())
        text = user_text or _last_user_text(messages)
        parameters: dict[str, Any] = {}
        if max_tokens is not None:
            parameters["max_tokens"] = max_tokens
        if reasoning_effort is not None:
            parameters["reasoning_effort"] = reasoning_effort
            parameters["enable_thinking"] = reasoning_effort != "none"
        if context_window is not None:
            parameters["context_length"] = context_window

        history = messages if messages else [{"role": "user", "content": text}]
        payload = {
            "request_id": request_id,
            "request_set_id": request_id,
            "chat_record_id": request_id,
            "session_id": str(uuid.uuid4()),
            "stream": True,
            "chat_task": "FREE_INPUT",
            "chat_context": {
                "text": text,
                "features": [],
                "extra": {
                    "context": [],
                    "modelConfig": {"key": model_key, "is_reasoning": supports_thinking},
                    "originalContent": text,
                },
                "chatPrompt": "",
                "imageUrls": None,
            },
            "is_reply": True,
            "is_retry": False,
            "source": 1,
            "version": "3",
            "agent_id": "agent_common",
            "task_id": "common",
            "session_type": "qodercli",
            "aliyun_user_type": "",
            "model_config": {
                "key": model_key,
                "display_name": display_name,
                "model": "",
                "format": "openai",
                "is_vl": supports_image,
                "is_reasoning": supports_thinking,
                "api_key": "",
                "url": "",
                "source": model_source,
                "max_input_tokens": context_window or 200_000,
            },
            "custom_model": None,
            "system": (
                [{"type": "text", "text": system_text}] if system_text else []
            ),
            "messages": history,
            "tools": tools or [],
            "parameters": parameters,
            # 🔴 `business` 必填：服务端按它选路由池，缺了会落到故障节点
            # （xdpool 实测：qfmodel 恒报 `[FAIL]node:... msg:Execution failed`）。
            "business": {"type": "agent"},
        }

        body_text = _compact(payload)
        glue = self._glue
        result = glue.call_pointer(lambda stack: glue.exports["qodercontext_prepareInferRequest"](
            glue.store, stack, self._context,
            glue.write_string(self._host), glue.last_length,
            glue.write_string(body_text), glue.last_length,
            glue.write_string(model_key), glue.last_length,
            glue.write_string(model_source), glue.last_length,
        ))

        # 🔴 先读 url/body 再 take headers：headers 会消费 result 上的引用。
        url = glue.result_text("requestresult_url", result)
        body = glue.result_text("requestresult_body", result)
        header_map = glue.take_object(
            glue.exports["requestresult_headers"](glue.store, result))
        headers: dict[str, str] = {}
        iterable = header_map.to_dict() if hasattr(header_map, "to_dict") else {}
        for key, value in (iterable or {}).items():
            headers[str(key)] = str(value)

        if not url:
            raise EncryptedInferError("WASM 没有产出请求地址（签名失败）")
        return {"url": url, "headers": headers, "body": body or body_text}


def _last_user_text(messages: list[dict[str, Any]]) -> str:
    """取最后一条 user 消息的文本（Qoder 的 chat_context.text 用它）。"""
    for message in reversed(messages or []):
        if message.get("role") != "user":
            continue
        content = message.get("content")
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            return "".join(
                str(block.get("text", "")) for block in content
                if isinstance(block, dict) and block.get("type") == "text"
            )
    return ""


__all__ = [
    "CLIENT_METADATA",
    "ENCRYPTED_INFER_HOSTS",
    "EncryptedInferError",
    "QoderEncryptedClient",
    "WasmGlueError",
]
