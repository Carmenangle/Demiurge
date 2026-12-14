"""仓库 RAG 知识库路由：生成历史自动入库 + 手动参考资料入库。

接口地址/密钥/模型由前端从「设置 → 对话模型」透传（与 /api/ai/chat 一致）。
"""
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from pydantic import BaseModel

from app.services import (
    asset_import,
    asset_index_queue,
    asset_library,
    asset_store,
    embed_resolution,
    rag_store,
    repo_meta,
)
from app.services.rag_backend import EmbedConfig

router = APIRouter()


class _EmbedFields(BaseModel):
    """三元组 wire 字段的公共基类；embed_cfg() 收成单一属主对象。"""
    base_url: str = ""
    api_key: str = ""
    embed_model: str = "text-embedding-3-small"
    embed_mode: Literal["remote", "local"] = "remote"
    embed_model_dir: str = ""
    reranker_model_dir: str = ""
    proxy_url: str = ""

    def embed_cfg(self) -> EmbedConfig:
        return embed_resolution.resolve_or(EmbedConfig(
            base_url=self.base_url,
            api_key=self.api_key,
            embed_model=self.embed_model,
            model_dir=self.embed_model_dir,
            reranker_dir=self.reranker_model_dir,
            mode=self.embed_mode,
            proxy=self.proxy_url,
        ))


class IndexGenRequest(_EmbedFields):
    thread_id: str = "home"        # 仓库 id
    prompt: str = ""               # 出图提示词 / 反推描述
    tags: str = ""                 # D站标签（版权/角色/普通/原数据）
    image_url: str = ""            # 结果图地址
    # 2026-10-16 补：生成溯源元数据（可选）。此前该端点不收这三个字段 ⇒ 经此链路
    # 入库的图在资产库详情里「模板 / 模型 / LoRA」恒为空（真机实测 130 条全空）。
    template_name: str = ""        # 工作流模板名（或「云端」标识）
    model_name: str = ""           # 主模型 / UNet / 云端模型名
    lora_names: str = ""           # LoRA 名，逗号分隔


@router.post("/index-generation")
def index_generation(req: IndexGenRequest) -> dict[str, object]:
    """生图完成后调用，把这次生成的提示词/标签/图片入仓库知识库。
    重试 3 次：embedding 偶发瞬时失败(ollama 并发/超时)会让「图落盘了但提示词/生成历史没进知识库」
    →资产库内容丢失。工作流批量出图时几张挤一起调 embedding 最易触发，故退避重试兜底。"""
    try:
        rag_store.index_generation_reliable(
            req.thread_id, req.embed_cfg(), req.prompt, req.tags, req.image_url,
            template_name=req.template_name, model_name=req.model_name,
            lora_names=req.lora_names,
        )
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return {"ok": True}


class IndexDocRequest(_EmbedFields):
    thread_id: str = "home"
    text: str = ""                 # 参考资料正文
    title: str = ""


@router.post("/index-document")
def index_document(req: IndexDocRequest) -> dict[str, object]:
    """手动上传参考资料入库。返回入库条数。"""
    if not req.text.strip():
        raise HTTPException(status_code=400, detail="参考资料内容为空")
    try:
        n = rag_store.index_document(
            req.thread_id, req.embed_cfg(),
            req.text, req.title,
        )
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"入库失败：{e}")
    return {"ok": True, "chunks": n}


class ImportDoc(BaseModel):
    text: str = ""
    title: str = ""


class ImportDocsRequest(_EmbedFields):
    thread_id: str = "home"
    docs: list[ImportDoc] = []


@router.post("/import-documents")
def import_documents(req: ImportDocsRequest) -> dict[str, object]:
    """批量导入参考资料（从导出的 JSON 恢复 / 迁移到其它仓库）。返回导入的文档数与入库分块数。"""
    try:
        result = rag_store.import_documents(
            req.thread_id, req.embed_cfg(), [(item.text, item.title) for item in req.docs],
        )
    except rag_store.DocumentImportError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return {"ok": True, **result}


class RetrieveRequest(_EmbedFields):
    thread_id: str = "home"
    query: str = ""
    k: int = 4


@router.post("/retrieve")
def retrieve(req: RetrieveRequest) -> dict[str, object]:
    """检索本仓库知识库（供调试/前端展示用，对话内部已自动调用）。"""
    hits = rag_store.retrieve(
        req.thread_id, req.embed_cfg(), req.query, req.k,
    )
    return {"items": hits}


class EmbedAuth(_EmbedFields):
    pass


class ListRequest(EmbedAuth):
    repo_id: str = "home"


@router.post("/list")
def list_docs(req: ListRequest) -> dict[str, object]:
    """列出「系统库 + 本仓库库」所有条目（含系统指令，locked 标记）。顺带幂等播种系统指令。"""
    rag_store.seed_system_docs_best_effort(req.embed_cfg())
    return {"items": rag_store.list_docs(req.repo_id, req.embed_cfg())}


class DeleteDocRequest(EmbedAuth):
    id: str
    repo_id: str = "home"
    remove_file: bool = False      # 生成图：同时删除本机留存的图片文件


@router.post("/delete")
def delete_doc(req: DeleteDocRequest) -> dict[str, object]:
    """删除单条；系统指令（locked）拒绝删除。remove_file=True 时连本机图片文件一起删。"""
    ok = rag_store.delete_doc(req.id, req.repo_id, req.embed_cfg(), req.remove_file)
    if not ok:
        raise HTTPException(status_code=403, detail="系统指令条目不可删除")
    return {"ok": True}


class UpdateDocRequest(EmbedAuth):
    id: str
    text: str = ""
    title: str = ""
    repo_id: str = "home"


