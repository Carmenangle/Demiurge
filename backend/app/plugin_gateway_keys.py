"""services 侧代取「已声明的本地插件网关口令」的薄入口。

import-linter 合同禁止 `app.services → app.plugin_runtime`（装载器只做装载与校验）。
聊天路径需要在模型卡 API Key 为空时向本地插件网关补拿口令，但 services 不能直接
依赖装载器。这里做成**无依赖的注册表**：`plugin_runtime` 在日常导入时注册它的
解析函数（依赖方向：plugin_runtime → 本模块；services → 本模块，不形成 services →
plugin_runtime 的静态边）。未注册（纯服务单测/CLI）时返回空串，让原 401 如实暴露。
"""
from __future__ import annotations

import threading
from collections.abc import Callable
from urllib.parse import urlsplit

_resolver: Callable[[str], str] | None = None
_admins: dict[str, tuple[tuple[str, int], str]] = {}
_lock = threading.Lock()


def _local_address(url: str) -> tuple[str, int] | None:
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError:
        return None
    if (parsed.scheme != "http" or parsed.hostname not in ("127.0.0.1", "localhost", "::1")
            or parsed.username is not None or port is None):
        return None
    return parsed.hostname, port


def register_admin(provider_id: str, url: str, token: str) -> None:
    address = _local_address(url)
    if address is None:
        raise ValueError("托管网关管理面必须使用带端口的本机 HTTP 地址")
    with _lock:
        _admins[provider_id] = (address, token)


def unregister_admin(provider_id: str) -> None:
    with _lock:
        _admins.pop(provider_id, None)


def admin_headers(url: str, *, provider_id: str = "freepool") -> dict[str, str]:
    address = _local_address(url)
    if address is None:
        return {}
    with _lock:
        registered = _admins.get(provider_id)
        if registered and registered[0] == address:
            return {"Authorization": f"Bearer {registered[1]}"}
    return {}


def register_chat_resolver(resolver: Callable[[str], str]) -> None:
    """由 `plugin_runtime` 在模块导入时登记解析函数（幂等覆盖）。"""
    global _resolver
    _resolver = resolver


def resolve_chat_gateway_key(base_url: str) -> str:
    """空 key + 已声明的本地插件网关 → 网关口令；其余情况返回空串（不抛错）。"""
    resolver = _resolver
    if resolver is None:
        return ""
    try:
        return resolver(base_url) or ""
    except Exception:  # noqa: BLE001 - 代取失败不能影响正常模型调用，让原 401 如实暴露
        return ""
