"""PixAI Tagger v1.0 反推打标：service 单测（与 wd14 并肩的第二家族）。

用 onnx 包造最小可推理模型（ReduceMean→Flatten→Gemm，输出＝B＋W·输入通道均值），
全链真跑 onnxruntime（CPU）：锁六件事——
1. 预处理形状/值域：**NCHW 1008²、等比缩放 + 黑边 pad**（-1 是黑，不是白）、值域 [-1,1]；
2. 输出自动判定 logits（值域越界就 sigmoid）——社区 ONNX 有的含 sigmoid 有的不含；
3. 按类阈值：general 0.17 / style 0.15 / character 0.27，rating 默认剔除；
4. 模型文件优先级与 tagger.json 的 model_file 覆盖；
5. model_available 宽容、加载层硬校验、release 卸载；
6. 注册表按 family 分派 + 家族名解析 + 种子门槛。
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import onnx
import pytest
from onnx import TensorProto, helper
from PIL import Image

from app.services import pixai_tagger, tagger_registry

# 6 个标签：3 general(0) + 1 style(1) + 1 character(4) + 1 rating(9)
# ⚠ PixAI 的 category 是 Danbooru 语义（0 general / 1 style / 3 copyright / 4 character /
#   5 meta / 9 rating），**没有** WD14 那个占位行 ⇒ 行序即输出维序。
_TAGS = [("1girl", 0), ("solo", 0), ("long_hair", 0), ("watercolor", 1),
         ("hatsune_miku", 4), ("rating:s", 9)]
_N = len(_TAGS)


def _make_mini_onnx(path: Path, bias: list[float]) -> None:
    """造最小 tagger：logits = B + W·mean(input)（W 每通道只加前三个 general 标签）。"""
    w = np.zeros((3, _N), dtype=np.float32)
    w[0, 0] = 0.5
    w[1, 1] = 0.5
    w[2, 2] = 0.5
    b = np.array(bias, dtype=np.float32)
    nodes = [
        helper.make_node("ReduceMean", ["input"], ["gap"], axes=[2, 3], keepdims=1),
        helper.make_node("Flatten", ["gap"], ["flat"], axis=1),
        helper.make_node("Gemm", ["flat", "W", "B"], ["prediction"]),
    ]
    graph = helper.make_graph(
        nodes, "mini-pixai",
        [helper.make_tensor_value_info("input", TensorProto.FLOAT, [1, 3, 1008, 1008])],
        [helper.make_tensor_value_info("prediction", TensorProto.FLOAT, [1, _N])],
        [
            helper.make_tensor("W", TensorProto.FLOAT, [3, _N], w.tobytes(), raw=True),
            helper.make_tensor("B", TensorProto.FLOAT, [_N], b.tobytes(), raw=True),
        ],
    )
    model = helper.make_model(graph, opset_imports=[helper.make_opsetid("", 13)])
    model.ir_version = 9  # onnx 1.23 默认 IR 14 超出 onnxruntime 1.28 支持（max 13）
    onnx.checker.check_model(model)
    path.parent.mkdir(parents=True, exist_ok=True)
    onnx.save(model, str(path))


def _write_tags_csv(path: Path) -> None:
    lines = ["tag_id,name,category,count"]
    lines += [f"{i},{name},{cat},0" for i, (name, cat) in enumerate(_TAGS)]
    path.write_text("\n".join(lines), encoding="utf-8")


def _install(tmp_path: Path, bias: list[float], name: str = "model.onnx") -> Path:
    _make_mini_onnx(tmp_path / name, bias)
    _write_tags_csv(tmp_path / "selected_tags.csv")
    return tmp_path


def _make_image(path: Path, color: tuple[int, int, int], size=(600, 300)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, color).save(path, format="PNG")
    return path


@pytest.fixture()
def model(tmp_path, monkeypatch):
    # 偏置取 logits（1girl 高、solo 中、long_hair 低、watercolor 过线、character 不过线）
    _install(tmp_path, [3.0, 0.8, -3.0, 1.0, -3.0, 3.0])
    monkeypatch.setattr(pixai_tagger, "MODEL_DIR", tmp_path)
    pixai_tagger.release()
    yield tmp_path
    pixai_tagger.release()


# ===== 预处理 =====

def test_preprocess_is_nchw_1008_and_black_padded(tmp_path):
    """非方图 ⇒ 等比缩放后**黑边** pad：pad 区必须是 -1（黑），不是 WD14 的白 +1。"""
    src = _make_image(tmp_path / "wide.png", (255, 255, 255), size=(600, 300))
    batch = pixai_tagger._preprocess(src)
    assert batch.shape == (1, 3, 1008, 1008)
    assert batch.dtype.name == "float32"
    assert float(batch.min()) >= -1.0 and float(batch.max()) <= 1.0
    # 600×300 ⇒ 缩放后 1008×504，上下各 pad (1008-504)//2=252 行黑边
    assert np.allclose(batch[0, :, 0, :], -1.0)
    assert np.allclose(batch[0, :, 251, :], -1.0)
    assert np.allclose(batch[0, :, 504, :], 1.0)   # 白：255 → 1.0
    # 通道序是 RGB（三通道相同，换成别的图才验得出；这里只锁 NCHW 布局与值域）
    assert batch[0, 0].shape == (1008, 1008)


def test_preprocess_flat_alpha_on_white(tmp_path):
    """非 RGB（含透明）：官方处理器先铺白底再转，透明区不是黑边。"""
    src = tmp_path / "alpha.png"
    src.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGBA", (256, 256), (255, 255, 255, 0)).save(src, format="PNG")
    batch = pixai_tagger._preprocess(src, input_size=64)
    assert batch.shape == (1, 3, 64, 64)
    assert np.allclose(batch, 1.0)  # 全透明 ⇒ 铺白 ⇒ 1.0


# ===== 推理 =====

def test_predict_applies_sigmoid_when_graph_outputs_logits(model):
    src = _make_image(Path(model) / "a.png", (200, 100, 50))
    scored = dict(pixai_tagger.predict(src))
    # bias 是 logits：sigmoid(3.0)=0.953 ⇒ 概率域，绝不是 3.0
    assert 0.94 < scored["1girl"] < 0.97
    assert 0.0 <= min(scored.values()) and max(scored.values()) <= 1.0


def test_predict_category_thresholds_and_rating_exclusion(model):
    src = _make_image(Path(model) / "b.png", (10, 10, 10))
    names = [n for n, _s in pixai_tagger.predict(src)]
    assert "1girl" in names and "watercolor" in names       # general 0.17 / style 0.15
    assert "long_hair" not in names                          # sigmoid(-3)=0.047 不过线
    assert "hatsune_miku" not in names                       # sigmoid(-3)=0.047 < character 0.27
    assert "rating:s" not in names                           # rating 默认剔除
    scored = dict(pixai_tagger.predict(src, include_rating=True))
    assert "rating:s" in scored                              # include_rating 才保留
    # 按分降序
    ordered = pixai_tagger.predict(src)
    assert [s for _n, s in ordered] == sorted([s for _n, s in ordered], reverse=True)


def test_predict_threshold_overrides_follow_spec(model):
    """注册表按 spec.thresholds 传类阈值：把 general 抬到 0.99 ⇒ 只剩最确定那个。"""
    src = _make_image(Path(model) / "c.png", (10, 10, 10))
    names = [n for n, _s in pixai_tagger.predict(
        src, thresholds={0: 0.99, 1: 0.99, 4: 0.99, 9: 0.99})]
    assert names == []


def test_manifest_sigmoid_overrides_auto_detection(model):
    """清单里写 sigmoid=false ⇒ 值域越界也按概率直用（给「无 sigmoid 但输出恰好落在 0–1」的导出兜底）。"""
    src = _make_image(Path(model) / "f.png", (10, 10, 10))
    # 默认（自动）判定为 logits ⇒ sigmoid（落在概率域）
    hi = dict(pixai_tagger.predict(src))
    assert 0.9 < hi["1girl"] < 1.0
    (Path(model) / "tagger.json").write_text(json.dumps({"sigmoid": False}), encoding="utf-8")
    pixai_tagger._manifest_cache.clear()
    pixai_tagger.release()
    raw = dict(pixai_tagger.predict(src))
    assert raw["1girl"] > 2.0  # 原样当概率下发（不再过 sigmoid）


def test_as_probabilities_detects_range():
    probs = np.array([0.9, 0.1, 0.5], dtype=np.float32)
    assert np.allclose(pixai_tagger._as_probabilities(probs, None), probs)
    logits = np.array([2.0, -1.0, 0.0], dtype=np.float32)
    out = pixai_tagger._as_probabilities(logits, None)
    assert np.allclose(out, 1 / (1 + np.exp(-logits)), atol=1e-6)


# ===== 模型装配 =====

def test_model_available_lenient_and_load_layer_is_hard_gate(tmp_path, monkeypatch):
    monkeypatch.setattr(pixai_tagger, "MODEL_DIR", tmp_path / "empty")
    assert pixai_tagger.model_available() is False
    (tmp_path / "zero").mkdir()
    (tmp_path / "zero" / "model.onnx").write_bytes(b"")
    (tmp_path / "zero" / "selected_tags.csv").write_bytes(b"")
    monkeypatch.setattr(pixai_tagger, "MODEL_DIR", tmp_path / "zero")
    assert pixai_tagger.model_available() is False
    (tmp_path / "lfs").mkdir()
    (tmp_path / "lfs" / "model.onnx").write_bytes(
        b"version https://git-lfs.github.com/spec/v1\noid sha256:abc\nsize 548285507\n")
    _write_tags_csv(tmp_path / "lfs" / "selected_tags.csv")
    monkeypatch.setattr(pixai_tagger, "MODEL_DIR", tmp_path / "lfs")
    assert pixai_tagger.model_available() is True   # 宽容放过（大小猜不准）
    pixai_tagger.release()
    with pytest.raises(RuntimeError, match="下载不完整或损坏"):
        pixai_tagger._load_session()
    _install(tmp_path / "ok", [0.0] * _N)
    monkeypatch.setattr(pixai_tagger, "MODEL_DIR", tmp_path / "ok")
    assert pixai_tagger.model_available() is True


def test_model_file_priority_and_manifest_override(tmp_path, monkeypatch):
    """同目录多精度：默认 int8 优先；tagger.json 的 model_file 可指定。"""
    _write_tags_csv(tmp_path / "selected_tags.csv")
    (tmp_path / "model_int8.onnx").write_bytes(b"x" * 100)
    (tmp_path / "model_fp16.onnx").write_bytes(b"x" * 100)
    assert pixai_tagger.model_path(tmp_path).name == "model_int8.onnx"
    (tmp_path / "tagger.json").write_text(
        json.dumps({"model_file": "model_fp16.onnx"}), encoding="utf-8")
    pixai_tagger._manifest_cache.clear()
    assert pixai_tagger.model_path(tmp_path).name == "model_fp16.onnx"


def test_release_reports_previous_state(model):
    src = _make_image(Path(model) / "d.png", (0, 0, 0))
    pixai_tagger.predict(src)
    assert pixai_tagger.release() is True
    assert pixai_tagger.release() is False


# ===== 注册表 =====

def test_registry_lists_pixai_family():
    items = {t["id"]: t for t in tagger_registry.list_taggers()}
    assert "pixai-tagger-v1" in items
    assert items["pixai-tagger-v1"]["family"] == "pixai"
    assert items["pixai-tagger-v1"]["available"] is bool(
        pixai_tagger.model_available(tagger_registry.resolve("pixai-tagger-v1").dir))


def test_registry_resolves_family_alias():
    assert tagger_registry.resolve("pixai").family == "pixai"
    assert tagger_registry.resolve("wd14").family == "wd14"
    assert tagger_registry.resolve("").id == tagger_registry.DEFAULT_ID


def test_registry_install_hint_names_source_and_files():
    """503 文案要能直接照着装：点出 HF 仓库与要放的两种文件。"""
    from types import SimpleNamespace

    assert "Mexes/pixai-tagger-v1.0-onnx" in tagger_registry.install_hint(
        tagger_registry.resolve("pixai"))
    assert "SmilingWolf" in tagger_registry.install_hint(tagger_registry.resolve("wd14"))
    assert tagger_registry.install_hint(SimpleNamespace(family="nope")) == ""


def test_registry_seed_threshold_follows_family():
    """GBC 种子门槛按家族走：PixAI 0.17 / WD14 0.35（两家概率标定不同）。"""
    assert tagger_registry.seed_threshold(tagger_registry.resolve("pixai")) == pytest.approx(0.17)
    assert tagger_registry.seed_threshold(tagger_registry.resolve("wd14")) == pytest.approx(0.35)


def test_registry_predict_dispatches_to_pixai_engine(monkeypatch):
    calls: dict = {}

    def fake_predict(image_path, **kw):  # noqa: ARG001
        calls.update(kw)
        return [("a", 0.9)]

    monkeypatch.setattr(pixai_tagger, "predict", fake_predict)
    out = tagger_registry.predict("pixai", Path("x.png"), limit=3)
    spec = tagger_registry.resolve("pixai")
    assert calls["model_dir"] == spec.dir
    assert calls["input_size"] == 1008
    assert calls["layout"] == "NCHW"
    assert calls["thresholds"][3] == pytest.approx(0.24)
    assert out == [("a", 0.9)]


def test_registry_categories_filter_keeps_objects_only(tmp_path, monkeypatch):
    """GBC 只要 general 桶：character/style 即使过阈值也不得进种子描述。"""
    import dataclasses

    other = tmp_path / "char-model"
    _install(other, [3.0, 0.8, -3.0, 1.0, 2.0, 3.0])  # 让 character 也过线
    pixai_tagger.release()
    base = tagger_registry.resolve("pixai")
    monkeypatch.setattr(tagger_registry, "resolve", lambda _id: dataclasses.replace(base, dir=other))
    src = _make_image(tmp_path / "e.png", (30, 30, 30))
    full = [n for n, _s in tagger_registry.predict("pixai", src)]
    assert "watercolor" in full and "hatsune_miku" in full
    objects = [n for n, _s in tagger_registry.predict("pixai", src, categories=(0,))]
    assert objects == ["1girl", "solo"]
