"""模板发现、旧断点投影与多变体执行的回归。"""
import io
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from app.services import (
    agent_fabric, agent_graph_plan, agent_graph_supervisor, capability_handlers, capability_registry,
    capability_sandbox, fabric_checkpoint, fabric_loop, template_store, workflow_flatten,
    workflow_submission,
)


def test_按名称发现_旧断点不携带大图(tmp_path, monkeypatch):
    monkeypatch.setattr(template_store, "TEMPLATES_DIR", tmp_path)
    target = template_store.save_template({"name": "Lanpaint重绘工作流", "workflow_data": {
        "nodes": [{"id": 1, "type": "Test", "widgets_values": ["x" * 150_000]}],
    }})
    template_store.save_template({"name": "其他模板"})
    found = capability_handlers.list_templates(query="lanpaint", limit=1)
    assert [item["id"] for item in found["templates"]] == [target["id"]]
    assert "workflow_data" not in found["templates"][0]
    old = [
        {"role": "assistant", "content": json.dumps({"tool": "workflow.list_templates", "params": {}})},
        {"role": "user", "content": json.dumps({"tool_result": "x" * 150_000})},
    ]
    projected = fabric_loop._bounded_messages(old)
    assert "Lanpaint" in projected[1]["content"]
    assert "Lanpaint" not in old[1]["content"]


def test_批量重绘零回执不显示完成():
    result = fabric_loop.run_loop(
        intent="用 LanPaint 把这批图重绘",
        chat_fn=lambda *args, **kw: '{"done":true,"reply":"已完成"}',
        max_steps=2,
    )
    assert result.status != "done"
    assert "未入队" in result.error


def test_部分入队也能采集成功项_明确报告生成失败(monkeypatch):
    submitted = {"tool": "workflow.submit_batch", "ok": True, "params": {"url": "http://localhost"},
                 "result": {"results": [{"prompt_id": "one", "ok": True}, {"prompt_id": "two", "ok": True},
                                        {"name": "three", "ok": False, "detail": "缺少提示词"}]}}
    decisions = iter(['{"done":true}', '{"tool":"media.collect_comfy_outputs","params":{}}', '{"done":true}'])
    calls = []

    def dispatch(op, params):
        calls.append((op, params))
        return {"results": [{"ok": True, "prompt_id": "one", "file": "1.png"},
                            {"ok": False, "prompt_id": "two", "status": "failed", "detail": "缺少节点"}]}

    monkeypatch.setattr(fabric_loop, "_dispatch", dispatch)
    outcome = fabric_loop.run_loop(
        intent="用 LanPaint 批量重绘", configured_models={"image"},
        resume={"steps": [submitted]}, chat_fn=lambda *a, **k: next(decisions),
    )
    assert len(calls) == 1 and calls[0][1]["poll_once"] is True
    assert outcome.status == "partial"
    assert "1 条未入队" in outcome.error and "1 条生成失败" in outcome.error
    assert "缺少节点" in outcome.error and "缺少提示词" in outcome.error


def test_用户查看进度_走同会话原回执且不调用模型或提交(tmp_path, monkeypatch):
    cp = {"id": "fabric:chat", "status": "running", "thread_id": "chat", "repo_id": "work",
          "intent": "用 LanPaint 把这批图重绘", "steps": [
              {"tool": "workflow.submit_batch", "ok": True, "params": {"url": "http://localhost"},
               "result": {"results": [{"prompt_id": "one", "ok": True}]}}]}
    monkeypatch.setattr(fabric_checkpoint, "resumable",
                        lambda **kw: cp if kw == {"output_dir": str(tmp_path), "thread_id": "chat"} else None)
    monkeypatch.setattr(fabric_checkpoint, "delete", lambda key: cp.update(deleted=key))
    monkeypatch.setattr(agent_graph_supervisor, "_route_available", lambda *_: True)

    def dispatch(op, params):
        assert op == "media.collect_comfy_outputs"
        assert params["poll_once"] is True and params["comfyui_url"] == "http://localhost"
        assert params["submit_result"] == [cp["steps"][0]["result"]]
        return {"results": [{"ok": True, "prompt_id": "one", "file": "result.png"}]}

    monkeypatch.setattr(fabric_loop, "_dispatch", dispatch)
    ctx = {"message": "查看进度。", "thread_id": "chat", "output_dir": str(tmp_path),
           "chat_fn": lambda *_a, **_kw: pytest.fail("进度查询不能调用模型")}
    state = {"_ctx": ctx, "user_text": ctx["message"]}
    assert agent_graph_supervisor.supervisor_node(state)["route"] == "plan"
    reply = agent_graph_plan.plan_compiler_node(state)
    assert "已回填 1 条" in reply["result_text"]
    assert cp["deleted"] == cp["id"]


