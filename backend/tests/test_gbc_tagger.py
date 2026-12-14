"""GBC 场景图打标：MOSS 映射、配置生成、缺件判定、场景图存取。

真跑 `gbc.exe` 的路径不在单测里（外部引擎 + torch 权重）：这里锁**纯规则**——
坐标变换（交付形 vs 草稿形）、label 分档、缺件点名、子进程配置形状。
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from app import db as dbmod
from app.services import gbc_store, gbc_tagger
from app.services.gbc_tagger import GbcRuntime


def _graph() -> dict:
    return {
        "img_size": [768, 1536],
        "detail_caption": "A blonde girl in a black maid outfit with a yellow skirt.",
        "vertices": [
            {"vertex_id": "", "label": "image",
             "bbox": {"left": 0.0, "top": 0.0, "right": 1.0, "bottom": 1.0, "confidence": None},
             "descs": [{"text": "whole image"}]},
            {"vertex_id": "girl", "label": "entity",
             "bbox": {"left": 24 / 768, "top": 6 / 1536,
                      "right": 696 / 768, "bottom": 1530 / 1536, "confidence": 0.788},
             "descs": [{"text": "A blonde girl."}]},
            {"vertex_id": "thigh_1", "label": "entity",
             "bbox": {"left": 33 / 768, "top": 1116 / 1536,
                      "right": 309 / 768, "bottom": 1.0},
             "descs": [{"text": "A thigh with a strap."}]},
            {"vertex_id": "", "label": "relation",
             "bbox": {"left": 0.0, "top": 0.0, "right": 1.0, "bottom": 0.2},
             "descs": [{"text": "The skirt covers the thigh."}]},
        ],
    }


def _asset_row(**over) -> None:
    """目标条目写进**主表**（2026-11-17 真源下沉）：向量库有没有 doc 都不该影响打标。"""
    from app.services import asset_store

    item = {"id": "a1", "repo_id": "home", "image_url": "/pictures/a.png",
            "prompt": "p", "description": "", "tags": [], "created_at": 1}
    item.update(over)
    asset_store.upsert_asset(item)


def test_to_moss_delivered_centers_bbox_y_first() -> None:
    moss = gbc_tagger.to_moss(_graph())
    assert moss["summary"]["canvas"] == "single"
    assert moss["summary"]["caption"] == _graph()["detail_caption"]
    assert moss["bbox_coord_space"] == "abs_centralized"
    assert moss["bbox_format"] == "yxyx"
    assert [item["label"] for item in moss["items"]] == ["character", "object"]
    # [top-h/2, left-w/2, bottom-h/2, right-w/2]
    assert moss["items"][0]["bbox"] == [-762, -360, 762, 312]
    assert moss["items"][1]["bbox"] == [348, -351, 768, -75]


def test_to_moss_draft_is_abs_xyxy_with_canvas() -> None:
    draft = gbc_tagger.to_moss(_graph(), draft=True)
    assert draft["width"] == 768 and draft["height"] == 1536
    assert draft["bbox_coord_space"] == "abs"
    assert draft["bbox_format"] == "xyxy"
    assert draft["items"][0]["name"] == "girl"
    assert draft["items"][0]["bbox"] == [24, 6, 696, 1530]
    assert draft["items"][1]["bbox"] == [33, 1116, 309, 1536]


def test_to_moss_skips_entity_without_bbox() -> None:
    graph = _graph()
    graph["vertices"].append(
        {"vertex_id": "skirt", "label": "entity", "bbox": {}, "descs": [{"text": "x"}]})
    moss = gbc_tagger.to_moss(graph)
    assert [item["caption"] for item in moss["items"]] == ["A blonde girl.", "A thigh with a strap."]


def test_outline_lists_entities_and_relations() -> None:
    out = gbc_tagger.outline(_graph())
    assert [e["name"] for e in out["entities"]] == ["girl", "thigh_1"]
    assert out["relations"] == ["The skirt covers the thigh."]
    assert out["moss_items"] == 2


def test_missing_parts_names_each_piece(tmp_path: Path) -> None:
    assert gbc_tagger.missing_parts(GbcRuntime(exe="", sam3_dir="", embed_dir="")) == [
        "gbc.exe", "SAM-3 权重目录", "EmbeddingGemma 权重目录"]

    sam3 = tmp_path / "sam3"
    sam3.mkdir()
    (sam3 / "model.safetensors").write_bytes(b"x")
    exe = tmp_path / "gbc.exe"
    exe.write_bytes(b"")
    rt = GbcRuntime(exe=str(exe), sam3_dir=str(sam3), embed_dir=str(tmp_path / "missing"))
    assert gbc_tagger.missing_parts(rt) == ["EmbeddingGemma 权重目录"]


def test_build_config_keeps_key_out_of_file(tmp_path: Path) -> None:
    rt = GbcRuntime(exe="gbc.exe", sam3_dir=str(tmp_path / "sam3"),
                    embed_dir=str(tmp_path / "embed"), device="cuda", max_top_level=8)
    text = gbc_tagger.build_config(
        work_dir=tmp_path, job_path=tmp_path / "job.jsonl", sink_path=tmp_path / "out.jsonl",
        rt=rt, vlm_base_url="http://127.0.0.1:11434/v1/", vlm_model="qwen3vl:8b",
        has_api_key=True,
    )
    namespace: dict = {}
    exec(compile(text, "config.py", "exec"), namespace)  # noqa: S102 - 生成物必须可执行
    assert namespace["engines"]["detect"]["model"] == str(tmp_path / "sam3")
    # 本机端点 ⇒ detect 挪 CPU（见 test_local_vlm_keeps_detector_off_the_shared_gpu）
    assert namespace["engines"]["detect"]["devices"] == ["cpu"]
    assert namespace["engines"]["vlm"]["endpoints"][0]["base_url"] == "http://127.0.0.1:11434/v1"
    assert namespace["engines"]["vlm"]["endpoints"][0]["api_key_env"] == gbc_tagger.API_KEY_ENV
    assert namespace["controls"]["root"] == "tags"
    assert namespace["controls"]["max_top_level"] == 8
    assert namespace["source"]["path"] == str(tmp_path / "job.jsonl")
    # 本机 VLM（Ollama/vLLM）保留 schema 文法；输出预算本地/云端一律 4096
    # （2026-11-18 gemma4 thinking 默认开，512 被思考 tokens 烧光 ⇒ 0 实体）
    assert "structured" not in namespace["engines"]["vlm"]
    assert namespace["engines"]["vlm"]["sampling"] == {"max_tokens": gbc_tagger._CLOUD_MAX_TOKENS}

    plain = gbc_tagger.build_config(
        work_dir=tmp_path, job_path=tmp_path / "job.jsonl", sink_path=tmp_path / "out.jsonl",
        rt=rt, vlm_base_url="http://127.0.0.1:11434/v1", vlm_model="m", has_api_key=False,
    )
    assert "__key_env" not in plain and gbc_tagger.API_KEY_ENV not in plain


def test_cloud_vlm_asks_json_in_prompt_and_leaves_room_for_reasoning(tmp_path: Path) -> None:
    """云端 VLM 两条实测约束（2026-11-07，DeepSeek）：
    ① `response_format` json_schema strict 直接 HTTP 400 ⇒ 配置必须走 structured=prompt；
    ② 推理模型一次用掉 457/512 个输出 tokens 思考，实体 JSON 被截断后静默丢顶点
    ⇒ 用 sampling 抬高 max_tokens。本机端点不受影响（保住 grammar）。
    """
    rt = GbcRuntime(exe="gbc.exe", sam3_dir=str(tmp_path / "sam3"),
                    embed_dir=str(tmp_path / "embed"), device="cuda")
    text = gbc_tagger.build_config(
        work_dir=tmp_path, job_path=tmp_path / "job.jsonl", sink_path=tmp_path / "out.jsonl",
        rt=rt, vlm_base_url="https://api.deepseek.com/", vlm_model="deepseek-flash",
        has_api_key=True,
    )
    namespace: dict = {}
    exec(compile(text, "config.py", "exec"), namespace)  # noqa: S102
    vlm = namespace["engines"]["vlm"]
    assert vlm["structured"] == "prompt"
    assert vlm["sampling"]["max_tokens"] >= 4096
    assert vlm["endpoints"][0]["base_url"] == "https://api.deepseek.com"


def test_local_vlm_keeps_detector_off_the_shared_gpu(tmp_path: Path) -> None:
    """本机 VLM 与 SAM3 共卡会 CUDA OOM，且**必然先杀掉最小的 region**。

    2026-11-18 0357 实锤：SAM3 native 峰值 4.73 GiB reserved（GBC 自估 5.0 GB）＋
    qwen3vl:8b ≈5.5 GiB > 8 GiB 卡；Ollama 16:44:10.892 `runtime OOM detected` ⇒
    HTTP 500。togeari `default_classify` 只把 429/503 当可重试的 UnitError，500 归
    ItemError ⇒ 不重试、直接 fault，GBC 仍报 ok 交残缺图。而 `priority=area_depth`
    是大框优先，POV 手脚天生小框（hand 2.39 % 面积排 4/4）⇒ 每次抖动都恰好杀掉
    刚挂靠上的那只手。故本机端点一律把 detect 挪到 CPU（dtype 交 auto ⇒ float32）。
    """
    rt = GbcRuntime(exe="gbc.exe", sam3_dir=str(tmp_path / "sam3"),
                    embed_dir=str(tmp_path / "embed"), device="cuda")

    def detect_for(base_url: str) -> dict:
        text = gbc_tagger.build_config(
            work_dir=tmp_path, job_path=tmp_path / "job.jsonl",
            sink_path=tmp_path / "out.jsonl", rt=rt,
            vlm_base_url=base_url, vlm_model="m", has_api_key=False,
        )
        namespace: dict = {}
        exec(compile(text, "config.py", "exec"), namespace)  # noqa: S102
        return namespace["engines"]["detect"]

    for local in ("http://127.0.0.1:11434/v1", "http://localhost:11434/v1",
                  "http://[::1]:11434/v1"):
        detect = detect_for(local)
        assert detect["devices"] == ["cpu"], local
        assert detect["dtype"] == "auto", local

    # 云端/局域网 VLM 不占本机显存 ⇒ 仍按用户选的 device 走，保住 GPU 速度
    for remote in ("https://api.deepseek.com", "http://192.168.1.20:8000/v1"):
        detect = detect_for(remote)
        assert detect["devices"] == ["cuda:0"], remote
        assert detect["dtype"] == "bfloat16", remote

    # 没配 VLM 端点时无从判断共卡，不动用户的 device
    assert detect_for("")["devices"] == ["cuda:0"]


def test_detect_device_gets_index(tmp_path: Path) -> None:
    """裸 `cuda` 会让 GBC 的 `torch-cuda-all` 线程启动即死 ⇒ 永久挂起、GPU 0 %。

    真机现场（2026-11-06 23:19 单）：`togeari/engines/torch/runtime.py:297`
    `torch.cuda.set_device("cuda")` ⇒ `ValueError: Expected a torch.device with a
    specified index or an integer, but got:cuda`，线程死掉后任务留在 ready 队列，
    单元 inflight=1 / batches=0，进程一直挂到后端 1800 s 超时。
    """
    for raw, want in (("cuda", "cuda:0"), ("CUDA", "cuda:0"), ("cuda:1", "cuda:1"),
                      ("cpu", "cpu"), ("", "cpu")):
        rt = GbcRuntime(exe="gbc.exe", sam3_dir="", embed_dir="", device=raw)
        text = gbc_tagger.build_config(
            work_dir=tmp_path, job_path=tmp_path / "job.jsonl",
            sink_path=tmp_path / "out.jsonl", rt=rt,
            vlm_base_url="", vlm_model="", has_api_key=False,
        )
        namespace: dict = {}
        exec(compile(text, "config.py", "exec"), namespace)  # noqa: S102
        assert namespace["engines"]["detect"]["devices"] == [want], raw


def test_build_job_rounds_scores() -> None:
    job = gbc_tagger.build_job(key="a1", image_path=Path("D:/img.png"), caption="  A girl. ",
                               tags={"girl": 0.99831, "skirt": 0.66834})
    assert job["captions"]["detail"] == "A girl."
    assert job["tags"]["general"] == {"girl": 0.9983, "skirt": 0.6683}
    assert job["image"] == str(Path("D:/img.png"))


#: 2026-11-07 真机素材的 WD14 全量标签（生成图照画了剑与标题的那张）。
_ANIMA_TAGS = [
    "1girl", "breasts", "horns", "solo", "braid", "mole_under_mouth", "swimsuit",
    "one-piece_swimsuit", "mole", "twin_braids", "dark-skinned_female",
    "hair_over_one_eye", "white_one-piece_swimsuit", "dark_skin", "large_breasts",
    "smile", "long_hair", "leaning_forward", "cleavage", "looking_at_viewer",
    "thighlet", "outdoors", "official_alternate_costume", "blonde_hair",
    "asymmetrical_bangs", "horn_ornament", "jewelry", "very_long_hair",
    "long_bangs", "yellow_eyes", "sky", "bracelet",
]


def test_caption_from_tags_keeps_only_tag_backed_objects() -> None:
    """种子描述 = 标签里的物体清单：部位/表情/姿态/场景/元信息都不得变成实体。"""
    caption = gbc_tagger.caption_from_tags(_ANIMA_TAGS)
    assert caption == ("Objects in the image: girl, horns, white one-piece swimsuit, "
                       "thighlet, horn ornament, jewelry, bracelet.")
    for noise in ("breasts", "braid", "mole", "smile", "long hair",
                  "leaning", "cleavage", "blonde", "sky", "official", "eye"):
        assert noise not in caption


def test_caption_from_tags_normalizes_counts_phrases_and_plurals() -> None:
    caption = gbc_tagger.caption_from_tags([
        "2girls", "1boy", "white_one-piece_swimsuit", "one-piece_swimsuit",
        "swimsuit", "twin_braids", "alice_(genshin_impact)", "holding_sword",
        "shirt", "collared_shirt",
    ])
    # 2girls ⇒ girls、1boy ⇒ boy；部位复数（braids）不落实体；括号限定词剥掉
    assert caption.startswith("Objects in the image: girls, boy, white one-piece swimsuit, alice, ")
    # 后缀短语只留最具体的（swimsuit ⊂ white...；shirt ⊂ collared shirt）
    assert caption.count("one-piece swimsuit") == 1 and caption.count("swimsuit") == 1
    assert "collared shirt" in caption and "shirt," not in caption
    assert "twin braids" not in caption


def test_caption_from_tags_drops_act_and_state_tags() -> None:
    """行为/状态词不是物体：留在种子描述里只会占满顶层名额（0357 实测 4/10 浪费）。

    ⚠ 只是「不当作物体」——标签本身仍保留，`moss_layout.act_hint` 靠它写 caption。
    """
    caption = gbc_tagger.caption_from_tags([
        "1girl", "1boy", "sex", "sex_from_behind", "hetero", "nude", "erection",
        "ahegao", "solo_focus", "uncensored", "public_indecency", "viewer_holding_leash",
        "garter_belt", "sideboob", "midriff",
    ])
    assert caption == "Objects in the image: girl, boy, garter belt."
    for noise in ("sex", "hetero", "nude", "erection", "ahegao", "solo focus",
                  "uncensored", "indecency", "leash", "sideboob", "midriff"):
        assert noise not in caption


def test_caption_from_tags_drops_background_and_single_letter_tags() -> None:
    """背景/构图头词与单字母噪声不得变成实体（PixAI 场景词命中率明显高于 WD14）。"""
    caption = gbc_tagger.caption_from_tags([
        "1girl", "swimsuit", "blue_sky", "ocean", "beach", "waves", "sunlight",
        "dutch_angle", "w", "v",
    ])
    assert caption == "Objects in the image: girl, swimsuit."


def test_caption_from_tags_empty_without_objects() -> None:
    assert gbc_tagger.caption_from_tags(["solo", "outdoors", "sky", "smile"]) == ""
    assert gbc_tagger.caption_from_tags([]) == ""
    assert gbc_tagger.caption_from_tags(None) == ""


def test_pov_boost_prefers_the_tag_that_survives_the_caption_filter() -> None:
    """能过描述过滤器的肢体标签（`own_hands_together`）直接置顶原标签：名字最准、单框。

    第一轮实测：它与另起的代理 `hands` 并存 ⇒ 3 个重叠实体（same-wave 不合并）。
    所以这里必须**只返回一条**，且优先原标签（检出 0.962、单框覆盖双手）。
    """
    assert gbc_tagger.boost_candidates({
        "1girl": 0.99, "own_hands_together": 0.489, "pov": 0.44,
    }) == {"own_hands_together": 1.0}


def test_pov_boost_falls_back_to_singular_hand_proxy() -> None:
    """过不了描述过滤器的部位词（`own_hands` / `pov_hands` / `hand_on_own_*`）走单数代理。

    复数 `hands` 会被引擎判 multi 并保留多框（第一轮实测出 hands_0/hands_1）。
    """
    assert gbc_tagger.boost_candidates({"pov_hands": 0.6}) == {"hand": 1.0}
    assert gbc_tagger.boost_candidates({"own_hands": 0.7}) == {"hand": 1.0}
    assert gbc_tagger.boost_candidates({"hand_on_own_chest": 0.3}) == {"hand": 1.0}
    # 两者都在时也只出一条（走原标签）
    assert gbc_tagger.boost_candidates(
        {"own_hands": 0.7, "own_hands_together": 0.5}) == {"own_hands_together": 1.0}


def test_pov_boost_ignores_view_tag_but_uses_real_part_tags() -> None:
    """`pov` 只说明机位；标签真标出的部位仍然要提案（按实际情况，不按预设）。"""
    assert gbc_tagger.boost_candidates({"1girl": 0.99, "pov": 0.44}) == {}
    # 已有手部标签时不再另起代理：POV 分支优先用能过过滤器的原标签
    assert gbc_tagger.boost_candidates(
        {"own_hands_together": 0.5, "hands": 0.4}) == {"own_hands_together": 1.0}
    assert gbc_tagger.boost_candidates({"own_hands": 0.3, "hand": 0.36}) == {"hand": 1.0}
    assert gbc_tagger.boost_candidates({}) == {}
    assert gbc_tagger.boost_candidates(["own_hands_together"]) == {}


def test_pov_boost_follows_the_tags_not_a_position_table() -> None:
    """2026-11-19 用户定案：部位由**标签实际标出**的词决定，不由体位推。

    - 标了 `belly` / `thigh` / `hand` ⇒ 各用各的（复→单数归一）；
    - 只标了体位（`sex_from_behind` 等）而没有任何部位词 ⇒ **不提案**（文字承载，不猜）。
    """
    assert gbc_tagger.boost_candidates({"belly": 0.8}) == {"belly": 1.0}
    assert gbc_tagger.boost_candidates({"thighs": 0.7}) == {"thigh": 1.0}
    assert gbc_tagger.boost_candidates({"hand": 0.9}) == {"hand": 1.0}
    # 多个部位词：取 WD14 分最高的那个
    assert gbc_tagger.boost_candidates({"thigh": 0.5, "belly": 0.8}) == {"belly": 1.0}
    # 主体自有部位不进候选（已在 character 框里，再建只会重复）
    assert gbc_tagger.boost_candidates({"ass": 0.9, "breasts": 0.9}) == {}
    # 只有体位、没有部位词 ⇒ 不猜
    for position in ("sex_from_behind", "missionary", "cowgirl_position", "fellatio"):
        assert gbc_tagger.boost_candidates({position: 0.9}) == {}
    # 普通图不触发
    assert gbc_tagger.boost_candidates({"1girl": 0.99, "cup": 0.9}) == {}


def test_pov_boost_prioritises_pov_body_over_other_parts() -> None:
    """POV 肢体标签（明确属于观者）优先于其他部位词。"""
    assert gbc_tagger.boost_candidates(
        {"1girl": 0.9, "sex": 0.9, "belly": 0.8,
         "own_hands_together": 0.5}) == {"own_hands_together": 1.0}
    assert gbc_tagger.boost_candidates(
        {"1girl": 0.9, "thigh": 0.6, "pov_hands": 0.5}) == {"hand": 1.0}


def test_pov_body_tag_matches_families_only() -> None:
    """词族判定只认镜头角色身体；`pov` 本身和普通物体标签不算。"""
    assert gbc_tagger.pov_body_tag("own_hands_together")
    assert gbc_tagger.pov_body_tag("pov_hands")
    assert gbc_tagger.pov_body_tag("hand_on_own_chest")
    assert not gbc_tagger.pov_body_tag("pov")
    assert not gbc_tagger.pov_body_tag("hands")
    assert not gbc_tagger.pov_body_tag("1girl")


def test_caption_from_tags_appends_proxy_phrase_only() -> None:
    """代理词是唯一能进种子描述的部位词：裸 `hands` 仍被挡，显式代理才放行。"""
    assert gbc_tagger.caption_from_tags(["1girl", "hands"]) == "Objects in the image: girl."
    assert (gbc_tagger.caption_from_tags(["1girl", "cup"], proxies={"hand": 1.0})
            == "Objects in the image: girl, cup, hand.")


def test_gbc_tag_asset_builds_caption_from_tags(monkeypatch: pytest.MonkeyPatch) -> None:
    """前端不再传整图描述：caption 在服务端按 WD14 标签生成，且按同一门槛过滤。"""
    from app.services import asset_library, tagger_registry, thumbnail_store, tipo_captioner
    from app.services.rag_backend import EmbedConfig

    # 本机装了 TIPO 模型时这条会真推理（20 s+）且结果依赖采样 ⇒ 显式钉成「无 TIPO」
    monkeypatch.setattr(tipo_captioner, "generate_caption", lambda *_a, **_k: "")

    spec = tagger_registry.TaggerSpec("wd14", "WD14", Path("models"))
    monkeypatch.setattr(tagger_registry, "resolve", lambda _id: spec)
    monkeypatch.setattr("app.services.wd14_tagger.model_available", lambda _dir: True)
    monkeypatch.setattr(tagger_registry, "predict", lambda *_a, **_k: [
        ("1girl", 0.98), ("white_one-piece_swimsuit", 0.81), ("sword", 0.2),
    ])
    _asset_row()
    monkeypatch.setattr(thumbnail_store, "local_path_of_url", lambda _url: Path("a.png"))
    seen: dict = {}

    def fake_run(**kwargs):
        seen.update(kwargs)
        return {"img_size": [100, 100], "detail_caption": "x", "_elapsed_s": 1.0,
                "vertices": [{"vertex_id": "girl", "label": "entity",
                              "bbox": {"left": 0.1, "top": 0.1, "right": 0.9, "bottom": 0.9},
                              "descs": [{"text": "a girl"}]}]}

    monkeypatch.setattr(gbc_tagger, "run_one", fake_run)
    saved: dict = {}
    monkeypatch.setattr("app.services.gbc_store.save",
                        lambda _id, _repo, **kw: saved.update(kw))
    monkeypatch.setattr(asset_library.rag_store, "add_tag_snapshot",
                        lambda *_a, **_k: {"id": "s1", "tags": ["1girl"]})

    out = asset_library.gbc_tag_asset(
        "a1", "home", runtime=GbcRuntime(exe="gbc.exe", sam3_dir="s", embed_dir="e"),
        vlm_base_url="http://v", vlm_model="m", vlm_api_key="", cfg=EmbedConfig())

    assert seen["caption"] == "Objects in the image: girl, white one-piece swimsuit."
    assert seen["tags"] == {"1girl": 0.98, "white_one-piece_swimsuit": 0.81, "sword": 0.2}
    assert saved["engine"]["caption"] == seen["caption"]
    assert out["total"] == 1


def test_gbc_tag_asset_boosts_one_pov_hand_proposal(monkeypatch: pytest.MonkeyPatch) -> None:
    """POV 肢体标签：只多条置顶提案、名字沿用原标签、名额与种子描述其余部分不变。

    第一轮真机（2026-11-18）：`own hands together` + 代理 `hands` 并存 ⇒ 3 个重叠手部实体。
    这条钉住「同一片像素只出一条提案」。
    """
    from app.services import asset_library, tagger_registry, thumbnail_store, tipo_captioner
    from app.services.rag_backend import EmbedConfig

    monkeypatch.setattr(tipo_captioner, "generate_caption", lambda *_a, **_k: "")
    spec = tagger_registry.TaggerSpec("wd14", "WD14", Path("models"))
    monkeypatch.setattr(tagger_registry, "resolve", lambda _id: spec)
    monkeypatch.setattr("app.services.wd14_tagger.model_available", lambda _dir: True)
    monkeypatch.setattr(tagger_registry, "predict", lambda *_a, **_k: [
        ("1girl", 0.99), ("cup", 0.9), ("own_hands_together", 0.489), ("pov", 0.44),
    ])
    _asset_row()
    monkeypatch.setattr(thumbnail_store, "local_path_of_url", lambda _url: Path("a.png"))
    seen: dict = {}

    def fake_run(**kwargs):
        seen.update(kwargs)
        return {"img_size": [100, 100], "detail_caption": "x", "_elapsed_s": 1.0,
                "vertices": [{"vertex_id": "own hands together", "label": "entity",
                              "bbox": {"left": 0.26, "top": 0.87, "right": 0.49, "bottom": 0.98},
                              "descs": [{"text": "two hands, fingers interlaced"}]}]}

    monkeypatch.setattr(gbc_tagger, "run_one", fake_run)
    saved: dict = {}
    monkeypatch.setattr("app.services.gbc_store.save",
                        lambda _id, _repo, **kw: saved.update(kw))
    snaps: dict = {}

    def fake_snapshot(_id, _repo, _cfg, tags, **_kw):
        snaps["tags"] = list(tags)
        return {"id": "s1", "tags": list(tags)}

    monkeypatch.setattr(asset_library.rag_store, "add_tag_snapshot", fake_snapshot)

    out = asset_library.gbc_tag_asset(
        "a1", "home", runtime=GbcRuntime(exe="gbc.exe", sam3_dir="s", embed_dir="e"),
        vlm_base_url="http://v", vlm_model="m", vlm_api_key="", cfg=EmbedConfig())

    # 种子描述不变（原标签本来就过过滤器），也没有多出 `hand`
    assert seen["caption"] == ("Objects in the image: girl, cup, own hands together.")
    # 只有一条置顶：原标签 1.0，其余保持打标器原分
    assert seen["tags"] == {"1girl": 0.99, "cup": 0.9, "pov": 0.44,
                            "own_hands_together": 1.0}
    assert seen["rt"].max_top_level == 10
    assert saved["engine"]["pov_boost"] == {"own_hands_together": 1.0}
    assert saved["engine"]["tags"] == ["1girl", "cup", "own_hands_together", "pov"]
    # 标签快照只留打标器真实产出
    assert snaps["tags"] == ["1girl", "cup", "own_hands_together", "pov"]
    assert out["total"] == 4


def test_gbc_tag_asset_adds_hand_proxy_when_body_word_filtered(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """`own_hands` / `pov_hands` 这类过不了描述过滤器的部位词 ⇒ 走单数代理 `hand`。"""
    from app.services import asset_library, tagger_registry, thumbnail_store, tipo_captioner
    from app.services.rag_backend import EmbedConfig

    monkeypatch.setattr(tipo_captioner, "generate_caption", lambda *_a, **_k: "")
    spec = tagger_registry.TaggerSpec("wd14", "WD14", Path("models"))
    monkeypatch.setattr(tagger_registry, "resolve", lambda _id: spec)
    monkeypatch.setattr("app.services.wd14_tagger.model_available", lambda _dir: True)
    monkeypatch.setattr(tagger_registry, "predict", lambda *_a, **_k: [
        ("1girl", 0.99), ("pov_hands", 0.6),
    ])
    _asset_row()
    monkeypatch.setattr(thumbnail_store, "local_path_of_url", lambda _url: Path("a.png"))
    seen: dict = {}
    monkeypatch.setattr(gbc_tagger, "run_one", lambda **kw: (
        seen.update(kw) or {"img_size": [100, 100], "detail_caption": "x", "_elapsed_s": 1.0,
                            "vertices": [{"vertex_id": "hand", "label": "entity",
                                          "bbox": {"left": 0.3, "top": 0.9, "right": 0.5,
                                                   "bottom": 1.0},
                                          "descs": [{"text": "a hand"}]}]}))
    saved: dict = {}
    monkeypatch.setattr("app.services.gbc_store.save",
                        lambda _id, _repo, **kw: saved.update(kw))
    monkeypatch.setattr(asset_library.rag_store, "add_tag_snapshot",
                        lambda _i, _r, _c, tags, **_k: {"id": "s1", "tags": list(tags)})

    asset_library.gbc_tag_asset(
        "a1", "home", runtime=GbcRuntime(exe="gbc.exe", sam3_dir="s", embed_dir="e"),
        vlm_base_url="http://v", vlm_model="m", vlm_api_key="", cfg=EmbedConfig())

    assert seen["caption"] == "Objects in the image: girl, hand."
    assert seen["tags"]["hand"] == 1.0
    # 原部位词留在表里也无害：种子描述没有它，引擎 grounded() 直接丢弃
    assert seen["tags"]["pov_hands"] == 0.6
    assert saved["engine"]["pov_boost"] == {"hand": 1.0}


def test_gbc_tag_asset_stops_when_no_object_tags(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services import asset_library, tagger_registry, thumbnail_store
    from app.services.rag_backend import EmbedConfig

    spec = tagger_registry.TaggerSpec("wd14", "WD14", Path("models"))
    monkeypatch.setattr(tagger_registry, "resolve", lambda _id: spec)
    monkeypatch.setattr("app.services.wd14_tagger.model_available", lambda _dir: True)
    monkeypatch.setattr(tagger_registry, "predict",
                        lambda *_a, **_k: [("solo", 0.9), ("looking_at_viewer", 0.8)])
    _asset_row()
    monkeypatch.setattr(thumbnail_store, "local_path_of_url", lambda _url: Path("a.png"))
    monkeypatch.setattr(gbc_tagger, "run_one",
                        lambda **_kw: pytest.fail("没有物体标签时不得启动 GBC"))

    with pytest.raises(ValueError, match="没有识别出可用于 GBC 的物体标签"):
        asset_library.gbc_tag_asset(
            "a1", "home", runtime=GbcRuntime(exe="gbc.exe", sam3_dir="s", embed_dir="e"),
            vlm_base_url="http://v", vlm_model="m", vlm_api_key="",
            cfg=EmbedConfig())


def test_gbc_tag_asset_uses_tagger_family_threshold(monkeypatch: pytest.MonkeyPatch) -> None:
    """GBC 可换打标器：PixAI 家族的 seed 门槛是 0.17（不是 WD14 的 0.35），门槛同源下传 GBC。"""
    from app.services import asset_library, pixai_tagger, tagger_registry, thumbnail_store, tipo_captioner
    from app.services.rag_backend import EmbedConfig

    monkeypatch.setattr(tipo_captioner, "generate_caption", lambda *_a, **_k: "")

    spec = tagger_registry.TaggerSpec(
        "pixai-tagger-v1", "PixAI", Path("models"), family="pixai", input_size=1008, layout="NCHW",
        thresholds={0: 0.17, 1: 0.15, 3: 0.24, 4: 0.27, 5: 0.17, 9: 0.41})
    monkeypatch.setattr(tagger_registry, "resolve", lambda _id: spec)
    monkeypatch.setattr(pixai_tagger, "model_available", lambda _dir: True)
    # 0.2 分：WD14 门槛（0.35）会挡掉，PixAI 门槛（0.17）必须留下
    monkeypatch.setattr(tagger_registry, "predict", lambda *_a, **_k: [
        ("1girl", 0.98), ("sword", 0.2),
    ])
    _asset_row()
    monkeypatch.setattr(thumbnail_store, "local_path_of_url", lambda _url: Path("a.png"))
    seen: dict = {}

    def fake_run(**kwargs):
        seen.update(kwargs)
        return {"img_size": [100, 100], "detail_caption": "x", "_elapsed_s": 1.0,
                "vertices": [{"vertex_id": "girl", "label": "entity",
                              "bbox": {"left": 0.1, "top": 0.1, "right": 0.9, "bottom": 0.9},
                              "descs": [{"text": "a girl"}]}]}

    monkeypatch.setattr(gbc_tagger, "run_one", fake_run)
    saved: dict = {}
    monkeypatch.setattr("app.services.gbc_store.save",
                        lambda _id, _repo, **kw: saved.update(kw))
    monkeypatch.setattr(asset_library.rag_store, "add_tag_snapshot",
                        lambda *_a, **_k: {"id": "s1", "tags": ["1girl", "sword"]})

    asset_library.gbc_tag_asset(
        "a1", "home", runtime=GbcRuntime(exe="gbc.exe", sam3_dir="s", embed_dir="e"),
        vlm_base_url="http://v", vlm_model="m", vlm_api_key="", cfg=EmbedConfig(),
        tagger="pixai")

    assert seen["tag_threshold"] == pytest.approx(0.17)
    assert seen["caption"] == "Objects in the image: girl, sword."
    assert saved["engine"]["tagger"] == "pixai-tagger-v1"


def test_gbc_route_forwards_tagger(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.routers import rag as rag_router
    from app.services import asset_library

    seen: dict = {}

    def fake(asset_id: str, repo_id: str, **kwargs):
        seen.update({"id": asset_id, "repo": repo_id, **kwargs})
        return {"ok": True}

    monkeypatch.setattr(asset_library, "gbc_tag_asset", fake)
    rag_router.gbc_tag(rag_router.GbcTagRequest(id="a1", gbc_exe="C:/gbc.exe", tagger="pixai"))
    assert seen["tagger"] == "pixai"


def test_gbc_seed_caption_stays_mechanical_even_with_tipo(monkeypatch: pytest.MonkeyPatch) -> None:
    """第 129 刀口径：主路径种子描述**恒为机械拼装**，TIPO 不参与（它改词形，GBC 落不上词）。"""
    from app.services import asset_library, tagger_registry, thumbnail_store, tipo_captioner
    from app.services.rag_backend import EmbedConfig

    spec = tagger_registry.TaggerSpec("wd14", "WD14", Path("models"))
    monkeypatch.setattr(tagger_registry, "resolve", lambda _id: spec)
    monkeypatch.setattr("app.services.wd14_tagger.model_available", lambda _dir: True)
    monkeypatch.setattr(tagger_registry, "predict", lambda *_a, **_k: [
        ("1girl", 0.98), ("white_one-piece_swimsuit", 0.81),
    ])
    _asset_row()
    monkeypatch.setattr(thumbnail_store, "local_path_of_url", lambda _url: Path("a.png"))
    called: list[str] = []
    monkeypatch.setattr(tipo_captioner, "generate_caption",
                        lambda *_a, **_k: called.append("tipo") or "A girl by the water.")
    seen: dict = {}

    def fake_run(**kwargs):
        seen.update(kwargs)
        return {"img_size": [100, 100], "detail_caption": "x", "_elapsed_s": 1.0,
                "vertices": [{"vertex_id": "girl", "label": "entity",
                              "bbox": {"left": 0.1, "top": 0.1, "right": 0.9, "bottom": 0.9},
                              "descs": [{"text": "a girl"}]}]}

    monkeypatch.setattr(gbc_tagger, "run_one", fake_run)
    saved: dict = {}
    monkeypatch.setattr("app.services.gbc_store.save",
                        lambda _id, _repo, **kw: saved.update(kw))
    monkeypatch.setattr(asset_library.rag_store, "add_tag_snapshot",
                        lambda *_a, **_k: {"id": "s1", "tags": ["1girl"]})

    asset_library.gbc_tag_asset(
        "a1", "home", runtime=GbcRuntime(exe="gbc.exe", sam3_dir="s", embed_dir="e"),
        vlm_base_url="http://v", vlm_model="m", vlm_api_key="", cfg=EmbedConfig())

    assert seen["caption"] == "Objects in the image: girl, white one-piece swimsuit."
    assert saved["engine"]["caption_source"] == "mechanical"
    assert called == []   # 主路径一次都不调 TIPO


def test_gbc_failure_writes_tipo_fallback_description(monkeypatch: pytest.MonkeyPatch) -> None:
    """GBC 被驳回 / 没生成 ⇒ 换 TIPO 纯凭标签写文段，落 description（不写空图、不写快照）。"""
    from app.services import asset_library, tagger_registry, thumbnail_store, tipo_captioner
    from app.services.rag_backend import EmbedConfig

    spec = tagger_registry.TaggerSpec("wd14", "WD14", Path("models"))
    monkeypatch.setattr(tagger_registry, "resolve", lambda _id: spec)
    monkeypatch.setattr("app.services.wd14_tagger.model_available", lambda _dir: True)
    monkeypatch.setattr(tagger_registry, "predict", lambda *_a, **_k: [
        ("1girl", 0.98), ("white_one-piece_swimsuit", 0.81),
    ])
    _asset_row(description="")
    monkeypatch.setattr(thumbnail_store, "local_path_of_url", lambda _url: Path("a.png"))
    tipo_text = "A young woman in a white one-piece swimsuit stands by the water."
    monkeypatch.setattr(tipo_captioner, "fallback_caption",
                        lambda *_a, **_k: (tipo_text, "tipo"))
    written: dict = {}
    monkeypatch.setattr(asset_library.rag_store, "set_generation_description",
                        lambda aid, repo, cfg, text: written.update(
                            {"id": aid, "text": text}) or True)
    monkeypatch.setattr(gbc_tagger, "run_one",
                        lambda **_kw: (_ for _ in ()).throw(gbc_tagger.GbcFailed(
                            "0 个实体且视觉模型有故障")))
    monkeypatch.setattr("app.services.gbc_store.save",
                        lambda *_a, **_k: pytest.fail("失败不得存空图"))
    monkeypatch.setattr(asset_library.rag_store, "add_tag_snapshot",
                        lambda *_a, **_k: pytest.fail("失败不得写标签快照"))

    with pytest.raises(gbc_tagger.GbcFailed) as err:
        asset_library.gbc_tag_asset(
            "a1", "home", runtime=GbcRuntime(exe="gbc.exe", sam3_dir="s", embed_dir="e"),
            vlm_base_url="http://v", vlm_model="m", vlm_api_key="", cfg=EmbedConfig())

    assert written == {"id": "a1", "text": tipo_text}
    assert tipo_text in str(err.value)
    assert "无构图" in str(err.value)


def test_gbc_failure_keeps_existing_description(monkeypatch: pytest.MonkeyPatch) -> None:
    """资产已有描述（VLM 写的更贴图）⇒ 兜底文段不覆盖。"""
    from app.services import asset_library, tagger_registry, thumbnail_store, tipo_captioner
    from app.services.rag_backend import EmbedConfig

    spec = tagger_registry.TaggerSpec("wd14", "WD14", Path("models"))
    monkeypatch.setattr(tagger_registry, "resolve", lambda _id: spec)
    monkeypatch.setattr("app.services.wd14_tagger.model_available", lambda _dir: True)
    monkeypatch.setattr(tagger_registry, "predict", lambda *_a, **_k: [("1girl", 0.98)])
    _asset_row(description="已有描述")
    monkeypatch.setattr(thumbnail_store, "local_path_of_url", lambda _url: Path("a.png"))
    monkeypatch.setattr(tipo_captioner, "fallback_caption",
                        lambda *_a, **_k: ("新文段", "tipo"))
    monkeypatch.setattr(asset_library.rag_store, "set_generation_description",
                        lambda *_a, **_k: pytest.fail("已有描述不得覆盖"))
    monkeypatch.setattr(gbc_tagger, "run_one",
                        lambda **_kw: (_ for _ in ()).throw(gbc_tagger.GbcUnavailable("缺件")))

    with pytest.raises(gbc_tagger.GbcUnavailable):
        asset_library.gbc_tag_asset(
            "a1", "home", runtime=GbcRuntime(exe="gbc.exe", sam3_dir="s", embed_dir="e"),
            vlm_base_url="http://v", vlm_model="m", vlm_api_key="", cfg=EmbedConfig())


def test_gbc_route_no_longer_accepts_caption(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.routers import rag as rag_router
    from app.services import asset_library

    seen: dict = {}

    def fake(asset_id: str, repo_id: str, **kwargs):
        seen.update({"id": asset_id, "repo": repo_id, **kwargs})
        return {"ok": True}

    monkeypatch.setattr(asset_library, "gbc_tag_asset", fake)
    out = rag_router.gbc_tag(rag_router.GbcTagRequest(id="a1", gbc_exe="C:/gbc.exe"))
    assert out == {"ok": True}
    assert seen["id"] == "a1" and "caption" not in seen
    assert "caption" not in rag_router.GbcTagRequest.model_fields


def test_run_one_rejects_incomplete_environment_before_spawning(tmp_path: Path) -> None:
    rt = GbcRuntime(exe=str(tmp_path / "nope.exe"), sam3_dir="", embed_dir="")
    with pytest.raises(gbc_tagger.GbcUnavailable):
        gbc_tagger.run_one(image_path=tmp_path / "a.png", caption="A girl.", tags={},
                           rt=rt, vlm_base_url="http://127.0.0.1:11434/v1", vlm_model="m")


class _StubResponse:
    def __init__(self, payload: object) -> None:
        self._body = json.dumps(payload).encode("utf-8")

    def __enter__(self) -> "_StubResponse":
        return self

    def __exit__(self, *exc: object) -> bool:
        return False

    def read(self) -> bytes:
        return self._body


class _StubOpener:
    def __init__(self, payload: object) -> None:
        self.payload = payload
        self.calls: list[tuple[str, bytes | None]] = []

    def open(self, target: object, timeout: int = 0) -> _StubResponse:
        url = target.full_url if hasattr(target, "full_url") else str(target)
        self.calls.append((url, getattr(target, "data", None)))
        return _StubResponse(self.payload)


def test_ollama_root_strips_openai_suffix() -> None:
    assert gbc_tagger._ollama_root("http://127.0.0.1:11434/v1") == "http://127.0.0.1:11434"
    assert gbc_tagger._ollama_root("http://127.0.0.1:11434/api/") == "http://127.0.0.1:11434"
    assert gbc_tagger._ollama_root("http://127.0.0.1:11434") == "http://127.0.0.1:11434"


def test_unload_local_vlm_releases_resident_model() -> None:
    opener = _StubOpener({"models": [{"name": "qwen3vl:8b", "size_vram": 5_479_008_829}]})
    assert gbc_tagger._unload_local_vlm("http://127.0.0.1:11434/v1", "qwen3vl:8b",
                                        opener=opener)
    assert [call[0] for call in opener.calls] == [
        "http://127.0.0.1:11434/api/ps", "http://127.0.0.1:11434/api/generate",
    ]
    assert json.loads((opener.calls[1][1] or b"{}").decode("utf-8")) == {
        "model": "qwen3vl:8b", "keep_alive": 0,
    }


def test_unload_local_vlm_keeps_cpu_only_model() -> None:
    opener = _StubOpener({"models": [{"name": "qwen3vl:8b", "size_vram": 0}]})
    assert not gbc_tagger._unload_local_vlm("http://localhost:11434/v1", "qwen3vl:8b",
                                            opener=opener)
    assert len(opener.calls) == 1


def test_unload_local_vlm_skips_remote_endpoint() -> None:
    opener = _StubOpener({"models": [{"name": "qwen3vl:8b", "size_vram": 1}]})
    assert not gbc_tagger._unload_local_vlm("https://api.example.com/v1", "qwen3vl:8b",
                                            opener=opener)
    assert opener.calls == []


def test_unload_local_vlm_tolerates_foreign_payload() -> None:
    opener = _StubOpener([{"name": "qwen3vl:8b"}])
    assert not gbc_tagger._unload_local_vlm("http://127.0.0.1:11434/v1", "qwen3vl:8b",
                                            opener=opener)
    assert len(opener.calls) == 1


def test_failure_summary_surfaces_placement_root_cause() -> None:
    output = "\n".join([
        "Traceback (most recent call last):",
        "ValueError: placement does not fit:",
        "  cuda:0: needs 5.00 GiB, 3.08 GiB free (less 5% headroom): "
        "detector weights and activations 5.00 GiB",
        "ValueError: engine hosts failed to start:",
        "  local: engine host 'local' exited (1)",
    ])
    text = gbc_tagger._failure_summary(output, 1)
    assert "ValueError: placement does not fit" in text
    assert "needs 5.00 GiB, 3.08 GiB free" in text
    assert "raise " not in text and "File \"" not in text
    assert "显存不足" in text and "cpu" in text


def test_failure_summary_falls_back_to_last_lines() -> None:
    text = gbc_tagger._failure_summary("warm up\nboom: bad config\ncleanup", 2)
    assert "boom: bad config" in text and "显存不足" not in text
    assert gbc_tagger._failure_summary("", 2) == "exit=2"


@pytest.fixture()
def isolated_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "app.db"
    monkeypatch.setattr(dbmod, "DB_PATH", path)
    dbmod._wal_ready = False
    dbmod.init_db()
    return path


def test_gbc_store_roundtrip(isolated_db: Path) -> None:
    graph = _graph()
    moss = gbc_tagger.to_moss(graph)
    layout = {"layout": {"summary": {"canvas": "single", "caption": "x"}, "items": []},
              "parts": {"style": "x"}}
    gbc_store.save("a1", "home", graph=graph, moss=moss,
                   moss_draft=gbc_tagger.to_moss(graph, draft=True),
                   engine={"vlm_model": "m", "device": "cuda"}, moss_layout=layout)
    saved = gbc_store.get("a1")
    assert saved is not None
    assert saved["graph"]["img_size"] == [768, 1536]
    assert saved["moss"]["items"][0]["bbox"] == [-762, -360, 762, 312]
    assert saved["engine"]["device"] == "cuda"
    assert saved["moss_layout"]["parts"]["style"] == "x"

    # 重跑 GBC 不带 moss_layout ⇒ 旧官方布局跟着图一起作废
    gbc_store.save("a1", "home", graph=graph, moss=moss, moss_draft={}, engine={})
    assert len(gbc_store.get("a1")["moss"]["items"]) == 2   # 同 id 覆盖，不叠加
    assert gbc_store.get("a1")["moss_layout"] == {}

    assert gbc_store.save_layout("a1", layout) is True
    assert gbc_store.get("a1")["moss_layout"]["layout"]["summary"]["caption"] == "x"
    assert gbc_store.save_layout("missing", layout) is False

    gbc_store.drop("a1")
    assert gbc_store.get("a1") is None


def test_gbc_graph_response_drops_unused_layout_payloads(isolated_db: Path) -> None:
    """详情面板只消费场景图摘要与官方布局；MOSS 交付形/草稿形/归一化 Layout
    不再交付（2026-11-07 用户定案），响应里不许再漏出来。"""
    from app.routers import rag as rag_router

    graph = _graph()
    gbc_store.save("a1", "home", graph=graph, moss=gbc_tagger.to_moss(graph),
                   moss_draft=gbc_tagger.to_moss(graph, draft=True), engine={})
    out = rag_router.gbc_graph(rag_router.GbcGraphRequest(id="a1"))
    assert out["ok"] is True
    assert [e["name"] for e in out["outline"]["entities"]] == ["girl", "thigh_1"]
    assert "layout" not in out and "moss" not in out and "moss_draft" not in out
    assert out["moss_layout"] == {}


def test_asset_gbc_table_created(isolated_db: Path) -> None:
    import sqlite3

    conn = sqlite3.connect(isolated_db)
    try:
        names = {r[0] for r in conn.execute(
            "select name from sqlite_master where type='table'")}
    finally:
        conn.close()
    assert "asset_gbc" in names


def test_asset_gbc_migration_adds_moss_layout(tmp_path: Path,
                                              monkeypatch: pytest.MonkeyPatch) -> None:
    """老库（没有 moss_layout_json）升级时要补列，而不是让详情面板 500。"""
    import sqlite3

    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.execute(
        """create table asset_gbc (
               asset_id text primary key,
               repo_id text not null default '',
               graph_json text not null default '{}',
               moss_json text not null default '{}',
               moss_draft_json text not null default '{}',
               engine_json text not null default '{}',
               created_at integer not null default 0)""")
    conn.execute("insert into asset_gbc (asset_id) values ('a1')")
    conn.commit()
    conn.close()

    monkeypatch.setattr(dbmod, "DB_PATH", path)
    dbmod._wal_ready = False
    dbmod.init_db()
    conn = sqlite3.connect(path)
    try:
        columns = {r[1] for r in conn.execute("pragma table_info(asset_gbc)")}
        old = conn.execute("select moss_layout_json from asset_gbc where asset_id='a1'").fetchone()
    finally:
        conn.close()
    assert "moss_layout_json" in columns
    assert old == ("{}",)


def test_no_proxy_sanitized_for_gbc_child(monkeypatch: pytest.MonkeyPatch) -> None:
    """机器级 NO_PROXY 含 `[::1]` 会让 GBC 的 api 引擎在建 httpx 客户端时直接死。

    2026-11-06 真机根因：httpx 0.28.1 的 `get_environment_proxies` 只认裸 IPv6，
    `[::1]` 退化成非法图案 `all://*[::1]` ⇒ `InvalidURL: Invalid port: ':1]'`
    ⇒ GBC 报 `lane 'vlm' unit 'api-0': start() failed: I/O loop did not start`。
    """
    import httpx

    dirty = "localhost,127.0.0.0/8,[::1],::1,bad[entry]"
    monkeypatch.setenv("NO_PROXY", dirty)
    monkeypatch.setenv("no_proxy", dirty)
    env = gbc_tagger._subprocess_env("")
    tokens = env["NO_PROXY"].split(",")
    assert "::1" in tokens            # 括号解包，语义保留
    assert "[::1]" not in tokens      # 脏项已清
    assert "bad" not in tokens        # 畸形项丢弃
    assert "127.0.0.1" in tokens and "localhost" in tokens

    # 真失败路径：脏环境建客户端必抛；清洗后的环境可建。
    monkeypatch.setenv("ALL_PROXY", "http://127.0.0.1:7890")
    with pytest.raises(httpx.InvalidURL):
        httpx.Client(trust_env=True)
    monkeypatch.setenv("NO_PROXY", env["NO_PROXY"])
    monkeypatch.setenv("no_proxy", env["NO_PROXY"])
    client = httpx.Client(trust_env=True)
    client.close()


def test_subprocess_env_carries_vlm_proxy(monkeypatch: pytest.MonkeyPatch) -> None:
    """云端视觉模型要走产品解析出的代理；直连时必须清掉继承来的系统代理。

    GBC 子进程只调 VLM，父进程若带 `HTTP_PROXY` 而前端选的是「直连」，不清掉就等于
    把用户选项静默推翻；反过来选了代理却不透传，就会出现「描述走代理、GBC 直连失败」。
    """
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
        monkeypatch.setenv(name, "http://127.0.0.1:7890")

    env = gbc_tagger._subprocess_env("")
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
        assert name not in env, name

    env = gbc_tagger._subprocess_env("sk-test", "http://127.0.0.1:7897")
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
        assert env[name] == "http://127.0.0.1:7897", name
    assert env[gbc_tagger.API_KEY_ENV] == "sk-test"
    assert "127.0.0.1" in env["NO_PROXY"].split(",")  # 本机回环仍直连


def _fault_event(message: str = "HTTP 500 from POST https://api.deepseek.com/chat/completions",
                 *, node: str = "chat", kind: str = "fault.taken") -> str:
    return json.dumps({"kind": kind, "error_node": node, "error_message": message},
                      ensure_ascii=False)


def test_vlm_faults_reads_chat_http_errors(tmp_path: Path) -> None:
    report = tmp_path / "report"
    report.mkdir()
    (report / "events.jsonl").write_text(
        _fault_event() + "\n" + _fault_event("HTTP 500 from POST https://api.deepseek.com/chat/completions")
        + "\n" + _fault_event("detect exploded", node="detect") + "\n",
        encoding="utf-8",
    )
    faults = gbc_tagger._vlm_faults(tmp_path)
    assert faults == ["HTTP 500 from POST https://api.deepseek.com/chat/completions"]


def test_vlm_faults_falls_back_to_lane_counts(tmp_path: Path) -> None:
    report = tmp_path / "report"
    report.mkdir()
    (report / "summary.json").write_text(json.dumps({
        "lanes": {"vlm": {"submitted": 2, "batches": 0}},
        "events": {"fault.taken": 2},
    }), encoding="utf-8")
    assert gbc_tagger._vlm_faults(tmp_path) == [
        "视觉模型调用未产出结果（提交 2 次、失败 2 次）"]


def test_empty_graph_error_only_when_vlm_faulted(tmp_path: Path) -> None:
    report = tmp_path / "report"
    report.mkdir()
    (report / "events.jsonl").write_text(_fault_event() + "\n", encoding="utf-8")
    empty = {"vertices": [{"label": "image"}]}

    msg = gbc_tagger._empty_graph_error(empty, tmp_path, cloud=True)
    assert msg is not None
    assert "HTTP 500" in msg and "本地视觉模型" in msg and "未保存空图" in msg
    # 本地端点不给「云端拒绝」的建议
    local = gbc_tagger._empty_graph_error(empty, tmp_path, cloud=False)
    assert local is not None and "检查视觉模型是否可用" in local

    # 有实体 ⇒ 不拦（部分成功仍交付）
    assert gbc_tagger._empty_graph_error(
        {"vertices": [{"label": "image"}, {"label": "entity"}]}, tmp_path, cloud=True) is None
    # 没有 fault ⇒ 保持原行为（0 实体是描述/标签问题，不是 VLM 故障）
    clean = tmp_path / "clean"
    (clean / "report").mkdir(parents=True)
    assert gbc_tagger._empty_graph_error(empty, clean, cloud=True) is None


def test_run_one_marks_partial_graph_with_vlm_faults(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """残缺图不得静默接受（2026-11-18 真机 0357：hand region 被 OOM 500 fault 掉、
    14 条语句被压掉，GBC 仍报 ok 交 3 实体残缺图）。有实体但 chat 有 fault ⇒
    图上挂 `_faults`，交给编排层变成用户可见告警；干净的图不带这个键。"""
    graph = {"img_size": [100, 100], "detail_caption": "x", "vertices": [
        {"vertex_id": "", "label": "image",
         "bbox": {"left": 0.0, "top": 0.0, "right": 1.0, "bottom": 1.0},
         "descs": [{"text": "root"}]},
        {"vertex_id": "girl", "label": "entity",
         "bbox": {"left": 0.1, "top": 0.1, "right": 0.9, "bottom": 0.9},
         "descs": [{"text": "a girl"}]}]}
    faulted = {"value": True}

    class _Proc:
        returncode = 0
        pid = 123

        def __init__(self, cmd: list, **_kw: object) -> None:
            self.work = Path(cmd[2]).parent   # gbc.exe run <config.py>

        def communicate(self, timeout: int | None = None) -> tuple[str, str]:
            (self.work / "graphs.jsonl").write_text(
                json.dumps(graph, ensure_ascii=False) + "\n", encoding="utf-8")
            report = self.work / "report"
            report.mkdir(exist_ok=True)
            if faulted["value"]:
                (report / "events.jsonl").write_text(
                    _fault_event() + "\n", encoding="utf-8")
            return ("ok", "")

    monkeypatch.setattr(gbc_tagger, "missing_parts", lambda _rt: [])
    monkeypatch.setattr(gbc_tagger, "_prune_work_dirs", lambda: None)
    monkeypatch.setattr(gbc_tagger, "_WORK_ROOT", tmp_path)
    monkeypatch.setattr(gbc_tagger.subprocess, "Popen", _Proc)
    rt = GbcRuntime(exe="gbc.exe", sam3_dir="s", embed_dir="e")

    out = gbc_tagger.run_one(image_path=tmp_path / "a.png", caption="A girl.",
                             tags={"1girl": 0.9}, rt=rt,
                             vlm_base_url="http://v", vlm_model="m")
    assert out["_faults"] == [
        "HTTP 500 from POST https://api.deepseek.com/chat/completions"]

    faulted["value"] = False
    clean = gbc_tagger.run_one(image_path=tmp_path / "a.png", caption="A girl.",
                               tags={"1girl": 0.9}, rt=rt,
                               vlm_base_url="http://v", vlm_model="m")
    assert "_faults" not in clean


def test_gbc_tag_asset_surfaces_partial_graph_faults(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """run_one 挂出的 `_faults` 必须进用户可见的 warning（前端两条打标入口都已显示
    result.warning）并落 engine 留痕——不能只存在日志里让用户以为图是完整的。"""
    from app.services import asset_library, gbc_store, tagger_registry, thumbnail_store, tipo_captioner
    from app.services.rag_backend import EmbedConfig

    monkeypatch.setattr(tipo_captioner, "generate_caption", lambda *_a, **_k: "")
    spec = tagger_registry.TaggerSpec("wd14", "WD14", Path("models"))
    monkeypatch.setattr(tagger_registry, "resolve", lambda _id: spec)
    monkeypatch.setattr("app.services.wd14_tagger.model_available", lambda _dir: True)
    monkeypatch.setattr(tagger_registry, "predict",
                        lambda *_a, **_k: [("1girl", 0.98), ("swimsuit", 0.81)])
    _asset_row()
    monkeypatch.setattr(thumbnail_store, "local_path_of_url", lambda _url: Path("a.png"))
    fault = "HTTP 500 from POST http://localhost:11434/v1/chat/completions"
    monkeypatch.setattr(gbc_tagger, "run_one", lambda **_kw: {
        "img_size": [100, 100], "detail_caption": "x", "_elapsed_s": 1.0,
        "_faults": [fault],
        "vertices": [
            {"vertex_id": "", "label": "image",
             "bbox": {"left": 0.0, "top": 0.0, "right": 1.0, "bottom": 1.0},
             "descs": [{"text": "root"}]},
            {"vertex_id": "girl", "label": "entity",
             "bbox": {"left": 0.1, "top": 0.1, "right": 0.9, "bottom": 0.9},
             "descs": [{"text": "a girl"}]}]})
    monkeypatch.setattr(gbc_store, "get", lambda _id: None)
    saved: dict = {}
    monkeypatch.setattr("app.services.gbc_store.save",
                        lambda _id, _repo, **kw: saved.update(kw))
    monkeypatch.setattr(asset_library.rag_store, "add_tag_snapshot",
                        lambda *_a, **_k: {"id": "s1", "tags": ["1girl"]})

    out = asset_library.gbc_tag_asset(
        "a1", "home", runtime=GbcRuntime(exe="gbc.exe", sam3_dir="s", embed_dir="e"),
        vlm_base_url="http://v", vlm_model="m", vlm_api_key="", cfg=EmbedConfig())
    assert out["ok"] is True
    assert "视觉调用失败" in str(out["warning"]) and "可能不完整" in str(out["warning"])
    assert fault in str(out["warning"])
    assert saved["engine"]["vlm_faults"] == [fault]


def test_gbc_tag_asset_empty_run_keeps_existing_graph(monkeypatch: pytest.MonkeyPatch) -> None:
    """空跑不得覆盖好数据（2026-11-18 真机：gemma4 thinking 烧光 512 预算 ⇒ 0 实体"成功"
    ⇒ 把有实体有布局的旧场景图整行清掉）。本轮 0 实体而存档已有实体 ⇒ 502、不写任何东西。"""
    from app.services import asset_library, gbc_store, tagger_registry, thumbnail_store, tipo_captioner
    from app.services.rag_backend import EmbedConfig

    monkeypatch.setattr(tipo_captioner, "generate_caption", lambda *_a, **_k: "")
    spec = tagger_registry.TaggerSpec("wd14", "WD14", Path("models"))
    monkeypatch.setattr(tagger_registry, "resolve", lambda _id: spec)
    monkeypatch.setattr("app.services.wd14_tagger.model_available", lambda _dir: True)
    monkeypatch.setattr(tagger_registry, "predict",
                        lambda *_a, **_k: [("1girl", 0.98), ("swimsuit", 0.81)])
    _asset_row()
    monkeypatch.setattr(thumbnail_store, "local_path_of_url", lambda _url: Path("a.png"))
    monkeypatch.setattr(gbc_tagger, "run_one", lambda **_kw: {
        "img_size": [100, 100], "detail_caption": "x", "_elapsed_s": 1.0,
        "vertices": [{"vertex_id": "", "label": "image",
                      "bbox": {"left": 0.0, "top": 0.0, "right": 1.0, "bottom": 1.0},
                      "descs": [{"text": "root"}]}]})
    prior_graph = {"img_size": [100, 100], "vertices": [
        {"vertex_id": "girl", "label": "entity",
         "bbox": {"left": 0.1, "top": 0.1, "right": 0.9, "bottom": 0.9},
         "descs": [{"text": "a girl"}]}]}
    monkeypatch.setattr(gbc_store, "get", lambda _id: {"graph": prior_graph, "engine": {}})
    saved: list = []
    monkeypatch.setattr("app.services.gbc_store.save",
                        lambda *_a, **_k: saved.append(_k))
    snaps: list = []
    monkeypatch.setattr(asset_library.rag_store, "add_tag_snapshot",
                        lambda *_a, **_k: snaps.append(_k))

    with pytest.raises(gbc_tagger.GbcFailed, match="已保留原有场景图与官方布局"):
        asset_library.gbc_tag_asset(
            "a1", "home", runtime=GbcRuntime(exe="gbc.exe", sam3_dir="s", embed_dir="e"),
            vlm_base_url="http://v", vlm_model="m", vlm_api_key="", cfg=EmbedConfig())
    assert saved == [] and snaps == []   # 旧场景图与标签快照都不被动


def test_gbc_tag_asset_empty_run_first_time_still_saves(monkeypatch: pytest.MonkeyPatch) -> None:
    """没有旧场景图时 0 实体维持成功（历史行为，手册「描述质量问题」），否则新图永远起不来。"""
    from app.services import asset_library, gbc_store, tagger_registry, thumbnail_store, tipo_captioner
    from app.services.rag_backend import EmbedConfig

    monkeypatch.setattr(tipo_captioner, "generate_caption", lambda *_a, **_k: "")
    spec = tagger_registry.TaggerSpec("wd14", "WD14", Path("models"))
    monkeypatch.setattr(tagger_registry, "resolve", lambda _id: spec)
    monkeypatch.setattr("app.services.wd14_tagger.model_available", lambda _dir: True)
    monkeypatch.setattr(tagger_registry, "predict", lambda *_a, **_k: [("1girl", 0.98)])
    _asset_row()
    monkeypatch.setattr(thumbnail_store, "local_path_of_url", lambda _url: Path("a.png"))
    monkeypatch.setattr(gbc_tagger, "run_one", lambda **_kw: {
        "img_size": [100, 100], "detail_caption": "x", "_elapsed_s": 1.0,
        "vertices": [{"vertex_id": "", "label": "image",
                      "bbox": {"left": 0.0, "top": 0.0, "right": 1.0, "bottom": 1.0},
                      "descs": [{"text": "root"}]}]})
    monkeypatch.setattr(gbc_store, "get", lambda _id: None)   # 从没跑过 GBC
    saved: dict = {}
    monkeypatch.setattr("app.services.gbc_store.save",
                        lambda _id, _repo, **kw: saved.update(kw))
    monkeypatch.setattr(asset_library.rag_store, "add_tag_snapshot",
                        lambda *_a, **_k: {"id": "s1", "tags": ["1girl"]})

    out = asset_library.gbc_tag_asset(
        "a1", "home", runtime=GbcRuntime(exe="gbc.exe", sam3_dir="s", embed_dir="e"),
        vlm_base_url="http://v", vlm_model="m", vlm_api_key="", cfg=EmbedConfig())
    assert saved["graph"]["vertices"] and saved["engine"]["tagger"] == "wd14"
    assert out["ok"] is True


def test_canvas_from_tags_person_count() -> None:
    """人数标签是 canvas 判定的唯一真源：`1girl, 1boy`＝双人 ⇒ multi（2026-11-18 实测双人图被判单人）。"""
    f = gbc_tagger.canvas_from_tags
    assert f(["1girl", "1boy", "hetero"]) == "multi"
    assert f(["1girl"]) == "single"
    assert f(["1boy"]) == "single"
    assert f(["2girls"]) == "multi"
    assert f(["multiple_boys"]) == "multi"
    assert f(["4+girls", "1boy"]) == "multi"
    assert f(["1girl (cosplay)"]) == "single"      # 括号限定词剥掉再判
    assert f(["1girls", "2boys"]) == "multi"       # 复数形式
    assert f(["solo", "outdoors"]) == "single"     # 无人数字段 ⇒ 保守 single
    assert f([]) == "single" and f(None) == "single"


def test_to_moss_canvas_follows_tags() -> None:
    graph = {"img_size": [100, 100], "detail_caption": "x", "vertices": []}
    assert gbc_tagger.to_moss(graph, tags=["1girl", "1boy"])["summary"]["canvas"] == "multi"
    assert gbc_tagger.to_moss(graph, tags=["1girl"])["summary"]["canvas"] == "single"
    assert gbc_tagger.to_moss(graph)["summary"]["canvas"] == "single"   # 未传标签维持 single