@router.post("/update")
def update_doc(req: UpdateDocRequest) -> dict[str, object]:
    """编辑单条；系统指令（locked）拒绝修改。"""
    ok = rag_store.update_doc(req.id, req.text, req.repo_id, req.embed_cfg(), req.title)
    if not ok:
        raise HTTPException(status_code=403, detail="内容为空或系统指令条目不可修改")
    return {"ok": True}


@router.post("/seed")
def seed(req: EmbedAuth) -> dict[str, object]:
    """手动触发系统指令播种（幂等）。"""
    n = rag_store.seed_system_docs(req.embed_cfg())
    return {"ok": True, "added": n}


class GenerationsRequest(EmbedAuth):
    repo_id: str = "home"
    repo_ids: list[str] = []   # 2026-10-18：非空 ⇒ 多仓库合并分页（资产库聚合页）
    limit: int = 0          # 0=全量（默认，兼容）；>0=每页条数
    before_ts: int = 0      # keyset 游标：只取 created_at 早于此的记录；0=不过滤
    offset: int = 0         # 按偏移取（2026-10-19：分页条要「共 N 页」+ 直达任意页）
    media_type: str = ""    # image/video/audio；空＝不限（2026-10-19 下推，别再前端过滤）
    # 资产库文件夹/组（2026-11-16）：group_id 非空＝看该组（不叠仓库范围）；
    # ungrouped＝仓库文件夹视图，只列未归组的图（与文件夹角标同口径）。
    group_id: str = ""
    ungrouped: bool = False


@router.post("/generations")
def list_generations(req: GenerationsRequest) -> dict[str, object]:
    """列出生成记录（图片+提示词+标签），供仓库详情页图片网格。

    读路径策略（主表↔向量库回退）、分页口径（keyset/offset、total 与 items 同口径）
    见 services/asset_library.list_generations_page（2026-10-24 审计中期项下沉）。
    """
    return asset_library.list_generations_page(
        req.repo_id, req.repo_ids, cfg=req.embed_cfg(), limit=req.limit,
        before_ts=req.before_ts, offset=req.offset, media_type=req.media_type,
        group_id=req.group_id, ungrouped=req.ungrouped,
    )


class SearchGenerationsRequest(EmbedAuth):
    repo_ids: list[str] = ["home"]
    query: str = ""
    k: int = 32
    output_dir: str = ""


@router.post("/search-generations")
def search_generations(req: SearchGenerationsRequest) -> dict[str, object]:
    """仅搜索资产 generation，不进入剧情知识检索。"""
    items = rag_store.search_generations(req.repo_ids, req.embed_cfg(), req.query, req.k)
    if req.output_dir:
        from app.services import visual_preference

        items = visual_preference.rank(req.output_dir, items)
    return {"items": items}


class GenerateThumbsRequest(EmbedAuth):
    repo_id: str = "home"
    repo_ids: list[str] = []   # 2026-10-18：非空 ⇒ 多仓库一次跑，聚合成一个总进度


@router.post("/generate-thumbs")
def generate_thumbs(req: GenerateThumbsRequest) -> dict[str, object]:
    """为本仓库历史资产补生成缩略图（P0-2）。只处理本机静态图；远程/裂图跳过。
    幂等可重跑；读路径有 thumb_url_if_ready 兜底发现，无需回写元数据（避免重嵌）。
    2026-10-18：登记为后台任务（jobs），面板显示 X/N 进度。任务循环见
    services/asset_library.generate_thumbs（2026-10-24 审计中期项下沉）。"""
    try:
        return asset_library.generate_thumbs(req.repo_id, req.repo_ids, req.embed_cfg())
    except RuntimeError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


class Wd14TagRequest(EmbedAuth):
    id: str
    repo_id: str = "home"


@router.post("/wd14-tag")
def wd14_tag(req: Wd14TagRequest) -> dict[str, object]:
    """对单条资产跑 WD14 反推打标（P0-3），结果合并进 tags（不动原有标签）。

    仅支持本机留存图片（远程图取不到字节）；模型未安装回 503 并附下载指引。
    打标编排见 services/asset_library.wd14_tag_asset（2026-10-24 审计中期项下沉）。
    """
    try:
        return asset_library.wd14_tag_asset(req.id, req.repo_id, req.embed_cfg())
    except asset_library.TaggerUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except asset_library.AssetMissing as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


class TaggerTagRequest(EmbedAuth):
    id: str
    repo_id: str = "home"
    model: str = ""   # 空＝默认打标器（见 tagger_registry.DEFAULT_ID）
    keep_active: bool = False   # 批量「新建快照并存」：已有当前版时不顶掉


@router.post("/taggers")
def list_taggers() -> dict[str, object]:
    """可用反推打标器列表（内置 WD14 家族 + 丢在 models/taggers/ 下的自定义）。"""
    from app.services import tagger_registry
    return {"items": tagger_registry.list_taggers(), "default": tagger_registry.DEFAULT_ID}


@router.post("/tag")
def tag_generation(req: TaggerTagRequest) -> dict[str, object]:
    """按指定打标器对单条资产反推打标（合并进 tags，不动原有）。可插拔，见 tagger_registry。
    打标编排见 services/asset_library.tag_asset_with（2026-10-24 审计中期项下沉）。"""
    try:
        return asset_library.tag_asset_with(req.id, req.repo_id, req.model, req.embed_cfg(),
                                            keep_active=req.keep_active)
    except asset_library.TaggerUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except asset_library.AssetMissing as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