def test_批准只投递当前会话待批重绘_不误批其他计划(tmp_path, monkeypatch):
    cp = {"status": "awaiting_approval", "thread_id": "chat",
          "intent": "用 LanPaint 批量重绘", "pending_tool": "workflow.submit_batch"}
    monkeypatch.setattr(fabric_checkpoint, "resumable",
                        lambda **kw: cp if kw["thread_id"] == "chat" else None)
    monkeypatch.setattr(agent_graph_supervisor, "_route_available", lambda *_: True)
    monkeypatch.setattr(agent_graph_plan, "_fabric_approval_word",
                        lambda word, *_: {"result_text": "重绘审批：" + word})
    ctx = {"message": "批准", "thread_id": "chat", "output_dir": str(tmp_path),
           "chat_fn": lambda *_a, **_kw: pytest.fail("重绘审批路由不能调用模型")}
    state = {"_ctx": ctx, "user_text": "批准"}
    assert agent_graph_supervisor.supervisor_node(state)["route"] == "plan"
    assert agent_graph_plan.plan_compiler_node(state)["result_text"] == "重绘审批：批准"


def test_同模板只转换一次且逐张绑定(monkeypatch):
    api = {key: {"class_type": cls, "inputs": {field: ""}}
           for key, cls, field in [("107", "LoadImage", "image"), ("1883", "LoadImage", "image"),
                                   ("1356", "LoadImage", "image"), ("162", "String", "String")]}
    bindings = [("107", "image", "base_image"), ("1883", "image", "mask_image"),
                ("1356", "image", "auxiliary_image"), ("162", "String", "prompt")]
    template = {"id": "large", "name": "Lanpaint重绘工作流", "workflow_data": {"nodes": []},
                "exposed": [{"node_id": k, "field": f, "binding": b} for k, f, b in bindings]}
    conversions, queued = [], []
    monkeypatch.setattr(template_store, "get_template", lambda key: template if key == "large" else None)
    monkeypatch.setattr(template_store, "list_templates", lambda: [template])
    monkeypatch.setattr(workflow_submission, "_ready_url", lambda url: url)
    monkeypatch.setattr(workflow_submission, "ui_to_api", lambda *_: conversions.append(1) or api)
    monkeypatch.setattr(workflow_submission.reranker, "release_accelerator_memory", lambda: None)
    monkeypatch.setattr(workflow_submission.model_lease, "acquire", lambda *a, **k: SimpleNamespace(token="test"))
    monkeypatch.setattr(workflow_submission.model_lease, "rebind", lambda *a: None)
    monkeypatch.setattr(workflow_submission.comfyui_client, "submit_prompt",
                        lambda url, graph, client: queued.append(graph) or f"prompt-{len(queued)}")
    variants = [{"base_image": f"{n}.png", "mask_image": f"{n}_mask.png",
                 "auxiliary_image": "white.png", "prompt": f"restore {n}"} for n in (1, 2)]
    result = capability_handlers.submit_batch("LanPaint", variants, url="http://localhost")
    assert result["submitted"] == 2 and [r["prompt_id"] for r in result["results"]] == ["prompt-1", "prompt-2"]
    assert conversions == [1]
    assert [[g[k]["inputs"][f] for k, f, _ in bindings] for g in queued] == [
        ["1.png", "1_mask.png", "white.png", "restore 1"],
        ["2.png", "2_mask.png", "white.png", "restore 2"],
    ]
    assert api["107"]["inputs"]["image"] == ""


def test_子图端口扇出不会只给最后一个节点():
    graph = {
        "nodes": [{"id": 7, "type": "sub", "inputs": [{"name": "width", "widget": {"name": "width"}}],
                   "widgets_values": [512]}],
        "links": [],
        "definitions": {"subgraphs": [{"id": "sub", "nodes": [
            {"id": 1, "type": "Resize", "inputs": [{"name": "w"}]},
            {"id": 2, "type": "Crop", "inputs": [{"name": "target_width"}]},
        ], "links": [[1, -10, 0, 1, 0, "INT"], [2, -10, 0, 2, 0, "INT"]]}]},
    }
    targets = {}
    _, overlay = workflow_flatten.flatten(graph, widget_targets=targets)
    assert targets == {"7.width": [("7~1", "w"), ("7~2", "target_width")]}
    assert overlay == {"7~1": {"w": 512}, "7~2": {"target_width": 512}}


