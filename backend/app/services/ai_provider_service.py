from datetime import datetime, timezone
from urllib.parse import urljoin
from uuid import uuid4

import requests

from app.db import get_connection
from app.schemas.ai_provider import AIProviderCreate, AIProviderPublic, AIProviderUpdate


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _normalized_base(base_url: str) -> str:
    """去掉调用后缀、补尾斜杠：模型列表与能力表共用同一套地址归一。"""
    normalized = base_url.rstrip("/")
    for suffix in (
        "/chat/completions", "/images/generations", "/images/edits",
        "/video/generations", "/videos/generations", "/embeddings",
    ):
        if normalized.lower().endswith(suffix):
            normalized = normalized[:-len(suffix)].rstrip("/")
            break
    return normalized + "/"


def candidate_model_urls(base_url: str) -> list[str]:
    normalized = _normalized_base(base_url)
    if normalized.rstrip("/").endswith("/v1"):
        return [urljoin(normalized, "models")]
    return list(dict.fromkeys([
        urljoin(normalized, "v1/models"),
        urljoin(normalized, "models"),
    ]))


def ollama_tags_url(base_url: str) -> str:
    """Ollama 原生 `/api/tags` 地址：与 OpenAI 兼容层同源，剥掉末尾的 `v1`。

    保留路径前缀（`https://host/ollama/v1` ⇒ `https://host/ollama/api/tags`），
    反代下的 Ollama 才探得到。
    """
    base = _normalized_base(base_url)
    if base.rstrip("/").endswith("/v1"):
        base = base.rstrip("/")[:-len("v1")]
    return urljoin(base, "api/tags")


def ollama_capabilities(base_url: str, headers: dict[str, str]) -> dict[str, list[str]]:
    """模型名 → 能力列表（`completion` / `vision` / `embedding` …）。

    `/api/tags` 一次请求就带 `capabilities`，不必逐个 `/api/show`。非 Ollama 服务
    探不到就返回空表——**能力未知一律按「不筛」处理**，云端 provider 的列表不受影响。
    """
    try:
        response = requests.get(ollama_tags_url(base_url), headers=headers, timeout=5)
        if not response.ok:
            return {}
        payload = response.json()
    except (requests.RequestException, ValueError):
        return {}
    items = payload.get("models") if isinstance(payload, dict) else None
    if not isinstance(items, list):
        return {}
    capabilities: dict[str, list[str]] = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or item.get("model") or "")
        raw = item.get("capabilities")
        if name and isinstance(raw, list):
            capabilities[name] = [str(cap) for cap in raw if isinstance(cap, str)]
    return capabilities


def discover_models(base_url: str, api_key: str = "") -> dict[str, object]:
    headers = {}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    last_error = ""
    for url in candidate_model_urls(base_url):
        try:
            response = requests.get(url, headers=headers, timeout=10)
            if not response.ok:
                last_error = f"{url} returned {response.status_code}"
                continue
            payload = response.json()
            data = payload.get("data", payload if isinstance(payload, list) else [])
            models = []
            #: 模型 id → 类别（2026-12-01）。上游常带类别元数据
            #: （OpenRouter 的 `architecture.output_modalities` /
            #: `type` / 中文描述里的「图像生成」），早先只取 id 全丢了，
            #: 前端只能靠名字猜 —— 猜错就是用户报的
            #: 「nano-banana-pro 明明是生图却标成对话」。
            kinds: dict[str, str] = {}
            #: 模型 id → 显示名（2026-12-03 用户报障）。
            #:
            #: 号池类网关的 `id` 是**内部代号**（`smodel` / `dfmodel` /
            #: `qmodel_38max`），只有 `name`/`label` 才是厂家真名
            #: （`Sonus` / `DeepSeek-Flash`）。早先这里只取 `id`，
            #: 于是界面上全是代号（用户截图：一堆 `auto`/`ultimate`/`smodel`，
            #: 他明明只勾了 DeepSeek-Flash）。
            #:
            #: 🔴 **`id` 永远不变**：那是发给上游的键，换成显示名会全部 404。
            labels: dict[str, str] = {}
            #: 模型 id → 渠道归属（号池网关才会给）。
            channels: dict[str, str] = {}
            for item in data:
                if isinstance(item, str):
                    models.append(item)
                elif isinstance(item, dict) and item.get("id"):
                    model_id = str(item["id"])
                    models.append(model_id)
                    kind = kind_from_upstream(item)
                    if kind:
                        kinds[model_id] = kind
                    # 显示名：`name`（OpenAI/Ollama 风格）→ `label`（自定义网关）。
                    # 与 id 相同时不记，省得前端多一层判断。
                    for key in ("name", "label", "display_name"):
                        raw_label = item.get(key)
                        if isinstance(raw_label, str) and raw_label.strip():
                            label = raw_label.strip()
                            if label != model_id:
                                labels[model_id] = label
                            break
                    raw_channel = item.get("channel")
                    if isinstance(raw_channel, str) and raw_channel.strip():
                        channels[model_id] = raw_channel.strip()
            return {
                "ok": True, "models": models, "source": url, "error": "",
                "capabilities": ollama_capabilities(base_url, headers),
                "kinds": kinds,
                # 这两个是**补充信息**：老前端不认识就忽略，不影响原有行为。
                "labels": labels,
                "channels": channels,
            }
        except requests.RequestException as exc:
            last_error = str(exc)
        except ValueError as exc:
            last_error = f"invalid json: {exc}"

    return {"ok": False, "models": [], "source": "", "error": last_error or "model discovery failed"}