class GbcTagRequest(EmbedAuth):
    """GBC 场景图打标：运行环境 + VLM 都走 wire 透传（与 embed 同模式）。

    前端不传整图描述：种子描述由后端按**标签**生成（标签是物体真源）；
    `vlm_*` 只用于 GBC 自己给实体写观察。`tagger` 选本地打标器（spec id 或家族名
    `wd14` / `pixai`，空＝默认），两条线共用这一条 GBC 链路。
    """
    id: str
    repo_id: str = "home"
    tagger: str = ""
    gbc_exe: str = ""
    sam3_dir: str = ""
    embed_dir: str = ""
    detect_device: str = "cuda"
    max_top_level: int = 10
    timeout_s: int = 1800
    vlm_base_url: str = ""
    vlm_model: str = ""
    vlm_api_key: str = ""
    vlm_proxy: str = ""
    keep_active: bool = False   # 批量「新建快照并存」：已有当前版时不顶掉
    reuse_active: bool = False  # 复用资产当前标签跑 GBC：不重新打标、不新建标签快照


@router.post("/gbc-tag")
def gbc_tag(req: GbcTagRequest) -> dict[str, object]:
    """GBC 场景图打标：本地打标器（WD14 / PixAI）出标签，GBC 产出实体/关系图 + MOSS 布局 JSON。

    GBC 是外部引擎（自带 torch/SAM-3），未配置或权重缺失回 503 并点名缺件。
    """
    from app.services import gbc_tagger

    runtime = gbc_tagger.GbcRuntime(
        exe=req.gbc_exe, sam3_dir=req.sam3_dir, embed_dir=req.embed_dir,
        device=req.detect_device, max_top_level=req.max_top_level,
        timeout_s=req.timeout_s,
    )
    try:
        return asset_library.gbc_tag_asset(
            req.id, req.repo_id, runtime=runtime,
            vlm_base_url=req.vlm_base_url, vlm_model=req.vlm_model,
            vlm_api_key=req.vlm_api_key, vlm_proxy=req.vlm_proxy, cfg=req.embed_cfg(),
            tagger=req.tagger, keep_active=req.keep_active, reuse_active=req.reuse_active,
        )
    except gbc_tagger.GbcUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except gbc_tagger.GbcFailed as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except asset_library.TaggerUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except asset_library.AssetMissing as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


class DescribeFromTagsRequest(EmbedAuth):
    """已有标签 → TIPO → 自然语描述（不重新打标、不碰场景图）。"""
    id: str
    repo_id: str = "home"
    model_dir: str = ""


@router.post("/describe-from-tags")
def describe_from_tags(req: DescribeFromTagsRequest) -> dict[str, object]:
    """用资产**已有标签**跑 TIPO 本地生成一段自然语描述，写回 `description`。

    给「已经打好标签、想要一段能读的描述」的场景。TIPO 是软依赖（模型目录 +
    transformers/torch）：未就绪回 503 并点名缺什么；资产没标签回 400（不偷偷先打标）。
    """
    try:
        return asset_library.describe_from_tags(
            req.id, req.repo_id, req.embed_cfg(), model_dir=req.model_dir or None)
    except asset_library.TaggerUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except asset_library.AssetMissing as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


class GbcGraphRequest(BaseModel):
    id: str


@router.post("/gbc-graph")
def gbc_graph(req: GbcGraphRequest) -> dict[str, object]:
    """取已存的 GBC 场景图与官方布局（详情面板用）；没有就回 ok=false，不报错。

    MOSS 交付形/草稿形与归一化 Layout 已不交付（2026-11-07 用户定案：
    官方布局 JSON 是唯一出口），从响应里摘掉，避免死字段。
    """
    from app.services import gbc_store, gbc_tagger

    saved = gbc_store.get(req.id)
    if saved is None:
        return {"ok": False}
    graph = saved.pop("graph", {})
    saved.pop("moss", None)
    saved.pop("moss_draft", None)
    # 残缺检测（2026-11-18）：`compose` 会给 skeleton 每个实体各补一条 item，光看条数永远
    # 「齐」⇒ 用 layout_gap 找出「其实是 GBC 兜底」的实体。详情页据此自动补生成，
    # 这样老资产/降级稿不必等用户手动重跑 GBC。
    from app.services import moss_layout as _moss_layout

    layout = saved.get("moss_layout") or {}
    gap = (_moss_layout.layout_gap(graph, layout, (saved.get("engine") or {}).get("tags"))
           if isinstance(layout, dict) and layout.get("layout") else [])
    return {"ok": True, **saved, "layout_gap": gap, "outline": gbc_tagger.outline(graph)}


class MossLayoutRequest(BaseModel):
    id: str
    vlm_base_url: str = ""
    vlm_api_key: str = ""
    vlm_model: str = ""
    vlm_proxy: str = ""
    hint: str = ""


class VlmCapacityRequest(BaseModel):
    vlm_base_url: str = ""
    vlm_model: str = ""


@router.post("/vlm-capacity")
def vlm_capacity(req: VlmCapacityRequest) -> dict[str, object]:
    """本机视觉模型能同时跑几路（批量打标的并发上限，2026-11-18）。

    唯一真源在 `services/vlm_capacity`：云端维持 3；本机按「空闲显存 // 模型体积」算，
    上限 2，算不出来一律保守取 1——宁可慢，不许几个请求挤同一张卡。
    """
    from app.services import vlm_capacity as _vlm_capacity

    return _vlm_capacity.probe(req.vlm_base_url, req.vlm_model)


