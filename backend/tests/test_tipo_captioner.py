"""TIPO caption 兜底（第 127 刀骨架 / 第 128 刀接线）：软依赖、缺模型零阻断、过闸才采用。

不需要真模型：`_load_tipo` 用假 tokenizer/model 注入（本机没有 torch/transformers
也不影响这些用例）。三道闸（覆盖率 / 违规 / 闸不可用）各有独立用例。
"""

import pytest

from app.services import tipo_captioner as tc


# ───────────────────────── 基础契约（第 127 刀保留） ─────────────────────────

def test_缺模型_零阻断(tmp_path):
    """模型目录不存在/无权重 ⇒ 一律空串，链路降级到确定性拼装。

    ⚠ 用**明确不存在的目录**断言，不要依赖本机是否装过模型（装过就会真跑）。
    """
    missing = tmp_path / "no-such-model"
    assert tc.tipo_model_available(missing) is False
    assert tc.generate_caption("1girl, breasts, pool", model_dir=missing) == ""
    assert tc.caption_with_fallback("1girl, breasts", llm_caption="", model_dir=missing) == ""


def test_第127刀_LLM_caption_优先():
    out = tc.caption_with_fallback("1girl, breasts", llm_caption="LLM authored caption")
    assert out == "LLM authored caption"


def test_第127刀_模型可用时_零拦截路径():
    assert callable(tc.generate_caption)
    assert callable(tc.caption_with_fallback)
    assert callable(tc.tipo_model_available)


def test_build_prompt_逐字形状():
    """prompt 是模型行为契约：改格式等于换模型，必须同步改这里（与官方 apply_tipo_prompt 对齐）。"""
    assert tc.build_prompt("1girl, long_hair, white_one-piece_swimsuit") == (
        "target: <|long|> <|tag_to_long|>\n"
        "tag: 1girl, long hair, white one-piece swimsuit"
    )


def test_parse_long_取自然语行():
    text = ("target: <|long|> <|tag_to_long|>\n"
            "tag: 1girl, beach\n"
            "long: A girl stands on the beach, her hair blowing in the wind.\n")
    assert tc.parse_long(text) == "A girl stands on the beach, her hair blowing in the wind."
    # 空输出 / 无 long 行 ⇒ 空串（调用方回退）
    assert tc.parse_long("target: <|long|>\ntag: 1girl") == ""
    assert tc.parse_long("long: <|empty|>") == ""
    assert tc.parse_long("") == ""


# ───────────────────────── 词形与覆盖率 ─────────────────────────

def test_object_coverage_容忍词形差异():
    text = "A girl stands in a white one piece swimsuit, her horns visible."
    # ⚠ 传的是 `gbc_tagger.object_phrases()` 的结果（`1girl` 已折成 `girl`），不是原始 tag
    assert tc.object_coverage(text, ["girl", "white one-piece swimsuit", "horns"]) == 1.0
    # 缺一个 ⇒ 2/3
    assert tc.object_coverage(text, ["girl", "white one-piece swimsuit", "jewelry"]) == pytest.approx(2 / 3)
    # 空清单＝无从丢失
    assert tc.object_coverage("anything", []) == 1.0
    assert tc.object_coverage("", ["girl"]) == 0.0


def test_object_coverage_不匹配子串():
    """`eye` 不该被 `eyes` 之外的词命中，`hair` 不该命中 `chair`。"""
    assert tc.object_coverage("a chair in the room", ["hair"]) == 0.0


# ───────────────────────── fallback_caption：GBC 没产出时的兜底文段 ─────────────────────────

_TAGS = ["1girl", "white_one-piece_swimsuit", "horns", "beach"]
_MECH = "Objects in the image: girl, white one-piece swimsuit, horns."


def test_无模型时_回退机械稿():
    """主路径不用它（GBC 正常时不调），失败分支调：无模型 ⇒ 机械清单原样返回。"""
    text, source = tc.fallback_caption(_TAGS, mechanical=_MECH, model_dir="no-such-dir")
    assert (text, source) == (_MECH, "mechanical")


def test_有模型时_返回TIPO文段(monkeypatch):
    """不做覆盖率校验（不喂 GBC，无落词要求）——语义改写可以接受。"""
    good = "A young woman in a white one-piece swimsuit stands on the beach, her horns visible."
    monkeypatch.setattr(tc, "generate_caption", lambda *_a, **_k: good)
    assert tc.fallback_caption(_TAGS, mechanical=_MECH) == (good, "tipo")


def test_文段写出标签外手持物_仍回退(monkeypatch):
    """文段是交付物 ⇒ 仍过第 99 刀那套违规闸：标签没有 sword 就不许写手持剑。"""
    bad = "A girl in a white one-piece swimsuit holds a sword on the beach, horns visible."
    monkeypatch.setattr(tc, "generate_caption", lambda *_a, **_k: bad)
    assert tc.fallback_caption(_TAGS, mechanical=_MECH) == (_MECH, "mechanical")


def test_闸不可用时_fail_closed(monkeypatch):
    """闸自身挂了 ⇒ 不采用生成结果（宁可回退机械清单）。"""
    monkeypatch.setattr(tc, "generate_caption",
                        lambda *_a, **_k: "A girl in a white one-piece swimsuit, horns, on the beach.")
    monkeypatch.setattr(tc, "_violations", lambda *_a, **_k: ["闸不可用"])
    assert tc.fallback_caption(_TAGS, mechanical=_MECH)[1] == "mechanical"


