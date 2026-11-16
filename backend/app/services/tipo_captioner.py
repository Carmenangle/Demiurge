"""TIPO caption 扩展——tag→自然语（第 127 刀骨架；第 129 刀定口径为「GBC 没产出时的兜底文段」）。

TIPO（KBlueLeaf）是 Danbooru tag→自然语 prompt 的**轻量扩展模型**（200M，CPU 可跑）。
设计用途＝把标签清单扩写成自然语 prompt——原生理解 Danbooru 语义（含露骨 tag），
**无安全层**（caption 扩展模型非 chat）。

定位（2026-11-16 用户定案，第 129 刀）：
  - **主路径不使用**：WD14/PixAI + GBC 正常出图时，种子描述恒为 `caption_from_tags` 机械拼装；
  - **只在 GBC 被驳回 / 没生成时**顶上：纯凭标签写一段文段，**不做构图分析**（没有实体框，
    也就不存在"落词"要求），文段写进资产 `description`（仅当为空）并带进 502 详情。

🔴 **为什么不进 GBC 的输入**：GBC 靠「标签名词在描述里逐字出现」落实体，而 TIPO 是生成模型，
会改写词形（`1girl→A young woman`、`swimsuit→bikini`、`eyewear on head→sunglasses on her head`）。
实测 5 张真实资产覆盖率 **0.00–0.09**（13 个物体标签最多命中 1）——原样喂进去，GBC 自己也会
因落不上词产出 0 实体、按第 99 刀抛 `GbcFailed`。2026-11-06 那次「中文描述落不了词、被迫改
英文名词清单」是同一机制。`object_coverage()` 保留为**度量**工具，不再当闸。

兜底文段仍过**违规闸**（复用 `moss_layout.find_violations`：手持物/画面内文字/泳装款型，
第 99 刀那套经全库误报校准）——文段是交付物，不许凭空写剑或标题；闸不可用即 fail-closed
回退机械清单（实测 TIPO 真的写出过 `holding a sword`）。

模型目录：`DATA_DIR/models/tipo/`（丢目录即可用，与 wd14-tagger / pixai-tagger 同约定）。
依赖：`transformers<5` + `sentencepiece` + `torch`，**可选**（`backend/requirements-tipo.txt`，
同 reranker 先例，不进基础离线 vendor）。不可用 ⇒ `generate_caption` 返回空串，自动降级，不阻断。

prompt 模板不是猜的——按 `tipo-kgen 0.3.1` 的 `apply_tipo_prompt`（meta 全空、`tag_to_long`、`long`）
逐字对齐（`build_prompt()` 有逐字测试锁）：

    target: <|long|> <|tag_to_long|>
    tag: 1girl, solo, long_hair, ...

模型续写 `long: <自然语>`，解析取该行（官方 `parse_tipo_result` 的 `TYPE_MAP["long"]="generated"`）。
`<|long|>` / `<|tag_to_long|>` 是模型自带 added tokens（vocab 32013）；tokenizer 未加载它们时
解析拿不到 `long:` ⇒ 空串 ⇒ 回退机械清单（安全失败，不会输出垃圾）。
采样同官方 `generate_with_retry`：temperature 0.35 / top_p 0.95 / top_k 60；
`max_new_tokens` 降到 256（512 实测 60 s、256 约 17–21 s，长度够用）；
`use_cache=True` 刻意覆盖 config 的 `false`（训练期设置，推理关 KV cache 会每 token 全量重算）。

⚠ 真机已验（2026-11-16，TIPO-200M / torch 2.15 CPU）：`fallback_caption` 20.8 s、`source=tipo`，
文段通顺但**会编颜色与数量**（`pink bikini`、`long blonde hair`、`two surfboards`）——
兜底文段可接受，不可当"标签转写"用。
"""

import re
import threading
from pathlib import Path

from app.config import DATA_DIR

TIPO_MODEL_DIR = DATA_DIR / "models" / "tipo"

#: 官方 TIPO prompt（`tipo-kgen.executor.tipo.apply_tipo_prompt`，meta 为空时的展开形态）
_PROMPT_TEMPLATE = "target: <|long|> <|tag_to_long|>\ntag: {tags}"

#: 输出 token 上限（官方 512；实测 256 已能收尾，长度换时间：256→17 s / 512→60 s）
_DEFAULT_MAX_NEW_TOKENS = 256
#: 输入截断（模型 max_position_embeddings=2048）
_MAX_INPUT_TOKENS = 256

_lock = threading.Lock()
_models: dict[str, tuple] = {}   # model_dir → (tokenizer, model)


def tipo_model_dir(model_dir: str | Path | None = None) -> Path:
    """TIPO 模型目录（可覆盖，缺省约定路径）。"""
    if model_dir:
        return Path(model_dir)
    return Path(TIPO_MODEL_DIR)


