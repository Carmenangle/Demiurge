"""技能扩展契约升级回归（2026-11-17 第③刀）：skills.json 从纯提示词层升级到
固化库同款契约（whenToUse + tools 绑定 + trust 来源），并经 skill.load 进 fabric。

合同：
- skill.load 只装载「已启用」的技能扩展，禁用/缺失 fail-closed；正文过低信任包裹；
- 解锁复用 load_doc 同一钩子（尾部 tool_result，messages[0] 前缀逐字节静态）；
- fabric/编译目录只列「启用且带契约（whenToUse 或 tools）」的技能，纯提示词技能
  仍只走对话注入（老行为不变）；
- Smithery dependsServers 真实绑定：服务器只添加不启用（trust=external_unreviewed），
  probe 取工具名生成 mcp op 绑定；probe 失败结构化报告不阻断；同源服务器复用不重复。
"""
from __future__ import annotations

import json

import pytest

from app.routers import skills as skills_router
from app.services import (agent_fabric, agent_knowledge, capability_handlers,
                          capability_registry, fabric_loop, mcp_capability,
                          mcp_client, mcp_store, skills_store, smithery_client)


def _fake_chat(decisions):
    calls = {"n": 0}

    def fake(base, key, model, system, user, **kw):
        idx = calls["n"]
        calls["n"] += 1
        return json.dumps(decisions[min(idx, len(decisions) - 1)], ensure_ascii=False)
    return fake


@pytest.fixture()
def stores_tmp(monkeypatch, tmp_path):
    """skills/mcp 落盘隔离到临时目录（两 store 都是模块级 DATA_DIR 绑定）。"""
    monkeypatch.setattr(skills_store, "DATA_DIR", tmp_path)
    monkeypatch.setattr(mcp_store, "DATA_DIR", tmp_path)
    return tmp_path


# ── skill.load 装载契约 ──────────────────────────────────────────────────────

def test_skill_load命中返回契约与低信任正文(monkeypatch):
    monkeypatch.setattr(skills_store, "load_skills", lambda: [{
        "id": "sk1", "name": "批量生图助手", "enabled": True,
        "prompt_fragment": "先读规范再提交批量",
        "whenToUse": "用户要批量生图时", "tools": ["workflow.submit_batch"],
    }])
    doc = capability_handlers.skill_load("批量生图助手")
    assert doc["skill"] == "sk1"
    assert doc["whenToUse"] == "用户要批量生图时"
    assert doc["tools"] == ["workflow.submit_batch"]
    assert "【外部指令来源：技能扩展：批量生图助手】" in doc["content"]
    assert "先读规范再提交批量" in doc["content"]
    assert "【外部指令结束】" in doc["content"]


def test_skill_load按id也能命中(monkeypatch):
    monkeypatch.setattr(skills_store, "load_skills", lambda: [{
        "id": "sk1", "name": "助手", "enabled": True, "prompt_fragment": "正文",
    }])
    doc = capability_handlers.skill_load("sk1")
    assert doc["name"] == "助手"
    assert "whenToUse" not in doc and "tools" not in doc  # 无契约不附空键


def test_skill_load禁用与缺失fail_closed(monkeypatch):
    monkeypatch.setattr(skills_store, "load_skills", lambda: [{
        "id": "sk1", "name": "助手", "enabled": False, "prompt_fragment": "正文",
    }])
    with pytest.raises(ValueError, match="未启用"):
        capability_handlers.skill_load("助手")
    with pytest.raises(ValueError, match="不存在"):
        capability_handlers.skill_load("没有这个")
    with pytest.raises(ValueError):
        capability_handlers.skill_load("")


def test_skill_load注册且进交付白名单():
    cap = capability_registry.get("skill.load")
    assert cap is not None
    assert cap.side_effect_level == capability_registry.SIDE_EFFECT_READONLY
    assert "skill.load" in capability_registry.FABRIC_DOC_DELIVERY_OPS
    module_name, _, func_name = cap.handler.partition(":")
    import importlib
    assert callable(getattr(importlib.import_module(module_name), func_name))


# ── fabric 目录注入与解锁链路 ────────────────────────────────────────────────

def test_fabric目录只列启用的契约技能(monkeypatch):
    monkeypatch.setattr(agent_knowledge, "injection_config", lambda: {})
    monkeypatch.setattr(agent_knowledge, "list_docs", lambda: [])
    monkeypatch.setattr(skills_store, "load_skills", lambda: [
        {"id": "a", "name": "契约技能", "enabled": True, "prompt_fragment": "x",
         "whenToUse": "做某事时", "tools": ["workflow.submit_batch"]},
        {"id": "b", "name": "纯提示词技能", "enabled": True, "prompt_fragment": "y"},
        {"id": "c", "name": "停用契约技能", "enabled": False, "prompt_fragment": "z",
         "whenToUse": "不会列出"},
        {"id": "d", "name": "只有tools", "enabled": True, "prompt_fragment": "w",
         "tools": ["file.read_text"]},
    ])
    text = agent_fabric._knowledge_catalog_text()
    assert "【技能扩展】" in text
    assert "契约技能" in text and "做某事时" in text
    assert "只有tools" in text
    assert "skill.load(name=技能名称)" in text
    assert "纯提示词技能" not in text
    assert "停用契约技能" not in text


