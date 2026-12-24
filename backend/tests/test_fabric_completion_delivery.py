"""真实交付回执才算完成；不依赖模型自报。"""
import json

import pytest

from app.services import (
    agent_graph_plan,
    capability_handlers,
    capability_sandbox,
    character_store,
    fabric_checkpoint,
    fabric_delivery,
    fabric_loop,
    plan_compiler,
    plan_tasks,
    repo_meta,
)


@pytest.mark.parametrize("intent", [
    "把这部小说转为合集卡",
    "把这个 ST 角色卡迁移到当前作品",
    "把当前作品的世界书和纪要合并成文档",
    "整理一份作品设定总集，世界书、角色卡和近期纪要都并进去。",
])
@pytest.mark.parametrize("ending", [{"done": True, "reply": "已完成"}, {"reply": "已完成"}, {}])
def test_显式交付零步骤不能报完成(intent, ending):
    assert plan_compiler.is_doc_delegation_intent(intent), "显式交付应进入挂载验收的执行路径"
    calls = []

    def answer(*args, **kwargs):
        calls.append(1)
        return json.dumps(ending if ending or len(calls) == 1 else {"reply": "已完成"})

    out = fabric_loop.run_loop(intent=intent, chat_fn=answer, max_steps=1)
    assert out.status == "needs_input" and not out.steps
    assert "未核验到" in out.error


def test_上下文合并必须有当前作品的文档回执且文件仍存在(tmp_path):
    args = dict(intent="把当前作品的世界书和纪要合并成文档", output_dir=str(tmp_path), repo_id="work",
                chat_fn=lambda *a, **kw: '{"reply":"完成"}', max_steps=1)
    unrelated = tmp_path / "elsewhere" / "docs" / "merged.md"
    unrelated.parent.mkdir(parents=True)
    unrelated.write_text("旧文档", encoding="utf-8")
    target = repo_meta.repo_folder_path(str(tmp_path), "work") / "docs" / "merged.md"
    for path in (unrelated, target):
        receipt = {"tool": "doc.create_repo", "ok": True, "result": {"path": str(path), "bytes": 9}}
        assert fabric_loop.run_loop(**args, resume={"steps": [receipt]}).status == "needs_input"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("汇总正文", encoding="utf-8")
    assert fabric_loop.run_loop(**args, resume={"steps": [receipt]}).status == "done"


def test_普通讨论仍允许直接回答():
    out = fabric_loop.run_loop(intent="如何把小说转为合集卡？", chat_fn=lambda *a, **kw: '{"reply":"先提取设定"}')
    assert out.status == "done"


def test_真实文档工具成功后可完成(tmp_path):
    lease = capability_sandbox.grant("delivery", [], mode=capability_sandbox.ACCESS_FULL)
    replies = iter([
        json.dumps({"tool": "doc.create_repo", "params": {"rel_path": "汇总.md", "content": "本次正文"}}),
        "{}",
        '{"reply":"已写好"}',
    ])
    result = fabric_loop.run_loop(
        intent="把当前作品的世界书和纪要合并成文档", output_dir=str(tmp_path), repo_id="work",
        chat_fn=lambda *a, **kw: next(replies), lease_id=lease["id"], access_mode=capability_sandbox.ACCESS_FULL,
        max_steps=2)
    assert result.status == "done"
    assert (repo_meta.repo_folder_path(str(tmp_path), "work") / "docs" / "汇总.md").read_text(encoding="utf-8") == "本次正文"


def test_恢复只认可同一交付任务和技能():
    old = {"intent": "把世界书和纪要合并成文档"}
    assert fabric_delivery.can_resume(old["intent"], old)
    assert not fabric_delivery.can_resume("把另一部小说转为合集卡", old)
    assert not fabric_delivery.can_resume("说说有什么区别", old)
    assert fabric_delivery.can_resume("请继续执行。", old)
    assert fabric_delivery.resumed_intent("请继续执行。", old) == old["intent"]
    assert not fabric_delivery.can_resume("继续执行", {"intent": "继续执行"}, "curing-02-novel-to-collection")
    assert fabric_delivery.contract("继续执行", "curing-04-context-merge") == "document"


def test_真实合集卡工具回执支持相对目录名且卡被删后不能完成(tmp_path):
    intent = "根据这部小说制作合集卡"
    lease = capability_sandbox.grant("delivery", [], mode=capability_sandbox.ACCESS_FULL)
    card = {"name": "合集", "first_mes": "开场", "character_book": {"entries": [
        {"comment": "设置", "content": "原文", "keys": ["设置"]},
    ]}}
    replies = iter([
        json.dumps({"tool": "character.upsert_repo", "params": {"card": card}}),
        '{"reply":"已完成"}',
    ])
    args = dict(intent=intent, output_dir=str(tmp_path), repo_id="work",
                lease_id=lease["id"], access_mode=capability_sandbox.ACCESS_FULL, max_steps=2)
    result = fabric_loop.run_loop(**args, chat_fn=lambda *a, **kw: next(replies))
    assert result.status == "done", result.error
    assert result.steps[-1]["result"]["folder"] == "合集"
    (character_store.card_dir(str(tmp_path), "合集") / character_store.CARD_FILE).unlink()
    out = fabric_loop.run_loop(**args, resume={"steps": result.steps},
                               chat_fn=lambda *a, **kw: '{"reply":"已完成"}')
    assert out.status == "needs_input"


