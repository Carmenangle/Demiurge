"""同步进来的新号必须**立刻可用**（2026-12-04 用户报「trae 少了个账号」）。

## 用户原话

> 关于同步账号，trae 少了个账号

排查结论：**同步功能没坏**，是那次同步之后才登录的新号
（凭据库 mtime 比号池晚 7 秒）。重新同步后 7 个号全到位。

## 但顺手挖出一个真缺陷

同步只搬**凭据**（凭据库是唯一有 token 的地方），不搬**模型目录** ——
模型目录是本端向上游逐个账号拉出来的。于是新号同步进来后是「0 个模型」。

危害不只是显示难看：`pool.candidates()` 只挑**持有该模型**的号，
**没有模型目录的号永远不会被路由到**。用户看到"号在里面"，实际用不上，
表现和"同步失败"几乎一样。

🩹 修法：同渠道已有账号的目录直接沿用（同一上游网关，可用模型集合相同）。
拉不到就仍是空表，等用户点「刷新模型」——**不假装有模型**。

## 这批测试钉住

1. 新号入池时继承同渠道已有的模型目录；
2. 该渠道一个目录都没有时，不虚构模型（保持空表）；
3. 继承的是**真实发现过**的并集（`models ∪ discovered`），不是某一条的。
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import pool  # noqa: E402
import serve  # noqa: E402


def _store(tmp_path: Path) -> serve.Store:
    target = tmp_path / "state.json"
    target.write_text("{}", encoding="utf-8")
    return serve.Store(target)


def _account(channel: str, name: str, *, models=None, discovered=None):
    return pool.from_dict([{
        "id": f"{channel}-{name}", "channel": channel, "name": name,
        "base_url": "", "api_key": "K",
        "models": models or [], "discovered": discovered or [],
        "disabled_models": [],
        "credential_kind": "bearer",
        "credential_meta": {"access_token": "T"},
    }])[0]


def test_新号继承同渠道已有模型目录(tmp_path, monkeypatch):
    """🔴 没有模型目录 ⇒ 永远不会被路由到 ⇒ 等于没同步进来。"""
    store = _store(tmp_path)
    store.accounts.append(_account(
        "trae", "old", models=["m1", "m2"], discovered=["m3"]))
    monkeypatch.setattr(serve, "STORE", store, raising=False)

    hint = serve._channel_models_hint("trae")
    assert hint == ["m1", "m2", "m3"], f"没取到同渠道已有目录：{hint}"


def test_该渠道没有目录时不虚构(tmp_path, monkeypatch):
    """一个号都没有目录时返回空表 —— 不能编一个模型出来。"""
    store = _store(tmp_path)
    store.accounts.append(_account("trae", "old"))
    monkeypatch.setattr(serve, "STORE", store, raising=False)

    assert serve._channel_models_hint("trae") == []


def test_不跨渠道继承(tmp_path, monkeypatch):
    """trae 的模型不能补给 qoder —— 那是两个不同的上游。"""
    store = _store(tmp_path)
    store.accounts.append(_account("trae", "t", models=["trae-model"]))
    store.accounts.append(_account("qoder", "q", models=["qoder-model"]))
    monkeypatch.setattr(serve, "STORE", store, raising=False)

    assert serve._channel_models_hint("trae") == ["trae-model"]
    assert serve._channel_models_hint("qoder") == ["qoder-model"]


def test_继承的是并集且去重(tmp_path, monkeypatch):
    """多个号有不同目录时取并集；同一个模型不重复。"""
    store = _store(tmp_path)
    store.accounts.append(_account(
        "trae", "a", models=["m1"], discovered=["m2"]))
    store.accounts.append(_account(
        "trae", "b", models=["m2"], discovered=["m3"]))
    monkeypatch.setattr(serve, "STORE", store, raising=False)

    assert serve._channel_models_hint("trae") == ["m1", "m2", "m3"]


def test_空字符串模型名被过滤(tmp_path, monkeypatch):
    """脏数据（空串/空白）不能进目录 —— 否则会出现在模型列表里。"""
    store = _store(tmp_path)
    store.accounts.append(_account(
        "trae", "a", models=["m1", "", "   "], discovered=None))
    monkeypatch.setattr(serve, "STORE", store, raising=False)

    assert serve._channel_models_hint("trae") == ["m1"]
