"""技能斜杠调用的 fabric 侧消费回归（2026-11-17）。

解析/匹配见 test_skill_invocation.py；本文件测命中后的三件事：
- 能力面：force_delivery 强制交付白名单面（不依赖 rest 文本命中交付强命令），
  技能声明的已注册工具解锁进面（**可超白名单**，如 project.run_shell）；未注册名 fail-closed；
- 上下文：技能全文预装载进历史，过 instruction_provenance 低信任块（可安装外部内容）；
- 前缀缓存铁律：解锁工具进 messages[0] **静态头 manifest**（开局第 0 步即在、跨步逐字节稳定）
  ——与 ① 刀（load_doc 后走尾部 tool_result、不进 messages[0]，见 test_fabric_skill_unlock.py）
  是两条不同时点的注入，本文件证明斜杠调用走的是头；
- 断点：invoked_skill 随 checkpoint 持久化，续跑（本轮无斜杠）从断点恢复标记，
  保证重算的能力面与断点 messages[0] manifest 一致（否则 dispatch 拒技能工具）。
"""
from __future__ import annotations

import json

from app.services import (
    agent_fabric,
    capability_handlers,
    chat_snapshot,
    fabric_checkpoint,
    fabric_loop,
    skill_invocation,
)


def _fake_chat(decisions):
    calls = {"n": 0}

    def fake(base, key, model, system, user, **kw):
        idx = calls["n"]
        calls["n"] += 1
        return json.dumps(decisions[min(idx, len(decisions) - 1)], ensure_ascii=False)
    return fake


def _marker(tools, rest="按这套穿搭批量出 8 张图"):
    return {"source": "extension", "name": "ext-tool", "label": "自建工具",
            "tools": list(tools), "rest": rest}


def _run_args(ctx, output_dir, *, delivery="按这套穿搭批量出 8 张图"):
    return agent_fabric._fabric_run_args(
        ctx, intent=delivery, history="固定历史", access_mode="full",
        lease_id="", output_dir=output_dir, repo_id="r",
        configured={"chat"}, images=[], delivery_intent=delivery)


# ── 能力面：force_delivery + 解锁超白名单 ──────────────────────────────

def test_斜杠标记强制交付面并解锁超白名单工具(tmp_path):
    # rest 是批量生图（非交付强命令）：无标记时本应全量面；有标记 → force_delivery 收窄交付面。
    ctx = {"chat_base": "b", "chat_key": "k", "chat_model": "m",
           "_invoked_skill": _marker(["project.run_shell"])}
    ops = {c["operation"] for c in _run_args(ctx, str(tmp_path))["capabilities"]}
    assert "doc.create_repo" in ops          # 交付白名单在场＝force_delivery 生效
    assert "project.run_shell" in ops        # 技能声明工具解锁，**超出**交付白名单
    assert "workflow.submit_batch" not in ops  # 未声明的非白名单能力不显形


def test_无标记同文本保持全量面(tmp_path):
    ctx = {"chat_base": "b", "chat_key": "k", "chat_model": "m"}
    ops = {c["operation"] for c in _run_args(ctx, str(tmp_path))["capabilities"]}
    assert "workflow.submit_batch" in ops    # 非交付意图＋无标记 → 全量面（对照上一例）


def test_未注册工具名fail_closed不显形(tmp_path):
    ctx = {"chat_base": "b", "chat_key": "k", "chat_model": "m",
           "_invoked_skill": _marker(["project.run_shell", "bogus.op"])}
    ops = {c["operation"] for c in _run_args(ctx, str(tmp_path))["capabilities"]}
    assert "project.run_shell" in ops and "bogus.op" not in ops


# ── 上下文：技能全文预装载过低信任块 ──────────────────────────────────

def test_技能正文预装载过低信任块(monkeypatch):
    monkeypatch.setattr(chat_snapshot, "load", lambda tid: [])
    monkeypatch.setattr(skill_invocation, "load_body", lambda invoked: "技能正文XYZ")
    ctx = {"thread_id": "t", "message": "任务",
           "_invoked_skill": _marker([], rest="任务")}
    out = agent_fabric._fabric_knowledge_history(ctx, "任务")
    assert "已装载技能：自建工具" in out
    assert "【用户显式调用技能】" in out and "技能正文XYZ" in out
    assert "【外部指令来源" in out and "【外部指令结束】" in out  # 低信任块包裹


def test_无标记不预装载技能块(monkeypatch):
    monkeypatch.setattr(chat_snapshot, "load", lambda tid: [])
    ctx = {"thread_id": "t", "message": "任务"}
    out = agent_fabric._fabric_knowledge_history(ctx, "任务")
    assert "【用户显式调用技能】" not in out and "已装载技能" not in out


# ── 前缀缓存铁律：解锁进 messages[0] 静态头、跨步字节稳定 ──────────────

