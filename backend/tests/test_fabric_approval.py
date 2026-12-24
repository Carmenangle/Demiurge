"""approval 自由循环断点续跑（2026-09-06）：内容生成型任务走自由循环 + 逐能力审批。

覆盖：fabric_loop 审批暂停→批准→断点续跑不重复；plan_compiler_node approval 内容型
分支落 checkpoint、对话审批词续跑、固化完成；过期租约批准自动续期（2026-09-14）。
"""
from __future__ import annotations

import json

import pytest

from app.services import (
    agent_graph as ag,
    capability_sandbox,
    fabric_checkpoint,
    fabric_loop,
    plan_tasks,
    task_progress_store,
)


def _fake_chat(decisions):
    calls = {"n": 0}

    def fake(base, key, model, system, user, **kw):
        idx = calls["n"]
        calls["n"] += 1
        return json.dumps(decisions[min(idx, len(decisions) - 1)], ensure_ascii=False)
    return fake


def _seed_already_asked(ctx: dict) -> None:
    """把本轮置为「事前固化询问已经问过」，跳过 2026-09-10 新增的前置闸门。

    本文件测的是 approval 自由循环与断点续跑本身。事前固化询问是后来加的前置闸门
    （清单无同类时先问一句「要不要固化」），这里用「同一意图已问过」的状态跳过它——
    等价于用户已经忽略/答复过那次询问，不再打断。若不是这样，本文件每个用例都得
    多绕一轮「要/直接跑」，噪音大于收益。
    """
    from app.services import recipe_match, recipe_offer_store
    message = str(ctx.get("message") or "")
    recipe_offer_store.save({
        "id": "seed-already-asked",
        "fingerprint": recipe_match.fingerprint(message),
        "intent": message,
        "output_dir": str(ctx.get("output_dir") or ""),
        "thread_id": str(ctx.get("thread_id") or ""),
    })


def test_fabric_loop_审批后断点续跑(tmp_path):
    # 首次：模型要写文件（durable）→ 租约未授权 → awaiting + checkpoint 历史带出
    lease = capability_sandbox.grant(
        "fabric:resume-test", [], mode=capability_sandbox.ACCESS_APPROVAL)
    target = tmp_path / "note.txt"
    chat1 = _fake_chat([
        {"tool": "file.write_text",
         "params": {"path": str(target), "content": "数据"}},
    ])
    out1 = fabric_loop.run_loop(
        intent="写文件", configured_models={"chat"},
        access_mode=capability_sandbox.ACCESS_APPROVAL,
        lease_id=lease["id"], output_dir=str(tmp_path),
        chat_base="", chat_key="", chat_model="m", chat_fn=chat1, max_steps=6,
    )
    assert out1.status == "awaiting_approval"
    assert out1.pending_tool == "file.write_text"
    assert out1.messages, "awaiting 必须带出对话历史供 checkpoint"

    # 批准：追加授权 → 从断点续跑（与真实链路一致：注入批准提示让模型重发被拦操作）
    capability_sandbox.grant_operation(lease["id"], "file.write_text", path=str(tmp_path))
    chat2 = _fake_chat([
        {"tool": "file.write_text",
         "params": {"path": str(target), "content": "数据"}},
        {"done": True, "reply": "已写入并完成"},
    ])
    resume_messages = list(out1.messages) + [{
        "role": "user",
        "content": json.dumps({
            "approval_granted": "用户已批准操作「file.write_text」，请重新发起该操作执行。"},
            ensure_ascii=False),
    }]
    out2 = fabric_loop.run_loop(
        intent="写文件", configured_models={"chat"},
        access_mode=capability_sandbox.ACCESS_APPROVAL,
        lease_id=lease["id"], output_dir=str(tmp_path),
        chat_base="", chat_key="", chat_model="m", chat_fn=chat2, max_steps=6,
        resume={"messages": resume_messages, "steps": out1.steps},
    )
    assert out2.status == "done"
    assert target.is_file()
    assert len(out2.steps) == 1, "断点续跑只执行被拦步骤，不重复已执行步骤"


