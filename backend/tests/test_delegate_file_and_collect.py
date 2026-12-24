"""委派扩展单测：file.read_text 越域读取授权链 + media.collect_comfy_outputs 采集闭环。"""
from __future__ import annotations

import json
import sqlite3
import threading

import pytest

from app.services import capability_handlers, capability_registry, capability_sandbox, plan_tasks, repo_meta
from app.services.structured_contracts import GenerationPlan, PlanBudgets, PlanStep


SCHEMA = """
create table plan_tasks (
    id text primary key, repo_id text not null default '', output_dir text not null default '',
    intent text not null default '', plan_json text not null, content_hash text not null,
    status text not null, lease_id text not null default '', error text not null default '',
    result_json text not null default '', created_at integer not null, updated_at integer not null,
    worker_id text not null default '', lease_expires_at integer not null default 0
);
create table plan_task_steps (
    task_id text not null, seq integer not null, step_id text not null, operation text not null,
    params_json text not null default '{}', inputs_from_json text not null default '[]',
    outputs_json text not null default '{}', status text not null default 'pending',
    attempts integer not null default 0, last_error text not null default '',
    updated_at integer not null, primary key (task_id, seq)
);
"""


def _connection_factory(path):
    def connect():
        connection = sqlite3.connect(path)
        connection.row_factory = sqlite3.Row
        return connection
    return connect


@pytest.fixture()
def store(tmp_path, monkeypatch):
    path = tmp_path / "tasks.db"
    with _connection_factory(path)() as connection:
        connection.executescript(SCHEMA)
    monkeypatch.setattr(plan_tasks, "get_connection", _connection_factory(path))
    progress: dict[str, dict] = {}

    class _FakeProgress:
        @staticmethod
        def load(namespace):
            return dict(progress)

        @staticmethod
        def save(namespace, tasks, limit=100):
            progress.clear()
            progress.update(tasks)

    monkeypatch.setattr(plan_tasks, "task_progress_store", _FakeProgress)
    capability_sandbox._reset_for_tests()
    works = tmp_path / "works"
    works.mkdir()
    yield {"path": path, "progress": progress, "works": works, "outside": tmp_path / "outside"}
    capability_sandbox._reset_for_tests()


def _run_once():
    task = plan_tasks._claim_next()
    if task is not None:
        plan_tasks._run_task(task, threading.Event())


# ── file.read_text ───────────────────────────────────────────────────────────

def test_read_text_handler安全边界(tmp_path):
    doc = tmp_path / "阮秋白.md"
    doc.write_text("# 套装一\n提示词内容", encoding="utf-8")
    out = capability_handlers.read_text_file(str(doc))
    assert "套装一" in out["text"] and out["truncated"] is False

    binary = tmp_path / "b.png"
    binary.write_bytes(b"\x89PNG\r\n\x1a\n")
    with pytest.raises(ValueError, match="UTF-8"):
        capability_handlers.read_text_file(str(binary))

    with pytest.raises(ValueError, match="不存在"):
        capability_handlers.read_text_file(str(tmp_path / "missing.md"))


def test_read_text_handler_分卷offset续读(tmp_path):
    """2026-09-06 实锤修复：长文本按 offset 分卷读，返回位置信息指导翻页。"""
    doc = tmp_path / "长篇小说.txt"
    body = "内容段落" * 15000  # 固定 4 字符/段 × 15000 = 6 万字符
    doc.write_text(body, encoding="utf-8")

    p1 = capability_handlers.read_text_file(str(doc), max_chars=20000)
    assert p1["offset"] == 0 and p1["total"] == len(body)
    assert p1["chars_read"] == 20000 and p1["has_more"] is True
    assert p1["truncated"] is True  # 兼容旧语义：还有更多

    p2 = capability_handlers.read_text_file(str(doc), max_chars=20000, offset=p1["offset"] + p1["chars_read"])
    assert p2["offset"] == 20000 and p2["text"] == body[20000:40000]
    assert p2["has_more"] is True

    p3 = capability_handlers.read_text_file(str(doc), max_chars=20000, offset=40000)
    assert p3["text"] == body[40000:]
    assert p3["has_more"] is False and p3["truncated"] is False
    # 分卷拼接 = 原文前段
    assert p1["text"] + p2["text"] + p3["text"] == body


