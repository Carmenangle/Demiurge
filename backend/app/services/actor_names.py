"""角色名同一人判定（纯字符串，零依赖）。

`agency_illustration_actors`（外貌段过滤）与 `scene_illustration`（条目外貌重取）
都要按「条目名 ⊃ 判据名」认同一角色（如「腓特烈大帝」⊃「腓特烈」）。放在这层
零依赖模块，`scene_illustration` 就不必反向 import 编排侧模块——否则会撞
`scene-illustration-purity` 合同（真机 2026-11-22：import-linter 链
scene_illustration → agency_illustration_actors → roleplay_agency → character_state）。
"""
from __future__ import annotations


def same_actor_name(left: str, right: str) -> bool:
    """角色名同一人：全等或双向超集（条目名常比判据名长）。

    单字名不参与包含匹配，防「甲」误吸「甲某」；与
    `image_prompt_profiles._base._same_character` 同口径，避免两处过滤各说各话。
    """
    left, right = str(left or "").strip(), str(right or "").strip()
    if not left or not right:
        return False
    if left == right:
        return True
    return min(len(left), len(right)) >= 2 and (left in right or right in left)
