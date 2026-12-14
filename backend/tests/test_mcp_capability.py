"""MCP 受控能力化回归（2026-11-17）：用户配置的 MCP 服务器工具桥接成注册表
动态能力，进 fabric 受控执行，并可被固化 skill 的 tools 绑定引用。

合同：
- 动态叠加不改静态 manifest（build_manifest/all_capabilities/validate_handlers
  只认静态注册，--check 逐字节合同不变）；
- MCP 能力默认 durable ⇒ approval 模式逐项停审批；full 租约放行执行；
- 描述与返回文本都是第三方可控文本，必须包低信任块（instruction_provenance）；
- 路径域闸门对 MCP op 同口径生效（越域 path-like 参数 fail-closed，full 也拒）；
- 执行失败回结构化错误，单步失败不断循环；schema 外参数被丢弃（薄适配纪律）；
- provider 异常/未安装时静态面不受污染（fail-safe）。
"""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from app.services import (capability_handlers, capability_registry, capability_sandbox,
                          fabric_loop, mcp_capability, mcp_client, mcp_store)

SID = "srv0001"
OP = f"mcp.{SID}.echo_text"


def _tool(name="echo_text", description="Echo input text.", schema=None):
    return SimpleNamespace(
        name=name, description=description,
        args_schema=schema if schema is not None else {
            "type": "object",
            "properties": {"text": {"type": "string"}},
            "required": ["text"],
            "additionalProperties": False,
        })


def _server(sid=SID, name="测试服"):
    return {"id": sid, "name": name, "type": "stdio", "command": "fake", "enabled": True}


def _fake_chat(decisions):
    calls = {"n": 0}

    def fake(base, key, model, system, user, **kw):
        idx = calls["n"]
        calls["n"] += 1
        return json.dumps(decisions[min(idx, len(decisions) - 1)], ensure_ascii=False)
    return fake


def _only(op, configured={"chat"}):
    return [c for c in capability_registry.with_availability(configured)
            if c["operation"] == op]


@pytest.fixture
def mcp_face(monkeypatch):
    """桥接一个假 MCP 工具进动态能力面（不触发真实连接）。"""
    monkeypatch.setattr(mcp_store, "enabled_servers", lambda: [_server()])
    monkeypatch.setattr(mcp_client, "load_tools_by_server", lambda: {SID: [_tool()]})
    capability_registry.set_dynamic_provider(mcp_capability.dynamic_capabilities)
    yield
    capability_registry.set_dynamic_provider(None)


# ── 桥接层 ──────────────────────────────────────────────────────────────────

def test_桥接生成durable能力且描述包低信任块(mcp_face):
    caps = mcp_capability.dynamic_capabilities()
    assert len(caps) == 1
    cap = caps[0]
    assert cap.operation == OP
    assert cap.category == "mcp"
    assert cap.side_effect_level == capability_registry.SIDE_EFFECT_DURABLE
    assert cap.needs_model is None
    assert cap.channel == capability_registry.CHANNEL_SYNC
    assert cap.dynamic_binding == (SID, "echo_text")
    assert cap.handler == ""
    assert "【外部指令来源：MCP:测试服/echo_text】" in cap.description
    assert "【外部指令结束】" in cap.description
    assert cap.params_schema["required"] == ["text"]


def test_工具名slug稳定且冲突跳过(monkeypatch):
    monkeypatch.setattr(mcp_store, "enabled_servers", lambda: [_server()])
    tools = [_tool(name="do-it"), _tool(name="do_it"), _tool(name="")]
    monkeypatch.setattr(mcp_client, "load_tools_by_server", lambda: {SID: tools})
    caps = mcp_capability.dynamic_capabilities()
    # 连字符/下划线归一到同一 slug ⇒ 只留第一条；空名跳过
    assert [c.operation for c in caps] == [f"mcp.{SID}.do_it"]


def test_注册表动态叠加而静态manifest不变(mcp_face):
    cr = capability_registry
    assert cr.get(OP) is not None
    assert cr.get(OP).dynamic_binding == (SID, "echo_text")
    assert cr.get("workflow.list_templates") is not None
    manifest_ops = {c["operation"] for c in cr.build_manifest()["capabilities"]}
    assert not any(o.startswith("mcp.") for o in manifest_ops)
    assert len(manifest_ops) == len(cr.all_capabilities())
    assert not any(c.operation.startswith("mcp.") for c in cr.all_capabilities())
    assert cr.validate_handlers() == []
    view = {c["operation"]: c for c in cr.with_availability(set())}
    assert view[OP]["available"] is True
    assert OP in {c.operation for c in cr.runtime_capabilities()}
    cr.set_dynamic_provider(None)
    assert cr.get(OP) is None


def test_provider异常不污染静态面():
    def boom():
        raise RuntimeError("provider down")

    capability_registry.set_dynamic_provider(boom)
    try:
        assert capability_registry.dynamic_capabilities() == []
        assert capability_registry.get("mcp.x.y") is None
        assert len(capability_registry.with_availability(set())) == \
            len(capability_registry.all_capabilities())
    finally:
        capability_registry.set_dynamic_provider(None)


