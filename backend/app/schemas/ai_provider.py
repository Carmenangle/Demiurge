from pydantic import BaseModel, Field


class AIProviderCreate(BaseModel):
    name: str
    base_url: str
    api_key: str = ""
    provider_type: str = "openai_compatible"
    default_model: str = ""
    enabled: bool = True
    models: list[str] = Field(default_factory=list)


class AIProviderUpdate(BaseModel):
    name: str
    base_url: str
    api_key: str = ""
    provider_type: str = "openai_compatible"
    default_model: str = ""
    enabled: bool = True
    models: list[str] = Field(default_factory=list)


class AIProviderPublic(BaseModel):
    id: str
    name: str
    base_url: str
    provider_type: str
    default_model: str = ""
    enabled: bool = True
    models: list[str] = Field(default_factory=list)


class DiscoverModelsRequest(BaseModel):
    base_url: str
    api_key: str = ""


class DiscoverModelsResponse(BaseModel):
    ok: bool
    models: list[str] = Field(default_factory=list)
    source: str = ""
    error: str = ""
    # 模型名 → 能力（Ollama `/api/tags`）。空表＝能力未知，消费端不得据此筛掉任何模型。
    capabilities: dict[str, list[str]] = Field(default_factory=dict)
    # 模型名 → 类别（2026-12-01）。上游若有明确的类别元数据
    # （OpenRouter 的 `output_modalities`、中转站的 `type`/`tags`）就在这里带出来；
    # 空表表示上游没给，前端退回按名字推断。
    kinds: dict[str, str] = Field(default_factory=dict)
    # 模型 id → **显示名**（2026-12-03 用户报障，2026-12-04 补上）。
    #
    # 🔴 这两个字段曾经**在服务层算出来了、却在这里被整个丢掉**：
    # `discover_models` 返回的 dict 里有 `labels`/`channels`，
    # 但路由是 `response_model=DiscoverModelsResponse` +
    # `model_validate(result)` —— pydantic 默认**丢弃未声明的字段**，
    # 于是前端永远收不到显示名，只能把 `dfmodel` 这种内部代号直接显示出来。
    #
    # 这就是用户反复报「名字还是代号」却怎么改都不生效的真正原因：
    # 修的是产出口，漏的是这条**静默截断的管道**。
    #
    # **新增字段时，服务层和数据模型必须一起改。**
    labels: dict[str, str] = Field(default_factory=dict)
    # 模型 id → 渠道归属（号池网关才会给）。仅用于分组展示，
    # 发给上游的永远只有 `models` 里的原始 id。
    channels: dict[str, str] = Field(default_factory=dict)


class ManualModelCreate(BaseModel):
    model_name: str