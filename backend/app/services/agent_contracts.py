from __future__ import annotations

import threading
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, TypedDict


_MISSING = object()


@dataclass(frozen=True)
class ModelConfig:
    base_url: str = ""
    api_key: str = ""
    model: str = ""


@dataclass
class RunContext:
    thread_id: str
    message: str
    turn_id: str = field(default_factory=lambda: uuid.uuid4().hex, compare=False)
    images: list[str] = field(default_factory=list)
    image_mask: dict[str, str] | None = None
    chat: ModelConfig = field(default_factory=ModelConfig)
    generation: ModelConfig = field(default_factory=ModelConfig)
    video: ModelConfig = field(default_factory=ModelConfig)
    embedding: ModelConfig = field(default_factory=ModelConfig)
    size: str = "1024x1024"
    image_quality: str = "high"
    output_dir: str = ""
    repo_id: str = ""
    message_id: str = ""
    proxy_url: str = ""
    chat_proxy_url: str = ""
    gen_proxy_url: str = ""
    video_proxy_url: str = ""
    embed_proxy_url: str = ""
    search_provider: str = ""
    route_model: str = ""
    provider_profile: str = "openai_compatible"
    style_template: str = ""
    agent_id: str = ""
    stream_output: bool = False
    approval_id: str = ""
    approval_action: str = ""
    edited_prompt: str = ""
    forced_route: str = ""
    user_message_id: str = ""
    workspace_mode: str = "story"  # story/generate/edit；edit 直达受限作品文件 Agent
    # 2026-11-09 聊天/群聊：显式交互模式（默认 story 零改变）。
    # chat=1:1 角色聊天；group_chat=按群聊节奏挑人回并允许有限接话（不做无人自动聊）。
    interaction_mode: str = "story"  # story/chat/group_chat
    chat_members: list[str] = field(default_factory=list, compare=False)  # 聊天室成员（角色卡名，顺序即轮转顺序）
    context_max_tokens: int = 20_000
    context_count: int = 6        # 已废弃（2026-09-11 上下文 token 化）：仅为 wire 兼容保留，后端不再消费；条数约束由 token 预算唯一承担
    compact_trigger_pct: int = 80  # 历史上下文占用达到有效预算的该百分比即自动压缩（/compact 对齐；0=关闭，摘要失败退机械裁剪）
    selfheal_attempts: int = 3    # 截断自愈次数上限（0=不自愈；设置→AI 模型可调）
    # 聊天室行为上限（设置→聊天室）：预设防拦截头/输出兜底/追问与重开次数/主动门槛。
    chat_guard_max_chars: int = 900
    chat_default_max_tokens: int = 0      # 0=跟随全局预设；>0=聊天独立输出上限
    chat_followup_max: int = 3
    chat_reopen_max: int = 2
    chat_initiative_idle_minutes: int = 120
    chat_initiative_cooldown_minutes: int = 360
    chat_initiative_daily_max: int = 6    # 每角色每天最多主动发起几次（0=不限）
    chat_cadence: str = "normal"          # quiet / normal / frequent：追问/重开延迟档位
    chat_active_window_minutes: int = 15  # 最后一条消息后多久内算「正在聊」
    chat_max_bot_turns: int = 5           # 连续 bot 气泡上限（超过不再追问）
    chat_min_affinity: int = 30           # 主动/追问的最低好感度
    chat_quiet_start: str = "00:30"       # 深夜安静时段开始（HH:MM；空=关闭）
    chat_quiet_end: str = "08:30"         # 深夜安静时段结束（HH:MM；空=关闭）
    chat_group_activity: str = "normal"   # quiet / normal / lively：群聊活跃度
    # 2026-09-04 设置整合：智能体参数预设（settings 全局权威：温度/top_p/top_k/frequency_penalty/
    # presence_penalty/openai_max_context/openai_max_tokens）。preset 顶层不再管理这些字段。
    # preset_store.sampling_params 已废弃；`agent_graph._roleplay_sampling` 只读 ctx.preset_sampling。
    preset_sampling: dict = field(default_factory=dict, compare=False)
    history_override: list[dict] | None = field(default=None, compare=False)  # 前端当前可见历史；显式 [] 表示已删空
    story_turn: int = 0  # M1（2026-09-06）：前端持久化剧情回合号（assistant 楼层绑定），删除/重生成不倒退；0=未提供走后端派生
    cancel_event: threading.Event = field(default_factory=threading.Event, compare=False)
    agent_cfg: dict | None = field(default=None, compare=False)
    builtin: dict = field(default_factory=dict, compare=False)  # ③ 内置 Agent 生效参数表（默认+用户覆盖）
    history: list[dict] = field(default_factory=list, compare=False)
    skill_frags: list[str] = field(default_factory=list, compare=False)
    has_mcp: bool = False
    stream_sink: Callable[[dict], None] | None = field(default=None, compare=False, repr=False)
    # 剧情扮演：关联角色卡时透传，供 roleplay 节点组装 persona 系统提示词。
    character_dir: str = ""       # 角色卡文件夹根（前端设置 characterDir）
    card_name: str = ""           # 本作品关联的角色卡名（空=非扮演，走通用对话）
    card_names: list[str] = field(default_factory=list, compare=False)  # 本作品绑定的全部角色卡
    opening_card_name: str = ""    # 兼容 card_name 的开场卡真源
    persona: str = field(default="", compare=False)  # 运行时富集：从卡组装的 persona 系统片段
    preset_dir: str = ""          # 偏置预设文件夹根（前端设置 presetDir）
    preset_name: str = ""         # 当前激活预设名（空=不用预设，走内置扮演提示）
    user_name: str = ""           # 用户人设名（填 {{user}} 宏）
    user_persona: str = ""        # 用户人设描述（填 personaDescription marker）
    persona_bound: bool = False   # 仓库显式绑定了人设：为真时 _apply_work_persona 不覆盖（用前端透传值）
    worldbook_dir: str = ""       # 独立世界书文件夹根（前端设置 worldbookDir）
    worldbook_name: str = ""      # 仓库绑定的独立世界书名（空=不绑；与卡内嵌世界书合并注入）
    illustrate: bool = False      # 剧情插画开关（开=构建 renderer 通能动性 D 阶段自动配图）
    comfy_illustrate: bool = False  # 前端已预设 ComfyUI 工作流模板：高潮点不同步 render，改发 illustrate_request 事件由前端走异步闭环
    comfy_audio: bool = False    # 前端已预设音频模板（IndexTTS）：剧情产出后发 audio_request 事件逐角色配音
    comfy_video: bool = False    # 前端已预设视频模板：开=高潮点编译 video_request（含提取 LLM 调用）；关=不调 LLM 不编译，零 token
    video_mode: str = ""        # 视频模式（""=缺省 climax / climax / firstlast），前端 preset.videoMode 透传；
                                # produce 层据此编译正片/转场 video_request（W3 前端 2 任务排队前置）
    prompt_profile: str = "anima_tags"  # 当前作品自动插画提示词模式，由主 Roleplay 同轮生成最终提示词（2026-08-31 默认切换自 krea2）；2026-10-25 起可为 custom:<id>（用户提示词模版）
    # 2026-10-25 提示词模版：prompt_profile 为 custom:<id> 时的内置协议族兜底
    # （模版缺失/坏文件 ⇒ 按该 kind 降级内置；空=anima_tags）。选择器侧与 prompt_profile 同步存。
    prompt_profile_kind: str = ""
    # 视频提示词模版 id（builtin:<kind> / custom:<hex> / 空=内置默认骨架）
    video_prompt_template_id: str = ""
    # 视频工作流模版 id（空=未知）：后端据此派生尾帧/参考图槽与默认时长，
    # 提示词只声明模板真能消费的图片（不声明无人接收的「图片2/3/4」）。
    video_template_id: str = ""
    # 全局模式分镜序列总时长预算（秒，0=按模板/正文估算）。
    video_duration_hint: int = 0
    # 生成输出语言（2026-11-29，属主=services/output_lang.py）：zh/en/ja/ko 具体值
    # （wire output_lang 前端已解析 follow；空/非法回退 user_state）。视频提示词/分镜/
    # 正文指令/智能体回答按它输出；zh 恒等改前行为（字节等价）。
    output_lang: str = "zh"
    appearance_source: str = "worldbook"  # worldbook / character_card
    # 画面人称手选（2026-09-20，UI＝多元数据插入面板按钮组）："" = 自动判定（按锚点段），
    # first_person / third_person = 用户手选优先（`scene_illustration.frame_viewpoint` 的 override）。
    illustration_viewpoint: str = ""
    # 全局模式参考形态开关（2026-11-20）："auto"|"local"|"cloud"；空=auto（按有没有云端 key 判）。
    reference_form_override: str = ""
    # 显式关闭 ComfyUI 模板的槽（text2img/img2img/inpaint/reference/video/audio）。
    template_disabled_slots: list[str] = field(default_factory=list)
    # 高潮点模式「批量生图数目」（2026-09-24，UI＝多元数据插入面板，仅高潮点模式出现）：
    # 0/缺省 = 1 张（单张路径逐字不变）；≥1 = 至多出这么多张锚点图（≥锚点数 ⇒ 全出，
    # < 锚点数 ⇒ 按判据 score 降序取前 N）。面板最小 1、无上限。
    illustration_batch_count: int = 0
    character_base_images: dict = field(default_factory=dict, compare=False)  # ⑥ 角色名→底图（gpt-image 系无 LoRA，按在场角色取底图锁一致性）
    illustration_actor_names: list[str] = field(default_factory=list, compare=False)  # 自动插画可识别的已配置角色名
    style_base_image: str = ""    # ⑥ 无角色底图时的兜底风格底图（gpt-image 系）
    attachments: list[dict] = field(default_factory=list, compare=False)  # 对话附件元信息 [{file_id,name,mime,size}]；节点转「文件参考」段落进上下文
    # 运行期瞬态键槽：graph 节点把中途算出的键（scene/_regex_scripts 等）写回 ctx，供后续节点读。
    # 早期 ctx 是纯 dict 可随意塞键；改 dataclass 后固定字段外的瞬态键统一进这里，
    # 经 __setitem__/__getitem__/get 走 dict 语义。不参与相等比较（纯运行期状态）。
    extras: dict = field(default_factory=dict, compare=False)

    def input_images(self) -> list[str]:
        images = list(self.images)
        source = (self.image_mask or {}).get("image", "")
        if source and source not in images:
            images.insert(0, source)
        return images

    def _legacy(self) -> dict:
        return {
            "thread_id": self.thread_id, "turn_id": self.turn_id,
            "message": self.message,
            "repo_id": self.repo_id or self.thread_id,
            "image_mask": self.image_mask,
            "chat_base": self.chat.base_url, "chat_key": self.chat.api_key, "chat_model": self.chat.model,
            "gen_base": self.generation.base_url, "gen_key": self.generation.api_key, "gen_model": self.generation.model,
            "vid_base": self.video.base_url, "vid_key": self.video.api_key, "vid_model": self.video.model,
            "embed_base": self.embedding.base_url, "embed_key": self.embedding.api_key, "embed_model": self.embedding.model,
            "size": self.size, "image_quality": self.image_quality,
            "output_dir": self.output_dir, "proxy": self.proxy_url,
            "chat_proxy": self.chat_proxy_url, "gen_proxy": self.gen_proxy_url,
            "vid_proxy": self.video_proxy_url, "embed_proxy": self.embed_proxy_url,
            "search_provider": self.search_provider,
            "route_model": self.route_model, "style_template": self.style_template,
            "provider_profile": self.provider_profile,
            "agent_id": self.agent_id, "message_id": self.message_id,
            "stream_output": self.stream_output, "stream_sink": self.stream_sink,
            "approval_id": self.approval_id, "approval_action": self.approval_action,
            "edited_prompt": self.edited_prompt, "forced_route": self.forced_route,
            "user_message_id": self.user_message_id, "cancel_event": self.cancel_event,
            "workspace_mode": self.workspace_mode,
            "interaction_mode": self.interaction_mode,
            "chat_members": self.chat_members,
            "context_max_tokens": self.context_max_tokens,
            "context_count": self.context_count,
            "compact_trigger_pct": self.compact_trigger_pct,
            "selfheal_attempts": self.selfheal_attempts,
            "chat_guard_max_chars": self.chat_guard_max_chars,
            "chat_default_max_tokens": self.chat_default_max_tokens,
            "chat_followup_max": self.chat_followup_max,
            "chat_reopen_max": self.chat_reopen_max,
            "chat_initiative_idle_minutes": self.chat_initiative_idle_minutes,
            "chat_initiative_cooldown_minutes": self.chat_initiative_cooldown_minutes,
            "chat_initiative_daily_max": self.chat_initiative_daily_max,
            "chat_cadence": self.chat_cadence,
            "chat_active_window_minutes": self.chat_active_window_minutes,
            "chat_max_bot_turns": self.chat_max_bot_turns,
            "chat_min_affinity": self.chat_min_affinity,
            "chat_quiet_start": self.chat_quiet_start,
            "chat_quiet_end": self.chat_quiet_end,
            "chat_group_activity": self.chat_group_activity,
            # 2026-10-20 补：以下两键此前**字段有、映射表没有** ⇒ `ctx.get()` 恒返回 None，
            # 属于「声明了但永远读不到」的静默失效（探针实证：`from_payload(preset_sampling=…)`
            # 之后 `ctx.get("preset_sampling")` 仍是 None）。
            # 后果实锤：`agent_graph._roleplay_sampling` 读到的 preset_sampling 永远是空字典
            # ⇒ 用户在「采样参数」里设的单次输出（600000）**从未生效** ⇒ 请求不带 max_tokens
            # ⇒ 中转默认 4096 ⇒ 每轮长生成在 4096 tokens 处 finish_reason=length 截断
            # ⇒ 自愈连环重掷（19:03/19:04 两次 length 实锤）。
            "preset_sampling": self.preset_sampling,
            "story_turn": self.story_turn,
            "history_override": self.history_override,
            "agent_cfg": self.agent_cfg, "builtin": self.builtin, "history": self.history,
            "skill_frags": self.skill_frags, "has_mcp": self.has_mcp,
            "character_dir": self.character_dir, "card_name": self.card_name,
            "card_names": self.card_names, "opening_card_name": self.opening_card_name,
            "persona": self.persona,
            "preset_dir": self.preset_dir, "preset_name": self.preset_name,
            "user_name": self.user_name, "user_persona": self.user_persona,
            "persona_bound": self.persona_bound,
            "worldbook_dir": self.worldbook_dir, "worldbook_name": self.worldbook_name,
            "illustrate": self.illustrate, "comfy_illustrate": self.comfy_illustrate,
            "comfy_audio": self.comfy_audio, "comfy_video": self.comfy_video,
            "video_mode": self.video_mode,
            "prompt_profile": self.prompt_profile,
            "prompt_profile_kind": self.prompt_profile_kind,
            "video_prompt_template_id": self.video_prompt_template_id,
            "video_template_id": self.video_template_id,
            "video_duration_hint": self.video_duration_hint,
            "output_lang": self.output_lang,
            "appearance_source": self.appearance_source,
            "illustration_viewpoint": self.illustration_viewpoint,
            "reference_form_override": self.reference_form_override,
            "template_disabled_slots": self.template_disabled_slots,
            "illustration_batch_count": self.illustration_batch_count,
            "character_base_images": self.character_base_images,
            "illustration_actor_names": self.illustration_actor_names,
            "style_base_image": self.style_base_image,
            "attachments": self.attachments,
        }

    def __getitem__(self, key: str):
        if key in self.extras:
            return self.extras[key]
        return self._legacy()[key]

    def __setitem__(self, key: str, value) -> None:
        # 瞬态运行期键写回 ctx（scene/_regex_scripts 等）。固定字段不经此路径写。
        self.extras[key] = value

    def __contains__(self, key: str) -> bool:
        return key in self.extras or key in self._legacy()

    def get(self, key: str, default=None):
        if key in self.extras:
            return self.extras[key]
        return self._legacy().get(key, default)

    def pop(self, key: str, default=_MISSING):
        """弹出运行期瞬态键；固定请求字段不是可变字典槽。"""
        if key in self.extras:
            return self.extras.pop(key)
        if default is _MISSING:
            raise KeyError(key)
        return default


class AgentEvent(TypedDict, total=False):
    """Agent 图内部领域事件；跨 HTTP 前必须由 chat_stream_protocol 编码。"""

    trace: str
    delta: str
    replace: str
    image: str
    video: str
    id: str
    insp: dict
    approval: dict
    route_choice: dict
    interrupted: bool
    thinking: str  # 思考流 delta（chat_stream_protocol 已编码；2026-10-24 补登记）
    error: str
    done: bool
    illustrate_request: dict  # 高潮点出图请求（{prompt}）；前端据本地预设模板走异步 ComfyUI 闭环
    chat_messages: list  # 2026-11-09 聊天/群聊：逐角色回复 [{id,speaker,text}]
    media_request: dict  # 2026-11-10 聊天室自发媒体：{kind: image|video, prompt}


# ctx 双形态（2026-10-23 mypy 收口）：图链执行上下文 RunContext（dict 协议适配器，
# 见类内 get/__getitem__/__contains__）或裸 dict（测试/旧路径/状态快照）。
# 业务助手历史上注解 `ctx: dict`，实则两者都收 ⇒ 统一加宽到本别名，调用侧零改动。
CtxLike = RunContext | dict[str, Any]
