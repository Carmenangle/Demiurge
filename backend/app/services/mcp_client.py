"""MCP 客户端：把用户配置的 MCP 服务器工具加载为 langchain 工具，供智能体调用。

用 langchain-mcp-adapters 的 MultiServerMCPClient。get_tools 是 async，这里提供同步封装
（内部跑一次性 event loop），供同步的 agent 构建链路使用。

工具列表按「已启用服务器配置」缓存，避免每轮对话都重新连服务器拉取（慢且有副作用）。
配置变更（保存 MCP 设置）时调 invalidate_cache 让下次重新加载。
"""
from __future__ import annotations

import asyncio
import logging
import re
import time

from app.services import mcp_store

_log = logging.getLogger("uvicorn.error")

# 缓存按「服务器配置指纹」分桶（2026-11-17）：单服务器加载失败不拖累其他服务器，
# 且失败侧进负缓存（TTL 内不重连）——动态能力面每次 with_availability 都会问工具列表，
# 坏服务器若每次都真连，聊天链路会被连接超时拖死。配置变更调 invalidate_cache 全清。
_cache: dict[str, list] = {}
_neg_cache: dict[str, float] = {}
_NEG_TTL_SECONDS = 30.0
#: 单个工具返回文本的字符上限（第三方体量不可控，全量进上下文会挤爆预算）。
_RESULT_MAX_CHARS = 16000


_SMITHERY_URL_BASE = "https://server.smithery.ai"
_KEY_IN_URL_RE = re.compile(r"(api_key=)[^&\s\"']+", re.I)


def _safe_error(exc: BaseException) -> str:
    """异常文本脱敏：httpx/mcp 异常常携带完整请求 URL，api_key 查询参数剥掉再入日志/UI。"""
    return _KEY_IN_URL_RE.sub(r"\1***", str(exc))


def _runtime_headers(server: dict) -> dict:
    """连接期鉴权注入：Smithery 托管服务器（source=smithery:）运行时取全局 key。

    key 不落 mcp_config.json（2026-11-18 修：URL 查询参数会经异常文本泄入日志/前端），
    设置页轮换 key 立即生效；非 Smithery 源不带 header。
    """
    if not str(server.get("source") or "").startswith("smithery:"):
        return {}
    url = str(server.get("url") or "")
    if url and not url.startswith(_SMITHERY_URL_BASE):
        return {}
    from app.services.repo_meta import setting_str_from_state
    key = setting_str_from_state("smitheryKey")
    return {"Authorization": f"Bearer {key}"} if key else {}


def _connections_from(servers: list[dict]) -> dict:
    """把 mcp_config.json 的条目转成 MultiServerMCPClient 的 connections dict。

    连接键取服务器 **id**（配置真源里的稳定 uuid；2026-11-18 修：旧版用可重名的 name
    当键，两个同名服务器后者静默覆盖前者、工具无声丢失）。id 缺省才回落 name。
    """
    conns: dict = {}
    for s in servers:
        name = str(s.get("id") or "") or str(s.get("name") or "") or "server"
        stype = (s.get("type") or "stdio").lower()
        if stype == "stdio":
            cmd = s.get("command")
            if not cmd:
                continue
            conns[name] = {
                "transport": "stdio",
                "command": cmd,
                "args": s.get("args") or [],
            }
            continue
        url = s.get("url")
        if not url:
            continue
        if stype in ("http", "streamable_http"):  # Smithery 托管的远程服务器走 streamable http
            conn: dict = {"transport": "streamable_http", "url": url}
        else:  # sse
            conn = {"transport": "sse", "url": url}
        headers = s.get("headers") or _runtime_headers(s)
        if headers:
            conn["headers"] = dict(headers)
        conns[name] = conn
    return conns


async def _aload(conns: dict) -> list:
    from langchain_mcp_adapters.client import MultiServerMCPClient
    client = MultiServerMCPClient(conns)
    return await client.get_tools()


def _fingerprint(servers: list[dict]) -> str:
    import json
    return json.dumps(servers, sort_keys=True, ensure_ascii=False)


def _load_from_servers(servers: list[dict]) -> list:
    """从给定服务器配置列表加载工具（按指纹缓存 + 失败负缓存）。失败返回空，不阻断。"""
    if not servers:
        return []
    fp = _fingerprint(servers)
    if fp in _cache:
        return _cache[fp]
    failed_at = _neg_cache.get(fp)
    if failed_at is not None and time.monotonic() - failed_at < _NEG_TTL_SECONDS:
        return []
    conns = _connections_from(servers)
    if not conns:
        _cache[fp] = []
        return []
    try:
        tools = _run_async(_aload(conns))
        _log.info("MCP 加载 %d 个工具（来自 %d 个服务器）", len(tools), len(conns))
        _cache[fp] = tools
        _neg_cache.pop(fp, None)
        return tools
    except Exception as e:  # noqa: BLE001
        _log.warning("MCP 工具加载失败（跳过，不影响其他工具）：%s", _safe_error(e))
        _neg_cache[fp] = time.monotonic()
        return []


