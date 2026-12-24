"""同一角色的多套服装横向拼图（W1 · 2026-12-04）。

用户定案（逐字）：「角色的参考图同一名角色一个入参的槽位不一定够用，及可能服装在这段剧情
生成过程可能有多件的情况，这时候我个人建议是生成多个服装情况的图，但是要保证比例一致，
这样就可以横向去拼接图片，然后交代这名角色的图片，从左至右分别对应的服装情况，这样也能
保证入参只有一个，节省空间」。

本模块只做两件事，都不调 LLM：

1. **选谁拼**（`plan_wardrobe_sheets`）：本场景里某角色出现了几套不同服装 —— 由
   `shot_plan.wardrobe_by_actor`（`[在场]` 括号 × 服装词表）与 `wardrobe_catalog.wardrobe_key`
   归并后得出。只用一套 ⇒ 不拼（单图入参，按旧行为逐字节不变）。
2. **怎么拼**（`compose_sheet`）：等比统一高度后横向拼接，格间插纯色竖线、每格左上角打
   一位数字编号，并把编号 → 服装键的对应表写进返回结构，供视频提示词逐字声明
   「从左往右第 N 套」。

⛔ 不生成图、不写缓存：底图由 `character_reference.generate_wardrobe_image` 出（完整态、
同套只出一次），本模块只消费其结果路径。
⛔ 不引入 PIL 之外的依赖（项目现成 `image_collage` 已用 Pillow）。

红线（对齐对方 agent 方案里可采的两条）：
- **分隔线 + 编号**：不加编号模型无从选择，会把拼图当成好几个人；
- **同姿势同角度**：由 `wardrobe_catalog.wardrobe_image_prompt` 的固定措辞保证（全身站姿、
  正面朝向镜头），本模块不逐套另写姿势 —— 换姿势就等于让模型认成不同的人。
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

# 单张拼图最多容纳的服装套数。再多会把每格压到看不清脸（角色细节正是最容易糊的部分），
# 且参考图槽位利用率极低——超过只是浪费分辨率，不是「更全」。
MAX_SHEET_CELLS = 4

# 目标格高：与角色状态参考图同档（9:16，864×1536 的缩略）。统一高度是横向拼接的前提，
# 也是用户口径「要保证比例一致」的落点。
CELL_HEIGHT = 640
# 格间分隔竖线的宽度（像素，按目标格高换算后的绝对值）
SEPARATOR_PX = 6
# 编号底衬的留白
LABEL_MARGIN = 10
LABEL_FONT_SIZE = 44

_SEPARATOR_COLOR = (255, 255, 255, 255)
_LABEL_BG = (0, 0, 0, 190)
_LABEL_FG = (255, 255, 255, 255)


@dataclass
class WardrobeVariant:
    """一名角色的一套服装。`index` 是**从左往右的第几套**（1 起）。"""

    index: int
    key: str
    source_text: str = ""
    image_path: str = ""

    def to_dict(self) -> dict:
        return {
            "index": self.index, "key": self.key,
            "source_text": self.source_text, "image_path": self.image_path,
        }


@dataclass
class WardrobeSheet:
    """一名角色的服装拼图结果。`used_index` 是本镜真正使用的那一套。"""

    name: str
    status: str                     # generated / single / failed
    image_path: str = ""            # 拼图路径（single 时即那唯一一张）
    variants: list[WardrobeVariant] = field(default_factory=list)
    used_index: int = 1
    error: str = ""

    @property
    def is_sheet(self) -> bool:
        """是否真的拼了（≥2 套）。1 套仍按单图入参，措辞与旧行为一致。"""
        return self.status == "generated" and len(self.variants) >= 2

    def to_dict(self) -> dict:
        return {
            "name": self.name, "status": self.status, "image_path": self.image_path,
            "used_index": self.used_index, "is_sheet": self.is_sheet,
            "variants": [variant.to_dict() for variant in self.variants],
            "error": self.error,
        }


def split_wardrobe_variants(text: str) -> list[str]:
    """一段服装文本 → 该角色在本场景里出现过的**多套**服装文本（按出现顺序，去重）。

    为什么要拆：`[在场]` 的服装锚点是**该场次的合并串**（`白色婚纱；深灰长外套`），
    而底图必须逐套出。拆法只认显式分隔（分号/斜杠/「→」这类换装箭头），**不按逗号拆**
    ——逗号在中文里通常是同一套衣服的并列修饰（`白色婚纱，项圈藏在头纱下`），按逗号拆
    会把一套衣服拆成两套，正是 `wardrobe_catalog` 明确禁止的「同套衣服生成两张底图」。
    """
    raw = str(text or "").strip()
    if not raw:
        return []
    parts = [part.strip(" ，,。") for part in re.split(r"[；;]|→|->|\s/\s", raw)]
    seen: list[str] = []
    keys: set[str] = set()
    from app.services import wardrobe_catalog

    for part in parts:
        if not part:
            continue
        key = wardrobe_catalog.wardrobe_key(part)
        if not key or key in keys:
            continue
        keys.add(key)
        seen.append(part)
    return seen


def variants_for_actor(
    name: str, wardrobe_by_actor: dict[str, str] | None, *, used_text: str = "",
) -> list[WardrobeVariant]:
    """该角色本场的服装变体（编号从左往右），`used_text` 命中的那套 `used_index` 优先。

    `wardrobe_by_actor` 是 `ShotPlan` 的字段（键为角色名，值是服装合并串）；角色名匹配
    复用 `shot_plan._wardrobe_key` 的包含关系规则（判据/正文常用全名或简称）。
    """
    from app.services import shot_plan

    mapping = wardrobe_by_actor or {}
    if not mapping:
        return []
    key = shot_plan._wardrobe_key(str(name or "").strip(), mapping)
    texts = split_wardrobe_variants(mapping.get(key, "")) if key else []
    if not texts:
        texts = split_wardrobe_variants(used_text)
    if not texts:
        return []
    variants: list[WardrobeVariant] = []
    from app.services import wardrobe_catalog

    for text in texts[:MAX_SHEET_CELLS]:
        variants.append(WardrobeVariant(
            index=len(variants) + 1,
            key=wardrobe_catalog.wardrobe_key(text) or text,
            source_text=text,
        ))
    return variants


def pick_used_index(variants: Sequence[WardrobeVariant], used_text: str) -> int:
    """本镜真正穿的是第几套：按 `used_text` 的归并键命中，命中不了退回第 1 套。

    退回第 1 套而不是报错：剧情文本里没写清本镜穿哪套时，拼图仍然有用（模型看得到全部
    服装），只是用「第 1 套」这个确定的默认，绝不空着让模型自己挑。
    """
    from app.services import wardrobe_catalog

    target = wardrobe_catalog.wardrobe_key(used_text) if used_text else ""
    if target:
        for variant in variants:
            variant_key = variant.key
            if variant_key == target or target in variant_key or variant_key in target:
                return variant.index
    return variants[0].index if variants else 1


def compose_sheet(
    images: Sequence[Path | str], *, cell_height: int = CELL_HEIGHT,
    separator: int = SEPARATOR_PX,
) -> tuple[bytes, int, int]:
    """等比统一高度后**横向**拼接，格间白竖线，每格左上角打 1/2/3 编号。

    返回 `(PNG 字节, 宽, 高)`。只用一套也会走这里（退化为单图，仍带编号「1」，
    保证「拼图与否」对提示词只有一处口径）。

    等比缩放是硬约束：绝不拉伸（与 `image_collage` 同一结论）。
    """
    from PIL import Image, ImageDraw, ImageFont

    paths = [Path(item) for item in images if str(item or "").strip()]
    opened: list[Image.Image] = []
    try:
        for path in paths:
            try:
                with Image.open(path) as handle:
                    opened.append(handle.convert("RGBA"))
            except OSError as exc:
                raise ValueError(f"服装图打不开：{path}（{exc}）") from exc
        if not opened:
            raise ValueError("没有可拼接的服装图")

        height = max(1, int(cell_height))
        scaled: list[Image.Image] = []
        for image in opened:
            width = max(1, round(image.width * height / image.height))
            scaled.append(image if image.height == height else image.resize(
                (width, height), Image.Resampling.LANCZOS))

        span = max(0, len(scaled) - 1) * max(0, int(separator))
        canvas_w = sum(image.width for image in scaled) + span
        canvas_h = height
        canvas = Image.new("RGBA", (canvas_w, canvas_h), _SEPARATOR_COLOR)
        draw = ImageDraw.Draw(canvas)
        try:
            font = ImageFont.load_default(size=LABEL_FONT_SIZE)
        except TypeError:  # Pillow < 10.1 没有 size 参数
            font = ImageFont.load_default()

        cursor = 0
        for number, image in enumerate(scaled, start=1):
            canvas.alpha_composite(image, (cursor, 0))
            # 编号底衬：黑底白字，压在左上角，避免与亮背景衣服混在一起
            label = str(number)
            try:
                box = draw.textbbox((0, 0), label, font=font)
                text_w, text_h = box[2] - box[0], box[3] - box[1]
            except (AttributeError, ValueError):
                text_w = text_h = LABEL_FONT_SIZE
            pad = max(2, LABEL_FONT_SIZE // 6)
            draw.rectangle(
                [cursor + LABEL_MARGIN, LABEL_MARGIN,
                 cursor + LABEL_MARGIN + text_w + pad * 2,
                 LABEL_MARGIN + text_h + pad * 2],
                fill=_LABEL_BG,
            )
            draw.text(
                (cursor + LABEL_MARGIN + pad, LABEL_MARGIN + pad),
                label, fill=_LABEL_FG, font=font,
            )
            cursor += image.width + separator

        from io import BytesIO

        buffer = BytesIO()
        canvas.save(buffer, format="PNG")
        return buffer.getvalue(), canvas_w, canvas_h
    finally:
        for image in opened:
            try:
                image.close()
            except Exception:  # noqa: BLE001 [EXC-保留] 关闭失败不影响已产出的字节
                pass


def variant_label(sheet: WardrobeSheet) -> str:
    """该角色本场服装的**逐格说明**：`第1套=白色婚纱；第2套=深灰长外套`。

    视频提示词靠它回答「图片里从左往右分别是什么」，没有这句，编号对模型等于无意义。
    """
    if not sheet.variants:
        return ""
    parts = []
    for variant in sheet.variants:
        from app.services import wardrobe_catalog

        text = wardrobe_catalog.wardrobe_base_text(variant.source_text) or variant.source_text
        if text:
            parts.append(f"第{variant.index}套={text}")
    return "；".join(parts)