@pytest.mark.parametrize(("instruction", "name", "operation", "params", "initial", "expected"), [
    ("请写一份使用文档，说明怎么打开模型设置", "readme.md",
     "file.write_text", {"content": "打开设置中的模型页。"}, None, "打开设置中的模型页。"),
    ("请修改项目文件 report.py，把标题改成日报", "report.py",
     "file.edit", {"old_str": "旧报", "new_str": "日报"}, 'title = "旧报"', 'title = "日报"'),
])
def test_工作区文件从普通对话进入真实写工具并按动作审批(
        tmp_path, monkeypatch, instruction, name, operation, params, initial, expected):
    from app.services import repo_meta

    monkeypatch.setattr(plan_tasks, "_agent_access_mode", lambda: capability_sandbox.ACCESS_APPROVAL)
    library = tmp_path / "library"
    work = library / "Sample"
    work.mkdir(parents=True)
    outside = library / "outside.txt"
    outside.write_text("其他作品", encoding="utf-8")
    target = work / name
    if initial is not None:
        target.write_text(initial, encoding="utf-8")
    monkeypatch.setattr(repo_meta, "_load_state", lambda: {
        "settings": {"outputDir": str(library)}, "repos": [{"id": "work", "name": work.name}],
    })
    change = {"tool": operation, "params": {**params, "path": str(target)}}
    ctx = {
        "chat_base": "b", "chat_key": "k", "chat_model": "m",
        "workspace_mode": "story", "message": instruction, "history": [],
        "output_dir": str(library), "repo_id": "work", "thread_id": "file-test",
        "chat_fn": _fake_chat([
            {"tool": "file.read_text", "params": {"path": str(outside)}},
            {"tool": "project.run_shell", "params": {"cwd": str(work), "command": "echo shell"}},
            change, change, {"done": True, "reply": "文件已写入。"},
        ]),
    }
    state = {"user_text": instruction, "images": [], "_ctx": ctx}
    assert ag.supervisor_node(state)["route"] == "plan"
    result = ag.plan_compiler_node(state)
    assert "需要批准" in result["result_text"]
    pending, = fabric_checkpoint.pending(output_dir=str(library))
    assert pending["pending_tool"] == operation
    assert pending["pending_params"]["path"] == str(target)
    assert pending["pending_action_hash"]
    assert [step["ok"] for step in pending["steps"]] == [False, False]
    if initial is None:
        assert not target.exists()
    else:
        assert target.read_text(encoding="utf-8") == initial

    ctx["message"] = "批准"
    state["user_text"] = "批准"
    assert ag.supervisor_node(state)["route"] == "plan"
    resumed = ag.plan_compiler_node(state)
    assert "文件已写入" in resumed["result_text"]
    assert target.read_text(encoding="utf-8") == expected
    assert outside.read_text(encoding="utf-8") == "其他作品"
    assert not fabric_checkpoint.pending(output_dir=str(library))


def test_plan_compiler_approval内容型走自由循环并落checkpoint(tmp_path, monkeypatch):
    monkeypatch.setattr(plan_tasks, "_agent_access_mode",
                        lambda: capability_sandbox.ACCESS_APPROVAL)
    store: dict = {}
    monkeypatch.setattr(task_progress_store, "load", lambda ns: store.get(ns, {}))
    monkeypatch.setattr(task_progress_store, "save",
                        lambda ns, tasks, limit=100: store.update({ns: tasks}))

    work = tmp_path / "作品"
    work.mkdir()
    target = work / "note.txt"
    chat = _fake_chat([
        {"tool": "file.write_text",
         "params": {"path": str(target), "content": "x"}},
        {"tool": "file.write_text",
         "params": {"path": str(target), "content": "x"}},
        {"done": True, "reply": "合集卡已整理完成"},
    ])
    ctx = {
        "chat_base": "b", "chat_key": "k", "chat_model": "m",
        "workspace_mode": "story", "has_mcp": False, "agent_cfg": None,
        "message": "根据这本小说制作合集卡，把全局机制、系统判定机制、角色等内容整理好",
        "output_dir": str(work), "repo_id": "work", "thread_id": "work",
        "chat_fn": chat,
    }
    state = {"user_text": ctx["message"], "images": [], "_ctx": ctx}
    _seed_already_asked(ctx)

    # 首次调用 → awaiting + checkpoint 落盘
    res = ag.plan_compiler_node(state)
    assert "需要批准" in res["result_text"]
    pend = fabric_checkpoint.pending(output_dir=str(work))
    assert pend and pend[0]["pending_tool"] == "file.write_text"

    # 批准后能写文件，但便条不是合集卡；保持断点，不能宣称交付完成。
    res2 = ag._fabric_approval_word("批准", ctx, str(work), [])
    assert res2 is not None
    assert "未核验到本次合集卡" in res2["result_text"]
    assert target.is_file(), "批准后续跑应完成写入"
    assert fabric_checkpoint.pending(output_dir=str(work))[0]["status"] == "running"

    capability_sandbox._reset_for_tests()