@router.post("/moss-layout")
def moss_layout(req: MossLayoutRequest) -> dict[str, object]:
    """已存 GBC 场景图 → MOSS 官方完整布局提示词（style/cast/逐项描述）。

    文字由视觉模型按官方写法生成，实体名与 bbox 用 GBC 已存的那份（模型不改几何）；
    style 与角色卡按官方格式折进 summary.caption / character 项。结果回存 `asset_gbc`。
    没跑过 GBC → 400；视觉模型未配置 → 503；模型输出不可用 → 502。
    """
    from app.services import moss_layout as _moss_layout

    try:
        return asset_library.moss_layout_asset(
            req.id, vlm_base_url=req.vlm_base_url, vlm_model=req.vlm_model,
            vlm_api_key=req.vlm_api_key, vlm_proxy=req.vlm_proxy, hint=req.hint,
        )
    except _moss_layout.MossLayoutUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except _moss_layout.MossLayoutFailed as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except asset_library.AssetMissing as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


class TagTextRequest(EmbedAuth):
    id: str
    repo_id: str = "home"
    text: str = ""
    model: str = ""
    label: str = ""
    save_description: bool = True
    keep_active: bool = False   # 批量「新建快照并存」：已有当前版时不顶掉


@router.post("/tag-text")
def tag_text(req: TagTextRequest) -> dict[str, object]:
    """两段式反推落库：标签行 → 新标签快照；描述段 → 资产描述（重建语义索引）。

    视觉推理由前端发起（wire 透传对话模型配置，模型可以是本地 llama.cpp / 云端），
    后端只做**解析 + 落库**。切分规则单一真源 = services/asset_library.parse_tagged_text，
    落库编排 = save_tag_text（2026-10-24 审计中期项下沉）。
    """
    try:
        return asset_library.save_tag_text(
            req.id, req.repo_id, text=req.text, model=req.model, label=req.label,
            save_description=req.save_description, cfg=req.embed_cfg(),
            keep_active=req.keep_active,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


class TagSnapshotRequest(EmbedAuth):
    id: str
    repo_id: str = "home"
    snapshot_id: str = ""


@router.post("/tag-snapshots")
def tag_snapshots(req: TagSnapshotRequest) -> dict[str, object]:
    """列出某资产的所有标签快照（版本）+ 当前版。"""
    return rag_store.list_tag_snapshots(req.id, req.repo_id, req.embed_cfg())


class TagPreflightRequest(BaseModel):
    ids: list[str]
    model: str = ""


@router.post("/tag-preflight")
def tag_preflight(req: TagPreflightRequest) -> dict[str, object]:
    """批量打标预检：所选资产里哪些已有「同一打标方式」（同 model）的快照。

    快照真源在主表 asset_tag_state，不需要嵌入配置。前端据此弹「跳过已打标 / 全部覆盖」；
    不同 model 的旧快照＝不同打标方式，重打就是再存一版，不拦。
    ids 上限 5000（客户端整批无上限会放大 IN 参数面；store 侧另有分片兜底，2026-11-18）。
    """
    from app.services import asset_store

    ids = [str(i) for i in req.ids if str(i).strip()]
    if len(ids) > 5000:
        raise HTTPException(status_code=400, detail="单次预检最多 5000 个资产，请分批选择。")
    return {"tagged": asset_store.ids_tagged_with(ids, req.model),
            "asked": len(ids)}


@router.post("/tag-snapshot/activate")
def tag_snapshot_activate(req: TagSnapshotRequest) -> dict[str, object]:
    """切到某一版标签快照（同步 metadata.tags）。"""
    ok = rag_store.set_active_tag_snapshot(req.id, req.repo_id, req.embed_cfg(), req.snapshot_id)
    return {"ok": bool(ok)}


@router.post("/tag-snapshot/delete")
def tag_snapshot_delete(req: TagSnapshotRequest) -> dict[str, object]:
    """删除某一版标签快照（删当前版时回退到最后一版）。"""
    ok = rag_store.delete_tag_snapshot(req.id, req.repo_id, req.embed_cfg(), req.snapshot_id)
    return {"ok": bool(ok)}


# ─── 字段版本（提示词/视觉描述/GBC 场景图，2026-11-18）：编排与值副作用都在
# asset_library.activate/delete_field_snapshot，端点只做字段白名单与 404 翻译。 ───

_FIELD_VERSION_FIELDS = frozenset({"prompt", "description", "gbc_scene"})


class FieldSnapshotRequest(EmbedAuth):
    id: str
    repo_id: str = "home"
    field: str = ""
    snapshot_id: str = ""


@router.post("/asset-snapshots")
def asset_snapshots(req: TagSnapshotRequest) -> dict[str, object]:
    """详情页版本 bundle：标签 + 提示词/描述/GBC 场景图四个字段的版本一次带回。"""
    return asset_library.list_asset_snapshots(req.id, req.repo_id, req.embed_cfg())


@router.post("/field-snapshot/activate")
def field_snapshot_activate(req: FieldSnapshotRequest) -> dict[str, object]:
    """把某字段切到某一版（字段值跟着走：description 重嵌 / prompt 待补 / gbc 整行还原）。"""
    if req.field not in _FIELD_VERSION_FIELDS:
        raise HTTPException(status_code=422, detail=f"未知字段：{req.field}")
    r = asset_library.activate_field_snapshot(
        req.id, req.repo_id, req.embed_cfg(), req.field, req.snapshot_id)
    if r is None:
        raise HTTPException(status_code=404, detail="资产或版本不存在")
    return {"ok": True, **r}


@router.post("/field-snapshot/delete")
def field_snapshot_delete(req: FieldSnapshotRequest) -> dict[str, object]:
    """删某字段的一版快照（删当前版回退最后一版且值跟着走；全删清空字段值）。"""
    if req.field not in _FIELD_VERSION_FIELDS:
        raise HTTPException(status_code=422, detail=f"未知字段：{req.field}")
    r = asset_library.delete_field_snapshot(
        req.id, req.repo_id, req.embed_cfg(), req.field, req.snapshot_id)
    if r is None:
        raise HTTPException(status_code=404, detail="资产或版本不存在")
    return {"ok": True, **r}


class VisualPreferenceRequest(BaseModel):
    output_dir: str
    repo_id: str
    winner_id: str
    loser_id: str
    reason: str = "other"


@router.post("/visual-preference")
def record_visual_preference(req: VisualPreferenceRequest) -> dict[str, object]:
    from app.services import visual_preference

    try:
        return {"ok": True, **visual_preference.record(
            req.output_dir, req.repo_id, winner_id=req.winner_id,
            loser_id=req.loser_id, reason=req.reason,
        )}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/visual-preference")
def visual_preference_summary(output_dir: str, repo_id: str) -> dict[str, object]:
    from app.services import visual_preference

    return visual_preference.summary(output_dir, repo_id)


class ClearVisualPreferenceRequest(BaseModel):
    output_dir: str
    repo_id: str


@router.post("/visual-preference/clear")
def clear_visual_preference(req: ClearVisualPreferenceRequest) -> dict[str, object]:
    from app.services import visual_preference

    visual_preference.clear(req.output_dir, req.repo_id)
    return {"ok": True}


class SetGenerationDescriptionRequest(EmbedAuth):
    id: str
    repo_id: str = "home"
    description: str = ""
    model: str = ""   # 进描述版本快照的 model 槽（vlm 模型名），用于版本下拉展示


@router.post("/set-generation-description")
def set_generation_description(req: SetGenerationDescriptionRequest) -> dict[str, object]:
    ok = rag_store.set_generation_description(
        req.id, req.repo_id, req.embed_cfg(), req.description, model=req.model,
    )
    if not ok:
        raise HTTPException(status_code=404, detail="资产不存在或描述为空")
    return {"ok": True}


@router.post("/index-visual-generations")
def index_visual_generations(req: GenerationsRequest) -> dict[str, object]:
    """为仓库图片建立独立视觉向量索引。

    2026-10-18：登记为**后台任务**（jobs），前端「后台活动」面板轮询 /jobs 显示 X/N 进度条；
    支持 repo_ids 多仓库一次跑（聚合出一个 1/157 的总进度）；分块编码、可协作式取消。
    任务循环见 services/asset_library.index_visual_generations（2026-10-24 审计中期项下沉）。
    """
    try:
        return asset_library.index_visual_generations(
            req.repo_id, req.repo_ids, req.embed_cfg(), group_id=req.group_id)
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


class _VlmCfg(BaseModel):
    """视觉模型三元组：由前端从设置透传（唯一真源仍是「设置 → 模型 → 视觉模型」）。

    后端刻意不解析 local/remote 两态——此前 activeVlmChat 的代理口径改过一次，
    在此重复实现必然再次漂移。
    """
    base_url: str = ""
    api_key: str = ""
    model: str = ""
    proxy: str = ""


class DescribeMissingRequest(EmbedAuth):
    repo_ids: list[str] = []
    group_id: str = ""      # 非空＝维护作用区间收到当前组（含子组）
    vlm: _VlmCfg = _VlmCfg()
    hint: str = ""
    concurrency: int = 3


@router.post("/describe-missing")
def describe_missing(req: DescribeMissingRequest) -> dict[str, object]:
    """批量补视觉描述（后台任务，立即返回 job_id）。

    2026-10-18：从浏览器端搬到后端。原实现有三个硬伤——
      ① 只覆盖「当前画廊已加载的条目」，全库要靠手动翻页；
      ② 切页/刷新即断；
      ③ 本地 8B VLM 全库跑十几分钟，浏览器端没有任何持久化进度。
    现在登记为 job：GET /jobs 轮询可得 X/N，「后台活动」面板显示进度条，可取消。
    任务循环见 services/asset_library.describe_missing_assets（2026-10-24 审计中期项下沉）。
    """
    if not str(req.vlm.model or "").strip() or not str(req.vlm.base_url or "").strip():
        raise HTTPException(status_code=400, detail="未配置视觉模型（设置 → 模型 → 视觉模型）")
    try:
        return asset_library.describe_missing_assets(
            req.repo_ids or ["home"], req.vlm.model_dump(), req.hint, req.concurrency,
            req.embed_cfg(), group_id=req.group_id,
        )
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.post("/dedup-generations")
def dedup_generations(req: GenerationsRequest) -> dict[str, object]:
    """清理某仓库里重复的生成记录（同一张图多条，历史随机 id 造成）。返回删除条数。"""
    try:
        n = rag_store.dedup_generations(req.repo_id, req.embed_cfg())
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"去重失败：{e}")
    return {"ok": True, "removed": n}