def test_read_text_handler_offset边界(tmp_path):
    doc = tmp_path / "短.md"
    doc.write_text("你好世界", encoding="utf-8")
    # offset 超界：空段 + has_more=False + total 仍返回
    out = capability_handlers.read_text_file(str(doc), max_chars=20, offset=100)
    assert out["text"] == "" and out["has_more"] is False and out["total"] == 4
    # offset 为负：拒绝
    with pytest.raises(ValueError, match="offset"):
        capability_handlers.read_text_file(str(doc), offset=-1)
    # 旧调用（无 offset）行为不变
    legacy = capability_handlers.read_text_file(str(doc))
    assert legacy["text"] == "你好世界" and legacy["offset"] == 0 and legacy["has_more"] is False


def test_read_text_handler_多字节字符跨块边界不劈开(tmp_path, monkeypatch):
    """P3-5 流式改造的等价性锁：块大小调到 7 字节，中文 3 字节/字必然跨块。

    旧实现整读后切片，天然不会劈开字符；改成流式后若用裸 `bytes[start:end].decode()`
    就会在多字节字符中间断开抛 UnicodeDecodeError 或产生替换符。用增量解码器必须逐字等值。
    """
    body = "中文内容测试" * 2000  # 12000 字 × 3 字节
    doc = tmp_path / "跨块.txt"
    doc.write_text(body, encoding="utf-8")

    monkeypatch.setattr(capability_handlers, "_READ_BLOCK_BYTES", 7)
    out = capability_handlers.read_text_file(str(doc), max_chars=500, offset=1000)
    assert out["total"] == len(body)
    assert out["text"] == body[1000:1500]
    assert out["has_more"] is True

    # 末页：必须精确到文件尾且 has_more=False
    last = capability_handlers.read_text_file(str(doc), max_chars=500, offset=len(body) - 100)
    assert last["text"] == body[-100:] and last["has_more"] is False


def test_read_text_handler_大文件只读窗口不整读(tmp_path, monkeypatch):
    """P3-5：模型误指大文件时不得把整个文件读进内存。

    判据用「磁盘读取字节数」而不是内存峰值（后者不可靠且平台相关）：handler 只应读到
    文件末尾做计数——但**绝不能**把内容整块留在内存。这里用 20MB 文件 + 小窗口，
    断言返回窗口正确、total 精确，且峰值保留字符串远小于文件体积。
    """
    import tracemalloc

    blob = ("段落内容" * 1000 + "\n")  # 5001 字节/行
    doc = tmp_path / "大日志.txt"
    lines = 4000  # ≈ 20MB
    with doc.open("w", encoding="utf-8", newline="") as fh:
        for _ in range(lines):
            fh.write(blob)
    size = doc.stat().st_size
    assert size > 19 * 1024 * 1024

    tracemalloc.start()
    try:
        out = capability_handlers.read_text_file(str(doc), max_chars=20000)
        _current, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert out["chars_read"] == 20000
    assert out["total"] == len(blob) * lines  # 精确字符总数，与旧实现一致
    assert out["has_more"] is True
    # 峰值必须远小于文件体积（旧实现会 ≈ 文件大小的两倍以上：bytes + str）
    assert peak < size / 4, f"峰值 {peak} 字节相对文件 {size} 字节过高，说明仍在整读"




