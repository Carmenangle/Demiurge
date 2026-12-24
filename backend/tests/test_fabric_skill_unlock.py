"""固化 skill tools 绑定消费回归（2026-11-17）：load_doc 命中后把技能声明的
已注册工具解锁进本 run 可见面。

合同：
- 解锁只改可见性，走尾部 tool_result 消息（messages[0] 前缀缓存铁律：逐字节静态）；
- 执行闸不变：注册表存在性 + 审批租约 + 路径域 + 环境注入（解锁≠免批）；
- 未注册名 fail-closed 忽略；未配置模型的能力不显形（与基础面同口径）。
"""
from __future__ import annotations

import json

from app.services import capability_handlers, capability_registry, capability_sandbox, fabric_loop, template_store


def _fake_chat(decisions):
    calls = {"n": 0}

    def fake(base, key, model, system, user, **kw):
        idx = calls["n"]
        calls["n"] += 1
        return json.dumps(decisions[min(idx, len(decisions) - 1)], ensure_ascii=False)
    return fake


def _delivery_caps(configured):
    """模拟交付类白名单面：只留 load_doc + read_text，其余注册能力不可见。"""
    return [c for c in capability_registry.with_availability(configured)
            if c["operation"] in {"knowledge.load_doc", "file.read_text"}]


def _stub_load_doc(monkeypatch, payload):
    monkeypatch.setattr(capability_handlers, "knowledge_load_doc",
                        lambda name: dict(payload))


def test_load_doc命中解锁声明工具可见(monkeypatch):
    _stub_load_doc(monkeypatch, {"content": "规范正文", "skill": "curing-01",
                                 "tools": ["workflow.submit_batch", "bogus.op"]})
    events = []
    chat = _fake_chat([
        {"tool": "knowledge.load_doc", "params": {"name": "固化01-批量生图规范"}},
        {"done": True, "reply": "已读规范"},
    ])
    outcome = fabric_loop.run_loop(
        intent="按文档批量生图", configured_models={"chat", "image"},
        capabilities=_delivery_caps({"chat", "image"}),
        chat_base="", chat_key="", chat_model="m", chat_fn=chat,
        max_steps=6, trace=lambda ev, **kw: events.append((ev, kw)),
    )
    assert outcome.status == "done"
    unlocked = outcome.steps[0]["result"]["skill_unlocked"]
    assert unlocked["operations"] == ["workflow.submit_batch"]
    assert unlocked["ignored"] == ["bogus.op"]
    # 可见性走尾部 tool_result：带 manifest 行（含必填参数标记），未注册名不进 manifest
    result_msg = json.loads(outcome.messages[2]["content"])["tool_result"]
    assert "workflow.submit_batch：" in result_msg
    assert "template_id*" in result_msg
    assert "bogus.op：" not in result_msg
    # 前缀缓存铁律：system 头不被写回
    assert "workflow.submit_batch" not in outcome.messages[0]["content"]
    assert any(ev == "skill.unlock" for ev, _ in events)


def test_普通知识文档不解锁(monkeypatch):
    _stub_load_doc(monkeypatch, {"content": "无头普通知识"})
    chat = _fake_chat([
        {"tool": "knowledge.load_doc", "params": {"name": "普通知识"}},
        {"done": True, "reply": "ok"},
    ])
    outcome = fabric_loop.run_loop(
        intent="读知识", configured_models={"chat"},
        capabilities=_delivery_caps({"chat"}),
        chat_base="", chat_key="", chat_model="m", chat_fn=chat, max_steps=6,
    )
    assert outcome.status == "done"
    assert "skill_unlocked" not in outcome.steps[0]["result"]


def test_已在面内工具不重复解锁(monkeypatch):
    _stub_load_doc(monkeypatch, {"content": "x", "skill": "s",
                                 "tools": ["workflow.submit_batch"]})
    caps = _delivery_caps({"chat", "image"})
    caps += [c for c in capability_registry.with_availability({"chat", "image"})
             if c["operation"] == "workflow.submit_batch"]
    chat = _fake_chat([
        {"tool": "knowledge.load_doc", "params": {"name": "s"}},
        {"done": True, "reply": "ok"},
    ])
    outcome = fabric_loop.run_loop(
        intent="x", configured_models={"chat", "image"}, capabilities=caps,
        chat_base="", chat_key="", chat_model="m", chat_fn=chat, max_steps=6,
    )
    assert outcome.status == "done"
    assert "skill_unlocked" not in outcome.steps[0]["result"]
    result_msg = json.loads(outcome.messages[2]["content"])["tool_result"]
    assert "workflow.submit_batch：" not in result_msg


def test_解锁不等于免批(monkeypatch, tmp_path):
    # 名称解析现在发生在审批前；固定模板目录，避免真实目录中多个名称都含旧占位符 "t"。
    monkeypatch.setattr(template_store, "TEMPLATES_DIR", tmp_path / "templates")
    template = template_store.save_template({"name": "回归专用模板"})
    _stub_load_doc(monkeypatch, {"content": "x", "skill": "s",
                                 "tools": ["workflow.submit_batch"]})
    chat = _fake_chat([
        {"tool": "knowledge.load_doc", "params": {"name": "s"}},
        {"tool": "workflow.submit_batch",
         "params": {"template_id": template["id"], "variants": [{}], "url": "http://127.0.0.1:8188"}},
    ])
    outcome = fabric_loop.run_loop(
        intent="批量生图", configured_models={"chat", "image"},
        capabilities=_delivery_caps({"chat", "image"}),
        access_mode=capability_sandbox.ACCESS_APPROVAL, lease_id="",
        output_dir=str(tmp_path),
        chat_base="", chat_key="", chat_model="m", chat_fn=chat, max_steps=6,
    )
    assert outcome.status == "awaiting_approval"
    assert outcome.pending_tool == "workflow.submit_batch"


def test_未配置模型的能力不显形(monkeypatch):
    _stub_load_doc(monkeypatch, {"content": "x", "skill": "s",
                                 "tools": ["workflow.submit_batch"]})
    chat = _fake_chat([
        {"tool": "knowledge.load_doc", "params": {"name": "s"}},
        {"done": True, "reply": "ok"},
    ])
    outcome = fabric_loop.run_loop(
        intent="x", configured_models={"chat"},
        capabilities=_delivery_caps({"chat"}),
        chat_base="", chat_key="", chat_model="m", chat_fn=chat, max_steps=6,
    )
    assert outcome.status == "done"
    assert "skill_unlocked" not in outcome.steps[0]["result"]