@router.post("/prune-generations")
def prune_generations(req: GenerationsRequest) -> dict[str, object]:
    """清理僵尸记录：指向本机留存图但磁盘文件已不存在的条目（手动删文件留下的裂图）。返回删除条数。"""
    try:
        n = rag_store.prune_missing_generations(req.repo_id, req.embed_cfg())
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"清理失败：{e}")
    return {"ok": True, "removed": n}


class RepairMediaPathsRequest(GenerationsRequest):
    dry_run: bool = False


@router.post("/repair-media-paths")
def repair_media_paths(req: RepairMediaPathsRequest) -> dict[str, object]:
    """校正「少一层 media 类型目录」的历史记录路径（2026-11-29）。

    这类记录（早期错误导入留下，写成 `<作品>/<name>.png`，真实文件在
    `<作品>/pictures/<name>.png`）会造成两头不一致：清理裂图判「文件还在」一条不删
    （用户看到「点了没反应」），而 local-view 按原路径直读 404（用户看到「全是裂图」）。
    这里把记录改对，两端同时恢复；**不删文件、不动提示词/标签**。
    dry_run=True 只判定不落库（前端先给用户看会改哪些）。
    """
    try:
        scope = req.repo_ids or ([req.repo_id] if req.repo_id else [])
        return rag_store.repair_stale_media_paths(
            scope, req.embed_cfg(), dry_run=req.dry_run)
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"路径校正失败：{e}")