def test_越域读取需审批_批准后执行(store, monkeypatch):
    outside = store["outside"]
    outside.mkdir()
    doc = outside / "阮秋白.md"
    doc.write_text("套装提示词内容", encoding="utf-8")
    plan = GenerationPlan(
        intent="读取设计文档", repo_id="work",
        budgets=PlanBudgets(max_steps=1, max_gpu_tasks=1, max_llm_calls=1),
        steps=[PlanStep(id="s1", operation="file.read_text",
                        params={"path": str(doc)})],
        approval_required=[])
    submitted = plan_tasks.submit_task(plan, output_dir=str(store["works"]),
                                       configured_models={"chat"})
    task_id = submitted["task_id"]
    _run_once()
    task = plan_tasks.get_task(task_id)
    # 越域 readonly 读取：无租约时必须停在待审批（审批卡已明示路径）
    assert task["status"] == "awaiting_approval"
    assert "needs_approval" in task["steps"][0]["last_error"]

    # 批准 → 租约包含该读取路径 → 执行成功且内容进入步骤产出
    plan_tasks.approve_task(task_id)
    _run_once()
    task = plan_tasks.get_task(task_id)
    assert task["status"] == "done"
    assert "套装提示词内容" in task["steps"][0]["outputs"]["text"]


def test_域内读取不需要审批(store, monkeypatch):
    inside = store["works"] / "notes.md"
    inside.write_text("作品域内笔记", encoding="utf-8")
    plan = GenerationPlan(
        intent="读笔记", repo_id="work",
        budgets=PlanBudgets(max_steps=1, max_gpu_tasks=1, max_llm_calls=1),
        steps=[PlanStep(id="s1", operation="file.read_text",
                        params={"path": str(inside)})],
        approval_required=[])
    task_id = plan_tasks.submit_task(plan, output_dir=str(store["works"]),
                                     configured_models={"chat"})["task_id"]
    _run_once()
    task = plan_tasks.get_task(task_id)
    assert task["status"] == "done"
    assert "作品域内笔记" in task["steps"][0]["outputs"]["text"]


def test_计划卡明示将读取的文件():
    from app.services import plan_compiler
    plan = GenerationPlan(
        intent="读设计文档出图", repo_id="work",
        budgets=PlanBudgets(max_steps=2, max_gpu_tasks=2, max_llm_calls=2),
        steps=[
            PlanStep(id="s1", operation="file.read_text",
                     params={"path": r"D:\video\拾光电台\形象提示词-阮秋白.md"}),
            PlanStep(id="s2", operation="workflow.submit_batch",
                     params={"template_id": "t", "variants": [{}], "prompt": "p",
                             "url": "http://127.0.0.1:8188"}),
        ],
        approval_required=["workflow.submit_batch"])
    card = plan_compiler.render_plan_card(plan, "x.plan.json")
    assert "将读取文件（批准即授权）" in card
    assert "形象提示词-阮秋白.md" in card
    md = plan_compiler.render_plan_md(plan)
    assert "将读取文件" in md and "形象提示词-阮秋白.md" in md


# ── media.collect_comfy_outputs ──────────────────────────────────────────────

