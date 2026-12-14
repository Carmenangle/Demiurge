"""为 AI 搭工作流解析本机节点候选。

RAG 只提供按功能召回的候选；ComfyUI ``object_info`` 是安装状态和节点接口的
唯一事实来源。RAG 为空或暂时不可用时，本模块仍从本机库存生成候选。
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass

from app.services import comfyui_client, node_index
from app.services.rag_middleware import expand_query


_LOG = logging.getLogger(__name__)

_COMMON_NODES = (
    "CheckpointLoaderSimple", "UNETLoader", "DualCLIPLoader", "CLIPLoader", "VAELoader",
    "CLIPTextEncode", "EmptyLatentImage", "KSampler", "VAEDecode", "SaveImage", "LoadImage",
    "VAEEncode",
)

_OPTIONAL_NODES = (
    "DanbooruGalleryNode", "LoraLoaderModelOnly",
    "Any Switch (rgthree)", "Fast Groups Muter (rgthree)", "ImpactConditionalBranch",
    "ImpactSwitch", "llama_cpp_model_loader", "llama_cpp_instruct_adv",
    "llama_cpp_parameters", "QwenTE_ModelLoader", "QwenTE_ImageInfer", "BLIPCaption",
    "DeepDanbooruCaption", "AILab_Florence2", "WD14Tagger|pysssss", "Florence2Run",
)


@dataclass(frozen=True)
class NodeCandidates:
    """一次候选解析的完整结果。"""

    object_info: dict
    packs: list[dict]
    names: list[str]
    named: list[str]


def named_nodes_in_text(text: str, object_info: dict) -> list[str]:
    """找出文本中明确点名且本机真实存在的节点（全量 object_info 版，保留给回退路径）。"""
    low = (text or "").lower()
    if not low:
        return []
    hits: list[str] = []
    for class_type, schema in object_info.items():
        if not isinstance(class_type, str):
            continue
        display_name = str(schema.get("display_name") or "") if isinstance(schema, dict) else ""
        if ((len(class_type) >= 4 and class_type.lower() in low)
                or (len(display_name) >= 4 and display_name.lower() in low)):
            hits.append(class_type)
    return hits


def named_nodes_in_names(text: str, names: list[str]) -> list[str]:
    """只凭类名做点名匹配：知识库目录没有 display_name，够用且不拉全量 schema。"""
    low = (text or "").lower()
    if not low:
        return []
    return [
        name for name in names
        if isinstance(name, str) and len(name) >= 4 and name.lower() in low
    ]


def _name_tokens(name: str) -> set[str]:
    """类名拆 token：Krea2ImageNode → {krea2, image, node}，NYMPHOMANIA_Flux → {nymphomania, flux}。"""
    spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", str(name))
    return {
        token.lower() for token in re.split(r"[^A-Za-z0-9]+", spaced)
        if token
    }


def inventory_candidates_from_names(query: str, names: list[str], limit: int = 24) -> list[str]:
    """按能力词匹配知识库里的类名。

    只做 token 级匹配（`krea2` 命中 Krea2ImageNode，而不是命中所有含 text 的编码器）；
    同分时短名优先，避免超长第三方节点名把核心节点挤下去。
    """
    terms = [term for term in _query_terms(query) if len(term) >= 3]
    scored: list[tuple[float, int, str]] = []
    for name in names:
        if not isinstance(name, str) or not name:
            continue
        tokens = _name_tokens(name)
        score = 0.0
        for term in terms:
            if term in tokens:
                score += 3.0
            elif len(term) >= 5 and any(term in token for token in tokens):
                score += 1.0
        if score:
            scored.append((score, len(name), name))
    scored.sort(key=lambda item: (-item[0], item[1], item[2]))
    return [name for _, _, name in scored[:limit]]


def _catalog_names(cfg) -> list[str]:
    """节点知识库目录；读不到（未同步/Chroma 不可用）时返回空，让调用方回退。"""
    try:
        return node_index.catalog_names(cfg)
    except Exception as exc:  # noqa: BLE001 - 目录不可用必须降级而不是挡死搭建
        _LOG.warning("Node catalog unavailable; falling back to object_info: %s", exc)
        return []


def _query_terms(query: str) -> set[str]:
    terms: set[str] = set()
    for expanded in expand_query(query):
        low = expanded.lower()
        terms.update(token for token in re.findall(r"[a-z0-9_]+", low) if len(token) >= 3)
        for phrase in re.findall(r"[\u4e00-\u9fff]{2,}", low):
            terms.add(phrase)
            terms.update(phrase[i:i + 2] for i in range(len(phrase) - 1))
    return terms


def inventory_candidates(query: str, object_info: dict, limit: int = 24) -> list[str]:
    """按能力词匹配本机库存，不制造或推断节点安装状态。"""
    terms = _query_terms(query)
    scored: list[tuple[float, str]] = []
    for class_type, schema in (object_info or {}).items():
        if not isinstance(class_type, str) or not isinstance(schema, dict):
            continue
        class_name = class_type.lower()
        blob = " ".join((
            class_type,
            str(schema.get("display_name", "")),
            str(schema.get("category", "")),
            str(schema.get("description", "")),
        )).lower()
        score = sum(2.0 if term in class_name else 1.0 for term in terms if term in blob)
        if score:
            scored.append((score, class_type))
    scored.sort(key=lambda item: (-item[0], item[1]))
    return [name for _, name in scored[:limit]]


# 知识库目录为空（从未同步）时仍允许走全量 object_info，但把超时放宽到实测量级：
# 本机 4700+ 节点 / 11MB，冷读 60~80s，30s 必失败。只在回退路径付这份代价。
_FULL_OBJECT_INFO_FALLBACK_TIMEOUT = 120.0
# 单次搭建最多向 ComfyUI 问多少个类型；按需逐类型查询很便宜，但仍要防 RAG 包过大。
_MAX_CANDIDATE_TYPES = 120


def resolve(cfg, query: str, comfy_url: str, *, k: int = 10) -> NodeCandidates:
    """准备候选节点：知识库目录给名字，ComfyUI 按类型给真实接口。

    正确路径（知识库非空）**不再拉全量 /object_info**：
      1. `node_index.catalog_names` 从已同步的知识库拿本机节点类名（命中缓存）；
      2. RAG 检索相关包（命中缓存），与点名/库存匹配合并成候选名；
      3. 只对候选名逐个 `/object_info/{type}` 取 schema（单类型实测 0.005~0.03s，且有缓存）。
    这样首屏不再被 11MB 全量 schema 的 60~80s 拖死，也不随节点总数增长恶化。
    """
    catalog = _catalog_names(cfg)
    try:
        packs = node_index.search(cfg, query, k=k)
    except Exception as exc:  # RAG 降级不能改变本机安装事实
        _LOG.warning("Node RAG unavailable; using catalog inventory: %s", exc)
        packs = []

    if not catalog:
        # 回退：知识库没同步过。全量读取一次（放宽超时），行为与旧版一致。
        _LOG.warning("节点知识库为空，回退全量 object_info（较慢）；建议先在节点知识库页同步")
        object_info = comfyui_client.fetch_object_info(
            comfy_url, timeout=_FULL_OBJECT_INFO_FALLBACK_TIMEOUT,
        )
        rag_names = [
            name
            for pack in packs
            for name in (pack.get("node_names", []) or [])
            if isinstance(name, str)
        ]
        named = named_nodes_in_text(query, object_info)
        ordered = [
            *named,
            *inventory_candidates(query, object_info),
            *_OPTIONAL_NODES,
            *_COMMON_NODES,
            *rag_names,
        ]
        names: list[str] = []
        seen: set[str] = set()
        for name in ordered:
            if name in object_info and name not in seen:
                names.append(name)
                seen.add(name)
        return NodeCandidates(object_info=object_info, packs=packs, names=names, named=named)

    # RAG 只取前 3 个包、每包前 20 个名：后面的包常常只是“语义沾边”，
    # 全量铺进候选会挤掉核心节点，也会让按类型取 schema 的次数白涨。
    rag_names = [
        name
        for pack in packs[:3]
        for name in (pack.get("node_names", []) or [])[:20]
        if isinstance(name, str)
    ]
    named = named_nodes_in_names(query, catalog)
    # RAG 完全没命中时，至少把知识库目录带进候选（截断由 _MAX_CANDIDATE_TYPES 兜底），
    # 否则模型连本机有哪些节点都看不到。
    catalog_fallback = [] if packs else catalog
    ordered = [
        *named,
        *_OPTIONAL_NODES,
        *_COMMON_NODES,
        *inventory_candidates_from_names(query, catalog),
        *rag_names,
        *catalog_fallback,
    ]
    candidate_names: list[str] = []
    candidate_seen: set[str] = set()
    for name in ordered:
        if name and name not in candidate_seen:
            candidate_names.append(name)
            candidate_seen.add(name)
            if len(candidate_names) >= _MAX_CANDIDATE_TYPES:
                break

    # 只问候选类型；None=确认未注册，键缺失=这轮没问到（都不放进 object_info）。
    manifest = comfyui_client.fetch_object_info_types(comfy_url, tuple(candidate_names))
    object_info = {
        name: schema for name, schema in manifest.items()
        if isinstance(schema, dict) and name in candidate_seen
    }
    candidate_names = [name for name in candidate_names if name in object_info]
    if not candidate_names:
        raise comfyui_client.ComfyError(
            "读取节点接口失败：ComfyUI 没有返回任何候选节点的 schema。"
            "请确认 ComfyUI 已启动；若刚装/卸过节点，请到节点知识库页重新同步。",
            502,
        )
    return NodeCandidates(object_info=object_info, packs=packs, names=candidate_names, named=named)