def kind_from_upstream(item: dict[str, object]) -> str:
    """从上游模型条目里读出类别（读不到返回空串，交给名字推断）。

    只认**明确的**元数据，不猜。各家字段名不同，这里按"先具体后笼统"试：

    1. `architecture.output_modalities`（OpenRouter）—— 出现在里面有
       `image` / `video` / `audio` 就说明能产出那种媒体；
    2. `type` / `model_type` / `category`（部分中转站直接给）；
    3. `tags` / `categories` 数组里找 `Drawing` / `Image` 这类词。
    """
    if not isinstance(item, dict):
        return ""

    # 1) OpenRouter 风格的多模态输出
    architecture = item.get("architecture")
    if isinstance(architecture, dict):
        outputs = architecture.get("output_modalities")
        if isinstance(outputs, list):
            lowered = {str(one).lower() for one in outputs}
            if "video" in lowered:
                return "video"
            if "audio" in lowered:
                return "audio"
            if "image" in lowered:
                return "image"

    # 2) 直接给的类别字段
    for key in ("type", "model_type", "category", "modality"):
        value = item.get(key)
        if isinstance(value, str) and value.strip():
            mapped = _map_kind_word(value)
            if mapped:
                return mapped

    # 3) 标签数组
    #
    # 🔴 不能"逐个标签先命中先返回"：`["image", "video"]` 会先命中 image，
    # 但一个能出视频的模型显然该算视频。所以**先收集所有词，再统一按优先级判** ——
    # 与 `_map_kind_word` 内部的顺序规则一致。
    words: list[str] = []
    for key in ("tags", "categories", "capabilities"):
        values = item.get(key)
        if isinstance(values, list):
            words.extend(str(one) for one in values)
    for word in words:
        mapped = _map_kind_word(word)
        if mapped == "video":
            return "video"
    for word in words:
        mapped = _map_kind_word(word)
        if mapped in ("audio", "embedding"):
            return mapped
    for word in words:
        mapped = _map_kind_word(word)
        if mapped:
            return mapped
    return ""


def _map_kind_word(raw: str) -> str:
    """把上游的类别词映射到我们的五类；认不出返回空串。"""
    text = raw.strip().lower()
    if not text:
        return ""
    # 🔴 顺序同前端：具体的先判（`image-to-video` 是视频不是生图）。
    if any(word in text for word in ("video", "视频", "影片")):
        return "video"
    if any(word in text for word in ("audio", "music", "speech", "tts", "音频", "音乐", "语音")):
        return "audio"
    if any(word in text for word in ("embedding", "embed", "向量")):
        return "embedding"
    if any(word in text for word in ("drawing", "image", "生图", "图像", "绘画", "text-to-image")):
        return "image"
    if any(word in text for word in ("presentation", "slide", "ppt", "幻灯片")):
        return "ppt"
    if any(word in text for word in ("vision", "visual", "视觉")):
        return "vision"
    if any(word in text for word in ("chat", "conversation", "text", "对话", "文本")):
        return "chat"
    return ""