def test_采集闭环_轮询取图落盘入库(store, tmp_path, monkeypatch):
    from app.services import comfyui_client

    polls = {"n": 0}

    def fake_fetch_result(url, prompt_id, filter_node_ids=None):
        polls["n"] += 1
        if polls["n"] == 1:  # 首轮还在跑
            return {"status": "running", "images": [], "videos": [], "audios": [], "texts": []}
        return {"status": "done",
                "images": [{"filename": "out.png", "subfolder": "", "type": "output"}],
                "videos": [], "audios": [], "texts": []}

    def fake_fetch_view(url, filename, type="output", subfolder="", timeout=15):
        return b"\x89PNG fake image bytes", "image/png"

    indexed: list[dict] = []

    def fake_index_generation(repo_id, cfg, prompt, tags="", image_url="", **kwargs):
        indexed.append({"repo_id": repo_id, "prompt": prompt, "tags": tags,
                        "image_url": image_url})

    monkeypatch.setattr(comfyui_client, "fetch_result", fake_fetch_result)
    monkeypatch.setattr(comfyui_client, "fetch_view", fake_fetch_view)
    import app.services.rag_store as rag_store
    monkeypatch.setattr(rag_store, "index_generation", fake_index_generation)

    works = store["works"]
    out = capability_handlers.collect_comfy_outputs(
        prompt_ids=["pid-1"], comfyui_url="http://127.0.0.1:8188",
        output_dir=str(works), repo_id="work", names=["套装一"],
        prompts=["套装一提示词"], timeout_seconds=10)
    assert out["collected"] == 1 and out["results"][0]["ok"] is True
    assert out["results"][0]["rag_indexed"] is True
    # 文件真实落在作品文件夹
    from pathlib import Path
    files = list(Path(works).rglob("*.png"))
    assert files and files[0].stat().st_size > 0
    # 资产库登记挂了套装名提示词与智能编造标签
    assert indexed[0]["prompt"] == "套装一提示词"
    assert "智能编造计划" in indexed[0]["tags"]
    assert indexed[0]["image_url"]


def test_采集闭环_submit整包回退取回每张完整提示词(store, tmp_path, monkeypatch):
    """回归（2026-09-04 阮秋白 14 套画像实锤）：collect 收到的 submit_result 是 submit_batch
    整包 {"submitted":…,"results":[{prompt_id, prompt}, …]}，提示词在 results[i] 而非顶层。
    旧回退把整包当单条取 .get("prompt") → 恒空 → 消息只剩套装名、资产库也只挂套装名。
    """
    from app.services import chat_snapshot, comfyui_client

    upserted: list[dict] = []
    monkeypatch.setattr(chat_snapshot, "upsert", lambda _tid, msg: upserted.append(msg))

    def fake_fetch_result(url, prompt_id, filter_node_ids=None):
        return {"status": "done",
                "images": [{"filename": "out.png", "subfolder": "", "type": "output"}],
                "videos": [], "audios": [], "texts": []}

    def fake_fetch_view(url, filename, type="output", subfolder="", timeout=15):
        return b"\x89PNG fake image bytes", "image/png"

    indexed: list[dict] = []

    def fake_index_generation(repo_id, cfg, prompt, tags="", image_url="", **kwargs):
        indexed.append({"repo_id": repo_id, "prompt": prompt, "tags": tags,
                        "image_url": image_url})

    monkeypatch.setattr(comfyui_client, "fetch_result", fake_fetch_result)
    monkeypatch.setattr(comfyui_client, "fetch_view", fake_fetch_view)
    import app.services.rag_store as rag_store
    monkeypatch.setattr(rag_store, "index_generation", fake_index_generation)

    works = store["works"]
    full_prompt_1 = "1girl, 阮秋白, 浅杏短款绗缝棉服, masterpiece, best quality"
    full_prompt_2 = "1girl, 阮秋白, 米白针织开衫, masterpiece, best quality"
    out = capability_handlers.collect_comfy_outputs(
        prompt_ids=None, comfyui_url="http://127.0.0.1:8188",
        output_dir=str(works), repo_id="work",
        names=["阮秋白-棉袄套一", "阮秋白-棉袄套二"],
        prompts=None,
        submit_result={
            "submitted": 2, "failed": 0,
            "results": [
                {"index": 0, "ok": True, "prompt_id": "pid-1", "prompt": full_prompt_1},
                {"index": 1, "ok": True, "prompt_id": "pid-2", "prompt": full_prompt_2},
            ],
        },
        timeout_seconds=10)
    assert out["collected"] == 2
    # 消息 = 套装名 + 完整提示词（像 /w 工作流「图片+提示词」格式），而不是只有套装名
    assert len(upserted) == 2
    assert upserted[0]["text"] == f"阮秋白-棉袄套一\n\n{full_prompt_1}"
    assert upserted[1]["text"] == f"阮秋白-棉袄套二\n\n{full_prompt_2}"
    assert upserted[0]["image"] and upserted[0]["meta"]["kind"] == "plan_collect"
    # 资产库登记同样挂完整提示词而非套装名
    assert indexed[0]["prompt"] == full_prompt_1
    assert indexed[1]["prompt"] == full_prompt_2