def test_running断点_step_limit保留并可接续(tmp_path, monkeypatch):
    """2026-09-07 治本的独立回归：step_limit 后断点必须保留（running）且再接续得到进度。

    2026-11-05 T3 拆刀：此前这条用「批准后连续写三次」制造 step_limit，而连续同参数
    durable 写在新合同下第二次就会重新请求批准（一次一批一个动作），那条路径已不存在。
    本用例改用**只读工具**（在域内、不触发批准）把循环跑到步数上限，从而把
    「断点保留 / 可接续」与「审批粒度」两件事解耦——只测前者。
    """
    from app.services import fabric_checkpoint
    monkeypatch.setattr(plan_tasks, "_agent_access_mode",
                        lambda: capability_sandbox.ACCESS_APPROVAL)
    store: dict = {}
    monkeypatch.setattr(task_progress_store, "load", lambda ns: store.get(ns, {}))
    monkeypatch.setattr(task_progress_store, "save",
                        lambda ns, tasks, limit=100: store.update({ns: tasks}))

    work = tmp_path / "作品"
    work.mkdir()
    probe = work / "_prep"
    probe.mkdir()
    # 模型永远调同一个只读工具、永不 done → 全程不需要批准，纯粹跑到 step_limit
    chat = _fake_chat([{"tool": "file.list_dir", "params": {"path": str(probe)}}])
    ctx = {
        "chat_base": "b", "chat_key": "k", "chat_model": "m",
        "workspace_mode": "story", "has_mcp": False, "agent_cfg": None,
        "message": "根据这本小说制作合集卡", "output_dir": str(work),
        "repo_id": "work", "thread_id": "work", "chat_fn": chat,
    }
    state = {"user_text": ctx["message"], "images": [], "_ctx": ctx}
    _seed_already_asked(ctx)

    res = ag.plan_compiler_node(state)
    assert "step_limit" in res["result_text"], f"应 step_limit 而非删除: {res}"
    # 关键断言：step_limit 后断点必须保留（running），用户可再接续
    pend = fabric_checkpoint.pending(output_dir=str(work))
    assert pend, "step_limit 后断点必须保留，不能删除"
    assert pend[0]["status"] == "running"
    assert not pend[0].get("pending_tool"), "running 断点没有待批动作，不得携带 pending_tool"
    # 再接续：resumable 能取到（模拟用户「继续补写」重发）
    cp = fabric_checkpoint.resumable(output_dir=str(work), thread_id="work")
    assert cp is not None and cp["status"] == "running"
    assert cp.get("steps"), "断点应带已执行步骤"
    fabric_checkpoint.delete(pend[0]["id"])
    capability_sandbox._reset_for_tests()


# ── 过期租约批准（2026-09-14 实盘 bug 修复）────────────────────────────────
# 断点停在审批点超过租约 TTL（24h）时：grant_operation 此前只查存在+未撤销，
# 追加「成功」→ 续跑 authorize 查过期再拦 → 批准死循环；若后端重启过租约不在
# 内存，批准则删断点丢进度。修复=授权时拒绝过期租约 + 批准路径先续期救活。


# P21：过期判定改用注入假钟（grant 在 t=1000 建租约、TTL 600 ⇒ 1600 到期；
# 判定时刻取 t=1e9），不再写 _LEASES[...]["expires_at"] 改内部结构。
_T_EXPIRED = 1e9


