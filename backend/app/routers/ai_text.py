"""一次性文本类 AI 端点：提示词生成/关键词/灵感/反推/工作流描述/润色/翻译/输入口编排。
无状态、单轮，均委托 ai_common 的 chat/build_chat_model。
"""
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.services.ai_common import ChatModelReq, build_chat_model, chat
# 反推系统提示 + 缩图实现统一放在 services/vlm_batch（后台批量描述任务复用同一套口径，
# 避免两处漂移）；这里保留旧名做别名，既有测试 import _downscale_datauri 不变。
from app.services.vlm_batch import REVERSE_SYSTEM as _REVERSE_SYSTEM
from app.services.vlm_batch import downscale_datauri as _downscale_datauri

router = APIRouter()


class PromptRequest(ChatModelReq):
    scene: str                     # 用户描述的画面/场景
    style: str = "image_prompt"    # image_prompt=出图正向提示词


_SYSTEM = (
    "你是 AI 绘画提示词助手。根据用户描述的画面，输出适合 Stable Diffusion / "
    "ComfyUI 使用的英文正向提示词，用逗号分隔的标签或短语，突出主体、画风、光影、"
    "构图、画质。只输出提示词本身，不要解释、不要引号、不要换行。"
)


@router.post("/prompt")
def gen_prompt(req: PromptRequest) -> dict[str, object]:
    """根据场景描述生成出图提示词（调用用户配置的对话模型）。"""
    if not req.scene.strip():
        raise HTTPException(status_code=400, detail="场景描述为空")
    prompt = chat(
        req.base_url, req.api_key, req.model, _SYSTEM, req.scene, proxy=req.proxy,
    )
    return {"prompt": prompt}


class ProfilePromptRequest(ChatModelReq):
    profile: str
    scene: dict[str, object]
    preset_dir: str = ""
    preset_name: str = ""
    user_name: str = ""


def _image_template_overrides(kind: str, record: dict | None) -> dict:
    """自定义生图模版 ⇒ generate()/generate_result() 的 override kwargs。"""
    from app.services import prompt_template_store

    return prompt_template_store.image_overrides(kind, record)


def _resolve_image_template(profile: str) -> tuple[str, dict | None, str]:
    """profile 取值 ⇒ (内置 kind, 自定义模版记录|None, 模版 id 供 trace)。

    2026-10-25 提示词模版：手动插入/首尾帧端点同样接受 custom:<id>；解析失败
    （模版缺失/坏文件）降级内置 anima_tags（与前端 normalizePromptProfile 的
    降级口径一致），不抛错、不 500。
    """
    from app.services import prompt_template_store

    kind, record = prompt_template_store.resolve_profile(profile)
    if not kind:
        kind = "anima_tags"
    return kind, record, (f"custom:{record['id']}" if record else "")


@router.get("/prompt/profile/defaults")
def profile_prompt_defaults(profile: str, rating: str = "nsfw") -> dict[str, str]:
    """设置页读取后端协议默认值，避免前端复制质量词真源。

    profile 可为 custom:<id>：返回该模版的质量/负面词（anima 档）。
    """
    from app.services import image_prompt_profiles

    kind, record, _tid = _resolve_image_template(profile)
    if record is not None and kind == "anima_tags":
        return {
            "quality_prompt": str(record.get("quality_tags") or ""),
            "negative_prompt": str(record.get("negative_tags") or ""),
        }
    try:
        return image_prompt_profiles.profile_defaults(kind, rating)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/prompt/profile")