@router.post("/prune-orphan-repos")
def prune_orphan_repos(req: EmbedAuth) -> dict[str, object]:
    """孤儿仓库清理：把「有记录但不在注册表、也非合成 repo」的仓库也纳入 prune
    （只删磁盘文件已缺失的裂图记录）。返回 {orphan_repos, removed, per_repo}。"""
    try:
        return rag_store.prune_orphan_repos(req.embed_cfg())
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"孤儿仓库清理失败：{e}")


class RepoSyncRequest(EmbedAuth):
    output_dir: str = ""


@router.post("/repo-sync-report")
def repo_sync_report(req: RepoSyncRequest) -> dict[str, object]:
    """仓库同步体检（**只读**）：对账「注册表/磁盘/索引」三方，报告漂移，不改数据。"""
    if not req.output_dir:
        raise HTTPException(status_code=400, detail="缺少 output_dir")
    from app.services import repo_sync

    return repo_sync.repo_sync_report(req.output_dir, req.embed_cfg())


@router.post("/repo-sync-fix")
def repo_sync_fix(req: RepoSyncRequest) -> dict[str, object]:
    """仓库同步修复（保守）：补录未入库文件 + 清理裂图/孤儿。不删磁盘、不覆盖已有索引。"""
    if not req.output_dir:
        raise HTTPException(status_code=400, detail="缺少 output_dir")
    from app.services import repo_sync

    return repo_sync.repo_sync_fix(req.output_dir, req.embed_cfg())


@router.post("/reindex-assets")
def reindex_assets() -> dict[str, object]:
    """按需唤醒文本语义索引补齐（维护菜单「补语义索引」，2026-11-19）。

    此前只有导入回执会 `notify()`：嵌入配置填错时整批失败，worker 进入指数退避
    （封顶 10 分钟），用户改好配置后既没有入口可点、也不知道要等——只能再导入一个
    文件来唤醒。本端点只唤醒，不在请求里嵌入（待补真源是主表 `indexed_at=0`）。
    ⚠ 与「构建视觉索引」是两条链：那条走本地 VL-Embedding 模型编码画面，不读嵌入槽。
    """
    from app.services import asset_index_queue

    return {"ok": True, "pending": asset_index_queue.notify()}


# ===== P1-3 结构化搜索（FTS5 + asset_tags）＋ P1-2 回收站（2026-10-18） =====

class SearchAssetsRequest(EmbedAuth):
    repo_id: str = "home"
    repo_ids: list[str] = []
    q: str = ""
    tags: list[str] = []
    media_type: str = ""
    limit: int = 0
    before_ts: int = 0
    group_id: str = ""      # 2026-11-16：组内搜索（非空 ⇒ 不叠仓库范围）
    ungrouped: bool = False


@router.post("/search-assets")
def search_assets(req: SearchAssetsRequest) -> dict[str, object]:
    """结构化搜索：FTS5 全文 + asset_tags 精确 AND + LIKE 兜底（中文子串）。

    与 /search-generations（Chroma hybrid 语义检索）**并存**，不是二选一：
    标签/chips/关键词走这里，语义开关走那里。检索与主表未回填时的内存兜底见
    services/asset_library.search_assets_page（2026-10-24 审计中期项下沉）。
    """
    return asset_library.search_assets_page(
        req.repo_id, req.repo_ids, cfg=req.embed_cfg(), q=req.q, tags=req.tags,
        media_type=req.media_type, limit=req.limit, before_ts=req.before_ts,
        group_id=req.group_id, ungrouped=req.ungrouped,
    )


class AssetIdRequest(EmbedAuth):
    id: str
    repo_id: str = "home"