def test_解锁工具进messages0头manifest且跨步字节稳定(monkeypatch, tmp_path):
    ctx = {"chat_base": "b", "chat_key": "k", "chat_model": "m",
           "_invoked_skill": _marker(["project.run_shell"])}
    args = _run_args(ctx, str(tmp_path))
    # load_doc 桩＝普通知识（不触发额外解锁），只为多走一步验证头字节稳定。
    monkeypatch.setattr(capability_handlers, "knowledge_load_doc",
                        lambda name: {"content": "x"})
    systems: list[str] = []

    def chat(base, key, model, system, user, **kw):
        systems.append(system)
        decisions = [{"tool": "knowledge.load_doc", "params": {"name": "x"}},
                     {"done": True, "reply": "ok"}]
        return json.dumps(decisions[min(len(systems) - 1, 1)], ensure_ascii=False)

    outcome = fabric_loop.run_loop(**{**args, "chat_fn": chat, "max_steps": 6})
    assert outcome.status == "done"
    # 斜杠解锁走头 manifest：开局即在 messages[0]（对照 ① 刀走尾部、不进 messages[0]）
    assert "project.run_shell" in outcome.messages[0]["content"]
    assert len(systems) >= 2
    assert all(s == systems[0] for s in systems)   # 头逐字节稳定，不写回
    assert "project.run_shell" in systems[0]


# ── 断点：持久化标记 + 续跑恢复能力面一致 ──────────────────────────────

def test_断点持久化技能标记(monkeypatch, tmp_path):
    monkeypatch.setattr(agent_fabric, "_fabric_knowledge_history",
                        lambda ctx, user_text, task_type="": "固定历史")
    marker = _marker(["project.run_shell", "file.write_text"], rest="处理这批文件")
    target = tmp_path / "out.txt"
    chat = _fake_chat([{"tool": "file.write_text",
                        "params": {"path": str(target), "content": "x"}}])
    ctx = {"chat_base": "b", "chat_key": "k", "chat_model": "m",
           "thread_id": "t6", "message": "/自建工具 处理这批文件",
           "chat_fn": chat, "_invoked_skill": marker, "_suppress_recipe": True}
    agent_fabric._run_fabric_content_loop(
        ctx, {"images": []}, intent_text="处理这批文件", judge_text="处理这批文件",
        text="处理这批文件", trace=[], output_dir=str(tmp_path), configured={"chat"})
    cp = fabric_checkpoint.resumable(output_dir=str(tmp_path), thread_id="t6")
    assert cp is not None and cp["status"] == "awaiting_approval"
    assert cp["pending_tool"] == "file.write_text"
    assert cp["invoked_skill"] == marker      # 标记随断点落盘


def test_续跑从断点恢复标记且能力面一致(monkeypatch, tmp_path):
    marker = _marker(["project.run_shell"], rest="处理")
    # 预置 running 断点（模拟上一轮中断），带技能标记；本轮 ctx 无斜杠、无标记。
    fabric_checkpoint.save({
        "id": "fabric:t7", "status": "running", "intent": "处理",
        "history": "固定历史", "delivery_intent": "处理",
        "messages": [{"role": "system", "content": "s"},
                     {"role": "user", "content": "处理"}],
        "steps": [], "lease_id": "", "output_dir": str(tmp_path),
        "repo_id": "t7", "thread_id": "t7", "invoked_skill": marker})
    monkeypatch.setattr(agent_fabric, "_fabric_knowledge_history",
                        lambda ctx, user_text, task_type="": "固定历史")
    captured: dict = {}
    real_args = agent_fabric._fabric_run_args

    def spy_args(ctx, **kw):
        out = real_args(ctx, **kw)
        captured["caps"] = out["capabilities"]
        return out
    monkeypatch.setattr(agent_fabric, "_fabric_run_args", spy_args)
    ctx = {"chat_base": "b", "chat_key": "k", "chat_model": "m",
           "thread_id": "t7", "message": "继续",
           "chat_fn": _fake_chat([{"done": True, "reply": "完成"}]),
           "_suppress_recipe": True}
    agent_fabric._run_fabric_content_loop(
        ctx, {"images": []}, intent_text="继续", judge_text="处理",
        text="继续", trace=[], output_dir=str(tmp_path), configured={"chat"})
    assert ctx["_invoked_skill"] == marker    # 从断点恢复标记
    restored = {c["operation"] for c in captured["caps"]}
    assert "project.run_shell" in restored
    # 不变量：续跑重算的能力面 == 带标记首次启动的能力面（否则 dispatch 拒技能工具）
    original = {c["operation"] for c in real_args(
        {**ctx, "_invoked_skill": marker}, intent="处理", history="固定历史",
        access_mode="full", lease_id="", output_dir=str(tmp_path), repo_id="t7",
        configured={"chat"}, images=[], delivery_intent="处理")["capabilities"]}
    assert restored == original