def _create_inputs(tmp_path):
    source = tmp_path / "素材"
    source.mkdir()
    for index, size in [(1, (32, 48)), (2, (48, 64)), (3, (64, 80))]:
        Image.new("RGB", size, "blue").save(source / f"item_{index:04d}_src.png")
        if index != 3:
            Image.new("RGB", size, "black").save(source / f"item_{index:04d}_mask.png")
    prompt = tmp_path / "提示词.md"
    prompt.write_text("# Test\n## 0001.jpg\nrestore a blue vase\n备注：ignored\n"
                      "## 0002.jpg\nrestore a green chair\n## 0003.jpg\nrestore a landscape\n", encoding="utf-8")
    return source, prompt


def _split_inputs(source):
    originals, masks = source / "待处理图", source / "蒙版图"
    originals.mkdir()
    masks.mkdir()
    for item in source.glob("*.png"):
        item.rename((masks if item.stem.endswith("_mask") else originals) / item.name)
    return originals, masks


def test_预检支持原图蒙版分目录且不跨目录搜素材(tmp_path):
    source, document = _create_inputs(tmp_path)
    _, masks = _split_inputs(source)
    (masks / "其他").mkdir()
    Image.new("RGB", (64, 80), "white").save(masks / "其他" / "item_0003_mask.png")

    result = capability_handlers.inspect_numbered_repaint(str(source), str(document))

    assert (result["ready"], result["skipped"]) == (2, 1)
    assert [row["name"] for row in result["examples"]] == ["item_0001", "item_0002"]
    assert "缺少 item_0003_mask.png" in result["issues"][0]["detail"]


def test_有明确整批输入时不用模型发起审批且不用旧路径(tmp_path, monkeypatch):
    source, document = _create_inputs(tmp_path)
    out = tmp_path / "works"
    out.mkdir()
    monkeypatch.setattr(template_store, "TEMPLATES_DIR", out)
    template = template_store.save_template({"name": "录屏 重绘工作流"})
    old = {"intent": "批量重绘", "steps": [
        {"tool": "workflow.inspect_numbered_repaint", "ok": True,
         "params": {"source_dir": str(tmp_path / "old"), "prompt_path": str(document)},
         "result": {"ready": 67, "skipped": 53, "issues": [{}] * 20}},
    ]}
    monkeypatch.setattr(fabric_checkpoint, "resumable", lambda **_: old)
    saved = []
    monkeypatch.setattr(fabric_checkpoint, "save", lambda x: saved.append(x))
    monkeypatch.setattr(fabric_loop, "run_loop", lambda **_: pytest.fail("信息齐全不应再让模型决定是否审批"))
    intent = (f"请用录屏重绘工作流批量重绘这批素材。\n备料根目录：{source}\n编号提示词文档：{document}\n"
              "先做只读预检；缺提示词的不补写、不提交。等我回复「批准」后再提交。")
    result = agent_fabric._run_fabric_content_loop(
        {"thread_id": "chat"}, {}, intent_text=intent, judge_text=intent, text=intent,
        trace=[], output_dir=str(out), configured={"image"})
    assert "智能编造需要批准" in result["result_text"]
    cp = saved[-1]
    assert cp["pending_tool"] == "workflow.submit_batch"
    assert cp["pending_params"]["template_id"] == template["id"]
    assert cp["pending_params"]["source_dir"] == str(source)
    assert cp["pending_params"]["prompt_path"] == str(document)
    assert cp["pending_action_hash"] == fabric_loop.action_fingerprint(cp["pending_tool"], cp["pending_params"])


@pytest.mark.parametrize("readonly", [False, True])
def test_已找到模板的执行请求一次展示两个读取路径(tmp_path, monkeypatch, readonly):
    source, document = _create_inputs(tmp_path)
    out = tmp_path / "works"
    out.mkdir()
    monkeypatch.setattr(template_store, "TEMPLATES_DIR", out)
    template = template_store.save_template({"name": "录屏重绘模板"})
    step = {"tool": "workflow.read_exposed_fields", "ok": True, "result": {"template": template}}
    action = json.dumps({"tool": "workflow.inspect_numbered_repaint",
                         "params": {"source_dir": str(source), "prompt_path": str(document)}})
    proposal = fabric_loop.run_loop(
        intent="用录屏模板批量重绘这批素材" + ("，只做预检，不要提交" if readonly else ""),
        configured_models={"image"}, output_dir=str(out),
        resume={"steps": [step]}, chat_fn=lambda *a, **k: action)
    assert proposal.status == "awaiting_approval"
    if readonly:
        assert proposal.pending_tool == "workflow.inspect_numbered_repaint"
        return
    assert proposal.pending_tool == "workflow.submit_batch"
    assert set(proposal.pending_paths) == {str(source), str(document)}
    assert proposal.pending_params["template_id"] == template["id"]


