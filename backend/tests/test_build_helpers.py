"""搭工作流纯 helper 测试：脱离 live ComfyUI/模型验证从路由下沉到服务层的纯逻辑。
覆盖 JSON 抽取容错、节点清单控量、控制流兜底注入、点名节点抽取、prompt 瘦身。"""
from app.services import node_candidates as nc
from app.services import node_index
from app.services import workflow_builder as wb
from app.services import workflow_graph_rules
from app.services.rag_backend import EmbedConfig


def test_extract_json_去围栏():
    assert wb._extract_json('```json\n{"a": 1}\n```') == {"a": 1}
    assert wb._extract_json('前言{"a": 1}后语') == {"a": 1}


def test_extract_json_无json抛错():
    import pytest
    with pytest.raises(ValueError):
        wb._extract_json("没有大括号")


def test_trim_catalog_超长截断():
    packs = [{"content": "x" * 5000}]
    out = wb._trim_catalog(packs, per_pack=100, total=12000)
    assert "已截断" in out and len(out) < 5000


def test_trim_catalog_总量封顶省略():
    packs = [{"content": "a" * 80}, {"content": "b" * 80}, {"content": "c" * 80}]
    out = wb._trim_catalog(packs, per_pack=200, total=100)
    assert "因篇幅省略" in out


def test_candidate_resolution_只补本机存在的(monkeypatch):
    catalog = ["Any Switch (rgthree)", "KSampler", "ImpactSwitch"]
    schemas = {"Any Switch (rgthree)": {}, "KSampler": {}}
    monkeypatch.setattr(nc.node_index, "catalog_names", lambda _cfg: catalog)
    monkeypatch.setattr(
        nc.comfyui_client, "fetch_object_info_types",
        lambda _url, types: {name: schemas.get(name) for name in types},
    )
    monkeypatch.setattr(nc.node_index, "search", lambda *_args, **_kwargs: [
        {"node_names": ["KSampler", "ImpactSwitch"]},
    ])
    out = nc.resolve(object(), "采样", "http://comfy")
    assert "Any Switch (rgthree)" in out.names    # 知识库有 + schema 问到→补
    assert "ImpactSwitch" not in out.names        # 知识库有但 ComfyUI 确认未注册→跳过
    assert out.names.count("KSampler") == 1        # 去重保序


def test_candidate_resolution_不拉全量object_info(monkeypatch):
    """正确路径只按候选类型取 schema；全量 /object_info 在本机要 60~80s，绝不能再走。"""
    def boom(*_args, **_kwargs):
        raise AssertionError("正确路径不应调用全量 fetch_object_info")

    monkeypatch.setattr(nc.comfyui_client, "fetch_object_info", boom)
    monkeypatch.setattr(nc.node_index, "catalog_names", lambda _cfg: ["KSampler"])
    monkeypatch.setattr(nc.comfyui_client, "fetch_object_info_types",
                        lambda _url, types: {"KSampler": {}})
    monkeypatch.setattr(nc.node_index, "search", lambda *_args, **_kwargs: [
        {"node_names": ["KSampler"]},
    ])
    out = nc.resolve(object(), "采样", "http://comfy")
    assert out.names == ["KSampler"]
    assert set(out.object_info) == {"KSampler"}


def test_关键能力节点不会被大型RAG包挤出接口表(monkeypatch):
    targets = [
        "DanbooruGalleryNode", "WD14Tagger|pysssss",
        "llama_cpp_model_loader", "llama_cpp_instruct_adv",
        "UNETLoader",
    ]
    catalog = [*targets, *(f"Noise{i}" for i in range(30))]
    monkeypatch.setattr(nc.node_index, "catalog_names", lambda _cfg: catalog)
    monkeypatch.setattr(
        nc.comfyui_client, "fetch_object_info_types",
        lambda _url, types: {name: {"input": {}, "output": []} for name in types},
    )
    monkeypatch.setattr(nc.node_index, "search", lambda *_args, **_kwargs: [
        {"node_names": targets},
    ])

    candidates = nc.resolve(object(), "搭建动漫流程", "http://comfy")
    sheet = workflow_graph_rules.interface_sheet(candidates.names, candidates.object_info, max_nodes=32)

    assert all(f"{name}:" in sheet for name in targets)