def gen_profile_prompt(req: ProfilePromptRequest) -> dict[str, object]:
    """按多元数据插入选择的模型协议生成最终生图提示词。"""
    from app.services import image_prompt_profiles

    kind, record, template_id = _resolve_image_template(req.profile)
    if kind == "moss_caption":
        # 第 143 刀续（2026-11-22 用户定案「外貌基础取条目，服装状态取剧情和表格」）：
        # 重试链的 scene 是**烤进 retryArgs 的旧值**（appearance 可能是表格旧 digest
        # 「黑色长发」）⇒ 编译前按 actor 强制重取条目【外貌】权威段
        # （repo_visual_profiles 按角色名查询，实测稳定命中）。失败保留旧 appearance。
        try:
            from app.services import repo_meta as _repo_meta
            from app.services import scene_illustration as _scene_illustration
            _settings = (_repo_meta.load_user_state().get("settings") or {})
            _out = str(_settings.get("outputDir") or "")
            _repo = str(req.scene.get("repo_id") or req.scene.get("thread_id") or "")
            _raw_actors = req.scene.get("actors")
            _actor_names = (
                [str(a).strip() for a in _raw_actors]
                if isinstance(_raw_actors, (list, tuple)) else []
            )
            if _out and _repo:
                _scene_illustration.refresh_entry_appearance(
                    req.scene,
                    actors=_actor_names,
                    output_dir=_out, repo_id=_repo,
                )
        except Exception:  # noqa: BLE001 [EXC-保留] 权威重取失败保留旧 appearance
            pass
    overrides = _image_template_overrides(kind, record)
    try:
        result = image_prompt_profiles.generate_result(
            kind,
            req.scene,
            lambda system, user: chat(
                req.base_url, req.api_key, req.model,
                image_prompt_profiles.system_with_preset(
                    system, req.scene,
                    preset_dir=req.preset_dir,
                    preset_name=req.preset_name,
                    user_name=req.user_name,
                ),
                user,
                temperature=0.3, proxy=req.proxy,
            ),
            **overrides,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    try:
        from app.services import run_trace

        run_trace.emit(
            {
                "turn_id": str(req.scene.get("turn_id") or ""),
                "thread_id": str(req.scene.get("thread_id") or req.scene.get("repo_id") or ""),
                "repo_id": str(req.scene.get("repo_id") or ""),
            },
            "illustration.profile",
            profile=kind,
            prompt_template_id=template_id,
            strategy=result.get("strategy", "direct"),
            validation_errors=result.get("validation_errors", []),
            # 2026-10-20：前端报「智能提示词结果为空」，而后端 generate 实测拒答也回退
            # 647~795 字（永不为空）⇒ 记成品长度才能区分「后端真返空」与「前端没拿到」。
            # 此前该事件不含长度，两边对不上账。
            prompt_chars=len(str(result.get("prompt") or "")),
        )
    except Exception:  # noqa: BLE001 [EXC-保留] 遥测发射 best-effort：Trace 不得阻断提示词生成
        pass
    return {**result, "profile": kind}


class PortraitPromptRequest(ChatModelReq):
    output_dir: str = ""           # 作品仓库文件夹：读世界书条目／通用表／外貌锚的根
    repo_id: str = ""
    name: str                      # 定妆角色名（与多元数据插入的 characterLoras 键同源）
    profile: str = "anima_tags"
    appearance_source: str = "worldbook"   # worldbook=角色条目外貌 | character_card=卡正文
    aspect_ratio: str = "9:16"
    rating: str = "nsfw"
    pose: str = ""                     # 定妆动作；空＝后端从预设表随机取一条
    preset_dir: str = ""
    preset_name: str = ""
    user_name: str = ""


@router.post("/prompt/portrait")
def gen_portrait_prompt(req: PortraitPromptRequest) -> dict[str, object]:
    """角色定妆底图提示词（第 92 刀）：**只出提示词**，提交/回收由前端走同一条工作流链。

    与 `/prompt/profile` 的唯一差别在画面合同——不接剧情、不接预设人称，画面主体恒为该角色
    一人、第三人称（口径与红线见 `services/character_portrait.py` 模块头）。
    """
    from app.services import character_portrait

    kind, record, template_id = _resolve_image_template(req.profile)
    overrides = _image_template_overrides(kind, record)
    try:
        result = character_portrait.generate_portrait(
            req.output_dir, req.repo_id, req.name,
            profile=kind,
            appearance_source=req.appearance_source,
            aspect_ratio=req.aspect_ratio,
            rating=req.rating,
            pose=req.pose,
            generate_text=lambda system, user: chat(
                req.base_url, req.api_key, req.model, system, user,
                temperature=0.3, proxy=req.proxy,
            ),
            overrides=overrides,
            preset_dir=req.preset_dir,
            preset_name=req.preset_name,
            user_name=req.user_name,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    try:
        from app.services import run_trace

        run_trace.emit(
            {"turn_id": "", "thread_id": req.repo_id, "repo_id": req.repo_id},
            "illustration.portrait",
            name=req.name,
            profile=kind,
            prompt_template_id=template_id,
            appearance_source=req.appearance_source,
            # 来源账本＝事实**实际**来自哪一路（entry/table/merged/none）：
            # 「底图不像本人」的第一手归因量，只记类别不记外貌正文。
            appearance_origin=result.get("appearance_origin", ""),
            gender=result.get("gender", ""),
            aspect_ratio=req.aspect_ratio,
            rating=req.rating,
            # 随机动作的归因量：预设表里的固定措辞，不含角色名与外貌正文。
            pose=result.get("pose", ""),
            strategy=result.get("strategy", "direct"),
            validation_errors=result.get("validation_errors", []),
            prompt_chars=len(str(result.get("prompt") or "")),
        )
    except Exception:  # noqa: BLE001 [EXC-保留] 遥测发射 best-effort：Trace 不得阻断提示词生成
        pass
    return result


class FramePromptsRequest(ChatModelReq):
    profile: str
    scene: dict[str, object]
    frames: dict[str, str]         # {"first": 楼层开头画面描述, "last": 楼层结尾画面描述}
    preset_dir: str = ""
    preset_name: str = ""
    user_name: str = ""


@router.post("/prompt/profile/frames")
def gen_frame_prompts(req: FramePromptsRequest) -> dict[str, object]:
    """首尾帧提示词：时点提取+同一 Profile 编译器，与高潮点生图同构。"""
    from app.services import image_prompt_profiles

    kind, record, template_id = _resolve_image_template(req.profile)
    overrides = _image_template_overrides(kind, record)
    try:
        from app.services.output_lang import output_lang_from_state
        scene_with_lang = {**req.scene, "output_lang": output_lang_from_state()}
        diagnostics: dict[str, object] = {}
        frames = image_prompt_profiles.generate_frame_prompts(
            kind,
            scene_with_lang,
            req.frames,
            lambda system, user: chat(
                req.base_url, req.api_key, req.model,
                image_prompt_profiles.system_with_preset(
                    system, req.scene,
                    preset_dir=req.preset_dir,
                    preset_name=req.preset_name,
                    user_name=req.user_name,
                ),
                user,
                temperature=0.3, proxy=req.proxy,
            ),
            diagnostics=diagnostics,
            **overrides,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    try:
        from app.services import run_trace

        first_frame = next(iter(frames), "")
        for frame, item in frames.items():
            run_trace.emit(
                {
                    "turn_id": str(req.scene.get("turn_id") or ""),
                    "thread_id": str(req.scene.get("thread_id") or req.scene.get("repo_id") or ""),
                    "repo_id": str(req.scene.get("repo_id") or ""),
                },
                "illustration.profile",
                profile=kind,
                prompt_template_id=template_id,
                frame=frame,
                strategy=item.get("strategy", "direct"),
                validation_errors=item.get("validation_errors", []),
                frame_extract_ok=diagnostics.get("frame_extract_ok"),
                # 观测（2026-09-23 甲）：首尾帧「成品几乎逐字相同」的归因证据。
                # 提取器输入/输出只在首个 frame 上记一次（两帧共用同一次提取调用）。
                **({
                    "frame_extract_input": diagnostics.get("frame_extract_input"),
                    "frame_extract_raw": diagnostics.get("frame_extract_raw"),
                    "frame_extract_parsed": diagnostics.get("frame_extract_parsed"),
                } if frame == first_frame else {}),
                frame_field_ledger=item.get("field_ledger") or {},
                frame_scene_keys=diagnostics.get(f"{frame}_scene_keys"),
                frame_prompt_chars=diagnostics.get(f"{frame}_prompt_chars"),
                frame_prompt=diagnostics.get(f"{frame}_prompt"),
            )
    except Exception:  # noqa: BLE001 [EXC-保留] 遥测发射 best-effort：Trace 不得阻断提示词生成
        pass
    return {"frames": frames, "profile": kind}


class ClimaxAnchorPromptConfig(BaseModel):
    # 无「启用」开关（2026-09-18 用户定案）：判据档常开，失败自动退回中文词表档。
    rubric: str = ""


class IllustrationPromptSettingsReq(BaseModel):
    climax_anchor: ClimaxAnchorPromptConfig = Field(default_factory=ClimaxAnchorPromptConfig)


@router.get("/prompt/settings")
def illustration_prompt_settings() -> dict[str, object]:
    """多元数据插入 → 提示词设置：当前用户态配置 + 缺省判据 + 只读输出合同。"""
    from app.services import illustration_prompt_store

    return illustration_prompt_store.settings_payload()


@router.post("/prompt/settings")
def save_illustration_prompt_settings(
    config: IllustrationPromptSettingsReq,
) -> dict[str, object]:
    """保存提示词设置；只保留合法字段，判据留空回缺省（属主 illustration_prompt_store）。"""
    from app.services import illustration_prompt_store

    illustration_prompt_store.save_config(config.model_dump())
    return illustration_prompt_store.settings_payload()


class KeywordsRequest(ChatModelReq):
    text: str                      # 提示词原文（中/英、有无分隔符均可）


_KEYWORDS_SYSTEM = (
    "你是标签提取助手。把给定的绘画提示词切分成 4-8 个简短关键词标签，"
    "覆盖主体、风格、场景、光影等要点。中文提示词输出中文标签。"
    "只输出标签本身，用英文逗号分隔，不要解释、不要编号、不要换行。"
)


@router.post("/extract-keywords")
def extract_keywords(req: KeywordsRequest) -> dict[str, object]:
    """把提示词轻量切分成关键词标签（纯文本，非反推，省 token）。返回 {tags:[...]}。"""
    if not req.text.strip():
        return {"tags": []}
    out = chat(req.base_url, req.api_key, req.model, _KEYWORDS_SYSTEM, req.text,
               temperature=0.2, proxy=req.proxy)
    import re as _re
    tags = [t.strip() for t in _re.split(r"[,，;；\n]+", out) if t.strip()][:8]
    return {"tags": tags}


class InspirationRequest(ChatModelReq):
    query: str                     # 用户想找的灵感（服装/发型/画风/角色设定/世界观等，主题不限）
    proxy_url: str = ""            # 联网搜索代理（访问外网）
    search_provider: str = ""      # 搜索源：空=自动回落链(bing-cn→ddg)；显式 bing-cn/ddg 则不回落


@router.post("/inspiration")
def inspiration(req: InspirationRequest) -> dict[str, object]:
    """联网找灵感 → 整理成「标题+内容」中文总结。返回 {title, content, sources[], images[]}，前端渲染成灵感卡。"""
    if not req.query.strip():
        raise HTTPException(status_code=400, detail="灵感主题为空")
    from app.services import inspiration as insp
    try:
        return insp.search_and_refine(req.query, req.base_url, req.api_key,
                                      req.model, proxy=req.proxy_url, chat_proxy=req.proxy,
                                      search_provider=req.search_provider or None)
    except insp.NoResults as e:
        raise HTTPException(status_code=502, detail=f"{e}，请重试或换关键词")
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except RuntimeError as e:
        raise HTTPException(status_code=502, detail=str(e))


class InspirationSelectRequest(BaseModel):
    thread_id: str
    message_id: str
    urls: list[str] = []           # 用户勾选的图片 full_url 列表


@router.post("/inspiration/select")
def inspiration_select(req: InspirationSelectRequest) -> dict[str, object]:
    """记录用户勾选的图片 URL 到灵感卡消息。

    会话快照只记选中项的 URL（全量搜索结果不落盘，防膨胀）。
    校验下沉到 chat_snapshot.select_inspiration。
    """
    from app.services import chat_snapshot
    return chat_snapshot.select_inspiration(req.thread_id, req.message_id, req.urls or [])


@router.get("/image-proxy")
def image_proxy(url: str, proxy: str = ""):
    """外网图片代理：中转灵感卡缩略图/原图。限 http(s) 与 5MB，防被当开放代理滥用。"""
    from app.services.image_proxy import (
        ImageProxyError,
        fetch_remote_image,
        proxied_image_response,
    )
    try:
        data, ctype = fetch_remote_image(url, proxy=proxy)
    except ImageProxyError as e:
        raise HTTPException(status_code=e.status, detail=e.detail) from e
    from fastapi.responses import Response
    ctype, headers = proxied_image_response(ctype)
    return Response(content=data, media_type=ctype, headers=headers)


class DescribeImageRequest(ChatModelReq):
    images: list[str] = []         # 待反推图片（data URI 或可访问 URL），送 VLM
    hint: str = ""                 # 可选额外要求（如「侧重画风」）；model 须为支持视觉的模型


@router.post("/describe-image")
def describe_image(req: DescribeImageRequest) -> dict[str, object]:
    """反推：看图输出提示词（/r）。需视觉模型，复用「对话模型」配置。"""
    if not req.images:
        raise HTTPException(status_code=400, detail="没有图片输入")
    # 先缩图再喂模型：降 token（塞进小 ctx VLM）＋加速（2026-10-18 qwen3vl:8b 实测 4150>4096 报 400）
    images = [_downscale_datauri(u) for u in req.images]
    llm = build_chat_model(
        req.base_url, req.api_key, req.model, temperature=0.3, proxy=req.proxy,
    )
    from langchain_core.messages import HumanMessage, SystemMessage
    content: list = [{"type": "text", "text": req.hint or "请反推这张图片的提示词"}]
    content += [{"type": "image_url", "image_url": {"url": u}} for u in images]
    try:
        resp = llm.invoke([SystemMessage(content=_REVERSE_SYSTEM),
                           HumanMessage(content=content)])
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"反推失败（模型需支持视觉）：{e}")
    from app.services import llm as _llm
    return {"prompt": _llm.flatten_content(resp.content).strip()}

class DescribeRequest(ChatModelReq):
    name: str = ""                 # 工作流名
    nodes: list[dict] = []         # 节点结构 [{id,type,title}]


_DESCRIBE_SYSTEM = (
    "你是 ComfyUI 工作流分析助手。根据工作流的名称和节点列表，用一句中文（40 字内）"
    "概括这个工作流的能力，例如「反推图片得到 Danbooru 标签提示词」「局部重绘」"
    "「图像放大」「文生图」。只输出这句描述，不要解释、不要标点结尾、不要换行。"
)


@router.post("/describe-workflow")
def describe_workflow(req: DescribeRequest) -> dict[str, object]:
    """根据工作流节点结构，AI 生成一句能力描述（模板描述弹窗的「AI 辅助生成」）。"""
    lines = [f"#{n.get('id')} {n.get('type', '')} {n.get('title', '')}".strip()
             for n in req.nodes]
    user = f"工作流名称：{req.name}\n节点列表：\n" + "\n".join(lines)
    desc = chat(
        req.base_url, req.api_key, req.model, _DESCRIBE_SYSTEM, user,
        temperature=0.3, proxy=req.proxy,
    )
    return {"description": desc}


class PolishRequest(ChatModelReq):
    text: str = ""                 # 用户已写的能力描述


_POLISH_SYSTEM = (
    "你是文本润色助手。把用户写的 ComfyUI 工作流能力描述改写得更清晰、结构化、"
    "便于 AI 理解和调用：保留原意和关键名词（模型名、节点名、参数），去掉口语和"
    "冗余，突出「输入→处理→输出」。控制在 60 字内，只输出润色后的描述本身，"
    "不要解释、不要换行。"
)


@router.post("/polish-description")
def polish_description(req: PolishRequest) -> dict[str, object]:
    """基于用户已输入的能力描述文本润色，使其更便于 AI 理解。"""
    if not req.text.strip():
        raise HTTPException(status_code=400, detail="描述文本为空")
    desc = chat(
        req.base_url, req.api_key, req.model, _POLISH_SYSTEM, req.text,
        temperature=0.4, proxy=req.proxy,
    )
    return {"description": desc}


class TranslateRequest(ChatModelReq):
    text: str = ""
    target_lang: str = "中文"          # 目标语言（自由文本，如 中文/English/日本語）
    polish: bool = False               # true=翻译同时润色通顺


@router.post("/translate")
def translate(req: TranslateRequest) -> dict[str, object]:
    """把文本翻译成目标语言（可选润色）。用于模型介绍的翻译/润色。"""
    if not req.text.strip():
        raise HTTPException(status_code=400, detail="待翻译文本为空")
    extra = "，并润色得通顺自然" if req.polish else ""
    system = (f"你是专业翻译。把用户文本翻译成{req.target_lang}{extra}。"
              "保留专业术语、模型名、参数、代码原样。只输出译文，不要解释、不要加引号。")
    out = chat(
        req.base_url, req.api_key, req.model, system, req.text,
        temperature=0.3, proxy=req.proxy,
    )
    return {"text": out}

class WorkflowPortsRequest(ChatModelReq):
    scene: str = ""                    # 用户本轮的自然语言需求
    image_count: int = 0               # 本轮随文图片数量（图按序号 1..n 指代）
    node_schema: list[dict] = []       # 选中节点的输入口结构（扩展端 collectNodeSchema 回传）
    model_name: str = ""               # 工作流里的 checkpoint/模型名，用于定提示词风格
    style: str = ""                    # 用户手动选的提示词风格 sd/gpt/banana/""(自动，按 model_name 判)
    style_template: str = ""           # 自定义风格存档内容（非空时优先）
    force: bool = False                # true=用户明确要编排(/a 或点按钮)，跳过意图判定
    repo_id: str = ""                  # 小仓库 id，用于取该仓库的当前色彩约束（空=不注入）


@router.post("/workflow-ports")
def workflow_ports(req: WorkflowPortsRequest) -> dict[str, object]:
    """根据用户需求 + 选中节点的输入口结构，AI 规划输入口填充计划（不执行，交前端确认）。"""
    from app.services import workflow_port_planner

    try:
        return workflow_port_planner.plan(
            scene=req.scene, image_count=req.image_count, node_schema=req.node_schema,
            model_name=req.model_name, style=req.style, style_template=req.style_template,
            force=req.force, repo_id=req.repo_id, base_url=req.base_url,
            api_key=req.api_key, model=req.model, proxy=req.proxy, chat_fn=chat,
        )
    except workflow_port_planner.WorkflowPortPlanError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except workflow_port_planner.WorkflowPortPlanResponseError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


class WorkflowPortsAsyncRequest(WorkflowPortsRequest):
    thread_id: str = ""            # 会话 id：任务归属 + 结果写回快照的定位键
    message_id: str = ""           # 占位消息 id：结果写回这一条（不追加幽灵消息）
    card_id: str = ""              # 目标工作流卡 id：计划卡「应用」按它找画布，必须随结果落快照


def _plan_runner(req: WorkflowPortsAsyncRequest):
    """构造后台任务体：延迟解析依赖，避免路由模块顶层耦合。"""
    from app.services import workflow_port_planner

    def run() -> dict[str, object]:
        return workflow_port_planner.plan(
            scene=req.scene, image_count=req.image_count, node_schema=req.node_schema,
            model_name=req.model_name, style=req.style, style_template=req.style_template,
            force=req.force, repo_id=req.repo_id, base_url=req.base_url,
            api_key=req.api_key, model=req.model, proxy=req.proxy, chat_fn=chat,
        )

    return run


@router.post("/workflow-ports/async")
def workflow_ports_async(req: WorkflowPortsAsyncRequest) -> dict[str, object]:
    """编排的**后台版**：立刻返回 task_id，规划在服务端线程里跑完并写回快照。

    为什么要异步（2026-11-29）：同步版的结果只活在前端那个 Promise 里，用户切到
    别的页面（组件卸载）就没人接结果，重新挂载时又被判成「编排已中断」。改成后台
    任务后，切页面不影响执行，切回来轮询即可拿到计划卡。详见
    `services/workflow_plan_task` 模块头。
    """
    from app.services import workflow_plan_task

    if not req.thread_id or not req.message_id:
        raise HTTPException(status_code=400, detail="缺少 thread_id / message_id，无法后台执行")

    # 先是可确定性失败（空需求/无节点结构），同步抛 400，不必开线程。
    if not req.scene.strip() and req.image_count == 0:
        raise HTTPException(status_code=400, detail="内容为空")
    if not req.node_schema:
        raise HTTPException(status_code=400, detail="没有可操作的节点结构")

    try:
        task = workflow_plan_task.start(
            req.thread_id, req.message_id, _plan_runner(req), card_id=req.card_id,
        )
    except workflow_plan_task.PlanTaskBusy as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"task_id": task.task_id, "status": task.status}


@router.get("/workflow-ports/running")
def workflow_ports_running() -> dict[str, object]:
    """在跑的编排任务列表：后台活动面板据此显示「编排中」并可点击跳回会话。"""
    from app.services import workflow_plan_task

    return {"items": workflow_plan_task.running_items()}


@router.get("/workflow-ports/task/{task_id}")
def workflow_ports_task(task_id: str) -> dict[str, object]:
    """查询后台编排任务状态；done 时带回 plan，failed 时带回 error。"""
    from app.services import workflow_plan_task

    task = workflow_plan_task.get(task_id)
    if task is None:
        # 404 而不是空结果：任务表只在内存，进程重启/超龄清理后确实查不到，
        # 前端据此把占位如实改成「已中断」，不能继续显示"正在编排"骗人。
        raise HTTPException(status_code=404, detail="编排任务不存在或已过期")
    return task.as_payload()