@router.post("/assets/import")
def import_assets(
    files: list[UploadFile] = File(...),
    repo_id: str = Form("home"),
    output_dir: str = Form(""),
    group_id: str = Form(""),
    on_conflict: str = Form("rename"),
) -> dict[str, object]:
    """把用户拖入/选中的图片·视频导入资产库。

    文件落到 `<仓库文件夹>/<repo_id>/pictures|videos`，读内嵌元信息（ComfyUI PNG /
    A1111 / EXIF / 视频容器标签）→ 提示词、模型、LoRA 与生成参数；
    单个文件失败不影响其余文件（errors 里带原始文件名与原因）。

    本请求只做「复制 + 主表记录」：记录写完即标待补索引（`indexed_at=0`），向量由后台
    worker（asset_index_queue）按主表游标批量补写——嵌入模型不可用或显卡被占满都不再
    拖慢导入，进程重启也不丢待补批次。

    同字节去重（2026-11-16）：目标目录里已有**同名且内容相同**的文件、记录仍在 ⇒ 回执标
    `duplicate=True` 并返回原记录（重拖整个训练集文件夹只补缺的图，不堆 `_2` 副本）。
    ⛔ 异名同字节照常导入（源训练集里 0827 与 0824 就是同图不同号、提示词各不同，
    按字节吞掉会丢一张；2026-11-16 用户报障「0827/1497 遗漏」后定的口径）。
    记录在回收站（删过图/删过文件）时重新导入＝**显式恢复**：清 `deleted_at` 回可见区，
    回执 `revived=True`、`revived` 单独计数；向量由后台 worker 按主表行补回。

    同名 `.txt`（2026-11-16）：**只在本批内**按文件名（不含扩展名、忽略大小写）配对该批媒体，
    非空 txt 作提示词（内嵌提示词留在 `source_meta.generation.embeddedPrompt`），txt 随图存档；
    ⛔ 不扫磁盘找 txt——否则后一批的 `0001.txt` 会套到前一批的 `0001.png` 上。

    归组（2026-11-16）：`group_id` 非空 ⇒ 本批入库的记录**在服务端**直接归入该组。
    客户端中途断开/超时也不会留下「文件已入库、却没进组」的半状态（旧链路要等前端
    拿全回执再发转移请求，第 3 批超时后 138 张漏组）。组不存在时先 404，不落任何文件。

    同名冲突（2026-11-16 用户定案）：同名且内容相同永远静默跳过（按 sha1 去重）；只有
    「同名、内容不同」才看 `on_conflict`——`ask` 不导入该文件、回执 `conflicts` 交前端
    弹窗（跳过／覆盖／另存副本／取消），`overwrite` 原位替换（文件/记录/txt/缩略图/向量
    全部以这次拖入的为准），`rename` 追加 `_2/_3`。冲突文件不归组、不排队索引。

    重拖更新（2026-11-20 用户定案）：同名同字节命中已有记录、但本批 txt 非空且与主表
    提示词不同 ⇒ **仅更新提示词**（写列 + 建一版快照可切回 + 标待补索引 + 磁盘 txt 原位
    重写），图文件/缩略图/标签/描述不动；回执 `promptUpdated` 单独计数（仍计入 duplicates）。
    txt 相同/缺失/为空仍静默跳过。⛔ 匹配键保持「同名 + 同字节」，异名同字节不触发更新。
    """
    if (err := repo_meta.works_root_violation(output_dir)):
        raise HTTPException(status_code=400, detail=err)
    policy = (on_conflict or "rename").strip().lower()
    if policy not in ("ask", "overwrite", "rename"):
        raise HTTPException(status_code=400, detail=f"on_conflict 不支持：{on_conflict}")

    group_id = (group_id or "").strip()
    if group_id:
        try:
            asset_library.ensure_group(group_id)
        except asset_library.GroupMissing as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    sidecars: dict[str, str] = {}
    media_uploads: list[UploadFile] = []
    for upload in files:
        name = upload.filename or ""
        if Path(name).suffix.lower() == ".txt":
            stem = Path(name).stem.strip().lower()
            try:
                if stem:
                    sidecars.setdefault(stem, asset_import.read_prompt_sidecar(upload.file))
            finally:
                upload.file.close()
        else:
            media_uploads.append(upload)

    target_repo = repo_id or "home"
    items: list[dict] = []
    errors: list[dict] = []
    used_stems: set[str] = set()
    duplicates = 0
    revived = 0
    prompt_updated = 0
    sidecar_prompts = 0
    conflicts: list[dict] = []
    # 一次请求内只解析一遍仓库根、只 stat 一遍目标目录：同尺寸才读 sha1，重拖大文件夹几乎零成本
    session = asset_import.ImportSession()
    for upload in media_uploads:
        name = upload.filename or ""
        stem = Path(name).stem.strip().lower()
        sidecar = sidecars.get(stem, "")
        try:
            result = asset_import.import_media(
                output_dir, target_repo, name, upload.file,
                sidecar_prompt=sidecar, session=session, on_conflict=policy,
            )
            if result.get("conflict"):
                # 同名不同内容且策略=ask：这个文件没落盘，交前端弹窗决定；txt 不算「没配到图」
                conflicts.append({
                    "name": name,
                    "existingName": str(result.get("existingName") or name),
                })
                if sidecar:
                    used_stems.add(stem)
                continue
            if result.get("duplicate"):
                duplicates += 1
                if result.get("revived"):
                    # 原记录在回收站：重拖同一份文件＝显式恢复，回执里单独计数
                    revived += 1
                if result.get("promptUpdated"):
                    # 图同字节、txt 不同 ⇒ 仅更新了提示词（图没动），单独计数
                    prompt_updated += 1
                # 同名图已存在（txt 相同/缺失则提示词沿用首次值），不算「txt 没配到图」
                if sidecar:
                    used_stems.add(stem)
            elif result.get("promptFromSidecar"):
                used_stems.add(stem)
                sidecar_prompts += 1
            items.append(result)
        except ValueError as exc:
            errors.append({"name": name, "error": str(exc)})
        except Exception as exc:  # noqa: BLE001 [EXC-留痕] 单文件失败不拖垮整批导入
            errors.append({"name": name, "error": f"导入失败：{exc}"})
        finally:
            upload.file.close()
    # 向量补写在后台排队：立即回执，不等嵌入模型（待补状态已在主表 indexed_at）
    asset_index_queue.notify()
    grouped = 0
    if group_id and items:
        ids = [str(it["item"]["id"]) for it in items if isinstance(it.get("item"), dict)]
        try:
            moved = asset_library.move_assets(ids, group_id)["moved"]
            grouped = moved if isinstance(moved, int) else 0
        except Exception:  # noqa: BLE001 [EXC-留痕] 归组失败不否决导入：文件已落盘入库，回执 grouped=0 如实反映
            grouped = 0
    return {
        "items": items, "errors": errors,
        "promptSidecars": sidecar_prompts,
        "sidecarMisses": len(set(sidecars) - used_stems),
        "duplicates": duplicates,
        "revived": revived,
        "promptUpdated": prompt_updated,
        "grouped": grouped,
        "conflicts": conflicts,
    }