def test_顾问禁止把候选表缺项判断为未安装():
    assert "不能据此断言本机未安装" in wb._PLAN_SYSTEM


def test_named_nodes_in_text_抽点名节点():
    oi = {"KSampler": {}, "VAEDecode": {"display_name": "VAE 解码"}}
    hits = nc.named_nodes_in_text("请用 KSampler 采样再 VAE 解码", oi)
    assert "KSampler" in hits and "VAEDecode" in hits


def test_inventory_candidates_anima_prefers_real_loaders():
    oi = {
        "UNETLoader": {"display_name": "UNET 加载器", "category": "loaders"},
        "DualCLIPLoader": {"display_name": "DualCLIP 加载器", "category": "loaders"},
        "VAELoader": {"display_name": "VAE 加载器", "category": "loaders"},
        "CheckpointLoaderSimple": {"display_name": "Checkpoint 加载器", "category": "loaders"},
    }
    hits = nc.inventory_candidates("Anima 模型", oi)
    assert "UNETLoader" in hits
    assert "VAELoader" in hits


def test_slim_graph_保连线省widget():
    base = {"1": {"class_type": "KSampler",
                  "inputs": {"model": ["2", 0], "seed": 12345, "text": "a" * 50}}}
    slim = wb._slim_graph_for_prompt(base)
    assert slim["1"]["inputs"]["model"] == ["2", 0]   # 连线原样留
    assert slim["1"]["inputs"]["seed"] == "…"          # 标量占位
    assert slim["1"]["inputs"]["text"].endswith("…")   # 长文本截断


def test_node_index_search_命中缓存(monkeypatch):
    node_index.clear_caches()
    calls = []
    monkeypatch.setattr(node_index._rag, "search_node_packs_many",
                        lambda *_a, **_k: calls.append(1) or [[]])
    monkeypatch.setattr(node_index._reranker, "rerank", lambda *_a, **_k: [])
    cfg = EmbedConfig("http://embed", "k", "m")

    first = node_index.search(cfg, "二次采样 krea2 文生图", k=5)
    second = node_index.search(cfg, "二次采样 krea2 文生图", k=5)

    assert first == second
    assert len(calls) == 1                      # 同一需求第二轮直接命中
    node_index._rag._invalidate(cfg)             # 同步/手改后版本号变化
    node_index.search(cfg, "二次采样 krea2 文生图", k=5)
    assert len(calls) == 2


def test_node_index_catalog_names_命中缓存并随写版本失效(monkeypatch):
    node_index.clear_caches()
    calls = []
    monkeypatch.setattr(
        node_index._rag, "list_node_packs",
        lambda _cfg: calls.append(1) or [
            {"node_names": ["A", "B"]}, {"node_names": ["B", "C"]},
        ],
    )
    cfg = EmbedConfig("http://embed", "k", "m")

    assert node_index.catalog_names(cfg) == ["A", "B", "C"]
    assert node_index.catalog_names(cfg) == ["A", "B", "C"]
    assert len(calls) == 1                      # 目录命中缓存
    node_index._rag._invalidate(cfg)
    assert node_index.catalog_names(cfg) == ["A", "B", "C"]
    assert len(calls) == 2                      # 写版本变化后重建


def test_ensure_graph_schemas_只补图内类型(monkeypatch):
    calls = []
    monkeypatch.setattr(
        wb.comfyui_client, "fetch_object_info_types",
        lambda _url, types: calls.append(tuple(types)) or {"B": {}, "C": None},
    )
    object_info = {"A": {}}
    out = wb._ensure_graph_schemas(
        {
            "1": {"class_type": "A"}, "2": {"class_type": "B"},
            "3": {"class_type": "C"}, "4": {"class_type": "D"},
        },
        object_info, "http://comfy",
    )
    assert calls == [("B", "C", "D")]            # 只问图内新增类型
    assert "B" in out                            # 已装 → 补进 schema
    assert "C" not in out                        # 确认未注册 → 留给缺失节点处理
    assert out["D"].get("_schema_unknown") is True  # 没问到 ≠ 没安装：保留，禁止误删