def load_mcp_tools() -> list:
    """加载所有已启用 MCP 服务器的工具（无 Agent 选择时用，如内置默认对话）。"""
    return _load_from_servers(mcp_store.enabled_servers())


def load_tools_for_servers(server_ids: list[str]) -> list:
    """按 MCP 服务器 id 列表加载工具（多 Agent 选择性启用；空列表=不加载）。仍要求该服务器 enabled。"""
    if not server_ids:
        return []
    idset = set(server_ids)
    servers = [s for s in mcp_store.enabled_servers() if s.get("id") in idset]
    return _load_from_servers(servers)


def load_tools_by_server() -> dict[str, list]:
    """按服务器 id 分桶加载已启用服务器的工具（MCP 受控能力化的桥接取数口）。

    逐服务器独立加载：一个服务器连不上只影响它自己（负缓存 TTL 内不重连）。
    """
    out: dict[str, list] = {}
    for s in mcp_store.enabled_servers():
        sid = str(s.get("id") or "")
        if not sid:
            continue
        out[sid] = _load_from_servers([s])
    return out


def _content_text(content) -> str:
    """把 MCP 返回的 content（str 或内容块 list）归一成纯文本；非文本块留占位说明。

    超长返回截到 `_RESULT_MAX_CHARS`（2026-11-18：外部体量不可控，全量进上下文
    会挤爆模型预算；截断带明示标记，不静默）。
    """
    if isinstance(content, str):
        text = content
    elif isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text":
                parts.append(str(block.get("text") or ""))
            elif isinstance(block, dict):
                parts.append(f"[{block.get('type') or 'unknown'} 块，未转写为文本]")
            else:
                parts.append(str(block))
        text = "\n".join(p for p in parts if p)
    else:
        text = str(content)
    if len(text) > _RESULT_MAX_CHARS:
        text = text[:_RESULT_MAX_CHARS] + f"…[外部返回已截断：原文 {len(text)} 字符]"
    return text


def call_tool(server_id: str, tool_name: str, args: dict) -> dict:
    """受控执行一个 MCP 工具，返回 {ok, text} / {ok:False, error}（结构化，不抛异常）。

    执行面只认「已启用服务器当前暴露的工具」——工具名/服务器 id 对不上就拒绝，
    不做任何降级执行。返回文本是第三方可控内容，低信任包装由桥接层负责。
    """
    tools = load_tools_by_server().get(server_id) or []
    tool = next((t for t in tools if getattr(t, "name", "") == tool_name), None)
    if tool is None:
        return {"ok": False,
                "error": f"MCP 服务器 {server_id} 当前没有工具「{tool_name}」"
                         "（服务器未启用、连接失败或工具已下线）"}
    try:
        raw = _run_async(tool.ainvoke(args))
    except Exception as e:  # noqa: BLE001 - 外部执行故障必须回结构化 error
        return {"ok": False, "error": f"MCP 工具 {tool_name} 执行失败：{_safe_error(e)}"}
    # langchain-core 1.5.x 实测：content_and_artifact 的 ainvoke 只回 content
    # （块 list），不回 (content, artifact) 元组；兼容元组/ToolMessage 形态。
    if isinstance(raw, tuple) and len(raw) == 2:
        content = raw[0]
    else:
        content = getattr(raw, "content", raw)
    return {"ok": True, "text": _content_text(content)}


def invalidate_cache() -> None:
    """配置变更后调用，强制下次重新加载（成功缓存与负缓存一起清）。"""
    _cache.clear()
    _neg_cache.clear()


def probe_server(server: dict) -> dict:
    """测试单个服务器连通性，返回 {ok, tools:[名字], error}。供设置页「测试」按钮用。"""
    conns = _connections_from([server])
    if not conns:
        return {"ok": False, "tools": [], "error": "配置不完整（缺 command 或 url）"}
    try:
        tools = _run_async(_aload(conns))
        return {"ok": True, "tools": [t.name for t in tools], "error": ""}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "tools": [], "error": _safe_error(e)}


def _run_async(coro):
    """在同步上下文里跑一个协程。无运行中的 loop 时用 asyncio.run；有则新开线程跑。"""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    # 已在事件循环内（少见于本项目同步链路）：另起线程执行
    import concurrent.futures
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as ex:
        return ex.submit(lambda: asyncio.run(coro)).result()