def test_grant_operation_过期租约拒绝追加授权():
    lease = capability_sandbox.grant(
        "fabric:expired-unit", [], mode=capability_sandbox.ACCESS_APPROVAL,
        now=lambda: 1000.0)
    with pytest.raises(PermissionError, match="已过期"):
        capability_sandbox.grant_operation(
            lease["id"], "file.write_text", now=lambda: _T_EXPIRED)


def test_renew_救活过期租约_续期后可授权可执行():
    lease = capability_sandbox.grant(
        "fabric:expired-unit", [], mode=capability_sandbox.ACCESS_APPROVAL,
        now=lambda: 1000.0)
    with pytest.raises(PermissionError):
        capability_sandbox.grant_operation(
            lease["id"], "file.write_text", now=lambda: _T_EXPIRED)
    renewed = capability_sandbox.renew(lease["id"], now=lambda: _T_EXPIRED)
    assert renewed["expires_at"] > _T_EXPIRED
    # 续期不扩大授权面：追加仍需逐条批准
    capability_sandbox.grant_operation(
        lease["id"], "file.write_text", path="D:/w", now=lambda: _T_EXPIRED)
    assert capability_sandbox.authorize(
        lease["id"], "file.write_text", path="D:/w", now=lambda: _T_EXPIRED)
    with pytest.raises(PermissionError):
        capability_sandbox.authorize(lease["id"], "doc.create_repo", now=lambda: _T_EXPIRED)
    # 撤销后不可续期
    capability_sandbox.revoke(lease["id"])
    with pytest.raises(PermissionError):
        capability_sandbox.renew(lease["id"], now=lambda: _T_EXPIRED)


def test_审批卡参数脱敏覆盖camelCase密钥键():
    """P3-4 同款缺口（2026-11-29 审计 R4）：审批卡旧表只认 snake_case。

    `apiKey`/`hfToken` 这类 camelCase 会在**用户眼前的审批卡上明文显示**——与 trace
    落盘漏脱敏同一类问题，但更直接：用户看到的就是明文。判定口径必须与 `run_trace`
    一致（同一归一化函数），否则「落盘盖住了、屏幕没盖住」这种半脱敏最难察觉。
    """
    from app.services import agent_fabric

    params = {
        "path": "D:/a.png",
        "apiKey": "secret-camel",
        "api_key": "secret-snake",
        "hfToken": "secret-hf",
        "authToken": "secret-unregistered",  # 未登记的新字段，靠词尾通配兜住
        "command": "ls",                     # 命令类必须完整可见（审批要能看全）
        "tokenBudget": 100,                  # 词中命中，不该误伤
    }
    preview = agent_fabric._approval_param_preview(params)

    for key in ("apiKey", "api_key", "hfToken", "authToken"):
        assert "secret-" not in str(preview[key]), key
        assert preview[key] == "***（密钥已隐藏）", key
    assert preview["command"] == "ls"
    assert preview["tokenBudget"] == 100
    # 只改展示：原 params 不得被脱敏（指纹仍按原值算）
    assert params["apiKey"] == "secret-camel"


# ── O-1 审批词收窄（2026-11-29 审计 R4，用户定案：方案 1+2 组合）─────────────
# 方案 1：词表删软词 ok/好。方案 2：必须存在待批对象才走直通车。
# 这两条一起才成立——只删词仍有「确认」歧义，只加闸仍会让「好」在有卡时误批。

def test_approval_word_o1_收窄_软词不再命中():
    """方案 1：`ok`/`好` 是中文对话最常用应答词，不得再被当成批准。"""
    from app.services import agent_graph_plan as agp

    for soft in ("好", "ok", "OK", "Ok", " 好 ", "\tOK\n"):
        assert agp._pc_approval_word(soft) is None, f"软词 {soft!r} 仍被当成审批词"

    # 明确的批准动词保留（2026-09-02 的原始修复依赖「批准」）
    for hard in ("批准", "同意", "执行", "确认", "approve", "取消", "撤销", "cancel"):
        assert agp._pc_approval_word(hard) == hard.lower(), hard

    # 近似负例不得命中（整句精确匹配语义不变）
    for near in ("大概批准", "批准一下", "好的", "好呀", "同 意", "批准。", "执行! "):
        assert agp._pc_approval_word(near) is None, near