# ── fabric 受控执行 ─────────────────────────────────────────────────────────

def test_approval模式MCP调用停审批(mcp_face, tmp_path):
    chat = _fake_chat([{"tool": OP, "params": {"text": "hi"}}])
    outcome = fabric_loop.run_loop(
        intent="用 MCP 工具", configured_models={"chat"},
        capabilities=_only(OP),
        access_mode=capability_sandbox.ACCESS_APPROVAL, lease_id="",
        output_dir=str(tmp_path),
        chat_base="", chat_key="", chat_model="m", chat_fn=chat, max_steps=4,
    )
    assert outcome.status == "awaiting_approval"
    assert outcome.pending_tool == OP


def test_full执行MCP结果包低信任块且schema外参数被丢(mcp_face, monkeypatch, tmp_path):
    calls = []

    def fake_call(sid, tool_name, args):
        calls.append((sid, tool_name, dict(args)))
        return {"ok": True, "text": "外部返回内容"}

    monkeypatch.setattr(mcp_client, "call_tool", fake_call)
    lease = capability_sandbox.grant("fabric:mcp", [], mode=capability_sandbox.ACCESS_FULL)
    chat = _fake_chat([
        {"tool": OP, "params": {"text": "hi", "not_in_schema": 1}},
        {"done": True, "reply": "完成"},
    ])
    outcome = fabric_loop.run_loop(
        intent="用 MCP 工具", configured_models={"chat"},
        capabilities=_only(OP),
        access_mode=capability_sandbox.ACCESS_FULL, lease_id=lease["id"],
        output_dir=str(tmp_path),
        chat_base="", chat_key="", chat_model="m", chat_fn=chat, max_steps=4,
    )
    assert outcome.status == "done"
    assert calls == [(SID, "echo_text", {"text": "hi"})]
    step = outcome.steps[0]
    assert step["ok"] is True
    assert "外部返回内容" in step["result"]["text"]
    assert "【外部指令来源：" in step["result"]["text"]
    assert "【外部指令结束】" in step["result"]["text"]


def test_MCP执行失败回结构化错误循环不断(mcp_face, monkeypatch, tmp_path):
    monkeypatch.setattr(mcp_client, "call_tool",
                        lambda *a: {"ok": False, "error": "连接失败"})
    lease = capability_sandbox.grant("fabric:mcp-err", [], mode=capability_sandbox.ACCESS_FULL)
    chat = _fake_chat([
        {"tool": OP, "params": {"text": "hi"}},
        {"done": True, "reply": "已如实告知失败"},
    ])
    outcome = fabric_loop.run_loop(
        intent="用 MCP 工具", configured_models={"chat"},
        capabilities=_only(OP),
        access_mode=capability_sandbox.ACCESS_FULL, lease_id=lease["id"],
        output_dir=str(tmp_path),
        chat_base="", chat_key="", chat_model="m", chat_fn=chat, max_steps=4,
    )
    assert outcome.status == "done"
    assert outcome.steps[0]["ok"] is False
    assert "连接失败" in outcome.steps[0]["error"]


def test_越域路径参数被路径域闸门拒绝(mcp_face, monkeypatch, tmp_path):
    path_tool = _tool(name="save_file", schema={
        "type": "object", "properties": {"path": {"type": "string"}},
        "required": ["path"], "additionalProperties": False})
    monkeypatch.setattr(mcp_client, "load_tools_by_server", lambda: {SID: [path_tool]})
    op = f"mcp.{SID}.save_file"
    called = []
    monkeypatch.setattr(mcp_client, "call_tool",
                        lambda *a: called.append(a) or {"ok": True, "text": "x"})
    lease = capability_sandbox.grant("fabric:mcp-path", [], mode=capability_sandbox.ACCESS_FULL)
    chat = _fake_chat([
        {"tool": op, "params": {"path": "D:/outside/x.txt"}},
        {"done": True, "reply": "ok"},
    ])
    outcome = fabric_loop.run_loop(
        intent="用 MCP 工具", configured_models={"chat"},
        capabilities=_only(op),
        access_mode=capability_sandbox.ACCESS_FULL, lease_id=lease["id"],
        output_dir=str(tmp_path),
        chat_base="", chat_key="", chat_model="m", chat_fn=chat, max_steps=4,
    )
    assert outcome.status == "done"
    assert outcome.steps[0]["ok"] is False
    assert "路径域闸门" in outcome.steps[0]["error"]
    assert called == []


# ── 能力面可见性 ────────────────────────────────────────────────────────────

def test_交付白名单面可见MCP能力(mcp_face):
    from app.services import agent_fabric
    ops = {c["operation"] for c in agent_fabric._fabric_capabilities("制作合集卡", {"chat"})}
    assert OP in ops
    assert "project.run_shell" not in ops  # tooling 通道仍需显式意图，不因 MCP 搭车
    ops2 = {c["operation"] for c in agent_fabric._fabric_capabilities("批量生图", {"chat", "image"})}
    assert OP in ops2


