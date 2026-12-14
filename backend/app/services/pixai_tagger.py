"""PixAI Tagger v1.0 反推打标引擎（与 `wd14_tagger` 同签名的第二家族，2026-11-14）。

定位：本地打标链的**第二主力**，与 WD14 并肩（用户定案：pixAI 标签 → GBC 识别构图 →
本地/云端模型出提示词）。和 WD14 一样只吃「模型目录」：`model.onnx` + `selected_tags.csv`，
输出同样是 Danbooru 体系标签 ⇒ `set_doc_tags` / 标签统计 / 搜索 / 向量索引零改动复用。

与 WD14 的三处**实质差异**（照抄 wd14 预处理会全盘失准，勿混用）：
1. **输入 1008×1008，RGB，NCHW**（WD14 是 448 的 NHWC）；先按短边等比缩放到 1008、
   **黑边（0）补成正方形**，再 `/255` 后 `(x-0.5)/0.5` 归一化（WD14 是白边 pad + 0–255 BGR）。
   依据官方 `tagger_pipeline.RescalePadProcessor`（`rescale_factor=1/255`、mean/std=0.5）。
2. **词表 30,877 行、六类**：`tags_split` 顺序 general→character→copyright→style→meta→rating，
   但 CSV 的 `category` 走 Danbooru 语义（0 general / 1 style / 3 copyright / 4 character /
   5 meta / 9 rating），阈值按类给（general .17 / style .15 / copyright .24 / character .27 /
   meta .17 / rating .41，官方 model card 的 per-category 最优阈值）。
3. **sigmoid 可能在图内也可能不在**（社区 ONNX 两种都有）：默认按输出值域自动判定
   （出现 <0 或 >1 ⇒ 视为 logits 就地 sigmoid），`tagger.json` 的 `"sigmoid"` 可显式覆盖。

推理成本：486 M 参数、1008² 输入，CPU 单图 **十几秒**（int8 + 16 线程实测 17 s，
fp32 更慢且加载峰值内存 ~9 GB）。所以本引擎**只做单张/少量**，别当批量流水线主力；
线程数默认取 CPU 核数一半（跑满全部核反而更慢，且会和后端其它请求抢核）。

模型文件选取顺序（同目录可同时放多精度）：`model.onnx` → `model_int8.onnx` →
`model_fp32.onnx` → `model_fp16.onnx`；`tagger.json` 的 `"model_file"` 可指定其一。
⚠ fp16 在 CPU 上比 fp32 更慢（无原生半精度算术），只建议给 DirectML/CUDA。
"""
from __future__ import annotations

import csv
import json
import logging
import os
import threading
from pathlib import Path

from app.config import DATA_DIR

_log = logging.getLogger("uvicorn.error")

MODEL_DIR = DATA_DIR / "models" / "pixai-tagger"
INPUT_SIZE = 1008
#: 官方 model card 的 per-category 最优阈值（按全词表 macro-F1 搜出来的）。
#: category 语义见模块 docstring：0 general / 1 style / 3 copyright / 4 character / 5 meta / 9 rating。
_THRESHOLDS = {0: 0.17, 1: 0.15, 3: 0.24, 4: 0.27, 5: 0.17, 9: 0.41}
_DEFAULT_THRESHOLD = 0.17
_RATING_CATEGORY = 9
#: 同目录多精度时的默认优先级（int8 优先：CPU 上最快、内存最省）
_MODEL_FILES = ("model.onnx", "model_int8.onnx", "model_fp32.onnx", "model_fp16.onnx")

_lock = threading.Lock()
_sessions: dict[str, object] = {}
_tags_cache: dict[str, list[tuple[str, int]]] = {}
_manifest_cache: dict[str, dict] = {}


def _dir(model_dir: Path | str | None) -> Path:
    return Path(model_dir) if model_dir else MODEL_DIR


def model_dir() -> Path:
    return MODEL_DIR


def _manifest(model_dir: Path | str | None) -> dict:
    """读目录里的 `tagger.json`（可选）：`model_file` / `sigmoid` / `threads`。坏了不影响推理。"""
    d = _dir(model_dir)
    key = str(d)
    cached = _manifest_cache.get(key)
    if cached is not None:
        return cached
    data: dict = {}
    path = d / "tagger.json"
    if path.is_file():
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                data = raw
        except Exception as exc:  # noqa: BLE001 清单坏了退回默认，不挡打标
            _log.warning("pixai tagger.json 解析失败 %s: %s", path, exc)
    _manifest_cache[key] = data
    return data