def row_to_provider(row, models: list[str]) -> AIProviderPublic:
    return AIProviderPublic(
        id=row["id"],
        name=row["name"],
        base_url=row["base_url"],
        provider_type=row["provider_type"],
        default_model=row["default_model"],
        enabled=bool(row["enabled"]),
        models=models,
    )


def get_provider_models(provider_id: str) -> list[str]:
    with get_connection() as connection:
        rows = connection.execute(
            "select model_name from ai_provider_models where provider_id = ? order by model_name",
            (provider_id,),
        ).fetchall()
    return [row["model_name"] for row in rows]


def list_providers() -> list[AIProviderPublic]:
    with get_connection() as connection:
        rows = connection.execute("select * from ai_providers order by created_at desc").fetchall()
    return [row_to_provider(row, get_provider_models(row["id"])) for row in rows]


def get_provider(provider_id: str) -> AIProviderPublic | None:
    with get_connection() as connection:
        row = connection.execute("select * from ai_providers where id = ?", (provider_id,)).fetchone()
    if row is None:
        return None
    return row_to_provider(row, get_provider_models(provider_id))


def replace_models(provider_id: str, models: list[str], source: str) -> None:
    created_at = now_iso()
    with get_connection() as connection:
        connection.execute("delete from ai_provider_models where provider_id = ? and source = ?", (provider_id, source))
        for model in models:
            if model.strip():
                connection.execute(
                    """
                    insert or ignore into ai_provider_models (id, provider_id, model_name, source, supports_image, created_at)
                    values (?, ?, ?, ?, null, ?)
                    """,
                    (str(uuid4()), provider_id, model.strip(), source, created_at),
                )


def create_provider(payload: AIProviderCreate) -> AIProviderPublic:
    provider_id = str(uuid4())
    created_at = now_iso()
    default_model = payload.default_model or (payload.models[0] if payload.models else "")
    with get_connection() as connection:
        connection.execute(
            """
            insert into ai_providers (id, name, provider_type, base_url, api_key, default_model, enabled, created_at, updated_at)
            values (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (provider_id, payload.name, payload.provider_type, payload.base_url, payload.api_key, default_model, int(payload.enabled), created_at, created_at),
        )
    replace_models(provider_id, payload.models, "discovered")
    provider = get_provider(provider_id)
    if provider is None:
        raise RuntimeError("provider create failed")
    return provider


def update_provider(provider_id: str, payload: AIProviderUpdate) -> AIProviderPublic | None:
    updated_at = now_iso()
    default_model = payload.default_model or (payload.models[0] if payload.models else "")
    with get_connection() as connection:
        cursor = connection.execute(
            """
            update ai_providers
            set name = ?, provider_type = ?, base_url = ?, api_key = ?, default_model = ?, enabled = ?, updated_at = ?
            where id = ?
            """,
            (payload.name, payload.provider_type, payload.base_url, payload.api_key, default_model, int(payload.enabled), updated_at, provider_id),
        )
        if cursor.rowcount == 0:
            return None
    replace_models(provider_id, payload.models, "discovered")
    return get_provider(provider_id)


def delete_provider(provider_id: str) -> bool:
    with get_connection() as connection:
        connection.execute("delete from ai_provider_models where provider_id = ?", (provider_id,))
        cursor = connection.execute("delete from ai_providers where id = ?", (provider_id,))
    return cursor.rowcount > 0


def add_manual_model(provider_id: str, model_name: str) -> bool:
    if get_provider(provider_id) is None:
        return False
    with get_connection() as connection:
        connection.execute(
            """
            insert or ignore into ai_provider_models (id, provider_id, model_name, source, supports_image, created_at)
            values (?, ?, ?, 'manual', null, ?)
            """,
            (str(uuid4()), provider_id, model_name.strip(), now_iso()),
        )
    return True