def test_用户不传ID或节点_按目录预检审批_续跑不重复入队(tmp_path, monkeypatch):
    out = tmp_path / "作品"
    out.mkdir()
    source, document = _create_inputs(tmp_path)
    assert capability_handlers.inspect_numbered_repaint(str(source), str(document))["ready"] == 2
    monkeypatch.setattr(template_store, "TEMPLATES_DIR", out)
    template = template_store.save_template({"name": "LanPaint 重绘", "api_workflow": {}})
    op = "workflow.submit_batch"
    params = {"template_id": "LanPaint", "source_dir": str(source), "prompt_path": str(document), "variants": []}
    action = json.dumps({"tool": op, "params": params})
    cap = next(c for c in capability_registry.with_availability({"image"}) if c["operation"] == op)
    lease = capability_sandbox.grant("test-repaint", [], mode=capability_sandbox.ACCESS_APPROVAL)
    calls = []
    monkeypatch.setattr(fabric_loop, "_dispatch", lambda op, p: calls.append(p) or {
        "submitted": 2, "results": [{"ok": True, "prompt_id": "one"}, {"ok": True, "prompt_id": "two"}],
    })
    args = dict(intent="用 LanPaint 把这批图重绘", capabilities=[cap],
                output_dir=str(out), configured_models={"image"}, lease_id=lease["id"])
    stopped = fabric_loop.run_loop(**args, chat_fn=lambda *a, **k: action)
    assert stopped.status == "awaiting_approval" and calls == []
    assert stopped.pending_params["template_id"] == template["id"]
    assert set(stopped.pending_paths) == {str(source), str(document)}
    card = agent_fabric._fabric_approval_text(stopped)
    assert template["name"] in card and template["id"] not in card
    assert str(source) in card and str(document) in card
    capability_sandbox.grant_operation(lease["id"], op, path=str(out), action_hash=stopped.pending_action_hash)
    still_waiting = fabric_loop.run_loop(**args, chat_fn=lambda *a, **k: action)
    assert still_waiting.status == "awaiting_approval" and calls == []
    for path in (source, document):
        capability_sandbox.grant_operation(lease["id"], op, path=str(path), action_hash=stopped.pending_action_hash)
    decisions = iter([action, '{"done":true}'])
    queued = fabric_loop.run_loop(**args, chat_fn=lambda *a, **k: next(decisions))
    assert queued.status == "queued" and len(calls) == 1
    decisions = iter([action, '{"done":true}'])
    resumed = fabric_loop.run_loop(**args, chat_fn=lambda *a, **k: next(decisions),
                                   resume={"messages": queued.messages, "steps": queued.steps})
    assert resumed.status == "queued" and len(calls) == 1