def test_采集幂等_同批重启续跑不重复落盘(store, tmp_path, monkeypatch):
    """2026-09-09 江瑶 14 套实锤修复：执行器在长轮询中途重启会把已完成输出从头
    再采一遍 → 同一张图多份文件（01-* ×4 md5 全同）+ 多条重复 plan_collect 消息。
    以 prompt_id 集合为键的侧车检查点让重启续跑幂等跳过：文件/消息/RAG 都不重做。
    """
    from pathlib import Path

    from app.services import chat_snapshot, comfyui_client

    polls = {"n": 0}
    upserted: list[dict] = []
    indexed: list[dict] = []

    def fake_fetch_result(url, prompt_id, filter_node_ids=None):
        polls["n"] += 1  # 幂等场景下第二次调用绝不该再轮询
        return {"status": "done",
                "images": [{"filename": f"{prompt_id}.png", "subfolder": "", "type": "output"}],
                "videos": [], "audios": [], "texts": []}

    def fake_fetch_view(url, filename, type="output", subfolder="", timeout=15):
        return f"bytes-{filename}".encode(), "image/png"

    def fake_upsert(_tid, msg):
        upserted.append(msg)

    def fake_index_generation(repo_id, cfg, prompt, tags="", image_url="", **kwargs):
        indexed.append({"repo_id": repo_id, "prompt": prompt, "image_url": image_url})

    monkeypatch.setattr(comfyui_client, "fetch_result", fake_fetch_result)
    monkeypatch.setattr(comfyui_client, "fetch_view", fake_fetch_view)
    monkeypatch.setattr(chat_snapshot, "upsert", fake_upsert)
    import app.services.rag_store as rag_store
    monkeypatch.setattr(rag_store, "index_generation", fake_index_generation)

    works = store["works"]
    kwargs = dict(comfyui_url="http://127.0.0.1:8188", output_dir=str(works),
                  repo_id="work", names=["春-套一", "春-套二"],
                  prompts=["提示词一", "提示词二"], timeout_seconds=10)

    # 第一次执行：两张都落盘 → 2 文件 / 2 消息 / 2 条 RAG
    out1 = capability_handlers.collect_comfy_outputs(prompt_ids=["pid-1", "pid-2"], **kwargs)
    assert out1["collected"] == 2
    pngs = sorted(Path(works).rglob("*.png"))
    assert len(pngs) == 2
    # 有明确标签（套装名/图号）时**产物名＝标签**（`春-套一.png`）：逐图号审核一眼对得上
    assert [p.name for p in pngs] == ["春-套一.png", "春-套二.png"]
    assert len(upserted) == 2 and len(indexed) == 2
    polls_before = polls["n"]

    # 第二次执行（模拟执行器重启后同一计划再跑）：全部命中检查点幂等跳过
    out2 = capability_handlers.collect_comfy_outputs(prompt_ids=["pid-1", "pid-2"], **kwargs)
    assert out2["collected"] == 2
    assert all(r.get("skipped") is True for r in out2["results"])
    assert polls["n"] == polls_before          # 未再轮询 ComfyUI
    assert len(list(Path(works).rglob("*.png"))) == 2   # 不新增文件
    assert len(upserted) == 2                  # 不重复写对话消息
    assert len(indexed) == 2                   # 不重复入 RAG
    # 返回的 file/url 与首次一致（引用已落盘的同一产物）
    assert out2["results"][0]["file"] == out1["results"][0]["file"]

    # 中途重启语义：pid-2 落盘前执行器被杀（检查点无 pid-2、物理文件也未生成）
    # → 续跑只补 pid-2，已完成的 pid-1 幂等跳过，不产生任何重复。
    ck_files = list(Path(works).rglob(".plan-collect-*.json"))
    assert len(ck_files) == 1  # 同批同 key 只留一个检查点
    ck = json.loads(ck_files[0].read_text(encoding="utf-8"))
    ck["done"].pop("pid-2")
    ck_files[0].write_text(json.dumps(ck, ensure_ascii=False), encoding="utf-8")
    for stale in list(Path(works).rglob("02-*.png")):  # 被杀前的 02 从未落盘
        stale.unlink()
    polls_before2 = polls["n"]
    upserted.clear()
    indexed.clear()
    out3 = capability_handlers.collect_comfy_outputs(prompt_ids=["pid-1", "pid-2"], **kwargs)
    assert out3["collected"] == 2
    assert out3["results"][0].get("skipped") is True    # pid-1 跳过
    assert out3["results"][1].get("skipped") is None    # pid-2 新采集（非跳过）
    assert polls["n"] == polls_before2 + 1              # 只补轮询 pid-2 一次
    assert len(list(Path(works).rglob("*.png"))) == 2   # 仍是两槽各一张
    assert len(upserted) == 1 and len(indexed) == 1     # 只有 pid-2 补消息/补 RAG
    assert upserted[0]["text"].startswith("春-套二")