def test_approval_word_reply_o1_无待批时不算审批(tmp_path, monkeypatch):
    """方案 2 核心：没有任何待批对象时，审批词必须交回正常对话（return None）。

    这是「误批」的真正入口——旧实现在无待批时回「当前没有待审批的计划。」并吞掉这句
    话；现在它变成一条普通消息。两条待批来源（计划任务 / 自由循环 checkpoint）都空。
    """
    from app.services import agent_graph_plan as agp

    work = tmp_path / "作品"
    work.mkdir()
    monkeypatch.setattr(plan_tasks, "list_tasks", lambda **_: [])
    monkeypatch.setattr(fabric_checkpoint, "pending", lambda **_: [])

    ctx = {"output_dir": str(work), "repo_id": "work", "thread_id": "work"}
    for word in ("批准", "同意", "确认"):
        assert agp._pc_approval_word_reply(ctx, word, str(work), []) is None, word


def test_approval_word_reply_o1_有待批时仍直通车(tmp_path, monkeypatch):
    """回归 2026-09-02 原始修复：存在待批计划时发「批准」必须直接审批，不再编译新计划。

    收窄不能把这条能力一起砍掉——O-1 的意图是「别误批」，不是「别批」。
    """
    from app.services import agent_graph_plan as agp

    work = tmp_path / "作品"
    work.mkdir()
    approved: list[str] = []
    pending_row = {"id": "t-1", "status": "awaiting_approval", "intent": "整理合集卡"}
    monkeypatch.setattr(plan_tasks, "list_tasks", lambda **_: [pending_row])
    monkeypatch.setattr(plan_tasks, "approve_task", lambda tid: approved.append(tid))
    monkeypatch.setattr(fabric_checkpoint, "pending", lambda **_: [])

    ctx = {"output_dir": str(work), "repo_id": "work", "thread_id": "work"}
    out = agp._pc_approval_word_reply(ctx, "批准", str(work), [])
    assert out is not None and "已批准计划" in out["result_text"]
    assert approved == ["t-1"], "有待批时「批准」必须真的批准"


def test_approval_word_reply_o1_软词即便有待批也不算批准(tmp_path, monkeypatch):
    """方案 1 与 2 的交叉点：哪怕真有待批计划，「好」也不该把它批掉。"""
    from app.services import agent_graph_plan as agp

    work = tmp_path / "作品"
    work.mkdir()
    approved: list[str] = []
    pending_row = {"id": "t-1", "status": "awaiting_approval", "intent": "整理合集卡"}
    monkeypatch.setattr(plan_tasks, "list_tasks", lambda **_: [pending_row])
    monkeypatch.setattr(plan_tasks, "approve_task", lambda tid: approved.append(tid))
    monkeypatch.setattr(fabric_checkpoint, "pending", lambda **_: [])

    ctx = {"output_dir": str(work), "repo_id": "work", "thread_id": "work"}
    # 「好」不是审批词 ⇒ 直接返回 None，连待批列表都不该查
    assert agp._pc_approval_word_reply(ctx, "好", str(work), []) is None
    assert agp._pc_approval_word_reply(ctx, "ok", str(work), []) is None
    assert approved == [], "软词不得批准任何计划"