def test_真实LanPaint两张绑定和子图尺寸传播(tmp_path, monkeypatch):
    template_path = os.environ.get("LAF_TEST_LANPAINT_TEMPLATE")
    comfy = os.environ.get("LAF_TEST_LANPAINT_COMFY")
    if not (template_path and comfy):
        pytest.skip("需本机真实 LanPaint 模板和只读 Comfy 节点目录")
    fixture = json.loads(Path(template_path).read_text(encoding="utf-8"))
    monkeypatch.setattr(template_store, "TEMPLATES_DIR", tmp_path)
    template_store.save_template(fixture)
    source, document = _create_inputs(tmp_path)
    originals, masks = _split_inputs(source)
    queued, uploaded, converted = [], {}, []
    real = workflow_submission.ui_to_api

    def convert(*args, **kwargs):
        converted.append(1)
        return real(*args, **kwargs)

    def upload(url, filename, data):
        uploaded[filename] = data
        return filename

    monkeypatch.setattr(workflow_submission, "ui_to_api", convert)
    monkeypatch.setattr(workflow_submission.reranker, "release_accelerator_memory", lambda: None)
    monkeypatch.setattr(workflow_submission.model_lease, "acquire", lambda *a, **k: SimpleNamespace(token="test"))
    monkeypatch.setattr(workflow_submission.model_lease, "rebind", lambda *a: None)
    monkeypatch.setattr(workflow_submission.comfyui_client, "upload_image", upload)
    monkeypatch.setattr(workflow_submission.comfyui_client, "submit_prompt",
                        lambda url, graph, client: queued.append(graph) or f"prompt-{len(queued)}")
    result = capability_handlers.submit_batch("LanPaint", [], url=comfy,
                                              source_dir=str(source), prompt_path=str(document))
    assert (result["submitted"], result["failed"], converted) == (2, 1, [1])
    assert [r.get("prompt_id") for r in result["results"]] == ["prompt-1", "prompt-2", None]
    for n, graph in enumerate(queued, 1):
        for key, suffix in [("107", "src"), ("1883", "mask")]:
            directory = originals if suffix == "src" else masks
            assert uploaded[graph[key]["inputs"]["image"]] == (directory / f"item_{n:04d}_{suffix}.png").read_bytes()
        with Image.open(io.BytesIO(uploaded[graph["1356"]["inputs"]["image"]])) as white:
            expected = (32, 48) if n == 1 else (48, 64)
            assert white.size == expected and white.getpixel((0, 0)) == (255, 255, 255)
        for key, width, height in [("147~106", "output_target_width", "output_target_height"),
                                   ("147~1819", "resize_type.width", "resize_type.height"),
                                   ("147~1820", "resize_type.width", "resize_type.height")]:
            assert (graph[key]["inputs"][width], graph[key]["inputs"][height]) == expected
    assert queued[0]["162"]["inputs"]["String"] == "restore a blue vase"
    assert queued[1]["162"]["inputs"]["String"] == "restore a green chair"


def test_真实Krea2全能流只保留启用输出和二采链(tmp_path, monkeypatch):
    template_path = os.environ.get("LAF_TEST_KREA2_TEMPLATE")
    comfy = os.environ.get("LAF_TEST_KREA2_COMFY")
    if not (template_path and comfy):
        pytest.skip("需本机真实 Krea2 模板和只读 Comfy 节点目录")
    fixture = json.loads(Path(template_path).read_text(encoding="utf-8"))
    source = Path(fixture.get("source_path") or "")
    raw = json.loads(source.read_text(encoding="utf-8")) if source.is_file() else fixture["workflow_data"]
    disabled = {str(node["id"]) for node in raw["nodes"] if node.get("mode") in (2, 4)}
    monkeypatch.setattr(template_store, "TEMPLATES_DIR", tmp_path)
    saved = template_store.save_template(fixture)
    assert capability_handlers.resolve_template_id("krea2 全能流") == saved["id"]
    graphs = []
    monkeypatch.setattr(workflow_submission.reranker, "release_accelerator_memory", lambda: None)
    monkeypatch.setattr(workflow_submission.model_lease, "acquire", lambda *a, **k: SimpleNamespace(token="test"))
    monkeypatch.setattr(workflow_submission.model_lease, "rebind", lambda *a: None)
    monkeypatch.setattr(workflow_submission.comfyui_client, "submit_prompt",
                        lambda url, graph, client: graphs.append(graph) or "offline-krea2")

    prompt = "Dry-run feasibility check; do not render."
    result = capability_handlers.submit_batch("krea2 全能流", [{"prompt": prompt}], url=comfy)
    assert result["submitted"] == 1 and len(graphs) == 1, result
    graph = graphs[0]
    assert not {node.split("~", 1)[0] for node in graph} & disabled
    assert graph["168"]["inputs"]["value"] == prompt
    primary = graph["1059"]["inputs"]["images"]
    first, upscale, second = "701~1245", "701~1450", "701~1246"
    assert graph[first]["class_type"] == graph[second]["class_type"] == "KSamplerAdvanced"
    assert graph[upscale]["inputs"]["latent"] == [first, 0]
    assert graph[second]["inputs"]["latent_image"] == [upscale, 0]
    seen = set()
    pending = [primary[0]]
    while pending:
        node = pending.pop()
        if node in seen:
            continue
        seen.add(node)
        pending.extend(value[0] for value in graph[node]["inputs"].values()
                       if isinstance(value, list) and len(value) == 2
                       and isinstance(value[0], str) and isinstance(value[1], int))
    assert {first, upscale, second} <= seen