def test_lora模糊解析与提交归一(monkeypatch, tmp_path):
    """LoRA 模糊匹配与 submit 归一，全部走临时触发词库，不依赖真机数据/网络。"""
    from app.services import capability_handlers as ch, comfyui_client, lora_index

    # 临时 lora_triggers 库（沿用 test_lora_triggers 的封闭模式）
    path = tmp_path / "lora.db"
    with sqlite3.connect(path) as connection:
        connection.row_factory = sqlite3.Row
        connection.execute(
            "create table lora_triggers ("
            " lora_name text primary key, triggers text not null default '',"
            " note text not null default '', suggested_weight real not null default 0.8,"
            " suggested_prompt text not null default '', source text not null default '',"
            " missing integer not null default 0, updated_at integer not null)"
        )
        connection.execute(
            "insert into lora_triggers (lora_name, triggers, suggested_weight, source,"
            " updated_at) values (?, ?, ?, 'manual', 0)",
            ("krea2_QRQ_韩漫风.safetensors", "QRQ,韩漫风", 0.7),
        )

    def _temp_connection():
        c = sqlite3.connect(path)
        c.row_factory = sqlite3.Row
        return c

    monkeypatch.setattr(lora_index, "get_connection", _temp_connection)
    # ComfyUI 置离线：枚举只来自临时库，真机是否在线不影响结果
    monkeypatch.setattr(comfyui_client, "fetch_object_info",
                        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("offline")))

    # 「QRQ 风格」应命中 krea2_QRQ_韩漫风（token 交叉 + 触发词）
    hit = ch.lora_resolve("QRQ 风格")
    assert hit["matched"] and "QRQ" in hit["file"].upper()
    assert hit["suggested_weight"] == 0.7

    # 未匹配 → 保留原值不猜
    miss = ch.lora_resolve("完全不存在的lora-xyz")
    assert miss["matched"] is False and miss["candidates"]

    # submit 归一：近似名→真实文件 + 建议权重自动补 strength
    values = {"lora_name": "QRQ 风格"}
    ch._resolve_lora_in_values(values)
    assert values["lora_name"].endswith(".safetensors")
    assert values["strength_model"] == hit["suggested_weight"]


