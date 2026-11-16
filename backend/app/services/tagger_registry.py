"""可插拔反推打标注册表：**丢模型目录 + 清单文件即可出现在可用打标器里**（2026-10-17）。

约定（与视觉 Embedding 模型同一思路，但这里是多模型可切换）：
- 内置家族：WD14 v3 系（SmilingWolf），各自一个目录：
  - 默认 `DATA_DIR/models/wd14-tagger/`（wd-swinv2-tagger-v3，当前在用的）
  - 其它 `DATA_DIR/models/taggers/<id>/`（eva02-large / vit-large / convnext …）
- 内置第二家族：PixAI Tagger v1.0（`DATA_DIR/models/pixai-tagger/`，1008² 输入、30,877 词表，
  与 WD14 并肩；2026-11-14 用户定案）。预处理/词表/阈值与 WD14 全不同，走 `pixai_tagger` 引擎。
- **丢模型**：把模型放到 `DATA_DIR/models/taggers/<任意名>/`，内含
  `model.onnx` + `selected_tags.csv` + 可选 `tagger.json`：
    {
      "id": "my-tagger", "name": "我的打标器", "family": "wd14",
      "input_size": 448, "layout": "NHWC",
      "thresholds": {"0": 0.35, "4": 0.75, "9": 0.5}, "rating_category": 9
    }
  不写 tagger.json 时按 id=目录名、默认 WD14 参数处理 ⇒ **纯丢文件也能被识别**。
- 家族只能取 `wd14` / `pixai`：两者的预处理、词表、阈值语义都不同（详见各引擎模块 docstring）。
  `predict()` 按 family 分派到对应引擎；新家族需在 `wd14_tagger` 旁加同签名引擎并登记到 `_ENGINES`。
- `resolve()` 除 id 外也认**家族名**（`"wd14"` / `"pixai"`）：取该家族第一个已装好的 spec。
  前端按模式传家族名，就不必写死某个 spec id。
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from pathlib import Path

from app.config import DATA_DIR
from app.services import pixai_tagger, wd14_tagger

_log = logging.getLogger("uvicorn.error")

TAGGERS_DIR = DATA_DIR / "models" / "taggers"
DEFAULT_ID = "wd-swinv2-v3"
_DEFAULT_THRESHOLDS = {0: 0.35, 4: 0.75, 9: 0.5}


@dataclass(frozen=True)
class TaggerSpec:
    id: str
    name: str
    dir: Path
    family: str = "wd14"
    input_size: int = 448
    layout: str = "NHWC"
    thresholds: dict[int, float] = field(default_factory=lambda: dict(_DEFAULT_THRESHOLDS))
    rating_category: int = 9
    source: str = "builtin"   # builtin | dropin


# 内置清单（未安装的文件 model_available 返回 False，UI 置灰即可）
BUILTIN_SPECS: tuple[TaggerSpec, ...] = (
    TaggerSpec("wd-swinv2-v3", "WD SwinV2 v3（均衡，默认）", DATA_DIR / "models" / "wd14-tagger"),
    TaggerSpec("wd-eva02-large-v3", "WD EVA02-Large v3（最高精度·~1.6G）",
               TAGGERS_DIR / "wd-eva02-large-v3"),
    TaggerSpec("wd-vit-large-v3", "WD ViT-Large v3（高精度·~1.1G）",
               TAGGERS_DIR / "wd-vit-large-v3"),
    TaggerSpec("wd-convnext-v3", "WD ConvNeXt v3（对照）",
               TAGGERS_DIR / "wd-convnext-v3"),
    # PixAI v1.0：1008² 输入 + 6 类 30,877 词表，CPU 单图十几秒（比 WD14 慢一个量级），
    # 换来的画师/角色/版权/风格分桶与新番覆盖。category 走 Danbooru 语义（0/1/3/4/5/9）。
    TaggerSpec("pixai-tagger-v1", "PixAI Tagger v1.0（1008·3 万词表·慢）",
               DATA_DIR / "models" / "pixai-tagger",
               family="pixai", input_size=1008, layout="NCHW",
               thresholds={0: 0.17, 1: 0.15, 3: 0.24, 4: 0.27, 5: 0.17, 9: 0.41},
               rating_category=9),
)

#: family → 引擎模块（两者同签名：model_available / predict / reverse_tags / release）
_ENGINES = {"wd14": wd14_tagger, "pixai": pixai_tagger}


def engine_of(spec: TaggerSpec):
    """spec 对应的推理引擎模块；未知/缺家族回落 WD14（保证老 dropin 清单与鸭子类型 spec 仍可用）。"""
    return _ENGINES.get(getattr(spec, "family", "wd14"), wd14_tagger)


def model_available(spec: TaggerSpec) -> bool:
    """按家族问对应引擎（WD14 与 PixAI 的「算装好」判据不同）。"""
    return engine_of(spec).model_available(spec.dir)


#: 装配提示（503 文案用）：没装模型时要告诉用户去哪儿下、放哪两个文件。
_INSTALL_HINTS = {
    "wd14": "HF: SmilingWolf/wd-swinv2-tagger-v3（model.onnx + selected_tags.csv）",
    "pixai": "HF: Mexes/pixai-tagger-v1.0-onnx-fp32-fp16-int8"
             "（model_int8.onnx 改名 model.onnx，配同仓 selected_tags.csv）",
}


def install_hint(spec: TaggerSpec) -> str:
    """该家族模型的来源与文件名（未登记家族回空串）。"""
    return _INSTALL_HINTS.get(str(getattr(spec, "family", "") or ""), "")


def _spec_from_manifest(folder: Path) -> TaggerSpec | None:
    mf = folder / "tagger.json"
    try:
        manifest = json.loads(mf.read_text(encoding="utf-8")) if mf.is_file() else {}
    except Exception as exc:  # noqa: BLE001 清单坏了不影响其它打标器
        _log.warning("tagger.json 解析失败 %s: %s", mf, exc)
        return None
    if not isinstance(manifest, dict):
        manifest = {}
    thr_raw = manifest.get("thresholds") or {}
    try:
        thresholds = {int(k): float(v) for k, v in thr_raw.items()} or dict(_DEFAULT_THRESHOLDS)
    except Exception:  # noqa: BLE001
        thresholds = dict(_DEFAULT_THRESHOLDS)
    return TaggerSpec(
        id=str(manifest.get("id") or folder.name),
        name=str(manifest.get("name") or folder.name),
        dir=folder,
        family=str(manifest.get("family") or "wd14"),
        input_size=int(manifest.get("input_size") or 448),
        layout=str(manifest.get("layout") or "NHWC"),
        thresholds=thresholds,
        rating_category=int(manifest.get("rating_category", 9)),
        source="dropin",
    )


def _dropin_specs() -> list[TaggerSpec]:
    if not TAGGERS_DIR.is_dir():
        return []
    out: list[TaggerSpec] = []
    for folder in sorted(TAGGERS_DIR.iterdir()):
        if folder.is_dir() and not folder.name.startswith("."):
            spec = _spec_from_manifest(folder)
            if spec is not None:
                out.append(spec)
    return out


def _registry() -> dict[str, TaggerSpec]:
    d: dict[str, TaggerSpec] = {}
    for spec in _dropin_specs():
        d[spec.id] = spec
    for spec in BUILTIN_SPECS:
        d[spec.id] = spec          # 内置优先（同 id 时内置覆盖 dropin）
    return d


def list_taggers() -> list[dict]:
    """可用打标器列表（含 available 标记，供前端下拉/设置）。"""
    return [
        {
            "id": spec.id,
            "name": spec.name,
            "family": spec.family,
            "available": model_available(spec),
            "source": spec.source,
        }
        for spec in _registry().values()
    ]


def resolve(tagger_id: str | None) -> TaggerSpec:
    """按 id 取 spec；也认家族名（wd14 / pixai）；都找不到回落到默认（不抛错，保证打标总能跑）。"""
    reg = _registry()
    if tagger_id and tagger_id in reg:
        return reg[tagger_id]
    family = (tagger_id or "").strip().lower()
    if family in _ENGINES:
        same = [spec for spec in reg.values() if spec.family == family]
        for spec in same:   # 同家族优先已装好的那个
            if model_available(spec):
                return spec
        if same:
            return same[0]
    return reg[DEFAULT_ID]


def seed_threshold(spec: TaggerSpec) -> float:
    """种子描述/GBC 落实体用的置信度门槛：按该家族 general(0) 类的推荐阈值。

    WD14 与 PixAI 的概率标定不同（0.35 vs 0.17），共用同一个数会把一家的物体标签
    全挡掉或把另一家的噪声全放进来 ⇒ 门槛跟着 spec 走。
    """
    try:
        return float(spec.thresholds.get(0, 0.35))
    except (TypeError, ValueError):
        return 0.35


def predict(tagger_id: str | None, image_path: Path, *, include_rating: bool = False,
            limit: int = 0, categories: tuple[int, ...] | None = None) -> list[tuple[str, float]]:
    """按打标器反推标签（按 family 分派引擎）。未安装/坏图抛 RuntimeError。

    `categories` 只保留指定词表类别的标签（`None`＝全收）。给 GBC 这类「只要画面物体」的
    调用方用：PixAI 的 general/character/copyright/style 是四个不同桶，角色名与作品名
    不是物体，喂进场景图会变成凭空实体。
    """
    spec = resolve(tagger_id)
    engine = engine_of(spec)
    tags = engine.predict(
        image_path,
        model_dir=spec.dir,
        input_size=spec.input_size,
        layout=spec.layout,
        thresholds=spec.thresholds,
        rating_category=spec.rating_category,
        include_rating=include_rating,
    )
    if categories is not None:
        keep = set(categories)
        try:
            cats = engine.tag_categories(spec.dir)
        except Exception:  # noqa: BLE001 词表读不到就不过滤（退回老行为，别让打标整条挂）
            cats = {}
        tags = [(name, score) for name, score in tags if cats.get(name, next(iter(keep))) in keep]
    return tags[:limit] if limit else tags