def test_fabric循环skill_load解锁tools(monkeypatch):
    monkeypatch.setattr(capability_handlers, "skill_load", lambda name: {
        "name": name, "skill": "sk1", "content": "规范正文",
        "tools": ["workflow.submit_batch", "bogus.op"],
    })
    events = []
    chat = _fake_chat([
        {"tool": "skill.load", "params": {"name": "批量生图助手"}},
        {"done": True, "reply": "已读技能"},
    ])
    caps = [c for c in capability_registry.with_availability({"chat", "image"})
            if c["operation"] in {"skill.load", "file.read_text"}]
    outcome = fabric_loop.run_loop(
        intent="按技能批量生图", configured_models={"chat", "image"},
        capabilities=caps,
        chat_base="", chat_key="", chat_model="m", chat_fn=chat,
        max_steps=6, trace=lambda ev, **kw: events.append((ev, kw)),
    )
    assert outcome.status == "done"
    unlocked = outcome.steps[0]["result"]["skill_unlocked"]
    assert unlocked["operations"] == ["workflow.submit_batch"]
    assert unlocked["ignored"] == ["bogus.op"]
    result_msg = json.loads(outcome.messages[2]["content"])["tool_result"]
    assert "workflow.submit_batch：" in result_msg
    assert "workflow.submit_batch" not in outcome.messages[0]["content"]
    assert any(ev == "skill.unlock" for ev, _ in events)


# ── Smithery dependsServers 真实绑定 ─────────────────────────────────────────

def test_bind新建禁用服务器并生成op绑定(stores_tmp, monkeypatch):
    monkeypatch.setattr(mcp_client, "probe_server",
                        lambda srv: {"ok": True, "tools": ["echo_text", "do-it"], "error": ""})
    r = mcp_capability.bind_dependency_servers(["ns/srv"], api_key="k")
    assert r["errors"] == []
    assert len(r["servers"]) == 1
    sid = r["servers"][0]["id"]
    assert r["servers"][0]["created"] is True
    saved = mcp_store.load_servers()
    assert len(saved) == 1
    assert saved[0]["enabled"] is False          # 只添加不启用：启用是用户的信任决定
    assert saved[0]["trust"] == "external_unreviewed"
    assert saved[0]["type"] == "http"
    assert "server.smithery.ai/ns/srv/mcp" in saved[0]["url"]
    assert r["tools"] == [f"mcp.{sid}.echo_text", f"mcp.{sid}.do_it"]


def test_bind复用同源服务器不重复(stores_tmp, monkeypatch):
    mcp_store.save_servers([{
        "name": "已有", "type": "http", "url": "http://x/mcp",
        "enabled": True, "source": "smithery:ns/srv", "trust": "external_unreviewed",
    }])
    sid = mcp_store.load_servers()[0]["id"]
    monkeypatch.setattr(mcp_client, "probe_server",
                        lambda srv: {"ok": True, "tools": ["t1"], "error": ""})
    r = mcp_capability.bind_dependency_servers(["ns/srv"], api_key="k")
    assert len(mcp_store.load_servers()) == 1
    assert r["servers"][0]["id"] == sid
    assert r["servers"][0]["created"] is False
    assert r["tools"] == [f"mcp.{sid}.t1"]


def test_bind_probe失败结构化报告不阻断(stores_tmp, monkeypatch):
    monkeypatch.setattr(mcp_client, "probe_server",
                        lambda srv: {"ok": False, "tools": [], "error": "连不上"})
    r = mcp_capability.bind_dependency_servers(["ns/srv"], api_key="")
    assert r["tools"] == []
    assert r["errors"] and "连不上" in r["errors"][0]
    assert len(mcp_store.load_servers()) == 1    # 服务器仍添加，供用户日后启用/重绑


def test_smithery_add落契约并真实绑定(stores_tmp, monkeypatch):
    monkeypatch.setattr(skills_router, "_skey", lambda: "test-key")
    monkeypatch.setattr(smithery_client, "get_skill", lambda ns, slug, api_key="": {
        "ok": True, "skill": {
            "prompt": "技能正文", "displayName": "X技能", "description": "何时用我",
            "servers": [{"qualifiedName": "ns/srv"}, "ns/srv2"],
        }, "error": "",
    })
    monkeypatch.setattr(mcp_client, "probe_server",
                        lambda srv: {"ok": True, "tools": ["echo_text"], "error": ""})
    r = skills_router.smithery_add(skills_router.AddSkillRequest(namespace="ns", slug="sk"))
    assert r["ok"] is True
    assert r["dependsServers"] == ["ns/srv", "ns/srv2"]
    assert len(r["addedServers"]) == 2
    assert all(s["enabled"] is False for s in r["addedServers"])
    sk = [s for s in r["skills"] if s["name"] == "X技能"][0]
    assert sk["enabled"] is False
    assert sk["trust"] == "external_unreviewed"
    assert sk["whenToUse"] == "何时用我"
    assert sk["depends_servers"] == ["ns/srv", "ns/srv2"]
    assert len(sk["tools"]) == 2 and all(t.startswith("mcp.") for t in sk["tools"])
    assert r["boundTools"] == sk["tools"]


