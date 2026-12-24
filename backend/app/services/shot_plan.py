"""全局模式分镜计划（纯函数，2026-11-09）。

把判据选出的锚点数组转成**按正文序的镜头清单**：

- `cut`：本锚点单图动态延伸，下一锚点硬切进入；
- `move`：本锚点到下一锚点的单图连续运镜（下一锚点必须存在、原文相邻、同场景、
  `transition_desc` 非空）；首尾帧已搁置，旧实现仅供老作品兼容；
- `move_single`：本锚点单图运镜（`transition_desc` 必填），下一锚点硬切进入。

降级一律向 `cut` 收（硬切最多是少一次运镜；错误的 move 会把单图空间逼成乱晃）。
本模块不调用 LLM / 不读存储；提示词编译与事件组装由下游消费。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from app.services import image_prompt_extract, scene_card, scene_illustration, video_prompt

# 与 `video_prompt._SCENE_SHIFT_CUES` 同源；分镜额外把显式分隔线也算场景/时间切换。
SCENE_SHIFT_CUES = (*video_prompt._SCENE_SHIFT_CUES, "———", "——", "***")

_MIN_SHOT_S = 3
_MAX_SHOT_S = 15
# 2026-11-09 离线模拟定案：不同镜头能承受的时长不同——
# cut＝单图固定机位动态延伸，过长必然让模型在单图空间里自造运动（用户 8s 样片即此症），
# 故上限收到 6s；move_single＝单图一条连续运镜，4–10s；move＝跨锚点单图运镜，5–15s。
_SHOT_LIMITS: dict[str, tuple[int, int]] = {
    # 环境镜要沿主动线走完空间，太短会像「原地抖一下」⇒ 下限 5s。
    "establish": (5, 10),
    "cut": (3, 6),
    "move_single": (4, 10),
    "move": (5, 15),
}
_DEFAULT_TOTAL_MIN = 8
_CHARS_PER_ESTIMATE_SECOND = 80


def shot_limits(shot_type: str) -> tuple[int, int]:
    """该镜头类型的 (最短, 最长) 秒数；未知类型沿用全局兜底。"""
    return _SHOT_LIMITS.get(shot_type, (_MIN_SHOT_S, _MAX_SHOT_S))


def image_time_second(duration_s: int, timing: str) -> int:
    """图片相对本镜的**具体秒数**（用户 2026-11-10：必须交代图片在第几秒）。

    start ⇒ 0（首帧）；mid ⇒ 本镜时长中点；end ⇒ 本镜末秒。
    """
    duration = max(0, int(duration_s or 0))
    mode = str(timing or "start").strip().lower()
    if mode == "end":
        return duration
    if mode == "mid":
        return max(1, duration // 2)
    return 0


def _bigrams(text: str) -> set[str]:
    """中文字符二元组（去标点/空白）；用于锚点与 beats 的粗匹配，0 LLM。"""
    clean = re.sub(r"[\s，。！？!?；;：:、「」『』“”\"'（）()…—\-]", "", text or "")
    return {clean[index:index + 2] for index in range(len(clean) - 1)}


def _beat_score(anchor: str, beat: dict) -> tuple[int, int]:
    """锚点与单段 beats 的匹配分：**(尾句动作重叠, 全句重叠)**。

    动作通常在锚点最后一个分句；尾句优先，避免环境段靠氛围词抢走图片位置
    （镜0：beat0 日光树冠 vs beat1 人物入场，两者全句分相同，尾句分定胜负）。
    """
    text = " ".join(
        str(beat.get(key) or "") for key in ("description", "subject_motion", "framing")
    )
    target = _bigrams(text)
    full = len(_bigrams(anchor) & target)
    tail = re.split(r"[，,]", (anchor or "").strip("。！？!? "))[-1]
    return len(_bigrams(tail) & target), full


_PERSON_SIGNAL_RE = re.compile(
    r"她|他|你|我|姑娘|女人|男人|女子|男子|身影|人影|背影|孩童|孩子|人物",
)
_BODY_SIGNAL_RE = re.compile(r"手|脸|肩|眼|瞳|眸|唇|脚(?!步声|步)|腿|臂|腕|指|发|耳")


def _has_person_signal(text: str) -> bool:
    """粗判一段文字里有没有人物/身体局部；用来防止纯环境段抢走人物镜的图片位置。

    🔴 T174-3（2026-11-25）：**不得把作品专名写进本词表**。此前表里混进了一个群演/
    吉祥物专名，于是「仓库的窗子被<那个群演>用旧帆布蒙了一半…」这种纯环境锚点被判成
    "有人物" ⇒ `environment_only_establish` 返回 False ⇒ 空镜出人。
    词表只收**通用**人称与身体部位；专名属于作品数据，不进代码。

    ⚠ T175（2026-11-26）：`脚` 单字会把**听觉**信号判成身体入画（「脚步声」整句被判
    "有人物"）⇒ 声音类锚点永远排不进环境帧 ⇒ 模型画出不存在的人。现在只排除
    「脚步声/脚声」，真·身体入画（脚踝/赤脚/脚尖）照旧算。
    ⚠ 这只是**粗判**（服务于「防抢位」与「环境帧判定」），不是语义理解；单字匹配必然
      有假阳性/假阴性，宁可漏判也不要凭空造人。
    """
    return bool(_PERSON_SIGNAL_RE.search(text or "") or _BODY_SIGNAL_RE.search(text or ""))


def _beat_text(beat: dict) -> str:
    return " ".join(
        str(beat.get(key) or "")
        for key in ("framing", "camera_motion", "subject_motion", "description")
    )


def _beat_seconds(beat: dict) -> int:
    try:
        return max(1, int(float(beat.get("duration_s") or 2)))
    except (TypeError, ValueError):
        return 2


def _beat_index_at(beats: list[dict], second: int) -> int:
    """第 `second` 秒落在哪一段：段界按 `_beat_seconds` 累加（与视频 ④ 同源）。"""
    cursor = 0
    for index, beat in enumerate(beats):
        duration = _beat_seconds(beat)
        if cursor <= second < cursor + duration:
            return index
        cursor += duration
    return max(0, len(beats) - 1)


def _pick_image_beat(start_anchor: str, beats: list[dict],
                     image_timing: str, image_source: str | None = None) -> tuple[int, int, str]:
    """图片锁定在哪一拍：返回 (拍下标, 秒数, timing)。

    ⚠ 这是「图片＝视频第 N 秒」的**唯一选拍口**：`resolve_image_position`（元信息秒数）
    与 `image_beat`（该拍画面要件）必须共用它，否则秒数与拍内容各算一遍会漂移。
    """
    total = sum(_beat_seconds(beat) for beat in beats)
    timing = str(image_timing or "start").strip().lower()
    if timing == "scene":
        return 0, 0, timing
    if timing == "first":
        return 0, 0, "start"
    if image_source is not None:
        index = scene_illustration.storyboard_reference_index(beats, image_source) or 0
        return index, sum(_beat_seconds(beat) for beat in beats[:index]), "at" if index else "start"
    if timing == "end":
        return max(0, len(beats) - 1), total, "end"
    if timing == "mid":
        second = max(1, total // 2)
        return _beat_index_at(beats, second), second, "mid"
    best_index, best_score = 0, (-1, -1)
    for index, beat in enumerate(beats):
        score = _beat_score(start_anchor, beat)
        if score > best_score:
            best_index, best_score = index, score
    # 尾句没有动作命中、锚点里有人物 ⇒ 纯环境段不能占图片位（用户 2026-11-10 实锤：
    # 神权镜0/4/5 图片是人物，却被 0s 的空院/货车段抢走）。找第一段有人物信号的 beat。
    if (best_score[0] == 0 and _has_person_signal(start_anchor)
            and not _has_person_signal(_beat_text(beats[0]))):
        for index, beat in enumerate(beats):
            if _has_person_signal(_beat_text(beat)):
                best_index = index
                break
    if best_index <= 0:
        return 0, 0, "start"
    second = sum(_beat_seconds(beat) for beat in beats[:best_index])
    return best_index, second, "at"


def resolve_image_position(item: "ShotPlanItem") -> tuple[int, str]:
    """显式 at 从有效出处选拍，旧 start/mid/end 仍按原口径计算。"""
    beats = [beat for beat in (item.video_beats or []) if isinstance(beat, dict)]
    if not beats:
        timing = "start" if item.initial_frame or item.image_source is not None else item.image_timing
        return image_time_second(item.duration_s, timing), timing
    _index, second, timing = _pick_image_beat(item.start_anchor, beats, item.image_selection_timing, item.image_source)
    return second, timing


def image_beat(item: "ShotPlanItem") -> dict | None:
    """图片所在那一拍的 beat（与 `resolve_image_position` 同一套选拍）。

    图片已锁在视频第 N 秒，那一拍的景别/画面细节就该是本帧的构图与场景依据。
    `move` 已与 `move_single` 同为单图运镜，按本镜 beats 选图；无 beats ⇒ 空。
    """
    beats = [beat for beat in (item.video_beats or []) if isinstance(beat, dict)]
    if not beats:
        return None
    index, _second, _timing = _pick_image_beat(item.start_anchor, beats, item.image_selection_timing, item.image_source)
    if index < 0 or index >= len(beats):
        return None
    return beats[index]


# 景别核心词（**最长优先**：大远景/中近景/大特写必须先于 远景/近景/特写 命中）。
# 只用于判断「该拍与整镜是不是换了一个景别」，不参与渲染。
_SHOT_SIZE_CORES = (
    "大远景", "大特写", "中远景", "中近景", "远景", "全景", "中景", "近景", "特写", "全身", "半身",
)


def framing_core(text: str) -> str:
    """景别核心词（判据的 framing 常把姿态/光源/机位混在同一串里）。取不到 ⇒ 空串。"""
    src = str(text or "")
    for core in _SHOT_SIZE_CORES:
        if core in src:
            return core
    return ""


def image_beat_framing(item: "ShotPlanItem") -> str:
    """图片所在拍**应当生效**的景别（空＝不覆盖锚点整镜 framing）。

    显式中段图按所选拍取景。旧锚点仅在「该拍与整镜的核心景别不同」时返回——同一景别的措辞细化（`中景，侧身偏头` →
      `中景，侧身`、`中景` → `中景，两人交叠姿势`）不覆盖：那串里混的是姿态/光源，不是
      景别，拿它当构图会把「两人交叠姿势」写进构图槽。锚点没有景别词时照常采用该拍值。
    """
    beat = image_beat(item)
    if not isinstance(beat, dict):
        return ""
    value = str(beat.get("framing") or "").strip()
    if not value or (item.image_source and item.image_time_s > 0):
        return value
    anchor_core = framing_core(getattr(item, "framing", ""))
    beat_core = framing_core(value)
    if anchor_core and beat_core and anchor_core == beat_core:
        return ""
    return value


def environment_only_establish(shot_type: object, anchor: str) -> bool:
    """T171 不变量：`establish` + 锚点**没有人物/身体信号** ⇒ 本帧人物清单必须为空。

    ⚠ 不是「所有 establish 都清人」：判据会把「她把剑搁在门后」也标成 establish，
      那种锚点点名了角色，2026-11-11 用户定案要保留条目外貌（否则只剩 A woman）。
      只有**纯环境锚点**才清——这也是 T171 验收的原话（「锚点纯环境的 establish 镜」）。
    """
    return (
        scene_illustration.normalize_shot_type(shot_type) == "establish"
        and not _has_person_signal(str(anchor or ""))
    )


def frame_scope_for_item(item: "ShotPlanItem") -> dict:
    """本帧取材窗口（**图片与视频节拍同源同界**的唯一计算口，T171）。

    窗口＝图片所锁那一拍：`_pick_image_beat` 与视频 ④ 的拍窗口共用 `_beat_seconds`
    累加口径，因此这里给出的 `beat_start_s/beat_end_s` 就是视频提示词里「[Xs–Ys｜…]」
    那一行；自检见 `frame_scope_alignment_errors`。无 beats ⇒ 窗口＝整镜。
    """
    beats = [beat for beat in (item.video_beats or []) if isinstance(beat, dict)]
    second = max(0, int(item.image_time_s or 0))
    if not beats:
        return {
            "source": "anchor",
            "second": second,
            "beat_index": None,
            "beat_start_s": 0,
            "beat_end_s": max(1, int(item.duration_s or 1)),
        }
    index, _second, timing = _pick_image_beat(item.start_anchor, beats, item.image_selection_timing, item.image_source)
    start = sum(_beat_seconds(beat) for beat in beats[:index])
    return {
        "source": "beat",
        "second": second,
        "beat_index": index,
        "beat_start_s": start,
        "beat_end_s": start + _beat_seconds(beats[index]),
        "timing": timing,
    }


def frame_scope_alignment_errors(item: "ShotPlanItem", scope: dict) -> list[str]:
    """窗口自检（T171 验收「可断言同一组偏移量」）：空表＝图片落在自己那一拍内。"""
    errors: list[str] = []
    start = int(scope.get("beat_start_s") or 0)
    end = int(scope.get("beat_end_s") or 0)
    second = int(item.image_time_s or 0)
    if second != int(scope.get("second") or 0):
        # 窗口是**这一镜**算出来的：秒数不同源 ⇒ 手上拿的是别人的窗口（或已过期）。
        errors.append(
            f"镜 {item.shot_index}：窗口秒数 {scope.get('second')} 与图片秒数 {second} 不同源"
        )
    if end <= start:
        errors.append(f"镜 {item.shot_index}：节拍窗口非法（{start}s–{end}s）")
    elif not start <= second <= end:
        errors.append(
            f"镜 {item.shot_index}：图片锁定第 {second} 秒不在本拍窗口 {start}s–{end}s 内"
        )
    beat = image_beat(item)
    if beat is not None and scope.get("source") == "beat":
        beats = [b for b in (item.video_beats or []) if isinstance(b, dict)]
        index = scope.get("beat_index")
        if isinstance(index, int) and 0 <= index < len(beats) and beats[index] is not beat:
            errors.append(f"镜 {item.shot_index}：窗口与 image_beat 选拍结果不是同一拍")
    return errors

# T174-1（2026-11-25）：节拍落点观测。
# 判据被要求写「本关键帧内部时间轴」，实际给的是**整段**的时间轴 ⇒ 跨镜铺垫被塞进各镜
# 第 0 拍（实测某镜第 0 拍的动作发生在锚点之前 40+ 字处，属上一镜）。代码侧**无法可靠
# 判定归属**：beats 是改写文本、不是原文引用，片段命中率实测约 50% —— 严阈值会漏报、
# 宽阈值会误报。⇒ 这里**只产观测**，绝不据此删改任何一拍（误判丢内容比「看得出问题」更坏）。
# 完整解法需要判据为每拍给出正文出处（见交接任务书 T174-1 的后续方向）。
_BEAT_SCOPE_MIN_SEGMENT = 5     # 片段最短字数：短于此会大面积误命中通用词
_BEAT_SCOPE_CONFIRM_HITS = 2    # 至少这么多片段命中才认为落点可判读


def _beat_scope_segments(beat: dict) -> list[str]:
    """一拍里可用于正文定位的片段（描述＋主体动作，按标点切开后取够长的）。"""
    blob = f"{beat.get('description') or ''}；{beat.get('subject_motion') or ''}"
    parts = re.split(r"[，。；、：,.;:！？!?（）()\[\]]", blob)
    return [part.strip() for part in parts if len(part.strip()) >= _BEAT_SCOPE_MIN_SEGMENT]


def beat_scope_report(text: str, item: "ShotPlanItem") -> list[dict]:
    """每拍在正文里的**近似落点**（T174-1 · 只观测，不改产物）。

    `verdict` 取值：
    - `before_anchor`：命中的片段**全部**落在锚点偏移之前 ⇒ 该拍疑似演上一镜的内容；
    - `inside`：命中片段全部落在本镜区间（锚点 → 下一锚点）；
    - `after_scope`：命中片段全部落在本镜区间之后；
    - `straddles`：命中片段横跨区间边界；
    - `unknown`：命中不足 `_BEAT_SCOPE_CONFIRM_HITS`（低命中率是常态，宁缺勿猜）。

    ⚠ 本函数**不修改** `item`、不返回"应删除哪拍"。调用方只能把它当 trace 观测写出去。
    """
    body = str(text or "")
    start = item.start_offset
    end = item.end_offset
    out: list[dict] = []
    beats = [beat for beat in (item.video_beats or []) if isinstance(beat, dict)]
    for index, beat in enumerate(beats):
        segments = _beat_scope_segments(beat)
        offsets = [pos for pos in (body.find(seg) for seg in segments) if pos >= 0]
        entry: dict = {
            "beat_index": index,
            "hits": len(offsets),
            "segments": len(segments),
            "offset": min(offsets) if offsets else -1,
            "verdict": "unknown",
        }
        if len(offsets) >= _BEAT_SCOPE_CONFIRM_HITS and start is not None:
            lowest, highest = min(offsets), max(offsets)
            if end is not None and lowest >= start and highest < end:
                entry["verdict"] = "inside"
            elif highest < start:
                entry["verdict"] = "before_anchor"
            elif end is not None and lowest >= end:
                entry["verdict"] = "after_scope"
            else:
                entry["verdict"] = "straddles"
        out.append(entry)
    return out


def beat_source_report(text: str, item: "ShotPlanItem") -> list[dict]:
    """逐字 source 的本镜窗口校验；缺 source 保持 unknown，不拒绝旧数据。"""
    body = str(text or "")
    start = item.start_offset
    end = item.scope_end_offset
    if start is not None and item.start_anchor:
        start = max(0, start - len(item.start_anchor))
    report: list[dict] = []
    for index, beat in enumerate(item.video_beats or []):
        sources = scene_illustration.beat_sources(beat) if isinstance(beat, dict) else []
        checks = []
        for source in sources:
            offset = body.find(source)
            if start is None or end is None:
                verdict = "unknown"
            else:
                inside = body.find(source, start, end)
                if inside >= 0:
                    offset = inside
                    verdict = "inside"
                else:
                    verdict = "out_of_scope"
            checks.append({
                "source": source, "offset": offset, "verdict": verdict,
                "too_long": len(source) > 40,
            })
        report.append({
            "beat_index": index, "source_count": len(checks), "sources": checks,
            "verdict": (
                "out_of_scope" if any(check["verdict"] == "out_of_scope" for check in checks)
                else "inside" if checks and all(check["verdict"] == "inside" for check in checks)
                else "unknown"
            ),
        })
    return report


# 生成输出语言（2026-11-29）：「本拍画面」注记进图片提示词，非 zh 用对应语言
# （zh 包 = 改前字面量，字节等价）。景别值本身来自判据/骨架（zh 数据），保持原样。
_BEAT_NOTE_PACKS: dict[str, dict[str, str]] = {
    "zh": {
        "where_s": "第 {second} 秒", "where_first": "首帧",
        "note": (
            "【本拍画面】图片1＝视频{where}这一拍：景别 {value}；"
            "这一拍景别只用于本帧构图，人物姿态与动作结果仍只取上面的本帧落点，不写运镜与过程"
        ),
    },
    "en": {
        "where_s": "second {second}", "where_first": "the opening frame",
        "note": (
            "[This beat's frame] image 1 = the beat at {where} of the video: shot size {value}; "
            "this size is for this frame's composition only — pose and action outcome still follow "
            "this frame's landing note above; no camera motion, no process"
        ),
    },
    "ja": {
        "where_s": "{second} 秒", "where_first": "冒頭フレーム",
        "note": (
            "【この拍の画面】画像1＝動画の {where} のこの拍：ショットサイズ {value}。"
            "このサイズは本フレームの構図だけに使う。人物のポーズと動作の結果は上の本フレーム"
            "ランディング注記に従い、カメラワークと過程は書かない"
        ),
    },
    "ko": {
        "where_s": "{second}초", "where_first": "첫 프레임",
        "note": (
            "[이 비트의 화면] 이미지 1 = 영상의 {where} 비트: 숏 크기 {value}. "
            "이 크기는 이 프레임 구도에만 사용하며, 인물 포즈와 동작 결과는 위의 본 프레임 "
            "랜딩 노트를 따르고 카메라 워크와 과정은 쓰지 않는다"
        ),
    },
}


def image_beat_note(beat: dict | None, second: int, framing: str | None = None,
                    lang: str = "zh") -> str:
    """图片所在拍的**画面依据**：只补景别与场景/道具/光线，不补动作过程。

    图片是定格（`with_frame_focus` 已限定只取锚点这一句的静止结果），所以这里只搬
    「这一拍用哪个景别、画面里有什么」；机位/运镜是时间维度的语言，⛔ 不进图片提示词。

    `framing`：显式生效值。`None`（默认）＝回落到 beat 自身的 framing；传空串＝**明确不生效**
    ⇒ 不产注（调用方传 `image_beat_framing()` 的结果，空即「同景别不覆盖」，此时写注会与
    构图槽自相矛盾）。
    """
    if not isinstance(beat, dict):
        return ""
    value = (
        str(framing).strip() if framing is not None
        else str(beat.get("framing") or "").strip()
    )
    if not value:
        return ""
    pk = _BEAT_NOTE_PACKS.get(lang, _BEAT_NOTE_PACKS["zh"])
    where = pk["where_s"].format(second=int(second)) if int(second or 0) > 0 else pk["where_first"]
    return pk["note"].format(where=where, value=value)


def image_position_for_anchor(anchor: dict) -> tuple[int, str]:
    """判据锚点（尚未建计划）→ (图片秒数, timing)；供生产先写「本帧落点」。"""
    item = ShotPlanItem(
        shot_index=0,
        shot_type=scene_illustration.normalize_shot_type(anchor.get("shot_type")),
        start_anchor=str(anchor.get("anchor") or ""),
        end_anchor="", transition_desc="", duration_s=0,
        video_mode="", image_key="", end_image_key="",
        image_timing=str(anchor.get("image_timing") or "start"),
        initial_frame=anchor.get("image_timing") == "first",
        image_source=str(anchor.get("image_source") or "") if anchor.get("image_timing") == "at" else None,
        video_beats=[
            beat for beat in (anchor.get("video_beats") or []) if isinstance(beat, dict)
        ],
    )
    return resolve_image_position(item)


def bind_character_images(
    actors: list[str] | tuple[str, ...],
    base_images: dict[str, str] | None,
    *, start_index: int = 2, include_missing: bool = False,
) -> tuple[list[dict], list[str]]:
    """在场角色 → 角色底图编号（图片2 起步；图片1 留给本镜画面）。

    返回 `(bindings, missing)`：
    - bindings：`{"name","image_index","base_image","has_base_image"}`，按 actors 顺序；
      同一底图路径只占一个编号（后续角色复用该编号并标 `shared=True`）。
    - missing：没有底图的名字。`include_missing=False`（生产/审阅默认）时不占编号，
      避免后面角色的图片编号整体前移（缺底图的只报「未配置角色底图」）。
      `include_missing=True` 仅供需要预排槽位的调用方。
    """
    bindings: list[dict] = []
    missing: list[str] = []
    seen_names: set[str] = set()
    seen_sources: dict[str, int] = {}
    next_index = int(start_index)
    for raw in actors or []:
        name = str(raw).strip()
        if not name or name in seen_names:
            continue
        seen_names.add(name)
        source = str((base_images or {}).get(name) or "").strip()
        if not source:
            missing.append(name)
            if include_missing:
                bindings.append({
                    "name": name, "image_index": next_index,
                    "base_image": "", "has_base_image": False,
                })
                next_index += 1
            continue
        if source in seen_sources:
            bindings.append({
                "name": name, "image_index": seen_sources[source],
                "base_image": source, "has_base_image": True, "shared": True,
            })
            continue
        seen_sources[source] = next_index
        bindings.append({
            "name": name, "image_index": next_index,
            "base_image": source, "has_base_image": True,
        })
        next_index += 1
    return bindings, missing


def beat_cast_text(beats: list[dict] | tuple[dict, ...] | None) -> str:
    """本镜时间分镜的人名扫描文本：只取各段 `description` 与 `subject_motion`。

    不能拿整段 `narrative` 扫描：分镜窗口常包含相邻段落，下一镜才出场的角色会被
    提前算进本镜（示例作品甲镜0 实锤：分镜只演蛮啾，`腓特烈` 却因同窗口正文被绑定成
    图片2）。出场名单只认**这一镜真要演的段**。
    """
    parts: list[str] = []
    for beat in beats or []:
        if not isinstance(beat, dict):
            continue
        for key in ("description", "subject_motion"):
            value = str(beat.get(key) or "").strip()
            if value:
                parts.append(value)
    return "\n".join(parts)


# ── 主体人物性判定（第 115 刀 · 2026-11-14 用户实锤）──────────────────────────
# 判据/状态稿会把「戒指（魔戒/粉戒/誓约戒）」这类**物件**与「蛮啾」这类**生物群像**
# 点名成人物：戒指进了 characters 槽（参考绑定把一枚戒指锁成角色身份），蛮啾占了
# 出场名单。人物槽（出场名单/角色绑定/参考绑定）只收人物；物件与群像保留在叙事与
# 分镜拍里作画面内容。数据驱动：仓库出现新的非人实体时往集合/正则里补一行即可。
NON_PERSON_SUBJECT_NAMES = frozenset({"蛮啾", "戒指", "魔戒"})
NON_PERSON_SUBJECT_RE = re.compile(r"(?:戒|环|圈|绳|链)$")


def is_person_subject(name: str) -> bool:
    """主体名是否指向可绑定的**人物**（物件/群像 ⇒ False）。空名不是人物。"""
    value = str(name or "").strip()
    if not value:
        return False
    if value in NON_PERSON_SUBJECT_NAMES or NON_PERSON_SUBJECT_RE.search(value):
        return False
    return True


def filter_person_subjects(names) -> list[str]:
    """保序剔除非人物主体；其余逐字保留（零回归：人物名单不变）。"""
    return [name for name in (names or []) if is_person_subject(name)]


def narrator_subject_names(narrator: str) -> list[str]:
    """叙事者的全部画面名（本名＋元语言别名），供第一人称主体剔除共用。"""
    name = str(narrator or "").strip()
    ordered = ([name] if name else []) + sorted(scene_illustration._NARRATOR_ALIASES)
    return list(dict.fromkeys(ordered))


def filter_narrator_subjects(
    names, *, narrator: str = "", viewpoint: str = "",
) -> list[str]:
    """第一人称 ⇒ 叙事者（本名＋别名）不占画面主体；第三人称/未指明 ⇒ 原样保留。

    与生产 `filter_anchor_subjects` 的第 2 步同口径，但只做剔除不做吸附/收敛——
    供审阅 `_spec_for` 与生产各自的主体列表共用同一剔除口径（第 115 刀）。
    """
    values = [str(name).strip() for name in (names or []) if str(name).strip()]
    if str(viewpoint or "") != "first_person":
        return values
    drop = set(narrator_subject_names(narrator))
    return [name for name in values if name not in drop]


def shot_cast_names(
    actors: list[str] | tuple[str, ...],
    subjects: list[str] | tuple[str, ...],
    frame_subjects: list[str] | tuple[str, ...],
    known: list[str] | tuple[str, ...],
    *, anchor_text: str = "", beats: list[dict] | tuple[dict, ...] | None = None,
) -> list[str]:
    """视频出场名单（顺序＝角色底图绑定顺序）。

    并集口径：提示词 actors → 锚点 subjects → 帧主体 → 本镜锚点句/时间分镜点名的
    配置角色。只有**配置角色**参与点名扫描；群演/未配置角色保留在 actors 里供审计，
    但不会因正文提及而被拉进名单（用户 2026-11-10：出场角色必须与配置一致）。
    """
    known_names = [str(name).strip() for name in known if str(name).strip()]
    known_set = set(known_names)
    scan = "\n".join([str(anchor_text or ""), beat_cast_text(beats)])
    named = [name for name in known_names if name and name in scan]
    # 第 115 刀：物件/群像（戒指/蛮啾）即便进了配置或点名也不占出场名单——
    # 人物槽只收人物，画面内容留给叙事与分镜拍。
    return filter_person_subjects(list(dict.fromkeys([
        *[str(name).strip() for name in (actors or []) if str(name).strip()],
        *[str(name).strip() for name in (subjects or []) if str(name).strip() in known_set],
        *[
            str(name).strip() for name in (frame_subjects or [])
            if str(name).strip() in known_set
        ],
        *named,
    ])))


# ── 分镜动作归属守卫（2026-11-11）────────────────────────────────────────────
# 用户实锤：`手腕被拽` 既没说是谁的手腕，也没说是谁在拽；`手探出画面/手指在单上点划`
# 也没有归属。NSFW 里两个女角色在场时，`她` 还会指代不明。
_BODY_BINDING = (
    "手腕", "手指", "指尖", "指节", "手掌", "手臂", "胳膊", "手", "腿", "脚", "靴",
    "腰", "肩", "背", "胸", "乳", "臀", "下体", "腹股沟", "大腿", "小臂", "臂弯",
    "锁骨", "柱身", "肉棒", "阴茎", "性器",
)
_BODY_FOR_PRONOUN = set(_BODY_BINDING) - {"眼", "唇", "脸", "头"}
_ACTION_VERBS = (
    "探", "压", "按", "抓", "拉", "拽", "摸", "扣", "扶", "提", "掀", "伸", "停", "点",
    "划", "比", "拢", "悬", "转", "晃", "抬", "落", "穿", "解", "剥", "捏", "揉", "握",
    "抱", "推", "蹭", "拍", "打", "扯", "套", "戴", "摘", "捂", "捧", "托", "撩", "拨",
    "夹", "绞", "缠", "贴", "抵", "顶", "撞", "勾", "咬", "舔", "含", "插", "抽", "射",
    "流", "滴", "绷", "颤", "抖", "伏", "起伏",
)
_AGENT_WORDS = (
    "镜头角色", "叙事者", "我", "你", "他", "她", "风", "光", "日", "月", "海风",
    "夜风", "水", "雨", "手", "脚", "舌", "唇", "牙", "指", "掌",
    "木刺", "门框", "衣带", "石", "墙", "剑", "刀", "绳", "链", "布料", "衣料",
    "袖口", "床单", "婚纱", "裙", "帕", "被褥", "被子",
)
_BODY_START = re.compile("^(?:" + "|".join(_BODY_BINDING) + ")")
_HAS_ACTION = re.compile("|".join(_ACTION_VERBS))
_PERSON_NOUN = re.compile(r"者|人|男|女|兵|卫|角色")
# 「被」作名词（被子/被褥/掀被）不是被动句。
_PASSIVE = re.compile(r"(?<!掀)(?<!盖)(?<!裹)(?<!蒙)被(?!子|褥|单|面|角|沿|窝|下)")
# 只有真正涉及性器官/性状态的拍才强制点名；普通 NSFW 作品里的「她伸手接电文」
# 不强制重复名字（否则每个动作都要写全名，反而淹没动作）。
_NSFW_EXPLICIT = re.compile(
    r"肉棒|柱身|阴茎|性器|下体|腹股沟|内射|射精|白浊|精液|淫|穴|乳|臀"
)


def nsfw_requires_named(text: str, rating: str = "") -> bool:
    """NSFW 且这一拍确实写到性器官/性状态 ⇒ 肢体/器官必须点名。"""
    return str(rating or "").strip().lower() == "nsfw" and bool(
        _NSFW_EXPLICIT.search(text or "")
    )


def ownership_errors(
    text: str, *, cast: list[str] | tuple[str, ...] = (),
    require_named: bool = False,
) -> list[str]:
    """返回分镜文本里的「无主动作 / 无主身体部位 / 代词指代不明」错误。

    - `句首裸身体部位 + 动作`：`手探出画面`、`手指在单上点划`；
    - `被动句缺施动者`：`手腕被拽`、`腰侧被隔布蹭磨`；
    - `require_named=True`（NSFW/两个女角色在场）时，肢体/器官绑定用「她/他」
      且同一句没有点名角色 ⇒ 报错。
    """
    if not text:
        return []
    names = [str(name).strip() for name in cast if str(name).strip()]
    owners = (*_AGENT_WORDS, *names)
    errors: list[str] = []
    # 句子级：用于判断「同一完整句是否已经点名」
    for sentence in re.split(r"[。；;]", text):
        sentence = sentence.strip()
        if not sentence:
            continue
        # 同一句内主语延续：`，` 之内前面出现过主语/名字，后面的裸身体部位就合法；
        # 只有跨 `；`/`。` 换句才要求重新点名（用户 2026-11-11 定案）。
        subject_seen = False
        named_seen = False
        for clause in re.split(r"[，,]", sentence):
            clause = clause.strip("。 ")
            if not clause:
                continue
            clause_has_owner = any(owner in clause for owner in owners)
            clause_has_name = any(name and name in clause for name in names)
            if clause_has_owner:
                subject_seen = True
            if clause_has_name:
                named_seen = True
            if not any(body in clause for body in _BODY_BINDING):
                continue
            if (
                _BODY_START.match(clause) and _HAS_ACTION.search(clause)
                and not subject_seen
            ):
                errors.append(f"无主身体部位：{clause}")
            if _PASSIVE.search(clause):
                after = _PASSIVE.split(clause, 1)[1].lstrip()
                agent_hit = (
                    any(word in after[:8] for word in owners)
                    or bool(_PERSON_NOUN.search(after[:6]))
                )
                if not agent_hit:
                    errors.append(f"被动句缺施动者：{clause}")
            if (
                require_named and not named_seen
                and any(part in clause for part in _BODY_FOR_PRONOUN)
                and re.search(r"[她他]", clause)
            ):
                errors.append(f"NSFW 肢体/器官未点名：{clause}")
    return list(dict.fromkeys(errors))


# 姿势可用性（第 146 刀续，2026-11-22 用户定案）：趴/跪/伏 + 臀呈现的姿势，
# 双手必须留在臀部上，不能撑地/枕臂——手被占住，下一拍的掰开/进入/拉扯就接不上。
_PRESENTING_SUPPORT_TERMS = ("趴", "跪", "伏", "膝", "俯身")
_PRESENTING_HIP_TERMS = (
    "臀肉翘", "臀翘", "翘臀", "撅臀", "臀部朝", "臀朝", "臀肉朝向", "臀肉亮出", "掰开臀",
)
_HANDS_OCCUPIED_TERMS = ("双手被绑", "反绑", "反剪", "被按住双手", "双手被按住")
_PRESENTING_POSE_CONTRACT = (
    "双手放在臀部上（可扶着/掰开臀瓣），不得撑地、枕在臂弯或占用双手；"
    "膝/小腿着地，臀抬起，保持下一拍可直接进入/掰开的姿势"
)


def presenting_pose_contract(text: str) -> str:
    """趴/跪/伏 + 臀呈现 ⇒ 返回手部姿势合同；否则空串（零回归）。

    只做**姿势结构**判定（封闭词表：支撑面 + 臀呈现），不判断剧情语义；
    明确写了双手被绑/被按住 ⇒ 不覆盖（手确实不在臀上）。
    """
    source = str(text or "")
    if any(term in source for term in _HANDS_OCCUPIED_TERMS):
        return ""
    if not any(term in source for term in _PRESENTING_SUPPORT_TERMS):
        return ""
    if not any(term in source for term in _PRESENTING_HIP_TERMS):
        return ""
    return _PRESENTING_POSE_CONTRACT


def _result_instant(anchor: str) -> str:
    """锚点的**结果瞬间**＝尾句（与 `_beat_score` 同口径：动作通常在锚点最后一个分句）。

    图片是定格（用户 2026-11-17：图片仅针对视频第几秒的分镜）：锚点本身常是连续动作
    （「推到指上→粉光爬过→然后睁开眼」），本帧只定格其**最终既成状态**。这里取末句的
    最后一个分句、剥掉「然后/接着」等先后连接词，作为本帧定格焦点交给模型收敛成静止结果。
    ⚠ 只做**结构定位**（封闭：句读切分），不做开放域语义改写（过程→结果由 LLM 链完成）；
    ⚠ 不依赖 beats（beats 会漂移成通用入场模板，锚点才是本帧画面的真源）。
    """
    text = (anchor or "").strip().strip("。！？!? ")
    if not text:
        return ""
    last_sentence = re.split(r"[。！？!?]", text)[-1]
    tail = re.split(r"[，,]", last_sentence)[-1].strip()
    return re.sub(r"^(?:然后|接着|随后|于是|紧接着|继而|而后|最后)\s*", "", tail).strip()


def _clean_scope_text(value: str) -> str:
    """切分后的清理：折叠重复标点、压缩空行、去掉首尾分隔符。

    T175 修（2026-11-26）：锚点从段落中间被挖掉后，拼接处会留下**重复标点**
    （实测 `，，` 与 `。，`）。上下文是喂给模型读的，畸形标点会打断断句、
    让上下文读起来像两件事混在一起。
    """
    cleaned = re.sub(r"([，,。！？!?；;])\s*(?=[，,。！？!?；;])", "", value or "")
    cleaned = re.sub(r"\n{2,}", "\n", cleaned)
    return cleaned.strip(" ，,。;；")


def frame_scope_blocks(narrative: str, anchor: str) -> tuple[str, str, str]:
    """把段落摘录切成「本帧入画 / 锚点之前 / 锚点之后」三块（T171 窗口 · T177 拆分）。

    T171（2026-11-24）的根因不是提示词写得不够狠，而是**数据里没有窗口**：载荷里只有
    「锚点句 + 整段叙事」的一锅粥，模型分不清「这是要画的」还是「这是上下文」，
    于是按整段出画（`establish` 空镜出人、本帧带上下一镜独有细节都是这一条）。

    🔴 T177（2026-11-27）：原来把锚点**前**和锚点**后**拼成一个字符串，统一贴
    「不得画进本帧」。可这两块的语义相反：
    - 前面是**已经发生过的动作**（不该画，只用于推断既成状态/服装/光线/位置）；
    - 后面**可能是同一个画面的另一半**（该画）。
    真机实测：锚点是「仓库外面的天彻底黑下来，帆布缝漏进的那一线光也没了」，
    而紧接着的「灯把两个人的影子投在堆着白纱的墙上」被一起禁掉 ⇒ 模型只剩「墙变黑」可画，
    上一镜的动作却被留成上下文。同理，空镜锚点后的人物细节（她跪在长椅前、肩带、颈圈）
    也被禁，而判据的 `subjects` 明明说她在画面里。

    ⚠ 只切分、不删字（2026-11-10 用户定案「不截成单句」仍然成立）：三块合起来一个字都没丢。
    """
    text = (narrative or "").strip()
    needle = (anchor or "").strip()
    if not text:
        return needle, "", ""
    if not needle:
        return text, "", ""
    index = text.find(needle)
    if index < 0:
        # 锚点被模糊定位/判据改写过：入画用锚点本身，整段退为锚点之前。
        return needle, text, ""
    before = _clean_scope_text(text[:index])
    after = _clean_scope_text(text[index + len(needle):])
    return needle, before, after


def frame_scope_note(narrative: str, anchor: str) -> str:
    """取材窗口的**载荷形态**（进模型 prompt 的唯一写法）：三块带显式标题。

    ⚠ 「锚点之后」不做时间切分（试过取第一句，结果把「她走到石案边坐下」这种**后续动作**
    也归成同一瞬间）。改为**按内容类型**约定：静态可见内容（光影/倒影/陈设/人物位置）
    可用于补全本帧，其中的**动作过程**不得写入——这样「灯把两个人的影子投在墙上」可用，
    「她走到石案边坐下」不用。
    """
    in_frame, before, after = frame_scope_blocks(narrative, anchor)
    lines = [f"【本帧入画（只画这一块）】{in_frame}"]
    if after:
        lines.append(
            "【锚点之后的同段补充（可据其补全本帧的静态可见内容：光影、倒影、陈设、"
            "人物位置；⛔ 不得写入其中的动作过程，也不得画成动作序列）】" + after
        )
    if before:
        lines.append(
            "【锚点之前（已经发生，不得画进本帧；只用于推断既成状态、服装、光线与人物位置）】"
            + before
        )
    return "\n".join(lines)


def with_frame_focus(
    narrative: str, anchor: str, second: int = 0, *, carry: str = "",
    pose_contract: str = "",
) -> str:
    """段落摘录**保持全文**，只在末尾追加「本帧落点」一行。

    用户 2026-11-10 定案：图片输入与高潮点生图同口径（锚点所在段落附近 +
    条目/状态事实），不截成单句；同段多镜靠这一行锚点定位各自那一帧。
    ⚠ 图片是**定格**：必须写「动作结果/静止状态」，不能把锚点里的
    连续动作原样交给模型（否则会画出「走过去→坐下→摊开」的过程）。
    `carry`＝上一拍已成立的体位（分镜 `subject_motion`）；非空时追加
    「【承接上一拍】」子句，只承接体位、不重画上一拍动作（第 146 刀）。
    """
    text = (narrative or "").strip()
    needle = (anchor or "").strip()
    where = f"第 {int(second)} 秒" if int(second or 0) > 0 else "首帧"
    # 2026-11-10 复审（用户口径：图片是定格结果，不是过程）：只说「不写过程」小模型会
    # 把整段的后续动作一并画进去（镜 10 首帧写了掀被坐起）。这里显式限定「只取锚点这一
    # 瞬间」，段落其余文字只用于场景/服装/光线等静态事实；并给出英文静态句要求。
    focus = (
        f"【本帧落点】{where}的定格画面（只画这一瞬间）：本帧的人物姿态与动作结果只取锚点这一句，"
        "段落里锚点之前或之后的动作只用于确定场景、服装、光线与人物位置，不得画进本帧；"
        "只写这一秒已经呈现的静止状态与动作结果（站定/坐定/躺定/停住），"
        "不写过程、不写后续动作；英文用静态句（stands/sits/lies/rests），"
        "不用 walking/entering/reaching 等进行时"
    )
    if needle:
        # ①（2026-11-17 用户定案「①+②都落」）：锚点本身是连续动作时，「只取锚点这一句」
        # 仍会把整句过程交给模型（镜06「推戒→粉光爬→然后睁眼」被画成动作序列）。这里**追加**
        # 一条结果瞬间收敛子句：把焦点钉到锚点尾句的既成状态，指示模型把先后过程收敛成这一帧
        # 的静止结果。⚠ 追加式：现有 marker 逐字保留（只取锚点这一句/不得画进本帧/不写过程），
        # 锚点仍在结尾（既有锁全绿）；单句静态锚点 ⇒ 尾句即该句，子句是无副作用的澄清。
        instant = _result_instant(needle)
        if instant:
            focus = (
                f"{focus}；锚点若含连续动作，只定格其最终结果瞬间（{instant}这一秒已经呈现的既成状态），"
                "把先后过程收敛成这一帧的静止结果，不得画成动作序列"
            )
        # ②（2026-11-21 用户定案「按落点秒切片」）：锚点句里连动的动作/姿势要素**按落点秒取用**——
        # 跪坐+扶膝+前倾是首帧 ⇒ 首帧图只画这三项（解扣+起身属于下一拍，不画**不是缺陷**）；
        # 落点秒定在解扣拍 ⇒ 首帧姿势仍成立（跪坐扶膝继续）+解扣当刻呈现。旧「收敛」指令的病
        # 不是切，是**没有按秒切的规则**（镜02 只剩跪坐、扶膝前倾同秒要素也丢了）。
        # ③ 无出处接触细节禁令（镜01「面颊紧贴木凳」：正文只写趴在长椅上偏过头，「紧贴」
        # 是模型自造的接触）——「具体化必须有出处」落到接触细节层。
        focus += (
            "；锚点句里连动的动作与姿势要素**按落点秒取用**：落点秒之前已完成的动作写成既成状态"
            "（结果仍在画面里，如跪坐扶膝的姿势在解扣拍仍然成立）；落点秒当刻的姿势是画面主体，"
            "同一秒并发的姿势要素（跪坐+双手扶膝+身体前倾这类同时成立的体态）必须逐项写全、一项不丢；"
            "落点秒之后才发生的动作（如解开外套、起身走向窗边属于下一拍）不画不写——按秒取舍后的提示词没有缺陷；"
            "正文没写的身体接触细节（面颊紧贴、压住、贴住这类）不得自造"
        )
        # ④ 承接继承（镜03 体位推断，2026-11-21 用户定案）：段落里锚点之前的动作若构成
        # **仍然成立的姿势**（锚点句没有起身/换位/转身），该姿势延续为本帧体位，视角由此推断
        # （上一拍人物背对叙事者、俯身撑在桌沿 ⇒ 本帧叙事者在后方，镜头从后方看她的背与桌沿）；
        # 只有明确写了位移/换姿才按新状态画。
        # ⚠ 这是对「锚点之前或之后的动作不得画进本帧」的**姿势继承例外**：动作不画，姿势成立。
        if text:
            focus += (
                "；段落里锚点之前的动作若构成仍然成立的姿势（锚点句没有起身、换位、转身），"
                "该姿势延续为本帧体位，只有明确写了位移或换姿才按新状态画"
            )
        # ⑦ 视角写法（2026-11-22 用户定案）：第一人称的机位**不是随便给的**，它由
        # 「本帧体位 ＋ 后续动作发生在主体哪一侧」推出来。用户原话：「从 pov 角色扮演的
        # 视角看画面……画面描述了跪地趴地翘起臀部，且后续动作是主角 sex，这个动作能判断的
        # 仅可能是后入 ⇒ 角色位置在后方 ⇒ pov 拍摄视角就是从后方看到的」。
        # ⚠ 只给**推理链与措辞规范**，方位必须由本帧事实推出——这里不硬塞「身后」。
        focus += (
            "；【视角写法·第一人称】机位只能由本帧事实推出来，三步不可跳："
            "① 先定**主体朝向**——看体位（跪/趴/伏/坐/躺）＋ 后续动作落在主体的哪一侧"
            "（动作落在她身后 ⇒ 主体背对叙事者；落在她正面 ⇒ 主体面朝叙事者）；"
            "② 再由朝向定**叙事者站位**（主体背对 ⇒ 叙事者在主体身后；面朝 ⇒ 身前；侧转 ⇒ 侧位）；"
            "③ 最后才写**视角措辞**——提示词里只写「叙事者视线·<方位>·<高度>，看向<具体可见部位>」，"
            "方位取「身后/身前/侧面」，高度取「平视/略俯视/略仰视」；"
            "⛔ 不得用 from behind / rear view / back view / side view / from above 这类**旁观机位英文词**"
            "（那是第三人称的机位词汇，写进去等于把镜头搬到画面外），"
            "也不得写「镜头在某人上方/一侧」这种把镜头当第三者的句子。"
            "示例（中性场景）：人物背对叙事者俯身撑在桌沿、下一拍动作落在她身后 ⇒ 本帧写"
            "「叙事者视线·身后·略俯视，看向她的背、腰与桌沿」——"
            "而不是「从侧面看她俯身的全身」"
        )
        # ⑤ 上一拍体位显式承接（2026-11-22 用户定案「追根溯源，不做单例特别优化」）：
        # 分镜的 narrative 只摘锚点所在**自然段**，体位常写在上一段/上一拍（真机 -13-2：
        # 锚点段只有「她把额头抵在木板上」，跪伏与「膝盖磕在木板上」在上一拍）。
        # 模型拿不到上一拍 ⇒「木板」失去支撑面语境，被译成 plank wall。这里把**上一拍
        # 已解析出的体位**（计划 `subject_motion`）作为承接事实随落点块下传——它不是
        # 新事实，只是把分镜计划已经判对的那一拍接到本帧，避免编译层重新猜。
        if carry:
            focus += (
                f"；【承接上一拍】上一拍已成立的体位：{carry}；本帧不重画上一拍动作，"
                "只把其中仍然成立的体位承接为本帧姿势，并据此判定身体与支撑面的关系"
                "（膝、胸腹、额头贴的是哪个面，由承接体位决定，不得换成另一个平面）"
            )
        # ⑥ 姿势可用性（2026-11-22 用户定案「双手放在臀部上，不要撑地，后续动作才能延伸」）：
        # 只在「趴/跪/伏 + 臀呈现」的姿势成立；由 `build_shot_requests` 确定性判定后传入。
        # 动作不重画，但手的位置要为下一拍保留——撑地的手会把手占住，下一拍无法自然掰开/进入。
        if pose_contract:
            focus += (
                f"；【姿势可用性】{pose_contract}；手部位置是本帧硬事实，"
                "不得改写成撑地、枕在臂弯或扶在长椅上的占用手姿势"
            )
        focus = f"{focus}；锚点：{needle}"
    # T171（2026-11-24）：载荷里必须先给**取材窗口**再给落点说明——「只画本帧」从此是
    # 两个带标题的字段（入画/仅推断），不再是一锅粥段落 + 一句请求。
    # ⚠ 只有「段落 + 锚点」俱全才有窗口可切；空段（单句直喂）保持零回归，
    #   否则会多出一个只有入画块的壳。
    scope = frame_scope_note(text, needle) if (needle and text) else text
    return f"{scope}\n{focus}" if scope else focus


_FIRST_INSERT_RE = re.compile(r"(?:扎(?:在|入|进)|插(?:入|进)|刺(?:入|进)|嵌入|\b(?:drives?|inserts?|pushes?)\b.{0,32}\binto\b)", re.I)
_FIRST_CLOSE_RE = re.compile(r"(?:合上门|关上门|把门合上|拉门框|\b(?:pulls?|pushes?|closes?)\b.{0,22}\bdoor\b)", re.I)
_LATER_DISPLAY_RE = re.compile(r"(?:(?:屏幕|显示屏).{0,26}(?:显示|出现|给出)|在显示屏上给出|\bscreen\b.{0,24}\b(?:displays?|shows?|appears?)\b)", re.I)
_DISPLAY_SURFACE_RE = re.compile(r"屏幕|显示屏|\b(?:screen|monitor|display)\b", re.I)
_EMBEDDED_FACT_RE = re.compile(r"\b(?:(?:is|are|already)\s+)*(?:embedded|inserted|lodged)\s+(?:in|into)\s+", re.I)
_CLOSING_DOOR_FACT_RE = re.compile(r"\bdoor\s+being\s+(?:pulled|pushed)\s+(?:shut|closed)\b(?:\s+by\s+[^,.;]+)?", re.I)
_DOOR_CONTACT_FACT_RE = re.compile(r"\b(door(?: panel| edge)?)\s+(?:(?:is|remains|already)\s+)*(?:pressed|pressing|resting)\s+against\s+", re.I)
_SCREEN_CONTENT_FACT_RE = re.compile(r"\b(screen|display|monitor)\s+(?:(?:is|already)\s+)*(?:displaying|showing)\s+[^,.;]+", re.I)
_SCREEN_GLYPH_COMPARISON_RE = re.compile(r"(?:先前|之前|上一(?:个|次))[^，。！？；]{0,12}(?:字形|符号)[^，。！？；]{0,18}(?:相似|相同|笔画)")


def _storyboard_initial_transitions(facts: list[str], anchor: dict) -> list[str]:
    """回退能从节拍逐字辨认的状态变化。沿用事实中的实体和空间。"""
    beats = anchor.get("video_beats") or []
    if not beats:
        return facts
    evidence = [" ".join(scene_illustration.beat_sources(beat)) or str(beat.get("video_action") or "")
                for beat in beats]
    if _FIRST_INSERT_RE.search(evidence[0]) and sum(bool(_EMBEDDED_FACT_RE.search(fact)) for fact in facts) == 1:
        facts = [_EMBEDDED_FACT_RE.sub("poised just outside ", fact) for fact in facts]
    if _FIRST_CLOSE_RE.search(evidence[0]) and sum(bool(_CLOSING_DOOR_FACT_RE.search(fact)) for fact in facts) == 1:
        facts = [_CLOSING_DOOR_FACT_RE.sub("door open", fact) for fact in facts]
    if _FIRST_CLOSE_RE.search(evidence[0]) and sum(bool(_DOOR_CONTACT_FACT_RE.search(fact)) for fact in facts) == 1:
        facts = [_DOOR_CONTACT_FACT_RE.sub(r"\1 still separated from ", fact) for fact in facts]
    if not _DISPLAY_SURFACE_RE.search(evidence[0]) and any(_LATER_DISPLAY_RE.search(source) for source in evidence[1:]):
        facts = [_SCREEN_CONTENT_FACT_RE.sub(r"\1", fact) for fact in facts]
    return list(dict.fromkeys(facts))


def _show_screen_comparison(beats: list[dict], window: str, *, image_source: str = "") -> None:
    """两次屏显是辨认原文符号变化的证据，沿用同一取景来交代。"""
    if len(beats) < 2:
        return
    ending = beats[-1]
    source = " ".join(scene_illustration.beat_sources(ending))
    if not _SCREEN_GLYPH_COMPARISON_RE.search(source):
        return
    display_sources = [sentence[0].strip() for sentence in re.finditer(r"[^。！？\n]+[。！？]?", window)
                       if _LATER_DISPLAY_RE.search(sentence[0])]
    if len(display_sources) < 2:
        return
    first_source, next_source = display_sources[0], display_sources[-1]
    first_display = next((beat for beat in beats[:-1] if any(
        first_source in part or (_LATER_DISPLAY_RE.search(part) and part in first_source)
        for part in scene_illustration.beat_sources(beat)
    )), None)
    if first_display is None and len(beats) == 4:
        opening, next_display = beats[0], beats[-2]
        if image_source and any(image_source in part for beat in (next_display, ending)
                                for part in scene_illustration.beat_sources(beat)):
            return
        opening_sources = scene_illustration.beat_sources(opening)
        following_sources = scene_illustration.beat_sources(beats[1])
        first_position = window.find(first_source)
        if not (opening_sources and following_sources
                and 0 <= window.find(opening_sources[-1]) < first_position < window.find(following_sources[0])
                and any(part in next_source for part in scene_illustration.beat_sources(next_display))
                and (next_display.get("viewpoint") or "observer") == (ending.get("viewpoint") or "observer")
                and int(opening["duration_s"]) >= 2
                and int(next_display["duration_s"]) + int(ending["duration_s"]) <= 8):
            return
        first_display = {"source": first_source, "video_action": first_source, "duration_s": 2 if opening["duration_s"] >= 3 else 1,
                         "viewpoint": next_display.get("viewpoint") or "observer"}
        opening["duration_s"] -= first_display["duration_s"]
        opening["video_action"] = " ".join(opening_sources)
        ending["duration_s"] += next_display["duration_s"]
        ending["sources"] = [*scene_illustration.beat_sources(next_display), *scene_illustration.beat_sources(ending)]
        ending.pop("source", None)
        source = " ".join(ending["sources"])
        ending["sound_cue"] = str(next_display.get("sound_cue") or "")
        beats[-2:-1] = []
        beats.insert(1, first_display)
    if first_display is None:
        return
    for beat in (first_display, ending):
        beat.update(cut=True, framing="显示屏特写", camera_position="正对显示屏", camera_motion="固定机位")
    ending["subject_motion"] = ""
    ending["video_action"] = (
        "屏幕留在新字形，用与先前字形相同的取景，能看清两者相似的笔画"
        + ("，原先分开的部分已融合在新字形里" if re.search(r"融合|融在一起|合为一体", source) else "")
    )
    if not re.search(r"说|发声|声音|响|喊|低语|念出|叫", source):
        ending["sound_cue"] = ""


def apply_storyboard_reference_frame(scene: dict, anchor: dict, *, fallback_evidence: str = "") -> bool:
    """画面提取与本段正文分流。旧锚点或没有独立画面事实仍走原取材路径。"""
    if not scene_illustration.storyboard_reference_plan(anchor):
        return False
    initial = anchor.get("image_timing") == "first"
    opening_facts = scene_illustration._normalize_image_facts(scene.get("image_facts"))
    if initial:
        opening_facts = _storyboard_initial_transitions(opening_facts, anchor)
    facts, _conflicts = scene_illustration.storyboard_opening_facts(opening_facts, anchor.get("result_facts"))
    if not facts and not fallback_evidence:
        return False
    opening = "\n".join(facts) or fallback_evidence
    scene.update(initial_frame=initial, image_facts=facts, narrative=opening, protected_narrative=opening)
    for key in ("draft_prompt", "visual_facts", "scene_anchor", "action_sequence", "encounter"):
        scene.pop(key, None)
    return True


_STORYBOARD_DIALOGUE_RE = re.compile(r'「[^」]*」|『[^』]*』|“[^”]*”|"[^"\n]*"')


def resolve_storyboard_viewpoint(anchor: dict, window: str, *, narrator: str = "", preference: str = "") -> dict:
    """按本段本拍明确的观看动作分配眼位。输出拍与参考图共用这一份结论。"""
    if not scene_illustration.storyboard_reference_plan(anchor):
        return anchor
    opening, closing = str(anchor.get("anchor") or ""), str(anchor.get("clip_end") or "")
    end_offset = anchor.get("anchor_offset")
    start = _anchor_start(window, opening, end_offset) if isinstance(end_offset, int) else window.find(opening)
    end = window.find(closing, start) if closing and start is not None and start >= 0 else -1
    window = window[start:end + len(closing)] if start is not None and start >= 0 and end >= 0 else ""
    unquoted = _STORYBOARD_DIALOGUE_RE.sub(lambda match: " " * len(match[0]), window)
    actor = "|".join(re.escape(name) for name in (narrator.strip(), "我") if name)
    gaze = re.compile(
        rf"(?:^|[。！？；，、\n]\s*)(?:在)?(?:{actor})(?:的视野中|眼前|(?:抬眼|低头|转头|回头|转身)?"
        r"(?:终于|这才|才|就|便|清楚地|突然|猛然|只)?(?:看见|看到|看向|望向|望见|瞥见|目光落在|视线落在))"
    )
    eye_view = re.compile(rf"^\s*(?:在)?(?:{actor})(?:的视野[中里]|的眼前[，,：:]|眼前[，,：:])")
    hidden = re.compile(r"(?:并未|没能|没有|没|未曾|无法|不能)看见|看不见|未察觉|毫无察觉|浑然不觉")
    previous_view = ""
    beat_offset = 0
    beats: list[dict] = []
    for raw in anchor.get("video_beats") or []:
        beat = dict(raw)
        evidence = str(beat.get("pov_source") or "").strip()
        sources = scene_illustration.beat_sources(beat)
        local_sources = [unquoted[position:position + len(source)] for source in sources
                         if (position := window.find(source, beat_offset)) >= 0]
        evidence_is_local = bool(evidence) and any(evidence in source for source in local_sources)
        eye_view_source = next((source for source in local_sources if eye_view.search(source)
                                and not hidden.search(source)), "")
        pov = (
            preference != "third_person" and (
                eye_view_source or (beat.get("viewpoint") == "pov" and evidence_is_local
                                      and bool(gaze.search(evidence)) and not hidden.search(evidence))
            )
        )
        view = "pov" if pov else "observer"
        if view == "observer" and (beat.get("viewpoint") == "pov" or video_prompt._beat_viewpoint(beat) == "pov"):
            for key in ("camera_position", "framing"):
                beat[key] = ""
        elif view == "pov" and beat.get("viewpoint") != "pov":
            beat.update(camera_position="", framing="", subject_motion="",
                        video_action=eye_view.sub("", eye_view_source).lstrip("，,：: "))
        if previous_view and previous_view != view:
            beat["cut"] = True
        beat["viewpoint"] = view
        for source in sources:
            offset = window.find(source, beat_offset)
            if offset >= 0:
                beat_offset = offset + len(source)
        beats.append(beat)
        previous_view = view
    return {**anchor, "video_beats": beats}


@dataclass
class ShotPlanItem:
    """一个镜头 = 从某个锚点出发的一段视频。"""

    shot_index: int              # 起始锚点下标（正文序）
    shot_type: str               # establish / cut / move / move_single
    start_anchor: str
    end_anchor: str             # 仅 move：正文窗口终点（不是视频尾帧）；其余空串
    transition_desc: str         # move / move_single / 运镜型 establish
    duration_s: int
    video_mode: str              # shot_establish / shot_establish_move / shot_cut / ...
    image_key: str
    end_image_key: str           # 旧 firstlast 兼容字段；全局单图恒空
    start_offset: int | None = None
    end_offset: int | None = None
    framing: str = ""            # 景别/角度（胸部俯拍、脚部特写…）
    camera_motion: str = ""      # 机位怎么动
    subject_motion: str = ""     # 主体怎么动（固定机位也必须有）
    sound_cue: str = ""          # 触发本镜的声音/事件
    image_timing: str = "start"  # 图片相对本镜的位置：start/mid/end/at（at=锚点落在第 N 段）
    image_time_s: int = 0        # 图片对应的**具体秒数**（首帧=0，at=该段起点，中段/尾帧按比例）
    locale: str = ""            # 该镜所在地点（判据给；空=回落全局 locale）
    paragraphs: list[int] = field(default_factory=list)  # 覆盖账本：本帧覆盖的自然段号
    video_beats: list[dict] = field(default_factory=list)  # 关键帧内部时间轴（段间硬切）
    scene_key: str = ""          # 同场景分组键（scene-0/scene-1…）
    scene_anchor: str = ""       # 同场景共用的空间/陈设锚点（自动派生，非手工）
    scope_end_offset: int | None = None
    initial_frame: bool = False
    image_source: str | None = None  # None 为旧选拍；空串为显式 at 出处无效

    @property
    def image_selection_timing(self) -> str:
        return "first" if self.initial_frame else self.image_timing


@dataclass
class ShotPlan:
    sequence_id: str
    total_shots: int
    total_duration_s: int
    items: list[ShotPlanItem]
    warnings: list[str] = field(default_factory=list)
    # 角色名 → 当前服装锚点（从 `<status>` 的 `[在场]` 括号自动解析）。
    wardrobe_by_actor: dict[str, str] = field(default_factory=dict)
    # 场景键 → 场景卡（空间/建筑/陈设/光线/机位；空场景环境图的上游）。
    scene_cards: dict[str, dict] = field(default_factory=dict)


def _visible_text(text: str) -> str:
    try:
        return image_prompt_extract.visible_narrative_text(text or "")
    except Exception:  # noqa: BLE001 [EXC-保留] 纯兜底：可见正文解析失败不影响分镜计划
        return text or ""


# 分镜锚点的模糊定位阈值（第 167 刀 · C）：近似复制（中间少/改几个字）要能被认出来，
# 但真正的「判据幻觉」必须落 missing。用匹配块总长/锚点长度，不用最长连续块。
ANCHOR_FUZZY_MIN_RATIO = 0.8


def _locate_tiered(text: str, anchor: str) -> scene_illustration.AnchorLocation:
    """分镜锚点三级定位：exact / fuzzy / missing（**绝不回退高潮段**）。

    返回 `{tier, offset, similarity}`；missing 的 offset 为 None。
    """
    if not str(anchor or "").strip():
        return {"tier": "missing", "offset": None, "similarity": 0.0}
    return scene_illustration.illustration_anchor_location(
        text or "", anchor,
        allow_climax_fallback=False,
        fuzzy_min_ratio=ANCHOR_FUZZY_MIN_RATIO,
        fuzzy_scoring="blocks",
    )


def locate_shot_anchor(text: str, anchor: str) -> scene_illustration.AnchorLocation:
    """公开入口：分镜锚点三级定位（生产派发层与计划层共用同一判据）。"""
    return _locate_tiered(text, anchor)


def _locate(text: str, anchor: str) -> int | None:
    """锚点在正文里的**原始**句末偏移（分镜口：定位不到返回 None）。

    分镜窗口/同场景判定要看两锚点之间的原文，**不能先吸附到段尾**（同段两个锚点
    会塌成同一偏移）；真正建槽时由下游再按段落吸附。
    """
    return _locate_tiered(text, anchor)["offset"]


def same_scene(prev: dict, cur: dict, text: str) -> bool:
    """两个锚点之间是否没有显式场景切换。

    只在两处都能定位时才判定；定位不到 ⇒ False（move 降级 cut，宁硬切不乱晃）。
    """
    prev_off = prev.get("anchor_offset")
    cur_off = cur.get("anchor_offset")
    if prev_off is None or cur_off is None:
        return False
    if cur_off <= prev_off:
        return False
    between = (text or "")[prev_off:cur_off]
    return not any(cue in between for cue in SCENE_SHIFT_CUES)


# ── 连续锚点（2026-11-12）────────────────────────────────────────────────────
# 用户实锤：在验证脚本里逐镜写死 anchor 只能救一次，全自动生产必须从正文/状态块
# 自己派生。scene_anchor＝同场景各镜共用的空间/陈设事实；wardrobe_anchor＝同角色
# 当前服装事实。两者都只做「有据提取」，正文/状态没写就不编。
_SCENE_CUE_RE = re.compile(
    r"门|窗|墙|台|毯|廊|厅|房|仓|院|街|桥|梯|桌|床|地|顶|灯|幕|帷|柱|梁|阶|路|柜|镜|帘|纱|烛",
)
CLOTHING_CUES = (
    "婚纱", "礼服", "长裙", "短裙", "纱裙", "连衣裙", "旗袍", "裙装",
    "长袍", "战袍", "袍服", "袍子", "西装", "制服", "校服", "修女服",
    "外套", "风衣", "衬衫", "毛衣", "针织", "卫衣", "睡衣", "浴衣", "上衣",
    "白衣", "黑衣", "红衣", "铠甲", "甲胄", "披风", "斗篷",
    "头纱", "面纱", "项圈", "领带", "围裙", "围巾", "腰带", "束腰",
    "胸衣", "内衣", "泳装", "比基尼", "高跟鞋", "靴子", "丝袜", "手套", "帽子", "裸",
)
# 旧私有名保留：`parse_wardrobe_anchors` 与既有测试都按这个名引用；
# 2026-11-12 起角色状态卡（`character_state_card`）也从这里取词表，公开名作单一真源。
_CLOTHING_CUES = CLOTHING_CUES
# 场景地标只收「建筑/空间固定物」，不收花桶、酒杯这类可移动道具——后者出现在
# 建立镜不代表后续每镜都要有，硬塞会把特写拍成仓库全景。
_SPATIAL_LANDMARK_RE = re.compile(
    r"(?:木|侧|大|后|前|正|铁|旧|新|白|红|石|雕花|双开)?"
    r"(?:门框|侧门|木门|大门|红毯|地毯|木板台|台子|台前|走廊|长廊|仓库|礼堂|大厅|卧室|寝殿|房间|窗|墙)"
)
_GENERIC_ACTOR_NAMES = frozenset({"我", "你", "玩家", "{{user}}"})
# 分镜分组只认**显式转场**：人物入场/走近/时间词（走进、来到、片刻后、此时）都不换场；
# 「——」在正文里常是台词破折号，只有整行 `——`/`***` 才算分隔线。
_SCENE_GROUP_CUES = ("镜头一转", "转场", "另一边")
_SCENE_GROUP_RULE_RE = re.compile(r"(?m)^\s*(?:—{2,}|\*{3,})\s*$")
# 「隐含换场」判据（2026-11-23 · 用户实锤「场景锚点从槽2开始卡死，全是同一处场景」）：
# 上面三条只认**显式**转场词，连续叙事里主体走出空间（「停在铁门外面」）判不出来 ⇒
# 后续所有镜头共用前一个场景的空间锚点，机位失去依据。
# ⚠ 判据必须**保守**：光有位置词不算（「门外传来脚步声」人在门内，仍是同一场），
#   必须出现**位移动词 + 新位置**才算换场。
_SPACE_EXIT_RE = re.compile(
    r"(?:走到|走进|走入|来到|停在|行进|跨出|出了|走出|离开|挪到|移到|回到|退到|钻出)"
    r"[^，。；;！？!?]{0,10}?"
    r"(?:门外|门外面|外面|屋外|院外|墙外|窗外|走廊|长廊|另一间|隔壁|楼下|楼上|台阶|室外)"
)


def _space_exit_cue(anchor: str) -> bool:
    """本锚点句是否写明「主体已离开原空间」（隐含换场）。

    与 `_scene_shift_between` 分工：那条看**两锚点之间**有没有转场词，本函数看**当前锚点
    自身**有没有「位移到另一个空间」。两者都不命中 ⇒ 视为同一场（零回归）。
    """
    return bool(_SPACE_EXIT_RE.search(str(anchor or "")))


def _scene_shift_between(text: str, prev_off: int | None, cur_off: int | None) -> bool:
    if prev_off is None or cur_off is None or cur_off <= prev_off:
        return False
    between = (text or "")[prev_off:cur_off]
    if "镜头一转" in between or "转场" in between:
        return True
    # 「另一边的乳房」是身体部位，不是场景切换。
    if re.search(r"另一边(?!的)", between):
        return True
    return bool(_SCENE_GROUP_RULE_RE.search(between))


def _anchor_start(text: str, anchor: str, offset: int | None) -> int | None:
    """锚点句首偏移：优先按原文逐字回找；判据改写过的锚点退回所在句首。"""
    if offset is None:
        return None
    value = str(anchor or "")
    if value:
        found = (text or "").rfind(value, 0, offset)
        if found >= 0:
            return found
    cut = max(((text or "").rfind(mark, 0, offset) for mark in "。！？!?；;\n"), default=-1)
    return 0 if cut < 0 else cut + 1


def split_top_level(value: str) -> list[str]:
    """按 `；;、，,` 切分，但忽略括号内的分隔符。

    `[在场]` 的括号里常写「若干，端奶瓶」「白色婚纱，项圈藏在头纱下」——括号内的
    逗号不是角色分隔符，先切开就会把服装状态截断。
    """
    parts: list[str] = []
    buf: list[str] = []
    depth = 0
    for char in value or "":
        if char in "（(":
            depth += 1
        elif char in "）)":
            depth = max(0, depth - 1)
        if char in "；;、，," and depth == 0:
            parts.append("".join(buf))
            buf = []
            continue
        buf.append(char)
    parts.append("".join(buf))
    return [part.strip() for part in parts if part.strip()]


def _norm_actor_name(raw: str) -> str:
    name = re.split(r"[（(：:]", raw or "")[0].strip()
    return re.sub(r"(若干|们|等)$", "", name).strip()


def parse_wardrobe_anchors(present: str) -> dict[str, str]:
    """从 `[在场]` 行解析「角色（服装状态）」；动作/数量括号不算服装锚点。

    例：`腓特烈（白色婚纱，项圈藏在头纱下），蛮啾（若干，端奶瓶）`
    → `{"腓特烈": "白色婚纱，项圈藏在头纱下"}`。
    `[衣着]` 是全局服装真源，不在这里重复解析。
    """
    anchors: dict[str, str] = {}
    for clause in split_top_level(present):
        hit = re.match(r"^(.+?)[（(](.+)[）)]\s*$", clause)
        if hit:
            name, detail = _norm_actor_name(hit.group(1)), hit.group(2).strip()
        else:
            hit = re.match(r"^(.+?)[：:]\s*(.+)$", clause)
            if not hit:
                continue
            name, detail = _norm_actor_name(hit.group(1)), hit.group(2).strip()
        if not name or name in _GENERIC_ACTOR_NAMES or not detail:
            continue
        if not any(cue in detail for cue in _CLOTHING_CUES):
            continue
        anchors[name] = f"{anchors[name]}，{detail}" if name in anchors else detail
    return anchors


def _wardrobe_key(name: str, wardrobe_by_actor: dict[str, str]) -> str:
    if name in wardrobe_by_actor:
        return name
    # 判据/正文常用全名或简称（腓特烈大帝 ↔ 腓特烈），不做编辑距离，只认包含关系。
    for key in wardrobe_by_actor:
        if key and (key in name or name in key):
            return key
    return ""


def wardrobe_anchor_for(
    actors: list[str] | tuple[str, ...], wardrobe_by_actor: dict[str, str] | None,
) -> str:
    """按本镜出场角色取服装锚点；只写角色名与状态块已给的服装，不编造。"""
    mapping = wardrobe_by_actor or {}
    parts: list[str] = []
    for raw in actors or []:
        name = str(raw).strip()
        if not name:
            continue
        key = _wardrobe_key(name, mapping)
        if key:
            parts.append(f"{name}：{mapping[key]}")
    return "；".join(dict.fromkeys(parts))


def _locale_similar(prev: str, cur: str) -> bool:
    """两个 locale 是否指向同一场景；任一为空 ⇒ 不据此判切换（保守）。"""
    left, right = _bigrams(prev or ""), _bigrams(cur or "")
    if not left or not right:
        return True
    overlap = len(left & right) / max(1, min(len(left), len(right)))
    return overlap >= 0.34


_ANCHOR_MARKUP_RE = re.compile(
    r"</?(?:content|center|think|analysis|reasoning|details|summary)\b[^>]*>", re.I)


def _strip_markup(value: str) -> str:
    """剥正文里的结构化标记（`<content>` 等）——它们不是场景/画面事实。

    真机实锤（2026-11-22 审阅稿）：13 个槽的「场景锚」全部显示成
    `<content> 仓库的窗子被蛮啾用旧帆布蒙了一半…` —— `roleplay` 输出里的
    `<content>` 包裹标记被当成场景文本原样下发给了提示词编译器。
    """
    return _ANCHOR_MARKUP_RE.sub("", str(value or ""))


def _scene_window(
    text: str, start: int | None, next_start: int | None, *, boundary: int | None = None,
    start_bound: int | None = None,
) -> str:
    """取该镜所在自然段的**空间描述**；对白与「本帧落点」不算场景事实。

    `boundary`＝上一场景最后一镜的锚点偏移。场景切换句（「镜头一转」）通常写在
    新场景首镜**之前**，只从首镜锚点往后取会把「卧室里只有床头的灯亮着」漏掉。
    """
    if start is None:
        return ""
    paragraph_start = (text or "").rfind("\n\n", 0, start)
    paragraph_start = 0 if paragraph_start < 0 else paragraph_start + 2
    # 首镜从**段落开头**取：场景设定句常写在锚点动作句之前（「雨夜，面馆玻璃门…」）。
    begin = paragraph_start
    if boundary is not None and 0 <= boundary <= start:
        between = (text or "")[boundary:start]
        cue_pos = max((between.rfind(cue) for cue in _SCENE_GROUP_CUES), default=-1)
        if cue_pos >= 0:
            begin = boundary + cue_pos
        else:
            landmarks = list(_SPATIAL_LANDMARK_RE.finditer(between))
            if landmarks:
                # 新场景的地标常写在首镜动作之前（「卧室的门被推开…」）；从最后一条
                # 地标所在**整句**开始，把同句的床/窗帘/床头柜一起带进空间锚点。
                pos = landmarks[-1].start()
                cut = max((between.rfind(mark, 0, pos) for mark in "。！？!?；;\n"),
                          default=-1)
                begin = boundary + (cut + 1 if cut >= 0 else pos)
            else:
                begin = max(paragraph_start, boundary)
    if start_bound is not None:
        begin = max(begin, start_bound)
    paragraph_end = (text or "").find("\n\n", start)
    if paragraph_end < 0:
        paragraph_end = len(text or "")
    end = paragraph_end
    if next_start is not None and start < next_start < paragraph_end:
        # 同段多镜：不能把后面镜头的动作也并进场景锚点。
        end = next_start
    window = (text or "")[begin:end]
    window = re.sub(r"[「“][^」”\n]{0,200}[」”]", " ", window)
    window = window.replace("【本帧落点】", " ")
    window = re.sub(
        r"^(?:镜头一转|片刻后|此时|另一边|回到|转场)[，,：:\s]*", "", window.strip(),
    )
    window = re.sub(r"\s+", " ", window).strip(" ，。；;、")
    if len(window) > 200:
        cut = max(window.rfind(mark, 0, 200) for mark in "。！？!?；;")
        window = window[:cut + 1] if cut > 60 else window[:200]
    return _strip_markup(window).strip(" ，。；;、")


def _scene_landmarks(items: list[dict], group: list[int], window: str) -> list[str]:
    """汇总本场景各镜提到的固定地标（侧门/门框/红毯…），补进共用空间锚点。

    建立镜可能只写「木门前」，而「侧门」只出现在入场镜的动作句里；不把这类
    地标汇总进来，后续特写就会丢掉空间参照（用户 2026-11-11 实锤）。
    """
    landmarks: list[str] = []
    for index in group:
        item = items[index]
        texts = [str(item.get("anchor") or "")]
        for beat in item.get("video_beats") or []:
            if isinstance(beat, dict):
                texts.append(str(beat.get("description") or ""))
        for text in texts:
            for match in _SPATIAL_LANDMARK_RE.finditer(text):
                landmark = match.group(0)
                if not landmark or landmark in window or landmark in landmarks:
                    continue
                landmarks.append(landmark)
                if len(landmarks) >= 6:
                    return landmarks
    return landmarks


def assign_scene_anchors(
    items: list[dict], text: str, *, warnings: list[str] | None = None,
    continuity_locale: str | None = None,
) -> list[dict]:
    """给每个锚点写 `scene_key` / `scene_anchor`（同场景共用一个空间锚点）。

    分组：① `same_scene` 判显式切换词；② 判据给了不同 `locale` 且不相似时也切开。
    锚点：优先 establish（环境空镜信息最全），否则取空间线索最多的一镜；窗口取
    该镜所在自然段，同段多镜只取到下一锚点为止。

    第 167 刀（C 三级定位）：
    - missing（判据幻觉）⇒ **丢槽 + 告警**，绝不回退高潮段；
    - fuzzy（近似复制）⇒ 定位到最近段落并记 `anchor_relocated/anchor_similarity`；
      若与前一 establish 落在同一 offset ⇒ 判为幽灵场的重复建立镜，去重 + 告警。
    """
    if not items:
        return items
    kept: list[dict] = []
    used: dict[int, int] = {}
    for index, item in enumerate(items):
        anchor = str(item.get("anchor") or "")
        existing = item.get("anchor_offset")
        if existing is not None:
            location: scene_illustration.AnchorLocation = {
                "tier": "exact", "offset": int(existing), "similarity": 1.0,
            }
        else:
            location = _locate_tiered(text, anchor)
        offset = location["offset"]
        if offset is None:
            if warnings is not None:
                warnings.append(f"锚点定位失败（已丢槽）：{anchor[:24]}")
            continue
        # 模糊定位的 offset 是「对齐跨度末尾」，与逐字命中的句末会差几个标点/缺字；
        # 按锚点长度给容差，近似复制落回被复制那一镜才算同位。
        tolerance = min(24, max(4, len(anchor) // 5))
        nearest = min(used, key=lambda off: abs(off - offset)) if used else None
        previous_index = used.get(nearest) if nearest is not None else None
        if (
            location["tier"] == "fuzzy"
            and nearest is not None
            and previous_index is not None
            and abs(nearest - offset) <= tolerance
        ):
            prev_type = scene_illustration.normalize_shot_type(
                items[previous_index].get("shot_type"))
            cur_type = scene_illustration.normalize_shot_type(item.get("shot_type"))
            if "establish" in (prev_type, cur_type):
                if warnings is not None:
                    warnings.append(
                        f"近似锚点与第 {previous_index + 1} 镜同位（已去重）：{anchor[:24]}")
                continue
        used[offset] = index
        item["anchor_offset"] = offset
        if location["tier"] == "fuzzy":
            item["anchor_relocated"] = True
            item["anchor_similarity"] = location["similarity"]
        kept.append(item)
    items = kept
    if not items:
        return items
    offsets: list[int | None] = [item.get("anchor_offset") for item in items]
    starts: list[int | None] = [
        _anchor_start(text, str(item.get("anchor") or ""), item.get("anchor_offset"))
        for item in items
    ]
    groups: list[list[int]] = []
    previous_locale = continuity_locale or ""
    for index, item in enumerate(items):
        same = not groups or not _scene_shift_between(text, offsets[index - 1], offsets[index])
        if continuity_locale is not None:
            begin = (offsets[index - 1] or 0) if groups else 0
            evidence = text[begin:offsets[index]]
            if not same or (not groups and _scene_shift_between(text, 0, offsets[index])):
                previous_locale = ""
            if item.get("scene_source_span"):
                item["scene_locale"] = str(item.get("locale") or previous_locale)
            else:
                item["scene_locale"] = scene_card.resolve_scene_locale(
                    str(item.get("locale") or ""), evidence, previous_locale,
                    require_room_evidence=scene_illustration.storyboard_reference_plan(item),
                )
            if (not item.get("scene_source_span") and item["scene_locale"] == previous_locale
                    and _space_exit_cue(str(item.get("anchor") or ""))):
                item["scene_locale"] = ""
            previous_locale = item["scene_locale"]
        if not groups:
            groups.append([index])
            continue
        previous = items[index - 1]
        # ⚠ 同一锚点（正文偏移相同）**不可能换场**：判据常给同一句两次（一次特写一次中近景），
        # 而 locale 会各猜一个（「畜栏」「室内」「卧室」）⇒ 旧逻辑据此切场，把本该合成
        # 「一图多拍」的同句拆成两支视频（2026-11-20 堕落全文覆盖实测：镜 16/17、30/31）。
        if same and offsets[index] != offsets[index - 1]:
            if continuity_locale is None:
                same = _locale_similar(str(previous.get("locale") or ""), str(item.get("locale") or ""))
            else:
                left = scene_card.scene_location_identity(previous["scene_locale"])
                right = scene_card.scene_location_identity(item["scene_locale"])
                same = not (right and left != right and (left or previous["scene_locale"]))
        # 隐含换场（2026-11-23）：本锚点写明「位移到另一个空间」（停在铁门外面）⇒ 切场。
        # ⚠ 只在偏移不同（不是同句多景别）且 `_SPACE_EXIT_RE` 命中时才切；零命中零回归。
        if same and not item.get("scene_source_span") and offsets[index] != offsets[index - 1] and _space_exit_cue(
            str(item.get("anchor") or "")
        ):
            same = False
        if same:
            groups[-1].append(index)
        else:
            groups.append([index])
    room_boundaries: dict[int, int] = {}
    if continuity_locale is not None:
        for group in groups[1:]:
            first = group[0]
            previous_end, start = offsets[first - 1], starts[first]
            if previous_end is not None and start is not None and previous_end <= start:
                boundary = scene_card.room_entry_offset(text[previous_end:start], items[first]["scene_locale"])
                room_boundaries[first] = previous_end + boundary if boundary is not None else start
    for scene_index, group in enumerate(groups):
        candidates = [
            index for index in group
            if scene_illustration.normalize_shot_type(items[index].get("shot_type")) == "establish"
        ] or list(group)
        chosen = max(
            candidates,
            key=lambda index: (
                scene_illustration.normalize_shot_type(items[index].get("shot_type")) == "establish",
                len(_SCENE_CUE_RE.findall(str(items[index].get("anchor") or ""))),
                -index,
            ),
        )
        next_start = starts[chosen + 1] if chosen + 1 < len(items) else None
        first = group[0]
        after_first = room_boundaries.get(first + 1, starts[first + 1] if first + 1 < len(items) else None)
        anchor_text = _scene_window(
            text, starts[first], after_first,
            boundary=offsets[first - 1] if first > 0 and first not in room_boundaries else None,
            start_bound=room_boundaries.get(first),
        )
        if not anchor_text:
            anchor_text = _scene_window(text, starts[chosen], next_start)
        if not anchor_text:
            anchor_text = str(items[chosen].get("anchor") or "").strip()
        # 兜底路径（直接取锚点句）同样要剥标记：`_scene_window` 已剥，这里防漏。
        anchor_text = _strip_markup(anchor_text).strip(" ，。；;、")
        window = anchor_text
        if continuity_locale is not None:
            windows = [anchor_text]
            for index in group[1:]:
                end = room_boundaries.get(index + 1, starts[index + 1] if index + 1 < len(items) else None)
                part = _scene_window(text, starts[index], end, start_bound=offsets[index - 1])
                if part and part not in windows:
                    windows.append(part)
            window = "。".join(windows)
        if all(items[index].get("scene_source_span") for index in group):
            begin = items[first]["scene_source_span"][0]
            end = items[group[-1]]["scene_source_span"][1]
            window = _strip_markup(scene_card.without_scene_dialogue(text[begin:end])).strip()
        elif items[first].get("image_timing") == "scene":
            # 场景图给整间房间复用，收进两次换房间的正文，包含镜头之间的环境段。
            begin = room_boundaries.get(first, (starts[first] or 0) if first else 0)
            next_group = groups[scene_index + 1] if scene_index + 1 < len(groups) else []
            end = room_boundaries.get(next_group[0], starts[next_group[0]]) if next_group else len(text)
            window = _strip_markup(scene_card.without_scene_dialogue(text[begin:end])).strip() or window
        landmarks = _scene_landmarks(items, group, anchor_text)
        if landmarks:
            tail = f"；同场景地标：{'、'.join(landmarks)}"
            anchor_text += tail
            window += tail
        for index in group:
            items[index]["scene_key"] = f"scene-{scene_index}"
            items[index]["scene_anchor"] = anchor_text[:240]
            # 场景卡用完整窗口（含同场景地标后缀）；scene_anchor 只保留前 240 字给提示词。
            items[index]["scene_window"] = window[:1200]
    return items


def _window_weight(item: ShotPlanItem, text: str, next_offset: int | None) -> int:
    """该镜头正文窗口的权重（字符数）；窗口取不到时按锚点文本长度兜底。"""
    if item.start_offset is None:
        return max(1, len(item.start_anchor) * 2 + 20)
    if item.shot_type == "move" and item.end_offset is not None:
        return max(1, item.end_offset - item.start_offset)
    end = next_offset if next_offset is not None else len(text or "")
    return max(1, end - item.start_offset)


def plan_shot_durations(
    items: list[ShotPlanItem], text: str, total_s: int = 0,
    *, caps_duration: int = 0,
) -> tuple[list[int], int, list[str]]:
    """按正文窗口占比把整楼总时长预算分给各镜。

    返回 `(每镜秒数, 实际总秒数, warnings)`。单镜时长按**镜头类型**夹值
    （cut 3–6s / move_single 4–10s / move 5–15s，见 `_SHOT_LIMITS`）；预算不足/超出时
    抬到下限或压到上限并显式告警，绝不静默改口径。
    """
    warnings: list[str] = []
    n = len(items)
    if n <= 0:
        return [], 0, warnings
    # 关键帧自带视频时间轴：段时长就是成片时长，直接采用（不按总预算压缩、不砍近景）。
    beat_totals = [
        sum(int(beat.get("duration_s") or 2) for beat in item.video_beats)
        if item.video_beats else 0
        for item in items
    ]
    if any(beat_totals):
        durations = [
            max(3, min(15, total)) if total else shot_limits(items[index].shot_type)[0]
            for index, total in enumerate(beat_totals)
        ]
        warnings.append(
            "关键帧自带 video_beats 时间轴：按段落合计出片，不按总时长预算压缩",
        )
        return durations, sum(durations), warnings
    # 模板固定时长：只有调用方明确给 caps_duration 且没有总预算时才整批用它。
    if total_s <= 0 and caps_duration > 0:
        warnings.append(
            f"视频模板固定时长 {caps_duration}s：每镜按该值出片，总时长＝{n * caps_duration}s",
        )
        return [int(caps_duration)] * n, int(caps_duration) * n, warnings
    if total_s <= 0:
        visible = _visible_text(text)
        # 覆盖式分镜不设 30s 上限：镜头多就按每镜约 4s 自然增长，不砍镜（用户定案「不要压缩」）。
        estimated = max(n * 4, len(visible) // _CHARS_PER_ESTIMATE_SECOND)
        total_s = max(_DEFAULT_TOTAL_MIN, estimated)
        warnings.append(f"未设视频时长，按正文长度估算整楼总时长 {total_s}s")
    limits = [shot_limits(item.shot_type) for item in items]
    min_total = sum(low for low, _high in limits)
    max_total = sum(high for _low, high in limits)
    if total_s < min_total:
        warnings.append(
            f"总时长 {total_s}s 不足以给 {n} 镜各自下限（合计 {min_total}s："
            f"cut≥3s / move_single≥4s / move≥5s），已抬到 {min_total}s",
        )
        total_s = min_total
    if total_s > max_total:
        warnings.append(
            f"总时长 {total_s}s 超过 {n} 镜各自上限之和 {max_total}s（"
            f"cut≤6s / move_single≤10s / move≤15s），已压到 {max_total}s",
        )
        total_s = max_total

    next_offsets: list[int | None] = [
        items[i + 1].start_offset if i + 1 < n else None for i in range(n)
    ]
    weights = [max(1, _window_weight(item, text, next_offsets[i])) for i, item in enumerate(items)]
    weight_sum = sum(weights) or n
    durations = [
        max(limits[i][0], min(limits[i][1], round(total_s * weight / weight_sum)))
        for i, weight in enumerate(weights)
    ]
    diff = int(total_s) - sum(durations)
    guard = 0
    while diff != 0 and guard < 1000:
        guard += 1
        if diff > 0:
            candidates = [i for i, d in enumerate(durations) if d < limits[i][1]]
            if not candidates:
                break
            # 余量优先补给窗口更长的镜头（权重降序，稳定）
            candidates.sort(key=lambda i: (-weights[i], i))
            for i in candidates[:diff]:
                durations[i] += 1
                diff -= 1
        else:
            candidates = [i for i, d in enumerate(durations) if d > limits[i][0]]
            if not candidates:
                break
            candidates.sort(key=lambda i: (weights[i], i))
            for i in candidates[:abs(diff)]:
                durations[i] -= 1
                diff += 1
    actual_total = sum(durations)
    if actual_total != int(total_s):
        warnings.append(
            f"分镜时长无法精确落在 {total_s}s（实际 {actual_total}s）："
            "按镜头类型夹值（cut 3–6s / move_single 4–10s / move 5–15s）导致",
        )
    return durations, actual_total, warnings


_ENV_COMPOSITIONS = frozenset({"远景", "全景", "环境空镜", "远景/环境空镜", "大远景"})
# 开场环境镜默认沿主动线推近：用户定案「从门前的红地毯运镜延伸到仓库中央的台子上」。
_DEFAULT_ESTABLISH_MOVE = "镜头从场景入口沿主要动线缓慢推近到场景中央，保持空间连续"
# 人物入场拍：判据常把它当「低分过渡」跳过（真机实锤：开场后直接切到婚纱细节），
# 这里做确定性补拍，保证「门一响 → 人走进来(全身)」这一拍永远存在。
_ENTRANCE_CUES = ("走进", "推门", "进门", "踏入", "迈进来", "从侧门", "跨进门", "走进来")
# 人物动作句的起首人称：判据常把这类句子误标成 establish（环境空镜）。
_PERSON_PRONOUNS = ("她", "他", "你", "我", "她们", "他们")
# 对白句与「说话动作」信号：对白不做音频也必须拍口型（用户 2026-11-09 定案）。
_DIALOGUE_RE = re.compile(r"[「“][^」”\n]{1,}[」”]")
_SPEECH_ACTION_CUES = ("开口", "嘴唇", "口型", "说话", "念", "答", "低声", "出声", "喉")
# 口型只在**脸部可见**时补：背对/背影构图里写「嘴唇开合」会毁构图（用户 2026-11-10）。
_BACK_FACING_CUES = (
    "背对", "背向", "背过身", "背影", "后脑", "后颈", "背脊", "背身", "背朝", "背面",
)
_FACE_VISIBLE_CUES = (
    "正脸", "正面", "面向", "看向", "望向", "抬头", "抬眼", "回头",
    "转过脸", "侧过脸", "侧脸", "露出脸", "脸上",
)
# 画面动作句的最低信号：用来把「纯对白锚点」换成前一句真正可拍的动作。
_VISUAL_CUES = (
    "走", "坐", "站", "拿", "放", "搁", "抽", "摊", "看", "转", "抬", "低",
    "推", "拉", "披", "褪", "收", "握", "按", "压", "迈", "进", "出", "停",
    "靠", "倚", "跪", "蹲", "躺", "抱", "提", "拾", "递", "接", "开", "关",
)
# 近景信号：这些关键帧不再单独出图，合并进上一条全身/主画面关键帧的 video_beats。
_CLOSEUP_CUES = (
    "特写", "近景", "上半身", "胸部", "乳房", "背部", "腰后", "腰线", "腰部",
    "脚部", "高跟", "手部", "手指", "头纱",
)


def _is_closeup_anchor(item: dict) -> bool:
    signal = f"{item.get('composition') or ''} {item.get('framing') or ''}"
    return any(cue in signal for cue in _CLOSEUP_CUES)


def _closeup_beat(item: dict) -> dict:
    return {
        "duration_s": 3,
        "cut": True,
        "framing": str(item.get("framing") or item.get("composition") or "").strip()[:60],
        "camera_position": str(item.get("camera_position") or "沿用主帧机位").strip()[:100],
        "camera_motion": str(item.get("camera_motion") or "固定").strip()[:80],
        "subject_motion": str(
            item.get("subject_motion") or "主体随呼吸与动作轻微起伏"
        ).strip()[:160],
        "description": str(item.get("anchor") or "").strip()[:400],
        "sound_cue": str(item.get("sound_cue") or "").strip()[:60],
        "viewpoint": str(item.get("viewpoint") or "").strip()[:20],
    }


def _can_merge_closeup(previous: dict, item: dict) -> bool:
    if not _is_closeup_anchor(item):
        return False
    if scene_illustration.normalize_shot_type(previous.get("shot_type")) in ("move", "establish"):
        return False
    return bool(
        not previous.get("subjects")
        or not item.get("subjects")
        or set(previous.get("subjects") or []) & set(item.get("subjects") or [])
    )


def _merge_closeups_into_keyframes(items: list[dict], *, room_scoped: bool = False) -> list[dict]:
    """相邻近景不单独出图：合并进上一条主画面关键帧的 video_beats（2026-11-09 用户定案）。

    - 只在上一帧不是 `move` / `move_single`（连续运镜）或 `establish`（环境）时合并；
    - 主帧若原本没有时间轴，先用它自己的画面补第一段（cut=false），再追加近景段（cut=true）；
    - 主帧若原本是 `move_single`，合并后改 `cut`（同一张图内部硬切，不再声明连续路径）。
    """
    if len(items) < 2:
        return items
    merged: list[dict] = []
    for item in items:
        if not merged:
            merged.append(item)
            continue
        previous = merged[-1]
        if (room_scoped and previous.get("scene_key") != item.get("scene_key")) or not _can_merge_closeup(previous, item):
            merged.append(item)
            continue
        if not previous.get("video_beats"):
            previous["video_beats"] = [{
                "duration_s": 3,
                "cut": False,
                "framing": str(
                    previous.get("framing") or previous.get("composition") or "全身"
                ).strip()[:60],
                "camera_position": str(
                    previous.get("camera_position") or "沿用主帧机位"
                ).strip()[:100],
                "camera_motion": str(previous.get("camera_motion") or "固定").strip()[:80],
                "subject_motion": str(previous.get("subject_motion") or "").strip()[:160],
                "description": str(previous.get("anchor") or "").strip()[:400],
                "sound_cue": str(previous.get("sound_cue") or "").strip()[:60],
                "viewpoint": str(previous.get("viewpoint") or "").strip()[:20],
            }]
        previous["video_beats"] = [*previous["video_beats"], _closeup_beat(item)]
        # 被合并的近景帧也要把覆盖段号带进主帧，否则覆盖账本会凭空少段。
        scene_illustration.merge_paragraph_ledger(previous, item)
        if scene_illustration.normalize_shot_type(previous.get("shot_type")) == "move_single":
            previous["shot_type"] = "cut"
            previous["transition_desc"] = ""
    return merged


def _sentence_with_cue(segment: str, cues: tuple[str, ...]) -> str:
    for sentence in re.split(r"(?<=[。！？!?])", segment or ""):
        text = sentence.strip()
        if text and any(cue in text for cue in cues):
            return text
    return ""


def _beat_content_key(beat: dict, *, legacy_prefix: bool = False, preserve_sources: bool = False) -> tuple:
    description = str(beat.get("description") or "")
    motion = str(beat.get("subject_motion") or "")
    if legacy_prefix:
        description, motion = description[:40], motion[:40]
    return (
        description, motion, str(beat.get("video_action") or ""),
        str(beat.get("sound_cue") or ""), bool(beat.get("cut")),
        *(str(beat.get(key) or "") for key in ("framing", "camera_position", "camera_motion", "viewpoint", "focus")),
        tuple(scene_illustration.beat_sources(beat)) if preserve_sources else (),
        tuple(tuple(entry.values()) for entry in scene_illustration.beat_wardrobe(beat)) if preserve_sources else (),
    )


def fit_video_beats(value: object, *, min_total: int = 3, max_total: int = 15,
                    preserve_sources: bool = False) -> list[dict]:
    """关键帧内部时间轴：最多 4 段，单段 1–8s，总量夹到 3–15s。

    近景/硬切都在这里表达，**不再为每个近景单独生图**（2026-11-09 用户定案）。
    超过 4 段时**等比合并**而不是丢弃尾部（2026-11-20：原 `>= 4: break` 在堕落全文覆盖里
    丢过 12 段画面；合并函数与判据归一共用 `scene_illustration.merge_beats_to_limit`）。
    """
    if not isinstance(value, list):
        return []
    items = scene_illustration.merge_beats_to_limit(
        [item for item in value if isinstance(item, dict)], 4,
    )
    beats: list[dict] = []
    for item in items:
        try:
            duration = int(float(item.get("duration_s") or 2))
        except (TypeError, ValueError):
            duration = 2
        beat = {
            "duration_s": max(1, min(8, duration)),
            "cut": bool(item.get("cut")),
            "framing": str(item.get("framing") or "").strip()[:60],
            "camera_position": str(item.get("camera_position") or "").strip()[:100],
            "camera_motion": str(item.get("camera_motion") or "").strip()[:80],
            "subject_motion": str(item.get("subject_motion") or "").strip()[:160],
            "description": str(item.get("description") or "").strip()[:400],
            # T179：视频链执行指令，全链保留；缺省/空 = 视频段回落 description（逐字节旧行为）。
            "video_action": str(item.get("video_action") or "").strip()[:400],
            "sound_cue": str(item.get("sound_cue") or "").strip()[:60],
            # 逐拍视角（pov/observer）：全链保留，不能在这里丢。
            "viewpoint": str(item.get("viewpoint") or "").strip()[:20],
        }
        sources = scene_illustration.beat_sources(item)
        if len(sources) == 1:
            beat["source"] = sources[0]
        elif sources:
            beat["sources"] = sources
        if preserve_sources and item.get("focus"):
            beat["focus"] = str(item["focus"]).strip()[:100]
        if preserve_sources and (wardrobe := scene_illustration.beat_wardrobe(item)):
            beat["wardrobe"] = wardrobe
        # 与上一拍**完全相同**（画面+动作都同）⇒ 不新增，时长并入上一拍
        # （判据常把同一格写两条；留着会变成「四拍一模一样」，2026-11-20 堕落镜 16/22 实测）。
        if beats and _beat_content_key(beats[-1], preserve_sources=preserve_sources) == _beat_content_key(
            beat, preserve_sources=preserve_sources,
        ):
            beats[-1]["duration_s"] = min(
                8,
                int(str(beats[-1]["duration_s"])) + int(str(beat["duration_s"])),
            )
            sources = list(dict.fromkeys([
                *scene_illustration.beat_sources(beats[-1]),
                *scene_illustration.beat_sources(beat),
            ]))
            beats[-1].pop("source", None)
            beats[-1].pop("sources", None)
            if len(sources) == 1:
                beats[-1]["source"] = sources[0]
            elif sources:
                beats[-1]["sources"] = sources
            continue
        beats.append(beat)
        if len(beats) >= 4:
            break
    if not beats:
        return []
    # 全镜去重：判据常把**同一格**写成多条（不一定相邻、末尾偶尔多一句），
    # 相邻去重挡不住 ⇒ 这里按（画面, 动作）整体去重，时长并入首次出现的那一拍。
    deduped: list[dict] = []
    seen: dict[tuple, dict] = {}
    for beat in beats:
        # ⚠ 用前 40 字比较：判据常把同一格写两条、只在末尾多一小句（「…胸部起伏」/「…胸部起伏，
        # 然后转头」），全等比较挡不住 ⇒ 会出现「四拍几乎一模一样」（堕落镜 22 实测）。
        key = _beat_content_key(beat, legacy_prefix=True, preserve_sources=preserve_sources)
        if key in seen:
            kept = seen[key]
            kept["duration_s"] = min(
                8, int(str(kept["duration_s"])) + int(str(beat["duration_s"])),
            )
            sources = list(dict.fromkeys([
                *scene_illustration.beat_sources(kept),
                *scene_illustration.beat_sources(beat),
            ]))
            kept.pop("source", None)
            kept.pop("sources", None)
            if len(sources) == 1:
                kept["source"] = sources[0]
            elif sources:
                kept["sources"] = sources
            continue
        seen[key] = beat
        deduped.append(beat)
    beats = deduped
    durations = [int(beat["duration_s"]) for beat in beats]
    total = sum(durations)
    if total > max_total:
        # 按比例压到上限（保序、每段至少 1s），再补/削到精确上限。
        durations = [max(1, round(d * max_total / total)) for d in durations]
        while sum(durations) > max_total:
            index = max(range(len(durations)), key=lambda i: durations[i])
            if durations[index] <= 1:
                break
            durations[index] -= 1
        while sum(durations) < max_total:
            index = min(range(len(durations)), key=lambda i: durations[i])
            if durations[index] >= 8:
                break
            durations[index] += 1
    elif total < min_total:
        durations[-1] += min_total - total
    for beat, duration in zip(beats, durations):
        beat["duration_s"] = int(duration)
    return beats


def _first_sentence(text: str, limit: int = 120) -> str:
    text = (text or "").strip()
    if not text:
        return ""
    match = re.search(r"[^。！？!?]+[。！？!?]?", text)
    return (match.group(0) if match else text).strip()[:limit]


def _establish_anchor(sentence: str, original_index: float = -1) -> dict:
    return {
        "anchor": sentence,
        "composition": "环境空镜",
        "subjects": [],
        "reason": "补开场环境覆盖（判据未返回环境镜）",
        "score": 1,
        "shot_type": "establish",
        "transition_desc": "",
        "framing": "远景/环境空镜",
        "camera_motion": "固定",
        "subject_motion": "环境中的道具、群演、光线与尘埃持续轻微运动",
        "sound_cue": "",
        "original_index": original_index,
    }


def _ensure_entrance_shot(items: list[dict], text: str) -> list[dict]:
    """开场环境镜之后若没有「人物走进来」这一拍，从正文补一条全身硬切。"""
    if len(items) < 2:
        return items
    first = items[0]
    if scene_illustration.normalize_shot_type(first.get("shot_type")) != "establish":
        return items
    if any(
        any(cue in str(item.get("anchor") or "") for cue in _ENTRANCE_CUES)
        for item in items[1:]
    ):
        return items
    first_start = first.get("anchor_offset")
    if first_start is None:
        first_start = _locate(text, str(first.get("anchor") or ""))
    if first_start is None:
        return items
    boundary = _locate(text, str(items[1].get("anchor") or "")) or len(text or "")
    # `_locate` 返回的是锚点**句末**偏移（见 illustration_anchor_offset），不要再加 anchor 长度。
    segment = (text or "")[first_start:boundary]
    sentence = _sentence_with_cue(segment, _ENTRANCE_CUES)
    if not sentence:
        return items
    sound = "门轴声" if "门" in sentence else ("开门声" if "开" in sentence else "")
    first_original = first.get("original_index", 0)
    # 入场主体沿用**后面第一个有人物 subjects 的锚点**（刚走进来的角色），避免回落到全场群演。
    subject_source = next(
        (item for item in items[1:] if item.get("subjects")), items[1],
    )
    entrance_subjects = [
        str(name).strip() for name in (subject_source.get("subjects") or [])
        if str(name).strip()
    ]
    return [first, {
        "anchor": sentence,
        "composition": "全身",
        "subjects": entrance_subjects,
        "reason": "补人物入场拍（门响 → 走进来，全身）",
        "score": 1,
        "shot_type": "cut",
        "transition_desc": "",
        "framing": "全身",
        "camera_motion": "固定",
        "subject_motion": "她推门走进来，裙摆与头纱随步伐摆动",
        "sound_cue": sound,
        # 插在两锚点之间：用半整数保留判据原下标链（move 的「原文相邻」判定仍按 0,1,2…）。
        "original_index": float(first_original) + 0.5,
    }, *items[1:]]


def _is_dialogue_anchor(anchor: str, text: str) -> bool:
    """锚点是不是纯对白（引号内台词或以引号开头）——对白不能当画面起始锚点。"""
    value = (anchor or "").strip()
    if not value:
        return False
    if value[0] in "「“":
        return True
    return any(value in match.group(0) for match in _DIALOGUE_RE.finditer(text))


def _visual_fallback(text: str, pos: int) -> str:
    """从对白锚点往前找最近一句可拍的动作/环境句（不跨镜、不改正文）。"""
    prefix = (text or "")[max(0, pos - 400):pos]
    for sentence in reversed(re.split(r"(?<=[。！？!?])", prefix)):
        sentence = sentence.strip()
        if len(sentence) < 8 or _DIALOGUE_RE.search(sentence):
            continue
        if any(cue in sentence for cue in _VISUAL_CUES):
            return sentence
    return ""


def _replace_dialogue_anchors(items: list[dict], text: str) -> list[dict]:
    """把判据误选的「纯对白锚点」换成前一句画面动作句（用户 2026-11-10 实锤）。

    第 133 刀：闭引号/标点残渣锚点（判据把「」」碎片当锚点，真机婚纱回镜 44）
    同族处理——优先按账本段定位回落视觉句，避免窗口落到下一段。
    """
    for item in items:
        if item.get("scene_source_span"):
            continue
        anchor = str(item.get("anchor") or "").strip()
        first_line = anchor.splitlines()[0] if anchor else ""
        degenerate = bool(first_line) and not re.search(
            r"[一-鿿A-Za-z0-9]", first_line,
        )
        if not (_is_dialogue_anchor(anchor, text) or degenerate):
            continue
        pos = None
        if degenerate:
            paras = item.get("paragraphs") or []
            if isinstance(paras, list) and paras and isinstance(paras[0], int):
                span = _paragraph_span(text, paras[0])
                if span is not None:
                    pos = span[1]
        if pos is None:
            pos = _locate(text, anchor)
        if pos is None:
            continue
        fallback = _visual_fallback(text, pos)
        if fallback:
            item["anchor"] = fallback
    return items


def _paragraph_span(text: str, index: int) -> tuple[int, int] | None:
    """第 index 个空行分段在原文里的 (start, end) 偏移；越界 ⇒ None。"""
    start = 0
    para_idx = 0
    for match in re.finditer(r"\n\s*\n", text or ""):
        if para_idx == index:
            return (start, match.start())
        start = match.end()
        para_idx += 1
    if para_idx == index:
        return (start, len(text or ""))
    return None


def _infer_anchor_paragraphs(text: str, item: dict) -> dict:
    """判据漏写 `paragraphs` 时的落段兜底；属主在 scene_illustration（第 113 刀）。"""
    return scene_illustration.infer_anchor_paragraphs(text, item)


def _is_person_led_anchor(item: dict, main_persons: set[str]) -> bool:
    """锚点是否由**人物**主导：首分句点名主要角色，或以人称代词开头，或主体里有人物。

    只认人物（`is_person_subject`）——蛮啾/群演即便进了 `main_actors`（`[在场]` 里也常
    出现）也仍是环境镜内容，不能把环境空镜降级成人物镜。
    """
    head = str(item.get("anchor") or "").lstrip("*＊ \t")
    head_clause = re.split(r"[，,。；;！？!?]", head, maxsplit=1)[0]
    if any(name and name in head_clause for name in main_persons):
        return True
    if head.startswith(_PERSON_PRONOUNS):
        return True
    person_words = set(_PERSON_PRONOUNS) | set(scene_illustration._NARRATOR_ALIASES)
    for subject in (item.get("subjects") or []):
        value = str(subject).strip()
        if not value or not is_person_subject(value):
            continue
        if value in person_words or value in main_persons:
            return True
        if any(name and name in value for name in main_persons):
            return True
    return False


# 单镜时长/拍数上限（合并碎片镜头用，2026-11-20 用户实锤「镜头拆分细碎」）。
# 11-09 的「关键帧」口径是 2–12 个关键帧、每帧 5–15s；实测堕落全文覆盖给出 **51 镜 / 244s /
# 单镜中位 3s / 27 镜只覆盖 1 段正文** ⇒ 成本全花在「每镜一张图一支视频」上，视频本身碎。
# 上限取 H3 首帧模板的能力面（5–15s）；拍数仍按 11-09 的 4 拍口径 —— 4 拍 × 3–4s ≈ 12–15s，
# 再往上并就得把两段剧情压进同一拍，反而更难演。
MAIN_SHOT_MAX_SECONDS = 15
MAIN_SHOT_MAX_BEATS = 4
# 判据没给 beats 时，一个锚点算几秒（用于合并时长预算）。
_ANCHOR_FALLBACK_SECONDS = 3


def _anchor_seconds(anchor: dict) -> int:
    beats = [beat for beat in (anchor.get("video_beats") or []) if isinstance(beat, dict)]
    if not beats:
        return _ANCHOR_FALLBACK_SECONDS
    return sum(_beat_seconds(beat) for beat in beats)


def _anchor_as_beat(anchor: dict) -> dict:
    """把被并进来的锚点变成前一镜的一拍（内容不丢：锚点句进 description）。"""
    text = str(anchor.get("anchor") or "").strip()
    return {
        "duration_s": _anchor_seconds(anchor),
        "cut": True,
        "framing": str(anchor.get("framing") or "").strip()[:60],
        "camera_position": str(anchor.get("camera_position") or "").strip()[:100],
        "camera_motion": str(anchor.get("camera_motion") or "").strip()[:80],
        "subject_motion": str(anchor.get("subject_motion") or text).strip()[:160],
        "description": text[:400],
        "sound_cue": str(anchor.get("sound_cue") or "").strip()[:60],
        "viewpoint": str(anchor.get("viewpoint") or "").strip()[:20],
    }


def _merge_anchor_into(previous: dict, current: dict) -> None:
    beats = [beat for beat in (previous.get("video_beats") or []) if isinstance(beat, dict)]

    seen = {_beat_content_key(beat): beat for beat in beats}
    additions = [
        beat for beat in (current.get("video_beats") or []) if isinstance(beat, dict)
    ] or [_anchor_as_beat(current)]
    for beat in additions:
        # ⚠ 同一句锚点被连续合并时（`_same_anchor_scene` 命中），current 的拍会被反复追加
        # ⇒ 出现「四拍完全一样」（2026-11-20 堕落镜 22 实测）。完全相同的拍只保留一次。
        key = _beat_content_key(beat)
        if key in seen:
            kept = seen[key]
            sources = list(dict.fromkeys([
                *scene_illustration.beat_sources(kept),
                *scene_illustration.beat_sources(beat),
            ]))
            kept.pop("source", None)
            kept.pop("sources", None)
            if len(sources) == 1:
                kept["source"] = sources[0]
            elif sources:
                kept["sources"] = sources
            continue
        seen[key] = beat
        beats.append(beat)
    # ⚠ 超 4 拍要**合并**不要截断（2026-11-20：同 `fit_video_beats`，否则合并动作自己又丢内容）。
    previous["video_beats"] = scene_illustration.merge_beats_to_limit(
        beats, MAIN_SHOT_MAX_BEATS,
    )
    previous["subjects"] = list(dict.fromkeys([
        *[str(name).strip() for name in (previous.get("subjects") or []) if str(name).strip()],
        *[str(name).strip() for name in (current.get("subjects") or []) if str(name).strip()],
    ]))
    previous["paragraphs"] = sorted({
        *[int(value) for value in (previous.get("paragraphs") or []) if str(value).isdigit()],
        *[int(value) for value in (current.get("paragraphs") or []) if str(value).isdigit()],
    })
    previous["score"] = max(
        int(previous.get("score") or 0), int(current.get("score") or 0),
    )
    # 第 149 刀：碎片合并时姿势事实不能丢（合并后的镜头仍以**出发锚点**的体位起帧）。
    # 只在前者缺席时继承，**不做交叉合并**——两张不同体位的帧合成一个事实只会互相矛盾。
    if not previous.get("pose_facts") and current.get("pose_facts"):
        previous["pose_facts"] = dict(current["pose_facts"])
    previous["merged_from"] = [
        *[int(value) for value in (previous.get("merged_from") or [])],
        int(current.get("original_index") or 0),
    ]


# 「这张图里看得到的东西」词表（承载判断用）。只收**具体可画实体**：服装/道具/家具/装置；
# ⛔ 不收人物（人物走 `subjects`，判据已给）、⛔ 不收情绪/抽象词。
# 判据的 `image_facts` 在场时也并进同一集合（那是判据直出的英文可见事实，最准）。
_CARRY_PROP_TERMS = (
    "婚纱", "头纱", "裙撑", "项圈", "牵引绳", "戒指", "电文", "名册", "席次单", "笔",
    "榨乳器", "瓶子", "床头柜", "床", "榻", "床单", "枕头", "被褥", "毯子",
    "台", "木台", "铁桶", "白花", "红毯", "花束", "梯子", "横梁", "扫帚",
    "门", "门框", "窗", "墙", "墙角", "柱", "铁栏", "铁架", "铁管", "绳索",
    "铜盆", "杯子", "水槽", "水龙头",
    "桌", "石案", "椅", "帘", "灯", "蜡烛", "月光", "日光", "探照灯",
    "蛮啾", "手机", "喇叭",
)


def _anchor_visible_text(anchor: dict) -> str:
    """这一格锚点里所有**描述画面**的文本（判断承载时只看画面，不看分数/理由）。"""
    parts = [
        str(anchor.get("anchor") or ""),
        str(anchor.get("composition") or ""),
        str(anchor.get("framing") or ""),
        str(anchor.get("subject_motion") or ""),
        str(anchor.get("sound_cue") or ""),
    ]
    for beat in (anchor.get("video_beats") or []):
        if isinstance(beat, dict):
            parts.extend([
                str(beat.get("framing") or ""),
                str(beat.get("subject_motion") or ""),
                str(beat.get("description") or ""),
            ])
    parts.extend(str(item) for item in (anchor.get("image_facts") or []))
    return " ".join(parts)


def carry_entities(anchor: dict, *, include_beats: bool = False) -> set[str]:
    """这一张图**能承载**的实体：画面里看得到的人 + 道具/服装/家具。

    ⚠ 用途＝合并判据：后续拍只要不引入**这张图里没有的实体**，同一张图就能演出来
      （I2V 可以让静止图里的人走/转身/说话；演不了的是「画面里根本没出现的东西」）。
    ⚠ `image_facts` 是英文短语，与中文道具词表不在同一空间 ⇒ 它只参与**文本扫描**
      （里面的中文名词仍会被词表命中），不单独进集合。判据把道具写进 `anchor` 本身
      时命中率最高——这也是合同要求「写到道具/服装/关键部位一级」的原因。
    """
    text = _anchor_visible_text(anchor) if include_beats else " ".join((
        str(anchor.get("anchor") or ""), str(anchor.get("composition") or ""),
        *(str(item) for item in (anchor.get("image_facts") or [])),
    ))
    entities = {
        str(name).strip() for name in (anchor.get("subjects") or []) if str(name).strip()
    }
    entities |= {term for term in _CARRY_PROP_TERMS if term in text}
    return entities


def can_carry(previous: dict, current: dict) -> bool:
    """上一镜那张图能否承载当前这一拍（不引入任何新实体）。"""
    need = carry_entities(current, include_beats=True)
    if not need:
        return False
    return need <= carry_entities(previous)


def _anchor_text_key(anchor: dict) -> str:    return re.sub(r"[\s，。！？!?；;：:、「」『』“”\"'（）()…—\-]", "",
                  str(anchor.get("anchor") or ""))


def _same_anchor_scene(previous: dict, current: dict) -> bool:
    """两锚点是不是**同一句画面**（判据把同一动作拆成两次，或一句包含另一句）。"""
    left, right = _anchor_text_key(previous), _anchor_text_key(current)
    if not left or not right:
        return False
    if left == right:
        return True
    short, long = (left, right) if len(left) <= len(right) else (right, left)
    return len(short) >= 8 and short in long and len(short) / len(long) >= 0.6


def merge_fragmented_anchors(anchors: list[dict], *, max_seconds: int = MAIN_SHOT_MAX_SECONDS) -> list[dict]:
    """同场景相邻 `cut` 锚点合并成「一图多拍」，解决镜头过碎（2026-11-20 用户实锤）。

    用户口径（逐字）：「先把镜头拆分细碎的问题解决了，你要明白视频提示词生成视频，你不能把时间
    全砸在了生图上面」。实测某作品全文覆盖 51 镜 / 244s / 单镜中位 **3s**、27 镜只覆盖
    1 段正文 ⇒ 每镜一张图一支视频，成本全在生图上，成片反而碎。

    合并条件（**全部满足**才并，宁可少并不错并）：
    ① 两者都是 `cut`（`establish` 是开场环境、`move`/`move_single` 是运镜，都不并）；
    ② `scene_key` 相同且非空（换场景/换地点必须硬切，不能一镜跨场）；
    ③ 合并后拍数 ≤ `MAIN_SHOT_MAX_BEATS`、时长 ≤ `max_seconds`；
    ④ **语义可承载**：被并的锚点是**近景/局部**（`_is_closeup_anchor`：胸/腰/手/脚/头纱…
       是上一镜画面里的一部分），或与上一锚点是**同一句画面**（`_same_anchor_scene`）。

    ⚠ ④ 是 2026-11-20 补的硬条件。没有它时，规则会把「蛮啾跳上桌」「纸张飘落」「她向前走」
    三个**各自不同的画面**并成一镜四拍，而图片只能锁其中一格 ⇒ 另外三拍必然与图片不符
    （用户口径「如果图片的信息足够支撑多个硬切场景」——前提是那张图真的拍到）。
    近景/局部能并，是因为它就是主图那一格里的**另一个取景**，不是新发生的动作。

    合并时**内容不丢**：被并入的锚点变成前一镜的一拍（锚点句进 `description`），
    `subjects`/`paragraphs`/`score` 取并集，`merged_from` 留痕。
    ⚠ 只调结构、不改写文本；每镜仍只出一张图（图锁在该镜第 N 秒）。
    """
    merged: list[dict] = []
    for item in anchors or []:
        if not isinstance(item, dict) or not str(item.get("anchor") or "").strip():
            continue
        current = dict(item)
        if not merged:
            merged.append(current)
            continue
        previous = merged[-1]
        previous_beats = len([b for b in (previous.get("video_beats") or []) if isinstance(b, dict)])
        current_beats = len([b for b in (current.get("video_beats") or []) if isinstance(b, dict)]) or 1
        same_scene = (
            str(previous.get("scene_key") or "").strip()
            and str(previous.get("scene_key") or "").strip() == str(current.get("scene_key") or "").strip()
        )
        both_cut = (
            scene_illustration.normalize_shot_type(previous.get("shot_type")) == "cut"
            and scene_illustration.normalize_shot_type(current.get("shot_type")) == "cut"
        )
        duration = _anchor_seconds(previous) + _anchor_seconds(current)
        # ④ 语义可承载（2026-11-20，用户口径「规则层判断图片提示词的信息能否承载后续画面」）：
        #   a) 近景/局部（胸/腰/手/脚/头纱）＝主图同一格换取景；
        #   b) 同一句画面（判据把同一动作拆成两次）；
        #   c) **这一拍用到的实体全在这张图里**（`can_carry`：人与道具/服装/家具都算）。
        #      静止图能被 I2V 演成走/转身/说话，演不了的是「画面里根本没出现的东西」——
        #      蛮啾跳上桌、纸张飘落、拿出项圈，都是新实体 ⇒ 必须独立成镜。
        # 依据不足（判据没给 image_facts、锚点没写道具）时 c 会判 False ⇒ 退化成保守合并。
        explicit = scene_illustration.storyboard_reference_plan(previous) or scene_illustration.storyboard_reference_plan(current)
        carryable = not explicit and (
            _same_anchor_scene(previous, current)
            or (_is_closeup_anchor(current) and not (carry_entities(current) - carry_entities(previous)))
            or can_carry(previous, current)
        )
        if (
            both_cut and same_scene and carryable
            and previous_beats + current_beats <= MAIN_SHOT_MAX_BEATS
            and duration <= max_seconds
        ):
            _merge_anchor_into(previous, current)
            continue
        merged.append(current)
    return merged


def _split_scene_linked_clip(item: dict, text: str) -> list[dict]:
    """A scene-linked clip has one location image, so valid new-space beats start a new clip."""
    beats = item.get("video_beats") or []
    if item.get("image_timing") != "scene" or not any(beat.get("locale") for beat in beats):
        return [item]
    opening, closing = str(item.get("anchor") or ""), str(item.get("clip_end") or "")
    start = text.find(opening) if opening else -1
    end = text.find(closing, start) if start >= 0 and closing else -1
    if end < 0:
        return [item]
    window = text[start:end + len(closing)]
    cursor = 0
    locale = str(item.get("locale") or "")
    groups: list[tuple[str, list[dict], int, int]] = []
    for beat in beats:
        sources = scene_illustration.beat_sources(beat)
        first = -1
        for source in sources:
            offset = window.find(source, cursor)
            if offset < 0:
                return [item]
            if first < 0:
                first = offset
            cursor = offset + len(source)
        if first < 0:
            return [item]
        label = str(beat.get("locale") or "").strip()
        if label:
            locale = scene_card.resolve_scene_locale(
                label, scene_card.without_scene_dialogue(window[first:cursor]), locale,
                require_room_evidence=True,
            ) or locale
        if groups and groups[-1][0] == locale:
            _, group_beats, begin, _ = groups[-1]
            groups[-1] = locale, [*group_beats, beat], begin, cursor
        else:
            groups.append((locale, [beat], first, cursor))
    if len(groups) == 1:
        return [{**item, "locale": groups[0][0]}]
    result = []
    for index, (label, group, begin, finish) in enumerate(groups):
        current = {key: value for key, value in item.items() if key not in (
            "anchor_offset", "scene_key", "scene_locale", "scene_window", "scene_anchor",
        )}
        current.update(
            anchor=opening if index == 0 and len(opening) <= finish else window[begin:finish][:36],
            clip_end=closing if index == len(groups) - 1 else window[begin:finish][-36:],
            locale=label, video_beats=group,
        )
        if index:
            current.update(shot_type="cut", transition_desc="", framing=group[0].get("framing") or "")
        result.append(current)
    return result


def prepare_storyboard_anchors(
    anchors: list[dict], text: str, main_actors: list[str] | set[str] | None = None,
    *, max_shot_seconds: int = 0, warnings: list[str] | None = None,
    continuity_locale: str | None = None,
) -> list[dict]:
    """覆盖式分镜的第一道闸：保证开场环境镜 + 人物入场拍，首镜标为 establish。

    三种修法（都不额外调 LLM）：
    ① 判据首条本身就是环境（远景/全景且主体不含主要角色）⇒ 原地提升为 establish；
    ② 判据首条已在正文第一段之后 ⇒ 从开场正文补一条 establish（首句逐字）；
    ③ establish 之后没有「走进/推门/进门」拍 ⇒ 从两锚点之间的正文补一条全身硬切。
    """
    items = [
        dict(item) for item in (anchors or [])
        if isinstance(item, dict) and str(item.get("anchor") or "").strip()
    ]
    if not items:
        return []
    items = [part for item in items for part in _split_scene_linked_clip(item, text)]
    planned_clips = any(scene_illustration.storyboard_reference_plan(item) for item in items)
    if planned_clips and continuity_locale is None:
        continuity_locale = ""
    # 对白不能当画面起始锚点：先换成前一句动作句（用户 2026-11-10 实锤）。
    items = _replace_dialogue_anchors(items, text)
    first = items[0]
    main = {str(name).strip() for name in (main_actors or []) if str(name).strip()}
    person_main = {name for name in main if is_person_subject(name)}
    # 判据常把人物动作句误标成 establish——**不止首镜**（婚纱回「从侧门走进来」
    # 「裙撑太占地方，她干脆解下来」两镜真机实锤：下游按环境空镜清空人物，
    # 入场的人与当前婚纱一起消失）。全量按同一人物判据降回 cut。
    first_was_establish = (
        scene_illustration.normalize_shot_type(first.get("shot_type")) == "establish"
    )
    for item in items:
        if (
            scene_illustration.normalize_shot_type(item.get("shot_type")) == "establish"
            and _is_person_led_anchor(item, person_main)
        ):
            item["shot_type"] = "cut"
    subjects = {str(name).strip() for name in (first.get("subjects") or [])}
    composition = str(first.get("composition") or "").strip()
    main_in_first = bool(subjects & main)
    first_type = scene_illustration.normalize_shot_type(first.get("shot_type"))
    demoted = first_was_establish and first_type == "cut"
    if first_type != "establish":
        promoted = False
        # 已判为伪 establish 的不再按「构图是环境」反推回 establish——
        # 否则 subjects 为空时会被重新提升（2026-11-09 单测实锤）。
        if not demoted and composition in _ENV_COMPOSITIONS and not main_in_first:
            first["shot_type"] = "establish"
            if not str(first.get("framing") or "").strip():
                first["framing"] = composition
            promoted = True
        if not promoted:
            first_offset = first.get("anchor_offset")
            if first_offset is None:
                first_offset = _locate(text, str(first.get("anchor") or ""))
            # 首锚点就在**第一段**里 ⇒ 开场已被覆盖（短文本不因比例阈值被误补镜）。
            first_paragraph_end = (text or "").find("\n\n")
            if first_paragraph_end < 0:
                first_paragraph_end = len(text or "")
            if first_offset is not None and first_offset > first_paragraph_end:
                opening = (text or "")[:first_offset].strip()
                paragraph = next(
                    (part.strip() for part in re.split(r"\n\s*\n", opening) if part.strip()), "",
                )
                sentence = _first_sentence(paragraph)
                # 开场句里已出现主要角色 ⇒ 不是环境镜，不能拿来做 establish
                # （真机实锤 2026-11-09：开场「角色甲的手停在半空」被当空镜清空人物）。
                mentions_main = any(name and name in sentence for name in main)
                if sentence and sentence in (text or "") and not mentions_main:
                    first_original = first.get("original_index", 0)
                    items = [_establish_anchor(sentence, first_original - 1), *items]
    if not planned_clips:
        items = _ensure_entrance_shot(items, text)
    # 覆盖账本：判据漏写段号时按锚点逐字落段；近景合并/去重前先补齐，
    # 被合并的段号才能随 `merge_paragraph_ledger` 带进主帧。
    items = [_infer_anchor_paragraphs(text, item) for item in items]
    # 相邻近景合并进主画面关键帧：不再为胸/背/腰/脚单独出图（用户定案）。
    if continuity_locale is None:
        items = _merge_closeups_into_keyframes(items)
    # 全自动连续锚点：同场景各镜共用空间锚点，生产/离线模拟都从这里取，不再手工写死。
    items = assign_scene_anchors(items, text, warnings=warnings, continuity_locale=continuity_locale)
    if continuity_locale is not None and not planned_clips:
        items = _merge_closeups_into_keyframes(items, room_scoped=True)
    # 碎片镜头合并（2026-11-20）：同场景相邻 cut 锚点并成「一图多拍」。
    # 必须放在 `assign_scene_anchors` 之后（合并要靠 `scene_key` 判同场景）。
    if max_shot_seconds > 0 and not any(item.get("scene_source_span") for item in items):
        items = merge_fragmented_anchors(items, max_seconds=max_shot_seconds)
    return items


def _beats_mention_speech(beats: list[dict]) -> bool:
    """beats 里是否写到了可拍的说话动作（不看 sound_cue——声音不等于口型）。"""
    text = " ".join(
        str(beat.get(key) or "")
        for beat in beats
        for key in ("framing", "camera_motion", "subject_motion", "description")
    )
    return any(cue in text for cue in _SPEECH_ACTION_CUES)


def _dialogue_face_visible(beats: list[dict], raw: dict, anchor: str) -> bool:
    """说话角色在**末段**是否脸部可见（正脸/侧脸/回头）；纯背影 ⇒ 不补口型。

    只在「背对类」出现且没有「回头/侧脸/正脸」类时判不可见；没有朝向线索时
    按可见处理，避免把普通正面对白误杀。
    """
    last = beats[-1] if beats else {}
    focus = " ".join([
        str(anchor or ""),
        str(raw.get("framing") or ""),
        *[str(last.get(key) or "") for key in (
            "framing", "camera_motion", "subject_motion", "description",
        )],
    ])
    if any(cue in focus for cue in _BACK_FACING_CUES):
        return any(cue in focus for cue in _FACE_VISIBLE_CUES)
    return True


_NEUTRAL_LABEL_RE = re.compile(
    r"^the\s+(?:primary|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth"
    r"|additional)\s+adult\s+character$",
    re.I,
)


def _is_neutral_label(name: object) -> bool:
    """是不是「中性指代」（`the primary adult character` 这类），而不是角色本名。"""
    return bool(_NEUTRAL_LABEL_RE.match(str(name or "").strip()))


def normalize_anchor_subjects(
    anchors: list[dict],
    main_actors: list[str] | set[str] | None,
    *, warnings: list[str] | None = None,
) -> list[dict]:
    """把判据输出的**中性指代**还原成角色本名（T177）。

    判据在「正文不再出现真名」的段落里，会把 `subjects` 写成
    `the primary adult character` 这类通用指代——**这是模型跟随正文指代方式的自然行为**，
    不是被注入的（实测：判据合约与预设里都没有这个词；锚点 0–3 用真名、锚点 4+ 用标签，
    断崖正好落在正文不再出现真名的位置）。

    危害：下游拿 `subjects` 去查条目、绑角色底图，用标签必然查不到 ⇒
    外貌卡整段消失 + 角色图绑空 ⇒ LLM 自由发挥（真机实测写成「黑发、纤细」，
    而该角色是暗黄长发、近两米）。

    **归一规则（只有单角色才做，这一点不能放宽）**：
    - 本轮候选角色恰为 1 个 ⇒ 标签一律还原成它，零歧义。
    - 多角色 / 零角色 ⇒ **不映射**，只告警。标签的序数是否等于角色表顺序无法判定，
      猜错会把 A 的外貌安到 B 身上，那比「缺一张外貌卡」更坏。

    ⚠ 只替换**完全等于**中性指代的条目；`腓特烈`、`塞蕾娜` 这类本名与判据自造的画面
    主体一律原样保留（不扩大改动面）。
    """
    stem = "T177：判据 subjects 出现中性指代（the primary/second/… adult character）"
    # 候选集优先取**本轮锚点里出现的真名**（＝本轮实际出场）。
    # ⚠ `main_actors` 是**角色表**，含不在场的人：真机实测把它当候选会让「俾斯麦」
    #   （本镜在行政楼、根本没进画面）把候选撑成 2 个 ⇒ 归一化被保守策略挡掉。
    named: list[str] = []
    for raw in anchors:
        for value in (raw.get("subjects") or []):
            name = str(value).strip()
            if name and not _is_neutral_label(name):
                named.append(name)
    candidates = list(dict.fromkeys(named))
    if not candidates:
        # 整轮全是标签（正文一次真名都没出现）⇒ 退回角色表，仅当其唯一时可用。
        candidates = [str(name).strip() for name in (main_actors or []) if str(name).strip()]
        candidates = list(dict.fromkeys(candidates))

    hit_indexes: list[int] = []
    for index, raw in enumerate(anchors):
        subjects = raw.get("subjects")
        if not isinstance(subjects, (list, tuple)):
            continue
        if any(_is_neutral_label(name) for name in subjects):
            hit_indexes.append(index)

    if not hit_indexes:
        return anchors

    if len(candidates) != 1:
        if warnings is not None:
            warnings.append(
                f"{stem}，但本轮候选角色 {len(candidates)} 个（{candidates[:4]}）⇒ "
                "**不做映射**（序数无法判定，猜错会把别人的外貌安上去）。"
                "该锚点的外貌卡将缺失，出图可能不是角色本人。"
            )
        return anchors

    only = candidates[0]
    normalized = list(anchors)
    for index in hit_indexes:
        raw = dict(anchors[index])
        raw["subjects"] = [
            only if _is_neutral_label(name) else str(name).strip()
            for name in (raw.get("subjects") or [])
        ]
        # 同一锚点的其它名单字段若也是标签，一并还原（保持一处锚点内部自洽）。
        for key in ("frame_subjects",):
            value = raw.get(key)
            if isinstance(value, (list, tuple)):
                raw[key] = [
                    only if _is_neutral_label(name) else str(name).strip() for name in value
                ]
        normalized[index] = raw
    if warnings is not None:
        warnings.append(
            f"{stem}；本轮候选角色唯一（{only}）⇒ 已还原 {len(hit_indexes)} 个锚点。"
        )
    return normalized


def build_shot_plan(
    anchors: list[dict], text: str, *, sequence_id: str = "",
    total_s: int = 0, caps_duration: int = 0,
    main_actors: list[str] | set[str] | None = None,
    present: str = "", wardrobe_by_actor: dict[str, str] | None = None,
    max_shot_seconds: int = 0, continuity_locale: str | None = None,
) -> ShotPlan:
    """锚点数组 → 镜头清单（正文序、每锚点一支镜头、move 消费下一锚点正文但只用单图）。

    `present`＝状态块 `[在场]` 原文：同场景/同角色锚点都从这里自动派生，调用方
    不需要（也不应该）逐镜手写 anchor。
    `max_shot_seconds>0` ⇒ 同场景相邻 cut 锚点合并成「一图多拍」（碎片镜头治理）。
    """
    warnings: list[str] = []
    # T177：判据中性指代归一（唯一入口——解析/补段/单条三条路最终都汇到这里）。
    anchors = normalize_anchor_subjects(anchors, main_actors, warnings=warnings)
    anchors = prepare_storyboard_anchors(
        anchors, text, main_actors, max_shot_seconds=max_shot_seconds,
        warnings=warnings, continuity_locale=continuity_locale,
    )
    seq = sequence_id or "shots"
    items: list[ShotPlanItem] = []
    scene_windows: dict[str, str] = {}
    scene_locales: dict[str, str] = {}
    scene_framings: dict[str, str] = {}
    scene_spaces: dict[str, dict] = {}
    count = len(anchors)
    for index, raw in enumerate(anchors):
        anchor = str(raw.get("anchor") or "").strip()
        shot_type = scene_illustration.normalize_shot_type(raw.get("shot_type"))
        transition_desc = str(raw.get("transition_desc") or "").strip()[:200]
        camera_motion = str(raw.get("camera_motion") or "").strip()[:60]
        start_offset = raw.get("anchor_offset")
        if start_offset is None:
            start_offset = _locate(text, anchor)
        nxt = anchors[index + 1] if index + 1 < count else None
        next_original = None
        if nxt is not None:
            next_original = nxt.get("original_index", index + 1)
        current_original = raw.get("original_index", index)
        end_offset = None

        if shot_type == "move":
            next_offset = None
            if nxt is not None:
                next_offset = nxt.get("anchor_offset")
                if next_offset is None:
                    next_offset = _locate(text, str(nxt.get("anchor") or ""))
            reason = ""
            if nxt is None:
                reason = "最后一锚点没有下一帧"
            elif not transition_desc:
                reason = "缺少 transition_desc"
            elif next_original != current_original + 1:
                reason = "下一锚点在批量选择中被裁掉，不再相邻"
            elif continuity_locale is not None and raw.get("scene_key") != nxt.get("scene_key"):
                reason = "下一锚点属于不同的空间"
            elif not same_scene(
                {"anchor_offset": start_offset}, {"anchor_offset": next_offset}, text,
            ):
                reason = "两锚点之间有显式场景切换"
            if reason:
                warnings.append(f"第 {index} 锚点 move 降级 cut：{reason}")
                shot_type = "cut"
                transition_desc = ""
        elif shot_type == "move_single":
            if not transition_desc:
                warnings.append(f"第 {index} 锚点 move_single 降级 cut：缺少 transition_desc")
                shot_type = "cut"
        if shot_type == "move":
            end_anchor = str(nxt.get("anchor") or "").strip() if nxt else ""
            end_offset = nxt.get("anchor_offset") if nxt else None
            if end_offset is None:
                end_offset = _locate(text, end_anchor)
            video_mode = "shot_move_single"
            end_image_key = ""
        elif shot_type == "establish":
            end_anchor = ""
            end_image_key = ""
            # 首镜环境空镜默认沿主动线推近（判据写「固定」也按用户口径改成运镜）；
            # 后续环境镜尊重判据的机位运动。
            if index == 0 and not transition_desc and camera_motion in ("", "固定"):
                transition_desc = _DEFAULT_ESTABLISH_MOVE
                camera_motion = "缓慢推近"
            video_mode = "shot_establish_move" if transition_desc else "shot_establish"
        else:
            end_anchor = ""
            end_image_key = ""
            video_mode = "shot_cut" if shot_type == "cut" else "shot_move_single"

        scope_end = end_offset if end_offset is not None else len(text)
        if nxt is not None and end_offset is None:
            scope_end = nxt.get("anchor_offset")
            if scope_end is None:
                scope_end = _locate(text, str(nxt.get("anchor") or ""))
        if scope_end is not None and nxt is not None:
            scope_end = max(0, int(scope_end) - len(str(nxt.get("anchor") or "")))
        clip_end = str(raw.get("clip_end") or "")
        if raw.get("scene_source_span"):
            scope_end = raw["scene_source_span"][1]
        elif clip_end and start_offset is not None:
            opening = _anchor_start(text, anchor, start_offset)
            if opening is not None:
                endpoint = text.find(clip_end, opening, scope_end)
                if endpoint >= 0:
                    scope_end = endpoint + len(clip_end)
                else:
                    warnings.append(f"第 {index} 视频段末尾出处超出本段：{clip_end[:36]}")
        image_source = str(raw.get("image_source") or "") if raw.get("image_timing") == "at" else None
        raw_beats = raw.get("video_beats")
        if image_source and scene_illustration.storyboard_reference_index(
            [beat for beat in (raw_beats or []) if isinstance(beat, dict)], image_source,
        ) is None:
            image_source = ""
        beats = fit_video_beats(raw_beats, preserve_sources=scene_illustration.storyboard_reference_plan(raw))
        if scene_illustration.storyboard_reference_plan(raw) and start_offset is not None:
            window = text[max(0, start_offset - len(anchor)):scope_end]
            for beat in beats:
                sources = scene_illustration.beat_sources(beat)
                if not sources or any(source not in window for source in sources):
                    beat.pop("focus", None)
            if image_source is not None and scene_illustration.storyboard_reference_index(
                beats, image_source, window=window,
            ) is None:
                image_source = ""
            if raw.get("image_timing") != "scene":
                _show_screen_comparison(beats, window, image_source=image_source or "")
        elif image_source is not None:
            image_source = ""
        if image_source == "":
            warnings.append(f"第 {index} 镜中段参考图出处无效，回落开场画面")
        raw_count = sum(isinstance(beat, dict) for beat in raw_beats) if isinstance(raw_beats, list) else 0
        if raw_count > MAIN_SHOT_MAX_BEATS:
            warnings.append(
                f"第 {index} 关键帧 video_beats {raw_count} 段超过上限 {MAIN_SHOT_MAX_BEATS}，"
                f"已按顺序合并，整理后共 {len(beats)} 段",
            )
        source_scope = beat_source_report(text, ShotPlanItem(
            shot_index=index, shot_type=shot_type, start_anchor=anchor, end_anchor=end_anchor,
            transition_desc=transition_desc, duration_s=0, video_mode=video_mode,
            image_key="", end_image_key="", start_offset=start_offset,
            scope_end_offset=scope_end, video_beats=beats,
        ))
        for entry in source_scope:
            if entry["verdict"] == "out_of_scope":
                warnings.append(
                    f"第 {index} 镜第 {entry['beat_index']} 拍原文出处未在本镜窗口命中，仅告警不删拍"
                )
            if any(check["too_long"] for check in entry["sources"]):
                warnings.append(
                    f"第 {index} 镜第 {entry['beat_index']} 拍原文出处超过 40 字，保留原串仅告警"
                )
        # 对白必须有说话动作（用户 2026-11-09 定案）：不做音频也要拍到口型/张嘴。
        # 只告警不改稿——判据漏写时让人在离线模拟/真机审阅时看得见。
        if beats:
            window_end = end_offset if shot_type == "move" else None
            if window_end is None and nxt is not None:
                window_end = nxt.get("anchor_offset")
                if window_end is None:
                    window_end = _locate(text, str(nxt.get("anchor") or ""))
            if window_end is None:
                window_end = len(text)
            window = (
                text[start_offset:window_end]
                if start_offset is not None and window_end is not None else ""
            )
            # 对白只在**本镜第一段**内补口型：跨段对白属于别的时刻，
            # 塞进本镜会变成无关台词（用户 2026-11-10 实锤：石案镜头被塞前殿点卯台词）。
            paragraph_end = window.find("\n\n")
            if paragraph_end < 0:
                paragraph_end = len(window)
            local_dialogue = _DIALOGUE_RE.search(window[:paragraph_end])
            any_dialogue = _DIALOGUE_RE.search(window)
            if local_dialogue is not None and not _beats_mention_speech(beats):
                if not _dialogue_face_visible(beats, raw, anchor):
                    # 背对/后脑构图里没有嘴：补口型会强迫模型把脸转过来，破坏构图。
                    warnings.append(
                        f"第 {index} 关键帧含对白但说话角色背对镜头/脸部不可见，未补口型",
                    )
                else:
                    # 判据漏写时**确定性补**到末段：对白不做音频，但口型必须有。
                    # 只补末段（对白通常在本镜后段），不改段数/时长；台词截短只作口型提示。
                    line = local_dialogue.group(0)
                    short_line = line if len(line) <= 24 else line[:24] + "…"
                    last = beats[-1]
                    description = str(last.get("description") or "").strip()
                    last["description"] = (
                        f"{description}；嘴唇开合（无声音）；对白：{short_line}"
                        if description else
                        f"嘴唇开合（无声音）；对白：{short_line}"
                    )
                    subject_motion = str(last.get("subject_motion") or "").strip()
                    last["subject_motion"] = (
                        f"{subject_motion}；嘴唇开合（无声音）"
                        if subject_motion else "嘴唇开合（无声音）"
                    )
                    warnings.append(
                        f"第 {index} 关键帧含对白但 video_beats 未写说话动作，已补到末段",
                    )
            elif any_dialogue is not None:
                warnings.append(
                    f"第 {index} 关键帧窗口含对白但不在本镜第一段，未补口型",
                )
        scene_key = str(raw.get("scene_key") or "").strip()[:32]
        if scene_key and scene_key not in scene_windows:
            scene_windows[scene_key] = str(
                raw.get("scene_window") or raw.get("scene_anchor") or anchor
            ).strip()[:1200]
            scene_locales[scene_key] = str(raw.get("scene_locale", raw.get("locale")) or "").strip()[:80]
            scene_framings[scene_key] = str(raw.get("framing") or "").strip()[:40]
            if raw.get("scene_source_span") and isinstance(raw.get("scene_space"), dict):
                scene_spaces[scene_key] = raw["scene_space"]
        items.append(ShotPlanItem(
            shot_index=index, shot_type=shot_type,
            start_anchor=anchor, end_anchor=end_anchor,
            transition_desc=transition_desc,
            duration_s=0, video_mode=video_mode,
            image_key=f"{seq}:{index}", end_image_key=end_image_key,
            start_offset=start_offset, end_offset=end_offset,
            framing=str(raw.get("framing") or "").strip()[:40],
            camera_motion=camera_motion,
            subject_motion=str(raw.get("subject_motion") or "").strip()[:80],
            sound_cue=str(raw.get("sound_cue") or "").strip()[:40],
            image_timing=str(raw.get("image_timing") or "start").strip()[:8] or "start",
            locale=str(raw.get("scene_locale", raw.get("locale")) or "").strip()[:80],
            paragraphs=list(raw.get("paragraphs") or []),
            video_beats=beats,
            scene_key=scene_key,
            scene_anchor=str(raw.get("scene_anchor") or "").strip()[:240],
            scope_end_offset=scope_end,
            initial_frame=raw.get("image_timing") == "first",
            image_source=image_source,
        ))
    durations, actual_total, duration_warnings = plan_shot_durations(
        items, text, total_s, caps_duration=caps_duration,
    )
    warnings.extend(duration_warnings)
    for item, duration in zip(items, durations):
        item.duration_s = int(duration)
        # 图片位置换算成具体秒数：判据只给 start/mid/end，这里按锚点落在哪一段
        # 反推真实秒数（锚点在第 2 段 ⇒ 图片不是首帧，是 3–6s 的画面）。
        item.image_time_s, item.image_timing = resolve_image_position(item)
    # 同场景多镜却没有空间锚点＝正文没有可用陈设描述，显式告警，不假装连续。
    scene_sizes: dict[str, int] = {}
    for item in items:
        if item.scene_key:
            scene_sizes[item.scene_key] = scene_sizes.get(item.scene_key, 0) + 1
    warned_scenes: set[str] = set()
    for item in items:
        if (item.scene_key and item.scene_key not in warned_scenes
                and scene_sizes.get(item.scene_key, 0) > 1 and not item.scene_anchor):
            warned_scenes.add(item.scene_key)
            warnings.append(
                f"{item.scene_key} 有 {scene_sizes[item.scene_key]} 镜，但正文未提取到空间锚点"
                "（scene_anchor 为空）",
            )
    wardrobe_map = dict(wardrobe_by_actor or parse_wardrobe_anchors(present))
    # 第 162 刀（T4）：本场景各镜判据 `subjects` 的并集＝「本场出场角色」最可靠的一路证据
    # （真机正文只写「她/我」，窗口里扫不到名字）。⚠ 只按 `scene_key` 分组——
    # 绝不把全局 roster 塞进每张卡（那正是「场景锚卡死」的同款错误）。
    scene_subjects: dict[str, list[str]] = {}
    for raw in anchors:
        key = str(raw.get("scene_key") or "").strip()[:32]
        if not key:
            continue
        bucket = scene_subjects.setdefault(key, [])
        for name in raw.get("subjects") or []:
            text = str(name or "").strip()
            if text and text not in bucket:
                bucket.append(text)
    actor_names = [
        str(name).strip() for name in (main_actors or []) if str(name).strip()
    ]
    actor_names = list(dict.fromkeys([*actor_names, *wardrobe_map.keys()]))
    scene_cards = {
        key: scene_card.extract_scene_card(
            window,
            scene_key=key,
            locale=scene_locales.get(key, ""),
            framing=scene_framings.get(key, ""),
            known_actors=actor_names,
            scene_subjects=scene_subjects.get(key, []),
            room_scoped=continuity_locale is not None,
        )
        for key, window in scene_windows.items()
    }
    if continuity_locale is not None:
        for key, card in scene_cards.items():
            card["location_identity"] = scene_card.scene_location_identity(scene_locales[key])
            if space := scene_spaces.get(key):
                scene_card.apply_space_context(card, space)
            card["reference_scope"] = f"{seq}:{key}"
    return ShotPlan(
        sequence_id=seq, total_shots=len(items),
        total_duration_s=actual_total, items=items, warnings=warnings,
        wardrobe_by_actor=wardrobe_map, scene_cards=scene_cards,
    )