def test_plans路由output_dir必须来自配置真源(monkeypatch, tmp_path):
    # F3 回归：客户端不能指定任意目录撑大路径域校验
    # conftest 全局把「仓库根」指空以隔离真实库根，故此处显式给真源，
    # 让「配置了 → 放行」这一半不再依赖开发机是否配过 outputDir（原写法是 `if truth:` 环境分支）。
    from fastapi import HTTPException
    from app.routers import plans
    import pytest
    truth = str(tmp_path)
    monkeypatch.setattr(repo_meta, "output_dir_from_state", lambda: truth)
    with pytest.raises(HTTPException) as ei:
        plans._trusted_output_dir(r"C:\Windows")
    assert ei.value.status_code == 400
    assert plans._trusted_output_dir(truth) == truth


def test_collect嵌入配置来自user_state不经模型参数(tmp_path, monkeypatch):
    # F1 回归：collect schema 不含 embed_* 参数（密钥不进计划文档）；配置从 user_state 读
    cap = capability_registry.get("media.collect_comfy_outputs")
    assert "embed_base" not in (cap.params_schema.get("properties") or {})
    monkeypatch.setattr(repo_meta, "DATA_DIR", tmp_path)
    (tmp_path / "user_state.json").write_text(json.dumps({"settings": {"embedModel": {
        "baseUrl": "https://embed.example.com/v1", "apiKey": "k", "modelName": "m",
    }}}), encoding="utf-8")
    cfg = capability_handlers._embed_config_from_state()
    assert cfg.base_url == "https://embed.example.com/v1"
    assert cfg.api_key == "k" and cfg.embed_model == "m"


def _离线采集(store, monkeypatch):
    """把 ComfyUI / 快照 / RAG 全部替换成内存桩，返回 (works, upserted, indexed)。"""
    from app.services import chat_snapshot, comfyui_client

    upserted: list[dict] = []
    indexed: list[dict] = []

    def fake_fetch_result(url, prompt_id, filter_node_ids=None):
        return {"status": "done",
                "images": [{"filename": f"{prompt_id}.png", "subfolder": "", "type": "output"}],
                "videos": [], "audios": [], "texts": []}

    monkeypatch.setattr(comfyui_client, "fetch_result", fake_fetch_result)
    monkeypatch.setattr(comfyui_client, "fetch_view",
                        lambda url, filename, type="output", subfolder="", timeout=15:
                        (f"bytes-{filename}".encode(), "image/png"))
    monkeypatch.setattr(chat_snapshot, "upsert", lambda _tid, msg: upserted.append(msg))
    import app.services.rag_store as rag_store
    monkeypatch.setattr(rag_store, "index_generation",
                        lambda repo_id, cfg, prompt, tags="", image_url="", **kw:
                        indexed.append({"prompt": prompt, "url": image_url}))
    return store["works"], upserted, indexed


def test_采集按变体原序对齐_中间变体失败不串位(store, monkeypatch):
    """2026-09-26 核对：只收成功条目会让「采到第几条」与「第几个变体」错位 ——
    第 2 个变体提交失败时，第 3 个变体的产物会被命名成 02-*、挂上第 2 个变体的套装名
    与提示词（落盘名 / 对话消息 / RAG 三处一起错配到别的变体上）。"""
    from pathlib import Path

    works, upserted, indexed = _离线采集(store, monkeypatch)
    out = capability_handlers.collect_comfy_outputs(
        comfyui_url="http://127.0.0.1:8188", output_dir=str(works), repo_id="work",
        names=["图0531", "图0532", "图0533"], prompts=["正文一", "正文二", "正文三"],
        submit_result={"submitted": 2, "failed": 1, "results": [
            {"index": 0, "ok": True, "prompt_id": "pid-1", "prompt": "正文一", "name": "0531"},
            {"index": 1, "ok": False, "detail": "缺输入图"},
            {"index": 2, "ok": True, "prompt_id": "pid-3", "prompt": "正文三", "name": "0533"},
        ]},
        timeout_seconds=10)

    assert out["collected"] == 2
    on_disk = sorted(p.name for p in Path(works).rglob("*.png"))
    # 产物名＝变体标签（图号）；中间变体失败不影响第三个仍叫「图0533」而不是「图0532」
    assert on_disk == ["图0531.png", "图0533.png"]
    assert upserted[0]["text"].startswith("图0531")
    assert upserted[1]["text"].startswith("图0533")
    assert indexed[0]["prompt"] == "正文一"
    assert indexed[1]["prompt"] == "正文三"