def test_批准过期租约自动续期续跑_断点不删进度保留(tmp_path, monkeypatch):
    """实盘场景：断点停 43h > TTL 24h → 租约过期。批准必须续期救活租约并
    接续完成，而不是续跑即再拦（死循环）或删断点丢已完成步骤。"""
    monkeypatch.setattr(plan_tasks, "_agent_access_mode",
                        lambda: capability_sandbox.ACCESS_APPROVAL)
    store: dict = {}
    monkeypatch.setattr(task_progress_store, "load", lambda ns: store.get(ns, {}))
    monkeypatch.setattr(task_progress_store, "save",
                        lambda ns, tasks, limit=100: store.update({ns: tasks}))

    work = tmp_path / "作品"
    work.mkdir()
    target = work / "note.txt"
    chat = _fake_chat([
        {"tool": "file.write_text", "params": {"path": str(target), "content": "x"}},
        {"tool": "file.write_text", "params": {"path": str(target), "content": "x"}},
        {"done": True, "reply": "合集卡已整理完成"},
    ])
    ctx = {
        "chat_base": "b", "chat_key": "k", "chat_model": "m",
        "workspace_mode": "story", "has_mcp": False, "agent_cfg": None,
        "message": "根据这本小说制作合集卡，把全局机制整理好",
        "output_dir": str(work), "repo_id": "work", "thread_id": "work",
        "chat_fn": chat,
    }
    _seed_already_asked(ctx)

    res = ag.plan_compiler_node({"user_text": ctx["message"], "images": [], "_ctx": ctx})
    assert "需要批准" in res["result_text"]
    pend = fabric_checkpoint.pending(output_dir=str(work))
    assert pend and pend[0]["pending_tool"] == "file.write_text"
    # 模拟断点停留超过 TTL：租约已过期（未撤销，盘面仍登记）。
    # P21 备注：此处仍后拨内部字段 —— 该租约由 plan_compiler_node 内部用真实时钟创建，
    # 无法回填 now=；单测直接构造租约的路径（见上方两例）已改走注入时钟。
    capability_sandbox._LEASES[pend[0]["lease_id"]]["expires_at"] = 1.0

    res2 = ag._fabric_approval_word("批准", ctx, str(work), [])
    assert "未核验到本次合集卡" in res2["result_text"], res2
    assert target.is_file(), "续期后批准应真正执行写入"
    assert fabric_checkpoint.pending(output_dir=str(work))[0]["status"] == "running"
    capability_sandbox._reset_for_tests()


def test_批准租约已撤销时删断点并明确提示重发(tmp_path, monkeypatch):
    """租约不存在/已撤销确实无法接续：删断点是合理的，但必须明说原因与出路，
    不能只回「审批失败」让用户反复批准。"""
    monkeypatch.setattr(plan_tasks, "_agent_access_mode",
                        lambda: capability_sandbox.ACCESS_APPROVAL)
    store: dict = {}
    monkeypatch.setattr(task_progress_store, "load", lambda ns: store.get(ns, {}))
    monkeypatch.setattr(task_progress_store, "save",
                        lambda ns, tasks, limit=100: store.update({ns: tasks}))

    work = tmp_path / "作品"
    work.mkdir()
    chat = _fake_chat([
        {"tool": "file.write_text",
         "params": {"path": str(work / "note.txt"), "content": "x"}},
    ])
    ctx = {
        "chat_base": "b", "chat_key": "k", "chat_model": "m",
        "workspace_mode": "story", "has_mcp": False, "agent_cfg": None,
        "message": "根据这本小说制作合集卡", "output_dir": str(work),
        "repo_id": "work", "thread_id": "work", "chat_fn": chat,
    }
    _seed_already_asked(ctx)

    res = ag.plan_compiler_node({"user_text": ctx["message"], "images": [], "_ctx": ctx})
    assert "需要批准" in res["result_text"]
    pend = fabric_checkpoint.pending(output_dir=str(work))
    capability_sandbox.revoke(pend[0]["lease_id"])

    res2 = ag._fabric_approval_word("批准", ctx, str(work), [])
    assert "审批失败" in res2["result_text"]
    assert "重新发起" in res2["result_text"], "必须告知出路：重发任务"
    assert not fabric_checkpoint.pending(output_dir=str(work)), "无法接续的断点应清理"
    capability_sandbox._reset_for_tests()


# ── 租约存储失败（2026-11-05 T2）────────────────────────────────────────────
# 授权/撤销写盘失败 ≠ 授权失败：断点与已完成步骤必须保留，且不得宣称「已取消」。
# 此前 except Exception → delete(cp["id"]) 把进度一起丢掉，用户只能从头再跑一遍。