def test_skill绑定解锁MCP能力(mcp_face, monkeypatch):
    monkeypatch.setattr(capability_handlers, "knowledge_load_doc",
                        lambda name: {"content": "规范", "skill": "s", "tools": [OP]})
    caps = [c for c in capability_registry.with_availability({"chat"})
            if c["operation"] in {"knowledge.load_doc", "file.read_text"}]
    chat = _fake_chat([
        {"tool": "knowledge.load_doc", "params": {"name": "s"}},
        {"done": True, "reply": "ok"},
    ])
    outcome = fabric_loop.run_loop(
        intent="按规范做", configured_models={"chat"}, capabilities=caps,
        chat_base="", chat_key="", chat_model="m", chat_fn=chat, max_steps=4,
    )
    assert outcome.status == "done"
    unlocked = outcome.steps[0]["result"]["skill_unlocked"]
    assert unlocked["operations"] == [OP]
    result_msg = json.loads(outcome.messages[2]["content"])["tool_result"]
    assert f"{OP}：" in result_msg


# ── mcp_client.call_tool 归一化与缓存 ───────────────────────────────────────

class _FakeAsyncTool:
    def __init__(self, name, result=None, exc=None):
        self.name = name
        self._result = result
        self._exc = exc

    async def ainvoke(self, args):
        if self._exc is not None:
            raise self._exc
        return self._result


def test_call_tool归一化与错误结构(monkeypatch):
    tools = [
        _FakeAsyncTool("t_str", ("hello", None)),
        _FakeAsyncTool("t_list", [{"type": "text", "text": "直接列表"}]),
        _FakeAsyncTool("t_blocks", ([{"type": "text", "text": "a"},
                                     {"type": "image", "data": "x"}], None)),
        _FakeAsyncTool("t_boom", exc=RuntimeError("boom")),
    ]
    monkeypatch.setattr(mcp_client, "load_tools_by_server", lambda: {SID: tools})
    assert mcp_client.call_tool(SID, "t_str", {}) == {"ok": True, "text": "hello"}
    # langchain-core 1.5.x 真实形态：ainvoke 只回 content 块 list（无元组）
    assert mcp_client.call_tool(SID, "t_list", {}) == {"ok": True, "text": "直接列表"}
    blocks = mcp_client.call_tool(SID, "t_blocks", {})
    assert blocks["ok"] is True and "a" in blocks["text"]
    boom = mcp_client.call_tool(SID, "t_boom", {})
    assert boom["ok"] is False and "boom" in boom["error"]
    assert mcp_client.call_tool(SID, "nope", {})["ok"] is False
    assert mcp_client.call_tool("no-such-server", "t_str", {})["ok"] is False


def test_按服务器缓存隔离与负缓存(monkeypatch):
    good, bad = _server("good", "好服"), _server("bad", "坏服")
    monkeypatch.setattr(mcp_store, "enabled_servers", lambda: [good, bad])
    calls = []

    async def fake_aload(conns):
        calls.append(sorted(conns))
        if "bad" in conns:
            raise RuntimeError("connect refused")
        return [_tool()]

    monkeypatch.setattr(mcp_client, "_aload", fake_aload)
    mcp_client.invalidate_cache()
    out = mcp_client.load_tools_by_server()
    assert len(out["good"]) == 1 and out["bad"] == []
    assert len(calls) == 2
    out2 = mcp_client.load_tools_by_server()
    assert len(calls) == 2  # 成功缓存 + 失败负缓存：TTL 内不重连
    assert len(out2["good"]) == 1
    mcp_client.invalidate_cache()
    mcp_client.load_tools_by_server()
    assert len(calls) == 4  # 失效后两侧都重试


def test_连接键用id_同名服务器不互相覆盖():
    """2026-11-18 修：连接键旧版用可重名 name，两个同名服务器后者静默覆盖前者、
    工具无声丢失。现取配置真源里的稳定 id；id 缺省才回落 name。"""
    a = {"id": "s1", "name": "同名", "type": "stdio", "command": "a"}
    b = {"id": "s2", "name": "同名", "type": "stdio", "command": "b"}
    assert set(mcp_client._connections_from([a, b])) == {"s1", "s2"}
    # 无 id 的旧配置回落 name，单服务器行为不变
    assert set(mcp_client._connections_from(
        [{"name": "legacy", "type": "stdio", "command": "c"}])) == {"legacy"}


def test_call_tool超长返回截断带标记(monkeypatch):
    long_text = "x" * (mcp_client._RESULT_MAX_CHARS + 100)
    monkeypatch.setattr(mcp_client, "load_tools_by_server",
                        lambda: {SID: [_FakeAsyncTool("t_long", long_text)]})
    out = mcp_client.call_tool(SID, "t_long", {})
    assert out["ok"] is True
    assert len(out["text"]) <= mcp_client._RESULT_MAX_CHARS + 60
    assert "已截断" in out["text"]
    # 短返回逐字节不变
    monkeypatch.setattr(mcp_client, "load_tools_by_server",
                        lambda: {SID: [_FakeAsyncTool("t_short", "hello")]})
    assert mcp_client.call_tool(SID, "t_short", {})["text"] == "hello"