def test_合集多卡交付须同时有不同卡与本作品的世界书快照(tmp_path):
    base = str(tmp_path)
    repo = "work"
    steps = [
        {"tool": "character.upsert_repo", "ok": True,
         "result": capability_handlers.upsert_repo_character(base, {"name": name, "first_mes": "开场"})}
        for name in ("左侧角色", "右侧角色")
    ]
    result = capability_handlers.upsert_repo_worldbook(base, repo, [
        {"comment": "地图", "content": "内容", "keys": ["地图"]},
    ])
    book = {"tool": "worldbook.upsert_repo", "ok": True, "result": result}
    assert not fabric_delivery.missing("collection", [*steps, book], base, repo)
    assert fabric_delivery.missing("collection", [steps[0], steps[0], book], base, repo)
    assert fabric_delivery.missing("collection", steps, base, repo)
    assert fabric_delivery.missing("collection", [*steps, book], base, "other")


def test_真实ST迁移须无损并保留世界书及角色卡(tmp_path):
    base = tmp_path / "works"
    source = tmp_path / "来稿.json"
    source.write_text(json.dumps({"entries": [
        {"comment": "地图", "content": "原文", "keys": ["地图"]},
    ]}), encoding="utf-8")
    receipt = capability_handlers.migrate_mechanical(str(source), str(base), "work")
    step = {"tool": "character.migrate_mechanical", "ok": True, "result": receipt}
    args = dict(intent="把ST世界书迁移到当前作品", output_dir=str(base), repo_id="work",
                chat_fn=lambda *a, **kw: '{"done":true,"reply":"已完成"}')
    assert fabric_loop.run_loop(**args, resume={"steps": [step]}).status == "done"
    assert fabric_loop.run_loop(**args, resume={"steps": [
        {**step, "result": {**receipt, "lossless": {"ok": False}}},
    ]}).status == "needs_input"
    (character_store.card_dir(str(base), receipt["card_name"]) / character_store.CARD_FILE).unlink()
    assert fabric_loop.run_loop(**args, resume={"steps": [step]}).status == "needs_input"


def test_真实ST导入不能用旧源库的回执认领新源库文件(monkeypatch, tmp_path):
    source = tmp_path / "来稿.json"
    source.write_text('{"name":"主角"}', encoding="utf-8")
    library = tmp_path / "library"
    monkeypatch.setattr(repo_meta, "setting_dir_from_state", lambda key: str(library))
    receipt = capability_handlers.import_source_card(str(source))
    step = {"tool": "character.import_source", "ok": True, "result": receipt}
    args = dict(intent="导入这张 ST 角色卡", resume={"steps": [step]},
                chat_fn=lambda *a, **kw: '{"reply":"完成"}')
    assert fabric_loop.run_loop(**args).status == "done"
    library = tmp_path / "new_library"
    capability_handlers.import_source_card(str(source))
    assert fabric_loop.run_loop(**args).status == "needs_input"


def test_完全访问的显式技能及短续跑都不能假完成(monkeypatch, tmp_path):
    monkeypatch.setattr(plan_tasks, "_agent_access_mode", lambda: capability_sandbox.ACCESS_FULL)
    intent = "当前作品的世界书和近期纪要"
    marker = {"source": "knowledge", "name": "合并规范", "skill": "curing-04-context-merge",
              "rest": intent, "tools": []}
    ctx = {"chat_base": "b", "chat_key": "k", "chat_model": "m", "thread_id": "contract",
           "repo_id": "work", "chat_fn": lambda *a, **kw: '{"reply":"完成"}', "_invoked_skill": marker}
    kwargs = dict(judge_text=intent, output_dir=str(tmp_path), configured={"chat"}, trace=[])
    out = agent_graph_plan._pc_run_full_loop(ctx, {}, text=intent, **kwargs)
    assert "needs_input" in out["result_text"] and "未核验到" in out["result_text"]
    fabric_checkpoint.save({"id": "fabric:contract", "status": "running", "intent": intent,
                            "output_dir": str(tmp_path), "thread_id": "contract", "repo_id": "work",
                            "steps": [], "invoked_skill": marker})
    ctx.pop("_invoked_skill")
    out = agent_graph_plan._pc_run_full_loop(ctx, {}, text="继续", **kwargs)
    assert "needs_input" in out["result_text"] and "未核验到" in out["result_text"]
    assert fabric_checkpoint.resumable(output_dir=str(tmp_path), thread_id="contract") is not None