def test_重绘进度单次查询不等待前一张_且保留执行错误(store, monkeypatch):
    from app.services import comfyui_client

    works, upserted, indexed = _离线采集(store, monkeypatch)
    calls = []

    def fetch(_url, pid):
        calls.append(pid)
        return {
            "waiting": {"status": "pending"},
            "failed": {"status": "failed", "error": "节点 1883 找不到蒙版"},
            "ready": {"status": "done", "images": [{"filename": "ready.png"}]},
        }[pid]

    monkeypatch.setattr(comfyui_client, "fetch_result", fetch)
    out = capability_handlers.collect_comfy_outputs(
        comfyui_url="http://127.0.0.1:8188", output_dir=str(works), repo_id="work",
        prompt_ids=["waiting", "failed", "ready"], poll_once=True)
    assert calls == ["waiting", "failed", "ready"]
    assert [row.get("status") for row in out["results"][:2]] == ["pending", "failed"]
    assert "找不到蒙版" in out["results"][1]["detail"]
    assert out["collected"] == len(upserted) == len(indexed) == 1


def test_采集用submit回带的变体名命名产物(store, monkeypatch):
    """模型没在 collect 步骤写 names 时，产物名与消息标签仍要带变体名（图号）——
    名字由 submit_batch 回带的 results[].name 兜底，扩展名不进文件名。"""
    from pathlib import Path

    works, upserted, _indexed = _离线采集(store, monkeypatch)
    out = capability_handlers.collect_comfy_outputs(
        comfyui_url="http://127.0.0.1:8188", output_dir=str(works), repo_id="work",
        submit_result={"submitted": 1, "failed": 0, "results": [
            {"index": 0, "ok": True, "prompt_id": "pid-1", "prompt": "正文", "name": "0531.jpg"},
        ]},
        timeout_seconds=10)

    assert out["collected"] == 1
    png = next(Path(works).rglob("*.png"))
    assert png.name == "0531.png"
    assert upserted[0]["text"] == "0531.jpg\n\n正文"


def test_同批同名标签不互相覆盖_无标签退回序号命名(store, monkeypatch):
    """产物名＝标签；同一次采集内标签撞车要加尾号（绝不静默覆盖），无标签才退回旧格式。"""
    from pathlib import Path

    works, _upserted, _indexed = _离线采集(store, monkeypatch)
    out = capability_handlers.collect_comfy_outputs(
        comfyui_url="http://127.0.0.1:8188", output_dir=str(works), repo_id="work",
        submit_result={"submitted": 3, "failed": 0, "results": [
            {"index": 0, "ok": True, "prompt_id": "pid-1", "prompt": "甲", "name": "0218.jpg"},
            {"index": 1, "ok": True, "prompt_id": "pid-2", "prompt": "乙", "name": "0218.jpg"},
            {"index": 2, "ok": True, "prompt_id": "pid-3", "prompt": "丙"},
        ]},
        timeout_seconds=10)

    assert out["collected"] == 3
    on_disk = sorted(p.name for p in Path(works).rglob("*.png"))
    assert "0218.png" in on_disk and "0218-2.png" in on_disk   # 撞车加尾号，两张都留
    assert len(on_disk) == 3
    assert on_disk[-1].startswith("03-")                       # 无标签退回旧格式


def test_产物标签清洗():
    slug = capability_handlers._artifact_label_slug
    assert slug("0531.jpg") == "0531"
    assert slug("冬·套一") == "冬·套一"
    assert slug("../../etc/passwd") == "passwd"
    assert slug("a b:c") == "a b_c"
    assert slug("   ") == ""
    assert len(slug("x" * 80)) == 32