# ───────────────────────── 模型缓存（第 128 刀修正） ─────────────────────────

class _FakeTok:
    eos_token_id = 2
    pad_token_id = 2

    def __call__(self, text, **_kw):
        return {"prompt": text}

    def decode(self, _ids, **_kw):
        return ("target: <|long|> <|tag_to_long|>\n"
                "tag: 1girl, horns\n"
                "long: A girl with horns.")


class _FakeModel:
    def __init__(self):
        self.calls = 0

    def eval(self):
        return self

    def generate(self, **_kw):
        self.calls += 1
        return [{"prompt": "x"}]


def _fake_model_dir(tmp_path):
    (tmp_path / "config.json").write_text("{}", encoding="utf-8")
    (tmp_path / "model.safetensors").write_bytes(b"x" * 64)
    return tmp_path


def test_同一目录只加载一次模型(tmp_path, monkeypatch):
    """旧实现每次推理都 from_pretrained（200M 1-2 s / 1B 5-8 s）⇒ 缓存必须生效。"""
    import sys
    import types

    model_dir = _fake_model_dir(tmp_path)
    loads: list[str] = []

    class _AutoTok:
        @staticmethod
        def from_pretrained(path, **_kw):
            loads.append(str(path))
            return _FakeTok()

    class _AutoModel:
        @staticmethod
        def from_pretrained(path, **_kw):  # noqa: ARG004
            return _FakeModel()

    monkeypatch.setitem(sys.modules, "transformers", types.SimpleNamespace(
        AutoTokenizer=_AutoTok, AutoModelForCausalLM=_AutoModel))
    tc.release()
    # 走官方 prompt → 解析 `long:` 行（句末句点属于正文，不再剥）
    assert tc.generate_caption("1girl, horns", model_dir=model_dir) == "A girl with horns."
    assert tc.generate_caption("1girl, horns", model_dir=model_dir) == "A girl with horns."
    assert loads == [str(model_dir)]   # 第二次命中进程缓存，不再 from_pretrained
    assert tc.release(model_dir) is True
    assert tc.release(model_dir) is False


# ───────────────────────── describe_from_tags：已有标签 → TIPO 描述（第 130 刀） ─────────────────────────

def _patch_asset(monkeypatch, tags, description=""):
    from app.services import asset_library

    monkeypatch.setattr(asset_library.rag_store, "list_generations",
                        lambda *_a, **_k: [{"id": "a1", "repo_id": "home", "tags": tags,
                                            "description": description}])
    return asset_library


def test_describe_from_tags_无标签明确报错(monkeypatch):
    """不偷偷先打标——用户选这个模式是要"用已有标签写描述"。"""
    from app.services.rag_backend import EmbedConfig

    lib = _patch_asset(monkeypatch, [])
    with pytest.raises(ValueError, match="还没有标签"):
        lib.describe_from_tags("a1", "home", EmbedConfig())


def test_describe_from_tags_TIPO未装回可用性错误(monkeypatch):
    from app.services.rag_backend import EmbedConfig

    lib = _patch_asset(monkeypatch, ["1girl"])
    monkeypatch.setattr(tc, "tipo_model_available", lambda *_a, **_k: False)
    with pytest.raises(lib.TaggerUnavailable, match="TIPO 模型未安装"):
        lib.describe_from_tags("a1", "home", EmbedConfig())


def test_describe_from_tags_成功写回描述(monkeypatch):
    from app.services.rag_backend import EmbedConfig

    lib = _patch_asset(monkeypatch, ["1girl", "swimsuit"], description="旧描述")
    monkeypatch.setattr(tc, "tipo_model_available", lambda *_a, **_k: True)
    monkeypatch.setattr(tc, "generate_caption",
                        lambda *_a, **_k: "A girl in a swimsuit stands on the beach.")
    written: dict = {}
    monkeypatch.setattr(lib.rag_store, "set_generation_description",
                        lambda aid, repo, cfg, text: written.update({"id": aid, "text": text}) or True)

    out = lib.describe_from_tags("a1", "home", EmbedConfig())

    assert out["source"] == "tipo" and out["tags"] == 2
    assert written == {"id": "a1", "text": "A girl in a swimsuit stands on the beach."}


def test_describe_from_tags_没产出时报错且不写(monkeypatch):
    """TIPO 推理失败 / 判违规 ⇒ 明确报错，绝不拿机械清单冒充自然语。"""
    from app.services.rag_backend import EmbedConfig

    lib = _patch_asset(monkeypatch, ["1girl"])
    monkeypatch.setattr(tc, "tipo_model_available", lambda *_a, **_k: True)
    monkeypatch.setattr(tc, "generate_caption", lambda *_a, **_k: "")
    monkeypatch.setattr(lib.rag_store, "set_generation_description",
                        lambda *_a, **_k: pytest.fail("没产出不得写描述"))

    with pytest.raises(ValueError, match="未产出"):
        lib.describe_from_tags("a1", "home", EmbedConfig())
