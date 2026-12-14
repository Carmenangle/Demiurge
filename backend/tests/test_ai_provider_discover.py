"""模型发现的能力表（2026-11-19）。

用户实锤：嵌入槽选到了聊天模型 ⇒ Ollama `/v1/embeddings` 恒回 501，237 条语义索引
全批失败。根因是「读取本机模型」列的是全部已装模型，没有能力口径。这里钉住后端
**只透出能力、绝不代为筛选**：筛不筛、怎么筛由消费端决定，能力未知一律不筛。
"""
import pytest
import requests

from app.schemas.ai_provider import DiscoverModelsResponse
from app.services import ai_provider_service as svc


class _Response:
    def __init__(self, payload=None, ok=True):
        self._payload = payload
        self.ok = ok
        self.status_code = 200 if ok else 404

    def json(self):
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload


def _serve(monkeypatch, routes: dict[str, object]):
    """按 URL 尾巴派发的假 requests.get；未登记的路径一律 404。"""
    calls: list[str] = []

    def fake_get(url, **kwargs):
        calls.append(url)
        for suffix, payload in routes.items():
            if url.endswith(suffix):
                if isinstance(payload, Exception):
                    raise payload
                return _Response(payload)
        return _Response(ok=False)

    monkeypatch.setattr(svc.requests, "get", fake_get)
    return calls


_OLLAMA_TAGS = {"models": [
    {"name": "chat-model:latest", "capabilities": ["completion", "tools"]},
    {"name": "vision-model:3b", "capabilities": ["completion", "vision"]},
    {"name": "embed-model:latest", "capabilities": ["tools", "embedding"]},
]}
_OPENAI_MODELS = {"data": [
    {"id": "chat-model:latest"}, {"id": "vision-model:3b"}, {"id": "embed-model:latest"},
]}


@pytest.mark.parametrize(("base_url", "expected"), [
    ("http://localhost:11434/v1", "http://localhost:11434/api/tags"),
    ("http://localhost:11434/v1/", "http://localhost:11434/api/tags"),
    ("http://localhost:11434", "http://localhost:11434/api/tags"),
    ("http://localhost:11434/v1/embeddings", "http://localhost:11434/api/tags"),
    ("https://host.test/ollama/v1", "https://host.test/ollama/api/tags"),
])
def test_能力表地址剥掉v1且保留反代前缀(base_url, expected):
    assert svc.ollama_tags_url(base_url) == expected


def test_地址归一重构后模型列表候选不变():
    assert svc.candidate_model_urls("http://localhost:11434/v1") == [
        "http://localhost:11434/v1/models"]
    assert svc.candidate_model_urls("https://api.test") == [
        "https://api.test/v1/models", "https://api.test/models"]
    assert svc.candidate_model_urls("https://api.test/v1/chat/completions") == [
        "https://api.test/v1/models"]


def test_能力表随模型列表一起返回(monkeypatch):
    calls = _serve(monkeypatch, {"/v1/models": _OPENAI_MODELS, "/api/tags": _OLLAMA_TAGS})
    result = svc.discover_models("http://localhost:11434/v1", "ollama")

    assert result["ok"] is True
    assert result["models"] == ["chat-model:latest", "vision-model:3b", "embed-model:latest"]
    assert result["capabilities"]["embed-model:latest"] == ["tools", "embedding"]
    assert "completion" not in result["capabilities"]["embed-model:latest"]
    assert calls == ["http://localhost:11434/v1/models", "http://localhost:11434/api/tags"]


def test_非ollama服务探不到能力表时列表原样返回(monkeypatch):
    _serve(monkeypatch, {"/v1/models": {"data": [{"id": "gpt-test"}]}})
    result = svc.discover_models("https://api.test/v1", "secret")

    assert result["ok"] is True
    assert result["models"] == ["gpt-test"]
    assert result["capabilities"] == {}


def test_能力表请求异常不影响模型发现(monkeypatch):
    _serve(monkeypatch, {
        "/v1/models": _OPENAI_MODELS,
        "/api/tags": requests.ConnectionError("connection refused"),
    })
    result = svc.discover_models("http://localhost:11434/v1", "ollama")

    assert result["ok"] is True
    assert len(result["models"]) == 3
    assert result["capabilities"] == {}


def test_能力表坏json不影响模型发现(monkeypatch):
    _serve(monkeypatch, {"/v1/models": _OPENAI_MODELS, "/api/tags": ValueError("bad json")})
    result = svc.discover_models("http://localhost:11434/v1", "ollama")

    assert result["ok"] is True
    assert result["capabilities"] == {}


def test_能力表名字对不上时后端不丢任何模型(monkeypatch):
    _serve(monkeypatch, {
        "/v1/models": _OPENAI_MODELS,
        "/api/tags": {"models": [{"name": "别的名字:latest", "capabilities": ["embedding"]}]},
    })
    result = svc.discover_models("http://localhost:11434/v1", "ollama")

    assert result["models"] == ["chat-model:latest", "vision-model:3b", "embed-model:latest"]
    assert set(result["capabilities"]) == {"别的名字:latest"}


def test_能力表条目脏数据只跳过该条(monkeypatch):
    _serve(monkeypatch, {
        "/v1/models": _OPENAI_MODELS,
        "/api/tags": {"models": [
            "裸字符串",
            {"name": "", "capabilities": ["embedding"]},
            {"name": "无能力字段:latest"},
            {"name": "能力不是列表:latest", "capabilities": "embedding"},
            {"name": "embed-model:latest", "capabilities": ["embedding", 7]},
        ]},
    })
    result = svc.discover_models("http://localhost:11434/v1", "ollama")

    assert result["capabilities"] == {"embed-model:latest": ["embedding"]}


def test_模型列表本身失败时不探能力表(monkeypatch):
    calls = _serve(monkeypatch, {"/api/tags": _OLLAMA_TAGS})
    result = svc.discover_models("http://localhost:11434/v1", "ollama")

    assert result["ok"] is False
    assert result["models"] == []
    assert not any(url.endswith("/api/tags") for url in calls)


def test_响应模型缺能力字段时默认空表():
    parsed = DiscoverModelsResponse.model_validate({"ok": True, "models": ["m"], "source": "s"})
    assert parsed.capabilities == {}