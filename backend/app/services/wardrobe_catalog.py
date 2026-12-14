"""角色服装目录：剧情里的服装文本 → 服装键 → 完整态底图提示词（纯函数、零 LLM）。

用户定案（2026-11-20，逐字口径）：
- **同套衣服只生成一次**：「切主词，不按剧情修饰」——`半褪的婚纱` 与 `白色婚纱` 是同一套，
  只该有一张底图；
- **服装底图必须是完整态**：「不是那种剧情里面的破损态、半褪态，是完整态」；
- **破损/半褪靠视频提示词约束**：那些是剧情时刻，写进 `video_beats`，不体现在底图上。

⇒ 本模块只做三件事，不生成图：
1. `wardrobe_key(text)`：服装文本 → 归并键（主词优先，切不出主词退回归一化整串）；
2. `wardrobe_base_text(text)`：剥掉状态修饰（半褪/扯开/破损/湿透/凌乱…），只留服装本体；
3. `wardrobe_image_prompt(character, key, source_text)`：完整态底图的**中文意图**，
   交给 `image_prompt_profiles` 按模板编译（本模块不写英文 tag）。
"""

from __future__ import annotations

import re

# 主词表（**最长优先**：情趣内衣 必须先于 内衣，兔女郎 先于 女郎）。
# 覆盖常见剧情服装；新服装直接加词，切不出主词时退回整串（见 `wardrobe_key`）。
WARDROBE_MAIN_TERMS = (
    "情趣内衣", "女仆装", "护士服", "兔女郎", "婚纱", "礼服", "旗袍", "和服",
    "泳装", "泳衣", "内衣", "蕾丝内衣", "睡裙", "睡衣", "浴巾", "围裙", "制服",
    "校服", "运动服", "常服", "便服", "私服", "赤裸", "全裸", "裸体",
)

# 状态修饰：出现即说明这是**剧情时刻**，不进底图（用户口径：破损/半褪靠视频提示词约束）。
WARDROBE_STATE_MARKERS = (
    "半褪", "褪到", "褪下", "扯开", "撕开", "撕裂", "破损", "破洞", "破了",
    "湿透", "湿了", "湿", "凌乱", "皱", "滑落", "滑下", "滑到", "只剩", "露出",
    "沾", "脏", "汗", "透", "敞开", "解开", "散开", "掀开", "撩到", "堆在",
    "挂在", "垂到", "掉在", "半挂", "松垮", "歪", "斜", "裹着", "披着",
)

_NORMALIZE_RE = re.compile(r"[\s，。！？!?；;：:、\"'（）()【】\[\]…—\-]")


def _normalize(text: str) -> str:
    return _NORMALIZE_RE.sub("", str(text or ""))


def wardrobe_key(text: str) -> str:
    """服装文本 → **归并键**。同套衣服只应产生一个键（用户定案）。

    - 命中主词表 ⇒ 返回该主词（`半褪的婚纱` / `白色婚纱，项圈藏在头纱下` ⇒ `婚纱`）；
    - 一个主词都没有 ⇒ 退回**归一化整串**（宁可一衣一键，也不瞎归并）；
    - 空文本 ⇒ 空串（调用方据此跳过）。
    """
    source = str(text or "").strip()
    if not source:
        return ""
    for term in WARDROBE_MAIN_TERMS:
        if term in source:
            return term
    return _normalize(source)[:40]


def wardrobe_base_text(text: str) -> str:
    """剥掉状态修饰，只留服装本体（完整态底图的描述源）。

    按逗号/顿号切分句：含状态修饰的分句整条丢弃（`白色婚纱，项圈藏在头纱下，半褪到腰`
    ⇒ `白色婚纱，项圈藏在头纱下`）；全被剥光时退回原串（避免空描述）。
    """
    source = str(text or "").strip()
    if not source:
        return ""
    clauses = [part.strip() for part in re.split(r"[，,、；;]", source) if part.strip()]
    kept = [
        clause for clause in clauses
        if not any(marker in clause for marker in WARDROBE_STATE_MARKERS)
    ]
    return "，".join(kept) if kept else source


def wardrobe_image_prompt(character: str, key: str, source_text: str = "") -> str:
    """完整态底图的**中文意图**（交给 profile 按模板编译，不在这里写英文 tag）。

    ⚠ 刻意只写「穿好/整齐/全身/正面」这些**静态完整态**词：半褪、破损、凌乱一律不出现
      （用户口径「破损之类的靠视频提示词去约束就行」）。
    """
    name = str(character or "").strip()
    outfit = wardrobe_base_text(source_text) or str(key or "").strip()
    if not outfit:
        return ""
    who = f"{name}，" if name else ""
    return (
        f"{who}穿着{outfit}，服装完整整齐地穿在身上，全身站姿，正面朝向镜头，"
        "衣物无破损无滑落，光线均匀，背景干净"
    )