def test_rebind补齐tools(stores_tmp, monkeypatch):
    skills_store.save_skills([{
        "name": "待重绑", "enabled": False, "prompt_fragment": "正文",
        "depends_servers": ["ns/srv"], "tools": [],
    }])
    sid_skill = skills_store.load_skills()[0]["id"]
    monkeypatch.setattr(mcp_client, "probe_server",
                        lambda srv: {"ok": True, "tools": ["t1"], "error": ""})
    r = skills_router.rebind_skills(skills_router.RebindRequest(skill_id=sid_skill))
    assert r["ok"] is True
    sk = [s for s in r["skills"] if s["id"] == sid_skill][0]
    assert len(sk["tools"]) == 1 and sk["tools"][0].startswith("mcp.")


def test_skill模型roundtrip保留契约字段():
    s = skills_router.Skill(**{
        "name": "n", "whenToUse": "触发", "tools": ["mcp.x.y"],
        "depends_servers": ["ns/srv"], "source": "smithery:ns/sk",
        "trust": "external_unreviewed",
    })
    d = s.model_dump()
    assert d["whenToUse"] == "触发"
    assert d["tools"] == ["mcp.x.y"]
    assert d["depends_servers"] == ["ns/srv"]
    assert d["trust"] == "external_unreviewed"


# ── qn 白名单 + key 不进 URL（2026-11-18 安全审计修复）────────────────────────

def test_bind拒绝非法qualified_name且URL不落key(stores_tmp, monkeypatch):
    probed: list[str] = []
    monkeypatch.setattr(mcp_client, "probe_server",
                        lambda srv: probed.append(srv.get("source")) or
                        {"ok": True, "tools": ["echo_text"], "error": ""})
    r = mcp_capability.bind_dependency_servers(
        ["ns/srv", "../evil", "a?x=1", "a#x", "a b", ""], api_key="k")
    # 只有合法的 ns/srv 建了服务器并 probe；../evil、a?x=1、a#x、a b 全部拒绝并结构化报告
    assert [s["name"] for s in r["servers"]] == ["ns/srv"]
    assert probed == ["smithery:ns/srv"]
    assert len(r["errors"]) == 4
    assert all("非法字符" in e for e in r["errors"])
    saved = mcp_store.load_servers()
    assert "server.smithery.ai/ns/srv/mcp" in saved[0]["url"]
    assert "api_key" not in json.dumps(saved)          # 配置里彻底不落 key


def test_smithery服务器连接期注入鉴权header_配置不落key(stores_tmp, monkeypatch):
    from app.services import repo_meta
    mcp_store.save_servers([
        {"name": "S", "type": "http", "url": "https://server.smithery.ai/ns/srv/mcp",
         "enabled": False, "source": "smithery:ns/srv", "trust": "external_unreviewed"},
        {"name": "本地", "type": "stdio", "command": "fake",
         "enabled": True, "source": "local", "trust": "user_managed"},
    ])
    monkeypatch.setattr(repo_meta, "setting_str_from_state",
                        lambda name: "secret-key" if name == "smitheryKey" else "")
    conns = mcp_client._connections_from(mcp_store.load_servers())
    http_conn = next(c for c in conns.values() if c["transport"] == "streamable_http")
    assert http_conn["headers"] == {"Authorization": "Bearer secret-key"}
    assert all("api_key" not in json.dumps(c) for c in conns.values())
    stdio_conn = next(c for c in conns.values() if c["transport"] == "stdio")
    assert "headers" not in stdio_conn                 # 本机 stdio 不需要


def test_连接与探测错误文本脱敏api_key(stores_tmp, monkeypatch):
    assert mcp_client._safe_error(
        RuntimeError("GET https://s/x/mcp?api_key=ABC123&x=1 失败")) == \
        "GET https://s/x/mcp?api_key=***&x=1 失败"

    async def boom(conns):
        raise RuntimeError(
            "connect refused: https://server.smithery.ai/ns/srv/mcp?api_key=TOKEN")

    monkeypatch.setattr(mcp_client, "_aload", boom)
    out = mcp_client.probe_server({"name": "S", "type": "http",
                                   "url": "https://server.smithery.ai/ns/srv/mcp",
                                   "source": "smithery:ns/srv"})
    assert out["ok"] is False
    assert "api_key=***" in out["error"] and "TOKEN" not in out["error"]