@router.post("/assets/trash")
def list_trash(req: GenerationsRequest) -> dict[str, object]:
    """回收站列表（软删除记录，按删除时间倒序）。"""
    repo_ids = req.repo_ids or [req.repo_id]
    return {"items": asset_store.list_assets(repo_ids, limit=req.limit, deleted=True)}


@router.post("/assets/restore")
def restore_asset(req: AssetIdRequest) -> dict[str, object]:
    """从回收站恢复：**先重建向量、成功后才清 deleted_at**。

    顺序刻意如此：嵌入失败则保持回收站态（可重试），绝不出现「列表有、语义搜不到」
    的半状态。恢复流程见 services/asset_library.restore_asset（2026-10-24 审计中期项下沉）。
    """
    try:
        return asset_library.restore_asset(req.id, req.repo_id, req.embed_cfg())
    except asset_library.AssetMissing as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.post("/assets/purge")
def purge_asset(req: AssetIdRequest) -> dict[str, object]:
    """彻底删除（只允许回收站内记录；存活记录必须先删除）。"""
    row = asset_store.get_row(req.id)
    if row is None:
        raise HTTPException(status_code=404, detail="记录不存在")
    if row.get("deleted_at") is None:
        raise HTTPException(status_code=400, detail="该记录不在回收站（请先删除到回收站）")
    asset_store.purge(req.id)
    return {"ok": True}


@router.post("/assets/trash-clear")
def clear_trash(req: GenerationsRequest) -> dict[str, object]:
    """清空回收站（repo_ids 给范围；留空＝全部仓库）。"""
    return {"removed": asset_store.clear_trash(req.repo_ids)}


class TagStatsRequest(EmbedAuth):
    repo_ids: list[str] = ["home"]


@router.post("/tag-stats")
def tag_stats(req: TagStatsRequest) -> dict[str, object]:
    """聚合仓库集合的标签→图片数量（按量降序），供加标签/搜索的输入补全。

    主表已回填 ⇒ SQLite 聚合，否则回退 Chroma 全量扫——回退策略见
    services/asset_library.tag_stats（2026-10-24 审计中期项下沉）。
    """
    return asset_library.tag_stats(req.repo_ids, req.embed_cfg())


class SetTagsRequest(EmbedAuth):
    id: str
    repo_id: str = "home"
    tags: list[str] = []


@router.post("/set-tags")
def set_tags(req: SetTagsRequest) -> dict[str, object]:
    """覆盖某资产条目的标签（手动增删 / AI 打标落库）。

    手工编辑必须**同步进当前版快照**（2026-11-18 用户实测：只写 tags_json 时，
    切走版本再切回来，删掉的标签又被快照顶回来）。没有快照的旧库无操作。
    """
    ok = rag_store.set_doc_tags(req.id, req.repo_id, req.embed_cfg(), req.tags)
    if not ok:
        raise HTTPException(status_code=403, detail="条目不存在或系统条目不可改")
    synced = rag_store.sync_active_snapshot_tags(
        req.id, req.repo_id, req.embed_cfg(), req.tags)
    return {"ok": True, "snapshot_synced": bool(synced)}


# ───────────── 资产库文件夹 / 组（2026-11-16） ─────────────
#
# 资产库默认树形：仓库 → 小仓库 → 图；另加用户自建「组」（虚拟文件夹）。
# 文件夹摘要/组列表都由主表聚合（张数 + 最新封面），前端一次拿全画卡片。

class AssetFoldersRequest(BaseModel):
    repo_ids: list[str] = []


@router.post("/asset-folders")
def asset_folders(req: AssetFoldersRequest) -> dict[str, object]:
    """每仓库摘要：未归组张数 + 最新封面（组里的图不算在仓库文件夹里）。"""
    return asset_library.list_folders(req.repo_ids)


@router.post("/asset-groups/list")
def asset_groups() -> dict[str, object]:
    """资产库组列表（成员数 + 最新封面）。"""
    return asset_library.list_groups()


class AssetGroupNameRequest(BaseModel):
    group_id: str = ""
    name: str = ""
    parent_id: str = ""     # 非空＝建在该组内（组中组，任意层）
    repo_id: str = ""      # 顶层组的显示归属仓库（空＝资产库根目录；子组由后端继承父组）


@router.post("/asset-groups/create")
def create_asset_group(req: AssetGroupNameRequest) -> dict[str, object]:
    try:
        return asset_library.create_group(req.name, req.parent_id, req.repo_id)
    except asset_library.GroupMissing as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/asset-groups/rename")
def rename_asset_group(req: AssetGroupNameRequest) -> dict[str, object]:
    try:
        return asset_library.rename_group(req.group_id, req.name)
    except asset_library.GroupMissing as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


class AssetGroupIdRequest(BaseModel):
    group_id: str = ""


@router.post("/asset-groups/delete")
def delete_asset_group(req: AssetGroupIdRequest) -> dict[str, object]:
    """删组：只删分组关系，图回到所属仓库文件夹；子组上升到被删组的父级。"""
    try:
        return asset_library.delete_group(req.group_id)
    except asset_library.GroupMissing as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


class AssetGroupMoveRequest(BaseModel):
    asset_ids: list[str] = []
    group_id: str = ""      # 空＝移出组（回所属仓库文件夹）


@router.post("/asset-groups/move")
def move_assets_to_group(req: AssetGroupMoveRequest) -> dict[str, object]:
    """批量转移：把选中的资产移进组 / 移出组。一张图只属于一个组（转移而非复制）。"""
    try:
        return asset_library.move_assets(req.asset_ids, req.group_id)
    except asset_library.GroupMissing as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