def tipo_model_available(model_dir: str | Path | None = None) -> bool:
    """模型文件是否就绪（config.json + 模型权重文件至少一个）。"""
    d = tipo_model_dir(model_dir)
    if not d.is_dir():
        return False
    if not (d / "config.json").is_file():
        return False
    weight_exts = (".safetensors", ".bin", ".onnx")
    return any(f.suffix.lower() in weight_exts for f in d.iterdir() if f.is_file())


def _load_tipo(model_dir: Path):
    """延迟加载 TIPO（transformers 软依赖）+ **进程级缓存**。

    ⚠ 第 128 刀修正：旧实现每次 `generate_caption` 都 `from_pretrained` 一遍，
    一张图一次权重加载（200M 约 1-2 s、1B 约 5-8 s），接进逐张打标就是纯浪费。
    """
    key = str(model_dir)
    with _lock:
        cached = _models.get(key)
    if cached is not None:
        return cached
    from transformers import AutoModelForCausalLM, AutoTokenizer

    tokenizer = AutoTokenizer.from_pretrained(str(model_dir))
    model = AutoModelForCausalLM.from_pretrained(str(model_dir), torch_dtype="auto")
    try:
        model.eval()
    except Exception:  # noqa: BLE001 非 nn.Module 的导出（极少数）不阻断
        pass
    with _lock:
        _models[key] = (tokenizer, model)
    return tokenizer, model


def release(model_dir: str | Path | None = None) -> bool:
    """卸载已缓存的 TIPO 模型。model_dir 为空＝清全部。返回此前是否有缓存。"""
    with _lock:
        if model_dir is None:
            existed = bool(_models)
            _models.clear()
        else:
            existed = _models.pop(str(tipo_model_dir(model_dir)), None) is not None
        return existed


def _clean_tags(tags: str) -> str:
    """标签串清洗：下划线→空格、去括号注释、去空项。"""
    parts = [
        re.sub(r"\s+", " ", tag.replace("_", " ").strip())
        for tag in tags.split(",")
    ]
    return ", ".join(part for part in parts if part)


def build_prompt(tags: str) -> str:
    """tags → TIPO 官方 prompt（`target: <|long|> <|tag_to_long|>` + `tag:` 行）。

    字符级契约：测试逐字锁住这个形状——改格式等于换模型行为，必须同步改测试与文档。
    """
    return _PROMPT_TEMPLATE.format(tags=_clean_tags(tags))


def parse_long(text: str) -> str:
    """从 TIPO 输出里取 `long:` 那一行（官方 `TYPE_MAP["long"]="generated"` 同口径）。

    输入是「prompt + 续写」整串（官方 `generate` 返回的就是这个形状）。
    取不到 / `<|empty|>` / 空 ⇒ 返回空串（调用方回退机械拼装）。
    """
    body = (text or "").replace("<s>", " ").replace("</s>", " ")
    match = re.search(r"(?:^|\n)long:\s*(.*?)(?=\n[a-z_]+:|\Z)", body, re.S)
    if not match:
        return ""
    value = re.sub(r"\s+", " ", match.group(1)).strip()
    return "" if value == "<|empty|>" else value


def generate_caption(
    tags: str,
    *,
    model_dir: str | Path | None = None,
    max_new_tokens: int = _DEFAULT_MAX_NEW_TOKENS,
) -> str:
    """TIPO 推理：Danbooru tags → 扩展自然语 caption（本地推理，零拦截）。

    标签即事实清单（WD14/PixAI 已从图像提取）——TIPO 只做词形转换与扩写。
    模型缺失 / 依赖缺失 / 推理异常 / 输出不可解析 ⇒ 一律返回空串（调用方降级到确定性拼装）。

    ⚠ `use_cache=True` 是**刻意覆盖** config 的 `use_cache=false`：那是训练期设置，
    推理关 KV cache 会让每 token 全量重算（实测 512→60 s，开 cache 后 256→17 s，输出质量无差）。
    """
    d = tipo_model_dir(model_dir)
    if not tipo_model_available(d):
        return ""
    clean = _clean_tags(tags)
    if not clean:
        return ""
    try:
        tokenizer, model = _load_tipo(d)
        inputs = tokenizer(
            _PROMPT_TEMPLATE.format(tags=clean),
            return_tensors="pt", truncation=True, max_length=_MAX_INPUT_TOKENS)
        with _inference_context():
            outputs = model.generate(
                **inputs,
                max_new_tokens=max_new_tokens,
                do_sample=True,
                temperature=0.35,
                top_p=0.95,
                top_k=60,
                repetition_penalty=1.17,
                use_cache=True,
                pad_token_id=getattr(tokenizer, "pad_token_id", None)
                or getattr(tokenizer, "eos_token_id", None),
            )
        return parse_long(tokenizer.decode(outputs[0], skip_special_tokens=False))
    except ImportError:
        return ""
    except Exception:  # noqa: BLE001 推理失败不阻断出图
        return ""