def model_path(model_dir: Path | str | None = None) -> Path:
    d = _dir(model_dir)
    want = str(_manifest(d).get("model_file") or "").strip()
    if want:
        return d / want
    for name in _MODEL_FILES:
        candidate = d / name
        if candidate.is_file():
            return candidate
    return d / _MODEL_FILES[0]


def model_available(model_dir: Path | str | None = None) -> bool:
    """模型文件与词表都在且非空（宽容校验，完整性由加载层判）。"""
    d = _dir(model_dir)
    onnx = model_path(d)
    tags = d / "selected_tags.csv"
    return (onnx.is_file() and onnx.stat().st_size > 64
            and tags.is_file() and tags.stat().st_size > 8)


def _threads(model_dir: Path | str | None) -> int:
    """推理线程数：默认核数一半（跑满反而慢，且要给后端其它请求留核）。"""
    raw = _manifest(model_dir).get("threads")
    try:
        if raw is not None:
            return max(1, int(raw))
    except (TypeError, ValueError):
        pass
    return max(4, min(16, (os.cpu_count() or 8) // 2))


def _load_session(model_dir: Path | str | None = None):
    """延迟加载推理 session（CPU provider，按模型文件路径缓存）；坏文件转可读错误。"""
    path = model_path(model_dir)
    key = str(path)
    with _lock:
        sess = _sessions.get(key)
        if sess is not None:
            return sess
        if not model_available(model_dir):
            raise RuntimeError(
                "PixAI Tagger 模型未安装：请把 model.onnx 与 selected_tags.csv 放到 "
                f"{_dir(model_dir)}（HF: pixai-labs/pixai-tagger-v1.0 的 ONNX 转换）"
            )
        import onnxruntime

        opts = onnxruntime.SessionOptions()
        opts.log_severity_level = 3
        opts.intra_op_num_threads = _threads(model_dir)
        opts.inter_op_num_threads = 1
        try:
            sess = onnxruntime.InferenceSession(
                str(path), opts, providers=["CPUExecutionProvider"])
        except Exception as exc:  # noqa: BLE001 残缺/损坏/未下完的 onnx 转可读错误
            raise RuntimeError(
                f"PixAI Tagger 模型加载失败（文件可能下载不完整或损坏，请重新下载）：{exc}"
            ) from exc
        _sessions[key] = sess
        return sess


def _load_tags(model_dir: Path | str | None = None) -> list[tuple[str, int]]:
    """解析 selected_tags.csv → [(name, category)]，**按 tag_id 排序**与输出维度对齐。

    该 CSV 比 WD14 多一列 `count`（`tag_id,name,category,count`），也没有 WD14 那种
    占位行；category 缺列时按 general(0) 处理。按 tag_id 排序是为了不依赖文件行序
    （模型输出第 N 维就是 tag_id=N）。
    """
    d = _dir(model_dir)
    key = str(d)
    cached = _tags_cache.get(key)
    if cached is not None:
        return cached
    rows: list[tuple[int, str, int]] = []
    with (d / "selected_tags.csv").open(newline="", encoding="utf-8") as f:
        for row in csv.reader(f):
            if len(row) < 2 or not row[0].strip().isdigit():
                continue  # 表头/空行/脏行
            name = row[1].strip()
            if not name:
                continue
            category = int(row[2]) if len(row) >= 3 and row[2].strip().lstrip("-").isdigit() else 0
            rows.append((int(row[0].strip()), name, category))
    if not rows:
        raise RuntimeError("selected_tags.csv 无有效标签行")
    rows.sort(key=lambda item: item[0])
    out = [(name, category) for _tid, name, category in rows]
    _tags_cache[key] = out
    return out


def _preprocess(image_path: Path, input_size: int = INPUT_SIZE, layout: str = "NCHW"):
    """图片 → [1,3,N,N] 或 [1,N,N,3] float32（等比缩放 → 黑边 pad → /255 → mean/std 0.5）。"""
    import numpy as np
    from PIL import Image, ImageOps
    from app.services import image_guard  # noqa: F401 — 解码像素上限属主

    with Image.open(image_path) as opened:
        img = ImageOps.exif_transpose(opened)
        if img.mode != "RGB":  # 官方处理器：非 RGB 一律先铺白底再转（透明区不留黑）
            rgba = img.convert("RGBA")
            canvas = Image.new("RGBA", rgba.size, (255, 255, 255))
            canvas.alpha_composite(rgba)
            img = canvas.convert("RGB")
        w, h = img.size
        if w != input_size or h != input_size:
            ratio = min(input_size / h, input_size / w)
            new_w, new_h = int(w * ratio), int(h * ratio)
            img = img.resize((new_w, new_h), Image.Resampling.BILINEAR)
            padded = Image.new("RGB", (input_size, input_size), (0, 0, 0))
            padded.paste(img, ((input_size - new_w) // 2, (input_size - new_h) // 2))
            img = padded
    arr = np.asarray(img, dtype=np.float32) / 255.0
    arr = (arr - 0.5) / 0.5
    if layout == "NHWC":
        return np.ascontiguousarray(arr)[None, ...]
    return np.ascontiguousarray(arr.transpose(2, 0, 1))[None, ...]


def _sigmoid(values):
    import numpy as np

    out = values.astype("float32", copy=True)
    pos = values >= 0
    out[pos] = 1.0 / (1.0 + np.exp(-values[pos]))
    exp_neg = np.exp(values[~pos])
    out[~pos] = exp_neg / (1.0 + exp_neg)
    return out


def _as_probabilities(raw, sigmoid: bool | None):
    """输出向量 → 概率。`sigmoid=None` 时按值域自动判定（社区 ONNX 有的含 sigmoid 有的不含）。"""
    import numpy as np

    values = np.asarray(raw, dtype=np.float32).reshape(-1)
    if sigmoid is None:
        sigmoid = bool(values.size and (values.min() < -1e-6 or values.max() > 1 + 1e-6))
    return _sigmoid(values) if sigmoid else values


def predict(image_path: Path, *, model_dir: Path | str | None = None,
            input_size: int = INPUT_SIZE, layout: str = "NCHW",
            thresholds: dict[int, float] | None = None,
            rating_category: int = _RATING_CATEGORY,
            threshold_general: float | None = None,
            threshold_character: float | None = None,
            include_rating: bool = False,
            sigmoid: bool | None = None) -> list[tuple[str, float]]:
    """反推 Danbooru 标签 → [(tag, score)] 按分数降序。模型未就绪/坏图抛 RuntimeError。

    `threshold_general` / `threshold_character` 只有**显式传值**才覆盖 `thresholds`
    （默认 None＝沿用 spec 的类阈值），避免默认参数把注册表层调好的阈值盖掉。
    """
    session = _load_session(model_dir)
    tags = _load_tags(model_dir)
    try:
        batch = _preprocess(image_path, input_size, layout)
    except Exception as exc:  # noqa: BLE001 坏图/不支持的格式统一转可读错误
        raise RuntimeError(f"PixAI Tagger 预处理失败（图片可能损坏）：{exc}") from exc
    input_name = session.get_inputs()[0].name
    raw = session.run(None, {input_name: batch})[0]
    if sigmoid is None:  # 清单显式声明优先，其次按值域自动判定
        declared = _manifest(model_dir).get("sigmoid")
        if isinstance(declared, bool):
            sigmoid = declared
    probs = _as_probabilities(raw, sigmoid)
    thr = dict(_THRESHOLDS)
    if thresholds:
        thr.update({int(k): float(v) for k, v in thresholds.items()})
    if threshold_general is not None:
        thr[0] = float(threshold_general)
    if threshold_character is not None:
        thr[4] = float(threshold_character)
    out: list[tuple[str, float]] = []
    for (name, category), prob in zip(tags, probs):  # zip 截断防维度错位
        if category == rating_category and not include_rating:
            continue
        threshold = thr.get(category, _DEFAULT_THRESHOLD)
        if float(prob) >= threshold:
            out.append((name, float(prob)))
    out.sort(key=lambda item: item[1], reverse=True)
    return out


def tag_categories(model_dir: Path | str | None = None) -> dict[str, int]:
    """标签名 → 词表类别（0 general / 1 style / 3 copyright / 4 character / 5 meta / 9 rating）。

    给「只要 general 桶」的调用方用：PixAI 的 character(8308) / copyright(2460) / style(4917)
    三类词表很大且打得准，但它们不是画面物体——喂进 GBC 会变成凭空的实体与框。
    """
    return {name: category for name, category in _load_tags(model_dir)}


def reverse_tags(image_path: Path, limit: int = 32, *,
                 model_dir: Path | str | None = None) -> list[str]:
    """资产打标便捷包装：只返回标签名（按分降序，截 limit）。"""
    return [name for name, _score in predict(image_path, model_dir=model_dir)[:limit]]


def release(model_dir: Path | str | None = None) -> bool:
    """卸载推理 session 回收内存。model_dir 为空＝卸载全部。返回此前是否已加载。"""
    with _lock:
        if model_dir is None:
            existed = bool(_sessions)
            _sessions.clear()
        else:
            existed = _sessions.pop(str(model_path(model_dir)), None) is not None
        return existed
