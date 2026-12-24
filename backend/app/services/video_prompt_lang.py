"""视频提示词语言包（2026-11-29 生成语言，属主合同见 output_lang.py）。

en/ja/ko 三个包的翻译纪律（与 zh 包同一条措辞红线）：
- **不得出现切镜触发词**（cut / cut to / transitions to / switches to / カット割り等）
  ——H3 官方写法手册把它们逐字列为切镜触发词表，这条链没有 negative 通道；
- 机位静止一律用官方运动类型名 **肯定式**（Static Shot／固定_shot）表达，不写「无切镜」；
- `{path}`/`{segments}`/`{second}`/`{name}`/`{actors}` 等占位符与 zh 包逐一同名，
  消费点 `str.format` 填充；
- zh 包不在本文件：`video_prompt.py` 用既有模块常量就地构造（zh 字节等价由构造保证），
  本文件只放 en/ja/ko。
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class VideoLangPack:
    # ── 区块标题（不含 []；消费点拼成 [{title}]） ──
    title_meta: str
    title_binding: str
    title_subject: str
    title_segments: str          # climax/firstlast 的 ④ 段
    title_transition_segments: str  # transition 的 ④ 段
    title_audio: str
    # ── firstlast 节拍名 ──
    beat_open: str
    beat_mid: str
    beat_mid_alt: str            # `_FIRSTLAST_BEATS` 用（开场/主体演变/收尾）
    beat_close: str
    beat_generic: str            # action_sequence 无节拍名时的兜底
    beat_start: str              # climax 兜底分镜第 1 拍
    beat_extend: str             # climax 兜底分镜延伸拍（也是超出的默认拍名）
    beat_end: str                # climax 兜底分镜收尾拍
    # ── 镜头词汇表（motion 档位） ──
    cam_establish: dict[int, str]
    cam_middle: dict[int, tuple[str, ...]]
    cam_solo: dict[int, str]
    cam_close: dict[int, str]
    cam_frame_hold: str
    # ── 首帧声明 ──
    frame_fidelity_note: str
    establish_frame_note: str
    frame_note_mid: str          # {second}/{segments}
    # ── 转场运镜（保留给多镜头管线） ──
    camera_shift_slow: str
    camera_shift_fast: str
    # ── 身份锁 ──
    identity_lock: str
    # ── 机位契约 ──
    hold_camera_frame: str
    hold_camera_noframe: str
    hold_motion: str
    hold_rhythm_loop: str
    hold_rhythm_advance: str
    hold_meta: str
    shot_move_camera: str
    shot_move_meta: str          # {path}
    establish_hold_meta: str
    establish_move_meta: str     # {path}
    establish_move_late_meta: str  # {path}/{segments}
    establish_hold_late_meta: str  # {segments}
    establish_world: str
    reveal_camera_pan: str
    reveal_camera_tilt: str
    reveal_meta: str
    reveal_world: str
    # ── 视角声明 ──
    pov_view_anchored: str
    pov_view_plain: str
    pov_view_multi: str          # {segments}
    pov_view_mixed: str
    observer_view_note: str      # {segments}
    pov_limb_owner_claim: str
    # ── 元信息标签 ──
    camera_motion_label: str     # {value}
    duration_default: str
    # ── 参考绑定 ──
    ff_desc_short: str           # 楼层开头画面
    lf_desc_short: str           # 楼层结尾画面
    ff_desc_long: str            # 首帧/楼层开头画面
    lf_desc_long: str            # 尾帧/楼层结尾画面
    prev_tail_default: str
    cur_first_default: str
    establish_start_default: str
    shot_start_default: str
    shot_end_default: str
    action_moment_default: str   # 高潮动作段兜底
    beat_action_default: str     # move_single 合成 action_sequence 的节拍名
    climax_frame_default: str    # 高潮动作画面
    climax_frame_actors: str     # {actors}的高潮动作画面
    b_first_image1: str          # {desc}
    b_first_noref: str           # {desc}
    b_last_image2: str           # {desc}
    b_last_noref: str            # {desc}
    b_pt_image1: str             # {desc}
    b_pt_noref: str              # {desc}
    b_ff_image2: str             # {desc}
    b_ff_noref: str              # {desc}
    b_on_actors: str             # {actors}
    b_identity_keep: str         # {gloss}
    b_role_ref_line: str         # {idx}/{name}
    b_role_ref_note: str         # {name}（② manifest 用；以图片1为准）
    b_role_ref_note_anchors: str  # {name}（以首尾帧画面为准）
    b_role_ref_header: str       # {parts}
    wardrobe_sheet_line: str     # {name}/{count}/{order}/{used}/{used_text}（多套服装横拼图，W1）
    role_ref_downgraded: str     # {names}（超出参考位预算、降级为文本的角色，W3）
    b_image1_actors: str         # {actors}
    b_climax_establish_late: str  # {second}
    b_climax_establish: str
    b_climax_role_refs: str
    b_climax_norefs: str         # {desc}/{anchor}
    b_anchor_start: str          # 起始帧（climax 无角色名时的锚点词）
    b_anchor_late: str           # {second}（延迟图片的锚点短语，非 zh 时不再残留中文）
    b_climax_noref_identity: str
    transition_subject: str
    # ── 分镜渲染 ──
    scene_switch: str            # {scene}
    open_frame: str              # {desc}
    open_text: str               # {desc}
    open_extra_prev: str         # {desc}
    open_extra_solo: str
    mid_sync_note: str
    dialogue_quote_tail: str
    quotes_prefix: str
    quote_open: str
    quote_close: str
    mid_fallback: str
    close_frame: str             # {desc}
    close_text: str              # {desc}
    close_extra: str
    # ── 音频 ──
    audio_music_label: str       # {value}
    audio_music_default: str
    audio_sfx_label: str         # {value}
    audio_sfx_default: str
    audio_lines_label: str       # {value}
    audio_sync_label: str        # {value}
    audio_sync_default: str
    # ── 覆盖式分镜注记 ──
    shot_framing_label: str      # {value}
    shot_motion_label: str       # {value}
    shot_sound_label: str        # {value}
    frame_sound_label: str       # {value}
    label_transition_start: str
    label_transition_mid: str
    label_transition_end: str
    transition_start_frame: str  # {desc}
    transition_start_text: str   # {desc}
    transition_mid: str
    transition_end_frame: str    # {desc}
    transition_end_text: str     # {desc}
    img_span: str                # {duration}
    img_timing_at: str           # {second}/{span}
    img_timing_mid: str          # {second}/{span}
    img_timing_end: str          # {second}/{span}
    beats_first_establish: str   # {segments}
    beats_first_roles: str       # {segments}
    beats_first_plain: str       # {segments}


# ────────────────────────────── English ──────────────────────────────
EN = VideoLangPack(
    title_meta="Meta", title_binding="Reference binding", title_subject="Subject / Scene",
    title_segments="Timeline storyboard", title_transition_segments="Transition storyboard",
    title_audio="Audio",
    beat_open="Opening hold", beat_mid="Story evolution", beat_mid_alt="Subject evolution",
    beat_close="Closing hold", beat_generic="beat", beat_start="Hold start",
    beat_extend="Development", beat_end="Wrap-up",
    cam_establish={
        0: "Static camera, fully still, zero movement, only recording the action inside the frame",
        2: "The camera slowly moves toward the subject's face as the frame gradually tightens",
        3: "Low-angle shot, the camera arcs quickly around the subject",
    },
    cam_middle={
        0: (
            "The camera pans left, slowly bringing more elements into frame",
            "Focus shifts from the foreground subject to the background, guiding attention across",
            "The camera slowly moves toward the subject's face as the frame gradually tightens",
        ),
        2: (
            "The camera orbits 90 degrees around the subject",
            "The camera tracks sideways, following the subject's motion",
            "The camera slowly moves toward the subject's face as the frame gradually tightens",
        ),
        3: (
            "Handheld camera, intense shake with motion blur",
            "A fast push toward the subject then an abrupt stop",
            "The camera arcs quickly around the subject",
        ),
    },
    cam_solo={
        0: "The camera slowly moves toward the subject's face as the frame gradually tightens",
        2: "The camera orbits 90 degrees around the subject",
        3: "Low-angle shot, the camera arcs quickly around the subject",
    },
    cam_close={
        0: "The camera slowly pulls back", 2: "The camera slowly pulls back",
        3: "A fast push toward the subject then an abrupt stop",
    },
    cam_frame_hold="Static camera; framing and composition stay exactly as image 1, no push, pull, pan or track",
    frame_fidelity_note=(
        "; use the input image as the exact starting frame: the first frame must reproduce image 1's "
        "camera, composition, character pose and clothing verbatim, then keep evolving from that hold"
    ),
    establish_frame_note=(
        "; use the input image as the exact starting frame: the first frame must reproduce image 1's "
        "camera, composition, spatial relations, props and lighting verbatim, then keep evolving from that hold"
    ),
    frame_note_mid=(
        "; the input image is not the first frame: image 1 is only the composition anchor at second {second} "
        "of this shot, never frame 0 of the video; play the timeline to second {second} per [{segments}], "
        "then align with image 1's composition and continue"
    ),
    camera_shift_slow="Occlusion reveal: the lens is masked by the foreground, then moves aside to reveal the new scene",
    camera_shift_fast="Whip transition: the lens switches quickly with strong motion blur",
    identity_lock="The characters' identity and facial features must not change",
    hold_camera_frame="Static Shot; the frame follows image 1",
    hold_camera_noframe="Static Shot",
    hold_motion=(
        "The subject's motion may be as pronounced as the story needs, but every frame must arise from the "
        "deformation and physical follow-through of the very frame the shot starts on — the sway of weight and "
        "torso, the range of limbs, the swing of hair, fabric and liquid; nothing outside the frame — no new "
        "elements, body parts or props — may be introduced"
    ),
    hold_rhythm_loop="Advance with the story's rhythm; the final state returns to the same pose as the opening frame, allowing a seamless loop",
    hold_rhythm_advance="Advance with the story's rhythm; the final state rests on the frame given by the last beat",
    hold_meta="One Static Shot for the whole clip: camera, framing, shot size and background lighting stay identical throughout",
    shot_move_camera="The camera moves continuously along the path this clip declares, with no lens change and no recomposition midway",
    shot_move_meta="One continuous camera path for the whole clip: {path}",
    establish_hold_meta=(
        "One Static Shot for the whole clip: camera, framing and spatial relations stay unchanged; "
        "the frame keeps environment-level motion (props, background figures, light and dust keep moving); "
        "do not bring in main characters"
    ),
    establish_move_meta=(
        "One continuous camera path for the whole clip: {path}; the camera keeps travelling along this path while "
        "the frame only shows space and environment (props, background figures and light keep moving); "
        "do not bring in main characters"
    ),
    establish_move_late_meta=(
        "One continuous camera path for the whole clip: {path}; the camera keeps travelling along this path; "
        "the earlier portion only shows space and environment (props, background figures and light keep moving); "
        "once the timeline reaches the second where image 1 sits, align with its composition and the characters continue per [{segments}]"
    ),
    establish_hold_late_meta=(
        "One Static Shot for the whole clip: camera, framing and spatial relations stay unchanged; "
        "the earlier portion keeps environment-level motion (props, background figures, light and dust keep moving); "
        "once the timeline reaches the second where image 1 sits, align with its composition and the characters continue per [{segments}]"
    ),
    establish_world=(
        "The world inside the scene keeps moving on its own: props, sheer curtains, light and dust keep shifting; "
        "background figures or pets continue their own motions; do not conjure main characters out of thin air"
    ),
    reveal_camera_pan="The camera tracks slowly and continuously sideways, revealing the environment on both sides of the frame in turn",
    reveal_camera_tilt="The camera tilts slowly and continuously upward, sweeping from what is near up to the heights",
    reveal_meta="One continuous camera motion reveals the environment; the camera travels steadily forward along this path without interruption",
    reveal_world=(
        "The world inside the frame keeps moving: pedestrians keep walking, vehicles and scenery advance with the story; "
        "the motions of the characters on screen unfold as usual, amplitude unrestricted"
    ),
    pov_view_anchored="First-person view (POV): the lens shares the exact vantage of image 1",
    pov_view_plain="First-person view (POV)",
    pov_view_multi=(
        "First-person view (POV): every segment is the gaze of the one behind the lens; "
        "shift shot size and gaze direction per [{segments}]; never cut to a third-person camera, "
        "and never show the lens character's full body"
    ),
    pov_view_mixed=(
        "Mixed viewpoints (POV): segments marked first-person are the gaze of the one behind the lens — "
        "never show their full body; segments marked third-person are an observer camera and the narrator stays off screen; "
        "switch viewpoint per segment across hard cuts and never blend the two inside one segment"
    ),
    observer_view_note="Third-person observer camera: run each segment's camera per [{segments}], framing everything from the observer's view",
    pov_limb_owner_claim=(
        "The limbs entering from the frame edge below belong to the one behind the lens "
        "(in this frame they exist only as these parts, without torso or face); "
        "the body parts those limbs touch belong to the characters in the frame"
    ),
    camera_motion_label="camera motion={value}",
    duration_default="duration = video model default (short bridge)",
    ff_desc_short="Floor opening frame", lf_desc_short="Floor closing frame",
    ff_desc_long="First frame / floor opening", lf_desc_long="Last frame / floor closing",
    prev_tail_default="Previous floor's closing frame", cur_first_default="Current floor's opening frame",
    establish_start_default="The establishing shot's opening frame", shot_start_default="This shot's opening frame",
    shot_end_default="This shot's closing frame", action_moment_default="The moment of action",
    beat_action_default="Subject motion", climax_frame_default="Climax action frame",
    climax_frame_actors="Climax action frame of {actors}",
    b_first_image1="image 1={desc} (first frame / opening)",
    b_first_noref="First frame (no reference image; follow the text): {desc}",
    b_last_image2="image 2={desc} (last frame / target)",
    b_last_noref="Last frame (no reference image; follow the text): {desc}",
    b_pt_image1="image 1={desc} (previous floor's closing frame / transition start)",
    b_pt_noref="Previous floor's closing frame (no reference image; follow the text): {desc}",
    b_ff_image2="image 2={desc} (current floor's opening frame / transition end)",
    b_ff_noref="Current floor's opening frame (no reference image; follow the text): {desc}",
    b_on_actors="Characters on screen: {actors}",
    b_identity_keep="Keep {gloss}'s identity, face, clothing, hairstyle and styling exactly consistent",
    b_role_ref_line="image {idx}={name} (character reference: locks identity, face, hairstyle and build only; current clothing, pose and scene follow the first/last frames)",
    b_role_ref_note="{name}'s character reference (locks identity, face, hairstyle and build only; current clothing, pose and scene follow image 1)",
    b_role_ref_note_anchors="{name}'s character reference (locks identity, face, hairstyle and build only; current clothing, pose and scene follow the first/last frames)",
    b_role_ref_header="Character references: {parts}",
    wardrobe_sheet_line=(
        "{name} 's character reference is a horizontal sheet of {count} outfits, "
        "left to right: {order}; this shot uses only outfit {used} ({used_text}) — "
        "the other cells are comparison only and must not appear in frame, "
        "and the outfits must never be mixed into one"
    ),
    role_ref_downgraded=(
        "{names} do not take a reference-image slot: render them from the text and their written "
        "appearance only, never from any face in the reference images, and never as duplicates of "
        "the main characters"
    ),
    b_image1_actors="The characters at the centre of image 1 are {actors}",
    b_climax_establish_late=(
        "image 1 = the frame at second {second} of this shot (space, props, lighting and characters all follow image 1; "
        "do not add main characters absent from the image)"
    ),
    b_climax_establish="image 1 = the establishing shot's opening frame (locks space, props and lighting only; do not conjure main characters)",
    b_climax_role_refs="Clothing, pose and scene follow image 1; character appearance locks only to the character references (do not take clothing or pose from the base images)",
    b_climax_norefs="image 1={desc} (the sole reference, serving as {anchor})",
    b_anchor_start="the starting frame", b_anchor_late="the frame at second {second} of this shot", b_climax_noref_identity="Keep the identity, face, clothing, hairstyle and styling of the people in image 1 exactly consistent",
    transition_subject=(
        "Subject appearance and scene follow images 1 and 2; during the transition add no characters, "
        "change no location, and introduce no objects or devices absent from the two images"
    ),
    scene_switch="Scene change: {scene};",
    open_frame="Hold on the first-frame image: {desc}", open_text="Open on a textual first frame: {desc}",
    open_extra_prev="Continue naturally from the previous shot's closing frame ({desc}): camera, lighting and character states stay continuous, with no abrupt jump",
    open_extra_solo="Serve as this clip's standalone opening shot",
    mid_sync_note="Sync with the beat / accent",
    dialogue_quote_tail="; lip-sync the dialogue", quotes_prefix="; dialogue this beat: ",
    quote_open="「", quote_close="」",
    mid_fallback="The subject's motion evolves naturally with the story",
    close_frame="Hold the closing on the last-frame image: {desc}", close_text="Close on a textual last frame: {desc}",
    close_extra="Motion settles naturally, expression freezes, leaving a natural hand-off point for the next shot",
    label_transition_start="Transition start", label_transition_mid="Bridge", label_transition_end="Transition end",
    transition_start_frame="Hold on the previous floor's closing frame: {desc}",
    transition_start_text="Recreate the previous floor's closing frame in text: {desc} (no reference image; follow the text)",
    transition_mid="bridge naturally to the current floor's opening frame; camera motion stays continuous, lighting connects, character states carry over, with no abrupt jump",
    transition_end_frame="Settle and hold on the current floor's opening frame: {desc}",
    transition_end_text="Close onto the current floor's opening frame in text: {desc} (no reference image; follow the text)",
    audio_music_label="music={value}", audio_music_default="ambient bed in this episode's style",
    audio_sfx_label="sfx={value}", audio_sfx_default="ambient sound",
    audio_lines_label="dialogue={value}", audio_sync_label="sync={value}",
    audio_sync_default="visual events mark the beat",
    shot_framing_label="framing / angle: {value}",
    shot_motion_label="subject motion (required even on a static camera): {value}",
    shot_sound_label="this shot's sound / event: {value}",
    frame_sound_label="this frame's sound / event: {value}",
    img_span=", {duration} seconds in total",
    img_timing_at=(
        "image 1 = the frame at second {second} of this shot (not the first frame{span}): the video starts at the "
        "beginning of segment 1, plays the segments before second {second}, aligns with image 1's composition, then continues"
    ),
    img_timing_mid=(
        "image 1 = a mid-shot frame (second {second} of this shot{span}): the video starts at the beginning of "
        "segment 1 and aligns with image 1's composition, then continues"
    ),
    img_timing_end=(
        "image 1 = this shot's closing frame (second {second}{span}): the video starts at the beginning of segment 1 "
        "and lands on image 1's composition at the end"
    ),
    beats_first_establish=(
        "This clip follows image 1 for space, props and lighting; run the segments per [{segments}]; "
        "hard cuts between segments change camera and framing only, adding no main characters"
    ),
    beats_first_roles=(
        "image 1 = this shot's character, clothing, pose and scene reference; character appearance locks only to the "
        "character references; run the segments per [{segments}], with hard cuts to a new camera between segments and "
        "in-segment motion following that segment's camera; every segment keeps the identity and styling of the people "
        "in image 1 without re-designing them; scene and space follow what [{segments}] states per segment — scene cuts "
        "change camera and framing only, adding no characters"
    ),
    beats_first_plain=(
        "This clip takes image 1 as the sole reference for characters, clothing and scene; run the segments per "
        "[{segments}], with hard cuts to a new camera between segments and in-segment motion following that segment's "
        "camera; every segment keeps the identity and styling of the people in image 1 without re-designing them; "
        "scene and space follow what [{segments}] states per segment — scene cuts change camera and framing only, "
        "adding no characters"
    ),
)

# ────────────────────────────── 日本語 ──────────────────────────────
JA = VideoLangPack(
    title_meta="メタ情報", title_binding="参照バインド", title_subject="主体/シーン",
    title_segments="タイムライン絵コンテ", title_transition_segments="トランジション絵コンテ",
    title_audio="オーディオ",
    beat_open="オープニング静止", beat_mid="ストーリー展開", beat_mid_alt="主体の展開",
    beat_close="エンディング静止", beat_generic="拍", beat_start="静止の始点",
    beat_extend="展開", beat_end="収尾",
    cam_establish={
        0: "固定ショット、カメラは完全に静止、動きゼロ、画面内のアクションだけを記録する",
        2: "カメラが被写体の顔へゆっくり近づき、フレームが次第に寄っていく",
        3: "ローアングルから、カメラが被写体の周りを素早く弧を描いて動く",
    },
    cam_middle={
        0: (
            "カメラが左へパンし、ゆっくり揺れてより多くの要素を画面に収める",
            "フォーカスが前景の主体から背景へ切り替わり、注意の流れを導く",
            "カメラが被写体の顔へゆっくり近づき、フレームが次第に寄っていく",
        ),
        2: (
            "カメラが被写体の周りを90度回る",
            "カメラが横へ移動し、被写体の動きに同行する",
            "カメラが被写体の顔へゆっくり近づき、フレームが次第に寄っていく",
        ),
        3: (
            "ハンドヘルド、激しい揺れとモーションブラー",
            "被写体へ素早く寄ってから急停止する",
            "カメラが被写体の周りを素早く弧を描いて動く",
        ),
    },
    cam_solo={
        0: "カメラが被写体の顔へゆっくり近づき、フレームが次第に寄っていく",
        2: "カメラが被写体の周りを90度回る",
        3: "ローアングルから、カメラが被写体の周りを素早く弧を描いて動く",
    },
    cam_close={
        0: "カメラがゆっくり引きで広げる", 2: "カメラがゆっくり引きで広げる",
        3: "被写体へ素早く寄ってから急停止する",
    },
    cam_frame_hold="固定ショット、機位と構図は画像1のまま一文字も変えず、プッシュ・プル・パン・トラックは一切しない",
    frame_fidelity_note=(
        "；入力画像を正確な starting frame として使う：最初のフレームは画像1の機位・構図・"
        "人物のポーズと衣装を一字一句再現し、その静止から続きを展開すること"
    ),
    establish_frame_note=(
        "；入力画像を正確な starting frame として使う：最初のフレームは画像1の機位・構図・"
        "空間関係・小道具・光を一字一句再現し、その静止から続きを展開すること"
    ),
    frame_note_mid=(
        "；入力画像は最初のフレームではない：画像1はこのショットの {second} 秒目の構図アンカーに"
        "すぎず、動画の 0 秒目として扱わない；[{segments}] に従って {second} 秒目まで演じ、"
        "その後に画像1の構図へ整えて続けること"
    ),
    camera_shift_slow="遮蔽リビール：レンズが前景に遮られた後、退けて新しいシーンを明らかにする",
    camera_shift_fast="ホイップ 系トランジション：レンズを素早く切り替え、強いモーションブラーを伴う",
    identity_lock="人物のアイデンティティと顔立ちが変わってはならない",
    hold_camera_frame="固定ショット（Static Shot）、フレームは画像1をそのまま踏襲する",
    hold_camera_noframe="固定ショット（Static Shot）",
    hold_motion=(
        "主体の動きはストーリーの必要に応じて大きくてよい。ただし毎フレームは、ショットが始まる"
        "その一枚の画面自体の変形と物理的な追従から生まれること——重心と胴体の往復、四肢の振幅、"
        "髪・布・液体の揺れ。画面の外にある要素・部位・小道具を持ち込んではならない"
    ),
    hold_rhythm_loop="ストーリーのリズムで進め、終状態は冒頭の一枚と同じポーズへ戻り、シームレスなループが可能",
    hold_rhythm_advance="ストーリーのリズムで進め、終状態は最後の拍が指定した一枚で静止する",
    hold_meta="全編一本の固定ショット（Static Shot）：機位・フレーミング・ショットサイズ・背景の光は終始一致させる",
    shot_move_camera="カメラはこの動画が宣言する経路に沿って連続移動し、途中でレンズを替えず再構図もしない",
    shot_move_meta="全編一本の連続カメラ経路：{path}",
    establish_hold_meta=(
        "全編一本の固定ショット（Static Shot）：機位・フレーミング・空間関係は不変；"
        "画面は環境レベルの運動を保つ（小道具・エキストラ・光と塵は動き続ける）。主要人物を持ち込まないこと"
    ),
    establish_move_meta=(
        "全編一本の連続カメラ経路：{path}；カメラはこの経路に沿って移動し続け、"
        "画面は空間と環境だけを描写する（小道具・エキストラ・光は動き続ける）。主要人物を持ち込まないこと"
    ),
    establish_move_late_meta=(
        "全編一本の連続カメラ経路：{path}；カメラはこの経路に沿って移動し続ける。"
        "前半は空間と環境だけを描写し（小道具・エキストラ・光は動き続ける）、"
        "画像1の秒数に達して構図を合わせた後、人物は [{segments}] に従って続ける"
    ),
    establish_hold_late_meta=(
        "全編一本の固定ショット（Static Shot）：機位・フレーミング・空間関係は不変。"
        "前半は環境レベルの運動のみ（小道具・エキストラ・光と塵は動き続ける）、"
        "画像1の秒数に達して構図を合わせた後、人物は [{segments}] に従って続ける"
    ),
    establish_world=(
        "シーンの中の世界は普段通り動く：小道具・白い紗/カーテン・光と塵が変化し続け、"
        "エキストラやペットはそれぞれの動きを続ける。主要人物を無から出してはならない"
    ),
    reveal_camera_pan="カメラが水平方向へゆっくり連続して横移動し、フレーム両側の環境を順に明らかにする",
    reveal_camera_tilt="カメラがゆっくり連続して上方へチルトし、近くから高みまで一気に掃く",
    reveal_meta="全編一本の連続カメラ運動で環境を明らかにする。機位はこの経路に沿って前へ進み続け、途中で止まらない",
    reveal_world=(
        "画面の中の世界は普段通り動く：通行人は歩き続け、車両や環境要素はストーリーとともに進む。"
        "画面にいる人物の動きも普段通り展開し、振幅に制限を付けない"
    ),
    pov_view_anchored="一人称視点（POV）：レンズは画像1と同じ視点位置を共有する",
    pov_view_plain="一人称視点（POV）",
    pov_view_multi=(
        "一人称視点（POV）：どのセグメントもレンズの後ろにいる本人の視線である。"
        "[{segments}] に従ってショットサイズと視線方向を変え、三人称の機位へ切ってはならず、"
        "レンズ側人物の全身を映してはならない"
    ),
    pov_view_mixed=(
        "混合視点（POV）：『一人称』と示されたセグメントはレンズの後ろの本人の視線であり、全身を映してはならない。"
        "『三人称』と示されたセグメントは傍観の機位であり、語り手は画面にいない。"
        "セグメント間のハードスイッチで視点を切り替え、二つの視点を同じセグメントに混ぜてはならない"
    ),
    observer_view_note="三人称の傍観機位：[{segments}] に従って各セグメントの機位を実行し、画面は傍観の視点で構図する",
    pov_limb_owner_claim=(
        "以下、フレームの縁から入ってくる四肢はレンズの後ろにいる本人のものであり"
        "（この一枚の中では躯幹と顔のない、これらの部分だけが存在する）、"
        "それらの四肢が触れる部位は画面の中のキャラクターのものである"
    ),
    camera_motion_label="カメラ運動={value}",
    duration_default="長さ=動画モデルの既定（短いブリッジ）",
    ff_desc_short="フロア冒頭フレーム", lf_desc_short="フロア結尾フレーム",
    ff_desc_long="最初のフレーム/フロア冒頭", lf_desc_long="最後のフレーム/フロア結尾",
    prev_tail_default="前フロアの結尾フレーム", cur_first_default="現フロアの冒頭フレーム",
    establish_start_default="この鏡の環境空鏡の冒頭フレーム", shot_start_default="この鏡の冒頭フレーム",
    shot_end_default="この鏡の結尾フレーム", action_moment_default="アクションの瞬間",
    beat_action_default="主体の動き", climax_frame_default="クライマックス・アクション・フレーム",
    climax_frame_actors="{actors}のクライマックス・アクション・フレーム",
    b_first_image1="画像1={desc}（最初のフレーム/冒頭）",
    b_first_noref="最初のフレーム（参照画像なし、文章に従う）：{desc}",
    b_last_image2="画像2={desc}（最後のフレーム/ゴール）",
    b_last_noref="最後のフレーム（参照画像なし、文章に従う）：{desc}",
    b_pt_image1="画像1={desc}（前フロアの結尾フレーム/トランジション始点）",
    b_pt_noref="前フロアの結尾フレーム（参照画像なし、文章に従う）：{desc}",
    b_ff_image2="画像2={desc}（現フロアの冒頭フレーム/トランジション終点）",
    b_ff_noref="現フロアの冒頭フレーム（参照画像なし、文章に従う）：{desc}",
    b_on_actors="画面のキャラクター：{actors}",
    b_identity_keep="{gloss} のアイデンティティ・顔・服装・髪型・造形を完全に一致させ続けること",
    b_role_ref_line="画像{idx}={name}（キャラクター参照：アイデンティティ・顔・髪型・体格だけを固定。"
                    "現在の服装・ポーズ・シーンは最初/最後のフレームに従う）",
    b_role_ref_note="{name} のキャラクター参照（アイデンティティ・顔・髪型・体格だけを固定。"
                    "現在の服装・ポーズ・シーンは画像1に従う）",
    b_role_ref_note_anchors="{name} のキャラクター参照（アイデンティティ・顔・髪型・体格だけを固定。"
                            "現在の服装・ポーズ・シーンは最初/最後のフレームに従う）",
    b_role_ref_header="キャラクター参照：{parts}",
    wardrobe_sheet_line=(
        "{name} のキャラクター参照は {count} 着の衣装を横に並べた画像で、"
        "左から順に {order}；このカットで使うのは {used} 着目（{used_text}）のみ。"
        "ほかのマスは照合用で画面に出さず、複数の衣装を混ぜて一着にしない"
    ),
    role_ref_downgraded=(
        "{names} は参照画像の枠を使わない：本文と書かれた外見だけで描き、"
        "参照画像のどの顔も当てはめず、主要キャラクターの複製にもしない"
    ),
    b_image1_actors="画像1の中心にいるキャラクターは {actors}",
    b_climax_establish_late=(
        "画像1=この鏡の {second} 秒目の画面（空間・小道具・光・人物はすべて画像1に従う。"
        "画像にいない主要人物を付け足してはならない）"
    ),
    b_climax_establish="画像1=この鏡の環境空鏡の冒頭フレーム（空間・小道具・光だけを固定。主要人物を無から出さないこと）",
    b_climax_role_refs="服装・ポーズ・シーンは画像1に従う。キャラクターの外見はキャラクター参照だけに固定し"
                       "（ベース画像の服装とポーズは参照しない）",
    b_climax_norefs="画像1={desc}（唯一の参照画面、{anchor} として）",
    b_anchor_start="最初のフレーム", b_anchor_late="この鏡の {second} 秒目の画面",
    b_climax_noref_identity="画像1にいる人物のアイデンティティ・顔・服装・髪型・造形を完全に一致させ続けること",
    transition_subject=(
        "主体の外見とシーンは画像1・画像2に従う。トランジションの途中で人物を増やさず、場所を替えず、"
        "二枚の画像にない物件や装置を持ち込まないこと"
    ),
    scene_switch="シーン転換：{scene}；",
    open_frame="最初のフレーム画像に静止する：{desc}", open_text="文章による最初のフレームで開く：{desc}",
    open_extra_prev="前のショットの結尾フレーム（{desc}）から自然に続き、機位/光/人物の状態は連続で、唐突な跳びはしない",
    open_extra_solo="この動画の独立したオープニング・ショットとして機能する",
    mid_sync_note="ビート/アクセントに同期",
    dialogue_quote_tail="；セリフはリップシンクで合わせる", quotes_prefix="；この拍のセリフ：",
    quote_open="「", quote_close="」",
    mid_fallback="主体の動きはストーリーに沿って自然に展開する",
    close_frame="最後のフレーム画像で静止して終わる：{desc}", close_text="文章による最後のフレームで締める：{desc}",
    close_extra="動きは自然に収束し、表情は静止して、次のショットへの自然な受け渡し点を残す",
    label_transition_start="トランジション始点", label_transition_mid="ブリッジ", label_transition_end="トランジション終点",
    transition_start_frame="前フロアの結尾フレームに静止する：{desc}",
    transition_start_text="前フロアの結尾フレームを文章で再現する：{desc}（参照画像なし、文章に従う）",
    transition_mid="現フロアの冒頭フレームへ自然に橋渡しする。機位の運動は連続、光は接続、人物の状態は引き継がれ、唐突な跳びはなし",
    transition_end_frame="現フロアの冒頭フレームに収束・静止する：{desc}",
    transition_end_text="現フロアの冒頭フレームへ文章で収束する：{desc}（参照画像なし、文章に従う）",
    audio_music_label="音楽={value}", audio_music_default="このエピソードの作風に合わせた敷き music",
    audio_sfx_label="効果音={value}", audio_sfx_default="環境音",
    audio_lines_label="セリフ={value}", audio_sync_label="同期={value}",
    audio_sync_default="視覚イベントで拍を合わせる",
    shot_framing_label="フレーミング/角度：{value}",
    shot_motion_label="主体の運動（固定機位でも必須）：{value}",
    shot_sound_label="この鏡の効果音/イベント：{value}",
    frame_sound_label="このフレームの効果音/イベント：{value}",
    img_span="、計 {duration} 秒",
    img_timing_at=(
        "画像1=この鏡の {second} 秒目の画面（最初のフレームではない{span}）："
        "動画はこの鏡の第 1 セグメントの始点から演じ、{second} 秒目より前のセグメントを演じ終えてから"
        "画像1の構図へ整え、その後を続ける"
    ),
    img_timing_mid=(
        "画像1=この鏡の中盤の画面（この鏡の {second} 秒目{span}）："
        "動画はこの鏡の第 1 セグメントの始点から演じ、画像1の構図へ整えてから続ける"
    ),
    img_timing_end=(
        "画像1=この鏡の結尾フレーム（この鏡の {second} 秒目{span}）："
        "動画はこの鏡の第 1 セグメントの始点から演じ、最後に画像1の構図へ着地する"
    ),
    beats_first_establish=(
        "この動画は画像1の空間・小道具・光に従う。[{segments}] に従ってセグメントごとに実行し、"
        "セグメント間のハードスイッチは機位とフレーミングだけを替え、主要人物を増やさない"
    ),
    beats_first_roles=(
        "画像1=この鏡の人物・服装・ポーズ・シーン参照。キャラクターの外見はキャラクター参照だけで固定する。"
        "[{segments}] に従ってセグメントごとに実行し、セグメント間は新しい機位へハードスイッチ、"
        "セグメント内はそのセグメントの機位で動く。全セグメントは画像1の人物のアイデンティティと造形に従い、"
        "人物を再設定しない。シーンと空間は [{segments}] が各セグメントに明記したものに従い、"
        "景転換は機位とフレーミングだけを替え、人物を増やさない"
    ),
    beats_first_plain=(
        "この動画は画像1を人物・服装・シーンの唯一の参照とする。[{segments}] に従ってセグメントごとに実行し、"
        "セグメント間は新しい機位へハードスイッチ、セグメント内はそのセグメントの機位で動く。"
        "全セグメントは画像1の人物のアイデンティティと造形に従い、人物を再設定しない。"
        "シーンと空間は [{segments}] が各セグメントに明記したものに従い、景転換は機位とフレーミングだけを替え、"
        "人物を増やさない"
    ),
)

# ────────────────────────────── 한국어 ──────────────────────────────
KO = VideoLangPack(
    title_meta="메타 정보", title_binding="레퍼런스 바인딩", title_subject="피사체/장면",
    title_segments="타임라인 스토리보드", title_transition_segments="전환 스토리보드",
    title_audio="오디오",
    beat_open="오프닝 정지", beat_mid="스토리 전개", beat_mid_alt="피사체 전개",
    beat_close="엔딩 정지", beat_generic="비트", beat_start="정지 시작",
    beat_extend="전개", beat_end="마무리",
    cam_establish={
        0: "고정 카메라, 완전히 정지, 움직임 없음, 프레임 안의 액션만 기록한다",
        2: "카메라가 피사체의 얼굴로 천천히 다가가며 프레임이 점점 타이트해진다",
        3: "로우 앵글에서 카메라가 피사체 주위를 빠르게 호를 그리며 움직인다",
    },
    cam_middle={
        0: (
            "카메라가 왼쪽으로 이동하며 천천히 팬해 더 많은 요소를 화면에 담는다",
            "포커스가 전경 피사체에서 배경으로 전환되어 시선의 흐름을 이끈다",
            "카메라가 피사체의 얼굴로 천천히 다가가며 프레임이 점점 타이트해진다",
        ),
        2: (
            "카메라가 피사체 주위를 90도 돈다",
            "카메라가 옆으로 이동하며 피사체의 움직임을 따라간다",
            "카메라가 피사체의 얼굴로 천천히 다가가며 프레임이 점점 타이트해진다",
        ),
        3: (
            "핸드헬드, 격한 흔들림과 모션 블러",
            "피사체로 빠르게 밀어붙였다가 급정지한다",
            "카메라가 피사체 주위를 빠르게 호를 그리며 움직인다",
        ),
    },
    cam_solo={
        0: "카메라가 피사체의 얼굴로 천천히 다가가며 프레임이 점점 타이트해진다",
        2: "카메라가 피사체 주위를 90도 돈다",
        3: "로우 앵글에서 카메라가 피사체 주위를 빠르게 호를 그리며 움직인다",
    },
    cam_close={
        0: "카메라가 천천히 뒤로 당겨 넓혀본다", 2: "카메라가 천천히 뒤로 당겨 넓혀본다",
        3: "피사체로 빠르게 밀어붙였다가 급정지한다",
    },
    cam_frame_hold="고정 카메라, 기위치와 구도는 이미지 1을 그대로 유지하고 푸시·풀·팬·트랙 일절 없음",
    frame_fidelity_note=(
        "；입력 이미지를 정확한 starting frame 으로 사용한다: 첫 프레임은 이미지 1의 기위치·구도·"
        "인물 포즈와 의상을 한 글자도 틀리지 않고 재현한 뒤, 그 정지에서 이어서 전개한다"
    ),
    establish_frame_note=(
        "；입력 이미지를 정확한 starting frame 으로 사용한다: 첫 프레임은 이미지 1의 기위치·구도·"
        "공간 관계·소품·조명을 한 글자도 틀리지 않고 재현한 뒤, 그 정지에서 이어서 전개한다"
    ),
    frame_note_mid=(
        "；입력 이미지는 첫 프레임이 아니다: 이미지 1은 이 숏의 {second}초 지점 구도 앵커일 뿐이며 "
        "영상의 0초로 다루지 않는다. [{segments}] 에 따라 {second}초까지 연기한 뒤 이미지 1의 구도에 "
        "맞추고 이어간다"
    ),
    camera_shift_slow="가림 리빌: 렌즈가 전경에 가려진 뒤 물러나며 새 장면을 드러낸다",
    camera_shift_fast="휩 전환: 렌즈를 빠르게 전환하며 강한 모션 블러를 동반한다",
    identity_lock="인물의 정체성과 이목구비가 변해서는 안 된다",
    hold_camera_frame="Static Shot, 프레임은 이미지 1을 그대로 따른다",
    hold_camera_noframe="Static Shot",
    hold_motion=(
        "피사체의 동작 폭은 스토리가 필요로 하는 만큼 커도 된다. 다만 매 프레임은 숏이 시작되는 "
        "그 한 장의 화면 자체의 변형과 물리적 따라감에서 나와야 한다 — 무게중심과 몸통의 왕복, "
        "사지의 진폭, 머리카락·옷감·액체의 흔들림. 화면 밖의 요소·부위·소품을 들여오지 않는다"
    ),
    hold_rhythm_loop="스토리의 리듬으로 전개하고, 종료 상태는 시작 프레임과 같은 포즈로 돌아가 끊김 없는 루프가 가능하다",
    hold_rhythm_advance="스토리의 리듬으로 전개하고, 종료 상태는 마지막 비트가 지정한 프레임에 멈춘다",
    hold_meta="전편 하나의 고정 숏(Static Shot): 기위치·프레이밍·숏 크기·배경 조명을 끝까지 일치시킨다",
    shot_move_camera="카메라는 이 영상이 선언한 경로를 따라 연속 이동하고, 도중에 렌즈를 바꾸거나 재구도하지 않는다",
    shot_move_meta="전편 하나의 연속 카메라 경로: {path}",
    establish_hold_meta=(
        "전편 하나의 고정 숏(Static Shot): 기위치·프레이밍·공간 관계는 불변. "
        "화면은 환경 수준의 움직임을 유지한다(소품·엑스트라·빛과 먼지는 계속 움직인다). 주요 인물을 들여오지 않는다"
    ),
    establish_move_meta=(
        "전편 하나의 연속 카메라 경로: {path}; 카메라는 이 경로를 따라 계속 이동하며 화면은 공간과 환경만 묘사한다"
        "(소품·엑스트라·빛은 계속 움직인다). 주요 인물을 들여오지 않는다"
    ),
    establish_move_late_meta=(
        "전편 하나의 연속 카메라 경로: {path}; 카메라는 이 경로를 따라 계속 이동한다. "
        "전반부는 공간과 환경만 묘사하고(소품·엑스트라·빛은 계속 움직인다), "
        "이미지 1의 초 지점에 이르러 구도를 맞춘 뒤 인물은 [{segments}] 에 따라 이어간다"
    ),
    establish_hold_late_meta=(
        "전편 하나의 고정 숏(Static Shot): 기위치·프레이밍·공간 관계는 불변. "
        "전반부는 환경 수준의 움직임만 있고(소품·엑스트라·빛과 먼지는 계속 움직인다), "
        "이미지 1의 초 지점에 이르러 구도를 맞춘 뒤 인물은 [{segments}] 에 따라 이어간다"
    ),
    establish_world=(
        "장면 안의 세계는 평소처럼 움직인다: 소품·거미봉/커튼·빛과 먼지가 계속 변하고, "
        "엑스트라나 반려동물은 각자의 동작을 이어간다. 주요 인물을 하늘에서 불러내지 않는다"
    ),
    reveal_camera_pan="카메라가 수평 방향으로 천천히 연속해서 횡이동하며 프레임 양쪽의 환경을 차례로 드러낸다",
    reveal_camera_tilt="카메라가 천천히 연속해서 위로 틸트하며 가까운 곳에서 높은 곳까지 한 번에 훑는다",
    reveal_meta="전편 하나의 연속 카메라 운동으로 환경을 드러낸다. 기위치는 이 경로를 따라 계속 앞으로 진행하며 도중에 멈추지 않는다",
    reveal_world=(
        "화면 안의 세계는 평소처럼 움직인다: 행인은 계속 걷고 차량과 환경 요소는 스토리와 함께 진행된다. "
        "화면에 있는 인물의 동작도 평소처럼 전개되며 진폭에 제한을 두지 않는다"
    ),
    pov_view_anchored="일인칭 시점(POV): 렌즈는 이미지 1과 동일한 시점 위치를 공유한다",
    pov_view_plain="일인칭 시점(POV)",
    pov_view_multi=(
        "일인칭 시점(POV): 모든 세그먼트는 렌즈 뒤에 있는 그 본인의 시선이다. "
        "[{segments}] 에 따라 숏 크기와 시선 방향을 바꾸고, 삼인칭 기위치로 전환하지 않으며, "
        "렌즈 측 인물의 전신을 비추지 않는다"
    ),
    pov_view_mixed=(
        "혼합 시점(POV): 『일인칭』으로 표시된 세그먼트는 렌즈 뒤의 본인의 시선이며 전신을 비추지 않는다. "
        "『삼인칭』으로 표시된 세그먼트는 방관 기위치이며 화자는 화면에 없다. "
        "세그먼트 간 하드 스위치에서 시점을 바꾸고, 두 시점을 같은 세그먼트에 섞지 않는다"
    ),
    observer_view_note="삼인칭 방관 기위치: [{segments}] 에 따라 각 세그먼트의 기위치를 실행하고 화면은 방관 시점으로 구도한다",
    pov_limb_owner_claim=(
        "이하 프레임 가장자리에서 들어오는 사지는 렌즈 뒤에 있는 본인의 것이다"
        "(이 한 장 안에서는 몸통과 얼굴 없이 이 부위들만 존재하며), "
        "그 사지가 닿는 부위는 화면 속 캐릭터의 것이다"
    ),
    camera_motion_label="카메라 운동={value}",
    duration_default="길이=영상 모델 기본값(짧은 브리지)",
    ff_desc_short="층 시작 프레임", lf_desc_short="층 끝 프레임",
    ff_desc_long="첫 프레임/층 시작", lf_desc_long="마지막 프레임/층 끝",
    prev_tail_default="이전 층의 끝 프레임", cur_first_default="현재 층의 시작 프레임",
    establish_start_default="이 컷의 환경 공컷 시작 프레임", shot_start_default="이 컷의 시작 프레임",
    shot_end_default="이 컷의 끝 프레임", action_moment_default="액션의 순간",
    beat_action_default="피사체 동작", climax_frame_default="클라이맥스 액션 프레임",
    climax_frame_actors="{actors}의 클라이맥스 액션 프레임",
    b_first_image1="이미지 1={desc}(첫 프레임/시작)",
    b_first_noref="첫 프레임(참조 이미지 없음, 텍스트를 따름): {desc}",
    b_last_image2="이미지 2={desc}(마지막 프레임/목표)",
    b_last_noref="마지막 프레임(참조 이미지 없음, 텍스트를 따름): {desc}",
    b_pt_image1="이미지 1={desc}(이전 층의 끝 프레임/전환 시작점)",
    b_pt_noref="이전 층의 끝 프레임(참조 이미지 없음, 텍스트를 따름): {desc}",
    b_ff_image2="이미지 2={desc}(현재 층의 시작 프레임/전환 끝점)",
    b_ff_noref="현재 층의 시작 프레임(참조 이미지 없음, 텍스트를 따름): {desc}",
    b_on_actors="화면의 캐릭터: {actors}",
    b_identity_keep="{gloss} 의 정체성·얼굴·의상·헤어스타일·스타일링을 끝까지 완전히 일치시킨다",
    b_role_ref_line="이미지 {idx}={name}(캐릭터 참조: 정체성·얼굴·헤어스타일·체형만 고정. "
                    "현재 의상·포즈·장면은 첫/마지막 프레임을 따른다)",
    b_role_ref_note="{name} 의 캐릭터 참조(정체성·얼굴·헤어스타일·체형만 고정. "
                    "현재 의상·포즈·장면은 이미지 1을 따른다)",
    b_role_ref_note_anchors="{name} 의 캐릭터 참조(정체성·얼굴·헤어스타일·체형만 고정. "
                            "현재 의상·포즈·장면은 첫/마지막 프레임을 따른다)",
    b_role_ref_header="캐릭터 참조: {parts}",
    wardrobe_sheet_line=(
        "{name} 의 캐릭터 참조는 {count} 벌의 의상을 가로로 이어 붙인 이미지이며, "
        "왼쪽부터 {order}；이 컷에서 쓰는 것은 {used} 번째({used_text})만. "
        "나머지 칸은 대조용이라 화면에 내보내지 말고, 여러 의상을 섞어 한 벌로 만들지 말 것"
    ),
    role_ref_downgraded=(
        "{names} 는 참조 이미지 자리를 차지하지 않는다: 본문과 서술된 외형만으로 그리며, "
        "참조 이미지의 어떤 얼굴도 적용하지 말고 주요 캐릭터의 복제로도 만들지 않는다"
    ),
    b_image1_actors="이미지 1 중심의 캐릭터는 {actors}",
    b_climax_establish_late=(
        "이미지 1=이 컷의 {second}초 지점 화면(공간·소품·조명·인물 모두 이미지 1을 따른다. "
        "이미지에 없는 주요 인물을 덧붙이지 않는다)"
    ),
    b_climax_establish="이미지 1=이 컷의 환경 공컷 시작 프레임(공간·소품·조명만 고정. 주요 인물을 하늘에서 불러내지 않는다)",
    b_climax_role_refs="의상·포즈·장면은 이미지 1을 따른다. 캐릭터 외모는 캐릭터 참조만 고정한다"
                       "(베이스 이미지의 의상과 포즈는 참조하지 않는다)",
    b_climax_norefs="이미지 1={desc}(유일한 참조 화면, {anchor} 로서)",
    b_anchor_start="시작 프레임", b_anchor_late="이 컷의 {second}초 지점 화면",
    b_climax_noref_identity="이미지 1에 있는 인물의 정체성·얼굴·의상·헤어스타일·스타일링을 끝까지 완전히 일치시킨다",
    transition_subject=(
        "피사체의 외모와 장면은 이미지 1·2를 따른다. 전환 도중 인물을 추가하지 않고, 장소를 바꾸지 않으며, "
        "두 이미지에 없는 물건이나 장치를 들여오지 않는다"
    ),
    scene_switch="장면 전환: {scene};",
    open_frame="첫 프레임 이미지에 정지한다: {desc}", open_text="텍스트 첫 프레임으로 연다: {desc}",
    open_extra_prev="이전 숏의 끝 프레임({desc})에서 자연스럽게 이어가며 기위치/조명/인물 상태는 연속이고 급격한 단절이 없다",
    open_extra_solo="이 영상의 독립 오프닝 숏으로 기능한다",
    mid_sync_note="비트/강세에 동기",
    dialogue_quote_tail="; 대사는 립싱크로 맞춘다", quotes_prefix="; 이 비트의 대사: ",
    quote_open="「", quote_close="」",
    mid_fallback="피사체의 동작은 스토리에 따라 자연스럽게 전개된다",
    close_frame="마지막 프레임 이미지에 정지하며 끝낸다: {desc}", close_text="텍스트 마지막 프레임으로 마무리한다: {desc}",
    close_extra="동작이 자연스럽게 수렴하고 표정이 정지되어 다음 숏으로의 자연스러운 넘겨줄 지점을 남긴다",
    label_transition_start="전환 시작", label_transition_mid="브리지", label_transition_end="전환 끝",
    transition_start_frame="이전 층의 끝 프레임에 정지한다: {desc}",
    transition_start_text="이전 층의 끝 프레임을 텍스트로 재현한다: {desc}(참조 이미지 없음, 텍스트를 따른다)",
    transition_mid="현재 층의 시작 프레임으로 자연스럽게 연결한다. 기위치 운동은 연속, 조명은 이어지고, 인물 상태는 유지되며 급격한 단절이 없다",
    transition_end_frame="현재 층의 시작 프레임에 수렴·정지한다: {desc}",
    transition_end_text="현재 층의 시작 프레임으로 텍스트로 마무리한다: {desc}(참조 이미지 없음, 텍스트를 따른다)",
    audio_music_label="음악={value}", audio_music_default="이 에피소드의 스타일에 맞춘 배경 음악",
    audio_sfx_label="효과음={value}", audio_sfx_default="환경음",
    audio_lines_label="대사={value}", audio_sync_label="동기={value}",
    audio_sync_default="시각 이벤트로 비트를 맞춘다",
    shot_framing_label="프레이밍/앵글: {value}",
    shot_motion_label="피사체 운동(고정 기위치에서도 필수): {value}",
    shot_sound_label="이 컷의 효과음/이벤트: {value}",
    frame_sound_label="이 프레임의 효과음/이벤트: {value}",
    img_span=", 총 {duration}초",
    img_timing_at=(
        "이미지 1=이 컷의 {second}초 지점 화면(첫 프레임이 아님{span}): "
        "영상은 이 컷의 1번째 세그먼트 시작점에서 연기하고, {second}초 이전의 세그먼트를 연기한 뒤 "
        "이미지 1의 구도에 맞추고 이어간다"
    ),
    img_timing_mid=(
        "이미지 1=이 컷의 중반 화면(이 컷의 {second}초{span}): "
        "영상은 이 컷의 1번째 세그먼트 시작점에서 연기하며 이미지 1의 구도에 맞춘 뒤 이어간다"
    ),
    img_timing_end=(
        "이미지 1=이 컷의 끝 프레임(이 컷의 {second}초{span}): "
        "영상은 이 컷의 1번째 세그먼트 시작점에서 연기하며 마지막에 이미지 1의 구도로 착지한다"
    ),
    beats_first_establish=(
        "이 영상은 이미지 1의 공간·소품·조명을 따른다. [{segments}] 에 따라 세그먼트별로 실행하며, "
        "세그먼트 간 하드 스위치는 기위치와 프레이밍만 바꾸고 주요 인물을 추가하지 않는다"
    ),
    beats_first_roles=(
        "이미지 1=이 컷의 인물·의상·포즈·장면 참조. 캐릭터 외모는 캐릭터 참조만으로 고정한다. "
        "[{segments}] 에 따라 세그먼트별로 실행하고, 세그먼트 간에는 새 기위치로 하드 스위치하며 "
        "세그먼트 안은 그 세그먼트의 기위치로 움직인다. 모든 세그먼트는 이미지 1의 인물 정체성과 스타일링을 따르며 "
        "인물을 다시 설정하지 않는다. 장면과 공간은 [{segments}] 가 세그먼트마다 명시한 것을 따르며, "
        "장면 전환은 기위치와 프레이밍만 바꾸고 인물을 추가하지 않는다"
    ),
    beats_first_plain=(
        "이 영상은 이미지 1을 인물·의상·장면의 유일한 참조로 삼는다. [{segments}] 에 따라 세그먼트별로 실행하며, "
        "세그먼트 간에는 새 기위치로 하드 스위치하고 세그먼트 안은 그 세그먼트의 기위치로 움직인다. "
        "모든 세그먼트는 이미지 1의 인물 정체성과 스타일링을 따르며 인물을 다시 설정하지 않는다. "
        "장면과 공간은 [{segments}] 가 세그먼트마다 명시한 것을 따르며, "
        "장면 전환은 기위치와 프레이밍만 바꾸고 인물을 추가하지 않는다"
    ),
)

PACKS: dict[str, VideoLangPack] = {"en": EN, "ja": JA, "ko": KO}


@dataclass(frozen=True)
class KlingLangPack:
    reference: str
    ending: str
    camera: str
    action: str
    result: str
    sound: str
    cut: str
    pov: str
    observer: str
    focus: str
    environment: str
    continuity: str
    sections: tuple[str, str]
    separator: str = ". "
    period: str = "."


KLING_PACKS = {
    "zh": KlingLangPack(
        "开场沿用图片1的构图。维持画面内人物的身份、衣着和场景的空间关系。对白只做无声口型。",
        "结尾保持最后一拍的构图和可见状态。",
        "机位", "动作", "可见结果", "音效", "硬切", "第一人称", "第三人称",
        "焦点", "环境", "起帧延续", ("参考图", "结尾"), "；", "。",
    ),
    "en": KlingLangPack(
        "Open on the composition in Image 1. Preserve visible identities, wardrobe and spatial continuity. Mouth speech silently.",
        "End by holding the last beat's framing and visible state.",
        "Camera", "Action", "Visible result", "Sound effect", "Hard cut", "First-person POV", "Observer POV",
        "Focus", "Environment", "Opening continuity", ("Reference image", "Ending"),
    ),
    "ja": KlingLangPack(
        "画像1の構図から始める。画面内の人物の同一性、衣装、空間関係を保つ。台詞は声を出さず口の動きだけで表す。",
        "最終ビートの構図と目に見える状態を保って終わる。",
        "カメラ", "動作", "目に見える結果", "効果音", "カット", "一人称視点", "三人称視点",
        "焦点", "環境", "冒頭の連続性", ("参照画像", "結末"), "。", "。",
    ),
    "ko": KlingLangPack(
        "이미지 1의 구도로 시작한다. 화면 속 인물의 정체성, 의상과 공간 관계를 유지한다. 대사는 소리 없이 입술로 표현한다.",
        "마지막 비트의 구도와 화면에 보이는 상태를 유지하며 끝낸다.",
        "카메라", "동작", "화면에 보이는 결과", "효과음", "하드 컷", "일인칭 시점", "삼인칭 시점",
        "초점", "환경", "첫 장면의 연속성", ("참고 이미지", "마무리"),
    ),
}