def _inference_context():
    """torch 可用时用 inference_mode（省显存/去梯度），否则空上下文。"""
    try:
        import torch

        return torch.inference_mode()
    except ImportError:
        import contextlib

        return contextlib.nullcontext()


def _norm(text: str) -> str:
    """词形归一：小写、下划线/连字符→空格、去括号限定、去标点、压空白。"""
    body = text.lower().replace("_", " ").replace("-", " ")
    body = re.sub(r"\(.*?\)", " ", body)
    body = re.sub(r"[^a-z0-9 ]+", " ", body)
    return re.sub(r"\s+", " ", body).strip()


def _phrase_in(phrase: str, haystack: str) -> bool:
    """`phrase` 是否作为整词出现在已归一化的 `haystack` 里（容忍单复数）。"""
    target = _norm(phrase)
    if not target:
        return True
    variants = {target}
    if target.endswith("s"):
        variants.add(target[:-1])
    else:
        variants.add(target + "s")
    return any(
        re.search(rf"(?<![a-z0-9]){re.escape(v)}(?![a-z0-9])", haystack)
        for v in variants
    )


def object_coverage(text: str, objects: object) -> float:
    """TIPO 文本覆盖了多少物体短语（0..1）。`objects` 为空 ⇒ 1.0（无从丢）。

    ⚠ 第 129 刀起这是**度量**，不是闸：实测真实资产覆盖率 0.00–0.09，用它当闸会让 TIPO
    永不生效；它的用途是判读「TIPO 能不能喂 GBC」（结论：不能，GBC 要逐字落词）。
    """
    wanted = [str(item).strip() for item in objects] if isinstance(objects, (list, tuple)) else []
    wanted = [item for item in wanted if item]
    if not wanted:
        return 1.0
    haystack = _norm(text)
    if not haystack:
        return 0.0
    hit = sum(1 for item in wanted if _phrase_in(item, haystack))
    return hit / len(wanted)


def _tag_list(tags: object) -> list[str]:
    if isinstance(tags, str):
        return [item.strip() for item in tags.split(",") if item.strip()]
    if isinstance(tags, (list, tuple)):
        return [str(item).strip() for item in tags if str(item).strip()]
    return []


def _violations(text: str, tags: list[str]) -> list[str]:
    """第 99 刀那套输出闸（手持物/画面文字/泳装款型）。闸不可用 ⇒ 视为违规（fail-closed）。"""
    try:
        from app.services import moss_layout

        return moss_layout.find_violations({"caption": text}, tags)
    except Exception:  # noqa: BLE001 宁可回退机械拼装，也不赌生成结果
        return ["输出闸不可用"]


def fallback_caption(
    tags: object,
    *,
    objects: object = None,
    mechanical: str = "",
    model_dir: str | Path | None = None,
) -> tuple[str, str]:
    """**GBC 没产出时**的兜底文段 → `(text, source)`，source ∈ `tipo` / `mechanical`。

    口径（2026-11-16 用户定案）：
    - 主路径**不用**它——WD14/PixAI + GBC 正常出图时，种子描述仍是标签机械拼装；
    - 只有 GBC 被驳回 / 没生成，才走这条：**纯凭标签写一段文段，不做构图分析**
      （没有实体框，也就不存在"落词"要求，所以这里**不校验覆盖率**）；
    - 仍保留第 99 刀那套违规闸（手持物/画面文字/泳装款型）：文段要能当交付物给人看，
      不能凭空写剑或标题；不过闸就退回机械清单。

    `objects` 已不参与判据，保留参数只为兼容旧调用方。
    """
    tag_list = _tag_list(tags)
    if tag_list:
        text = generate_caption(",".join(tag_list), model_dir=model_dir)
        if text.strip() and not _violations(text, tag_list):
            return text, "tipo"
    return mechanical, "mechanical"


def caption_with_fallback(
    tags: str,
    *,
    llm_caption: str = "",
    model_dir: str | Path | None = None,
) -> str:
    """通用 caption 三层兜底（第 127 刀骨架）：LLM 编写 → TIPO → 空串（调用方接拼装）。

    ⚠ GBC 链**不要**用这个（第一层在 GBC 禁用），用 `seed_caption_with_source`。
    """
    if llm_caption.strip():
        return llm_caption
    tipo_out = generate_caption(tags, model_dir=model_dir)
    return tipo_out if tipo_out.strip() else ""