def _start_until_awaiting(tmp_path, monkeypatch):
    """跑到「模型要写作品域内文件 → 落 awaiting_approval 断点」，返回作品根/目标路径/上下文。"""
    monkeypatch.setattr(plan_tasks, "_agent_access_mode",
                        lambda: capability_sandbox.ACCESS_APPROVAL)
    store: dict = {}
    monkeypatch.setattr(task_progress_store, "load", lambda ns: store.get(ns, {}))
    monkeypatch.setattr(task_progress_store, "save",
                        lambda ns, tasks, limit=100: store.update({ns: tasks}))

    work = tmp_path / "作品"
    work.mkdir()
    target = work / "note.txt"
    chat = _fake_chat([
        {"tool": "file.write_text", "params": {"path": str(target), "content": "x"}},
        {"tool": "file.write_text", "params": {"path": str(target), "content": "x"}},
        {"done": True, "reply": "合集卡已整理完成"},
    ])
    ctx = {
        "chat_base": "b", "chat_key": "k", "chat_model": "m",
        "workspace_mode": "story", "has_mcp": False, "agent_cfg": None,
        "message": "根据这本小说制作合集卡", "output_dir": str(work),
        "repo_id": "work", "thread_id": "work", "chat_fn": chat,
    }
    _seed_already_asked(ctx)
    res = ag.plan_compiler_node({"user_text": ctx["message"], "images": [], "_ctx": ctx})
    assert "需要批准" in res["result_text"]
    return work, target, ctx


def test_批准时租约写盘失败断点保留并可重试(tmp_path, monkeypatch):
    work, target, ctx = _start_until_awaiting(tmp_path, monkeypatch)
    cp_before = fabric_checkpoint.pending(output_dir=str(work))[0]

    failing = {"on": True}

    def _boom(*_args, **_kwargs):
        if failing["on"]:
            raise OSError("注入：租约盘面写入失败")

    monkeypatch.setattr(capability_sandbox, "_save_persisted", _boom)

    res = ag._fabric_approval_word("批准", ctx, str(work), [])
    assert "租约存储写入失败" in res["result_text"], res
    assert "断点已保留" in res["result_text"], "必须给出「可重试」的出路"
    assert not target.exists(), "授权没落住时不得执行被拦工具"

    pend = fabric_checkpoint.pending(output_dir=str(work))
    assert pend and pend[0]["id"] == cp_before["id"], "断点不得被删或换 id"
    assert pend[0]["pending_tool"] == "file.write_text"

    # 故障解除后重试「批准」：这才是 T2 要的闭环——失败可重试，不是进度报废
    failing["on"] = False
    res2 = ag._fabric_approval_word("批准", ctx, str(work), [])
    assert "未核验到本次合集卡" in res2["result_text"], res2
    assert target.is_file()
    assert fabric_checkpoint.pending(output_dir=str(work))[0]["status"] == "running"
    capability_sandbox._reset_for_tests()


def test_取消时租约写盘失败不宣称已取消(tmp_path, monkeypatch):
    work, _target, ctx = _start_until_awaiting(tmp_path, monkeypatch)
    lease_id = fabric_checkpoint.pending(output_dir=str(work))[0]["lease_id"]

    failing = {"on": True}

    def _boom(*_args, **_kwargs):
        if failing["on"]:
            raise OSError("注入：租约盘面写入失败")

    monkeypatch.setattr(capability_sandbox, "_save_persisted", _boom)

    res = ag._fabric_approval_word("取消", ctx, str(work), [])
    assert "取消失败" in res["result_text"], res
    assert "已取消" not in res["result_text"], "撤销没落住时不能报已取消"
    assert fabric_checkpoint.pending(output_dir=str(work)), "断点必须留着等重试"
    assert capability_sandbox.lease_registered(lease_id), "内存租约也不得半提交"

    failing["on"] = False
    res2 = ag._fabric_approval_word("取消", ctx, str(work), [])
    assert "已取消智能编造" in res2["result_text"], res2
    assert not fabric_checkpoint.pending(output_dir=str(work))
    assert not capability_sandbox.lease_registered(lease_id), "重试取消必须真的撤销"
    capability_sandbox._reset_for_tests()
