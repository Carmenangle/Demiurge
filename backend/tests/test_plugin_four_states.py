"""插件四态在核心侧的行为契约（enabled / disabled / failed / incompatible）。

## 为什么这组测试必须有

四态若没有对应行为就只是标签。这里对每个态钉住同一件事：
**核心的每个对外面是否都按它收缩了**。

| 面 | 语义 |
|---|---|
| `/plugins` | **状态表**：四态都要列出（用户要能看到"它为什么不可用"） |
| `/views` `/panels` `/providers` | **贡献点**：只有 `enabled` 才有 |

真实缺陷背景（2026-12-01 用户实锤）：禁用插件后侧栏入口仍挂着。
根因是前端导航只在启动时注入一次、从不撤销。后端本身是对的，
但"后端对"必须被测试钉住，否则回归时没人发现。

## 隔离

每个用例用独立临时 `DATA_DIR`，不碰真实插件目录。
"""
from __future__ import annotations

import json

import pytest

from app import plugin_runtime as rt


def _manifest(pid: str, *, api_version: int = 1, with_panels: bool = True) -> dict:
    view: dict = {
        "kind": "view",
        "view_key": f"{pid}.panel",
        "entry": f"{pid}.panel",
        "nav": {"section": pid, "label": "测试入口", "order": 70},
    }
    if with_panels:
        view["panels"] = [
            {"id": "main", "title": "测试面板", "widgets": [{"type": "hint", "text": "x"}]}
        ]
    return {
        "id": pid,
        "label": f"测试插件 {pid}",
        "version": "0.1.0",
        "api_version": api_version,
        "permissions": [f"view:{pid}.panel", f"provider:{pid}"],
        "contributions": [
            view,
            {
                "kind": "provider_endpoint",
                "id": pid,
                "base_url": "http://127.0.0.1:9/v1",
                "auth": "user_state",
                "models_ref": "app.builtin_plugins.demo_provider:list_models",
                "health_ref": "app.builtin_plugins.demo_provider:health",
            },
        ],
    }


@pytest.fixture()
def env(tmp_path, monkeypatch):
    """隔离的插件目录；返回写入工具。"""
    root = tmp_path / "plugins"
    root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(rt, "DATA_DIR", tmp_path)
    rt.reset_for_tests()

    def write(pid: str, manifest: dict | None = None, *, raw: str | None = None) -> None:
        target = root / pid
        target.mkdir(parents=True, exist_ok=True)
        if raw is not None:
            (target / "plugin.json").write_text(raw, encoding="utf-8")
        elif manifest is not None:
            (target / "plugin.json").write_text(
                json.dumps(manifest, ensure_ascii=False), encoding="utf-8"
            )

    write.root = root  # type: ignore[attr-defined]
    yield write
    rt.reset_for_tests()


def _faces(pid: str) -> dict[str, bool]:
    return {
        "plugins": any(row["id"] == pid for row in rt.list_plugins()),
        "views": any(row["plugin_id"] == pid for row in rt.plugin_views()),
        "panels": any(row["plugin_id"] == pid for row in rt.plugin_panels(with_data=False)),
        "providers": any(row["plugin_id"] == pid for row in rt.plugin_providers()),
    }


def _state_of(pid: str) -> tuple[str, str]:
    row = next(r for r in rt.list_plugins() if r["id"] == pid)
    return row["state"], row.get("reason") or ""


# ── enabled ───────────────────────────────────────────────────────────────

def test_enabled的插件四个面全可见(env):
    env("alpha", _manifest("alpha"))
    rt.load_all()

    assert _state_of("alpha")[0] == rt.STATE_ENABLED
    faces = _faces("alpha")
    assert all(faces.values()), faces


# ── disabled ──────────────────────────────────────────────────────────────

def test_disabled只保留状态表并摘除全部贡献点(env):
    env("beta", _manifest("beta"))
    (env.root / "disabled.json").write_text(json.dumps({"disabled": ["beta"]}), encoding="utf-8")
    rt.load_all()

    state, reason = _state_of("beta")
    assert state == rt.STATE_DISABLED
    assert "禁用" in reason
    faces = _faces("beta")
    # 状态表仍要能看到它（否则用户不知道为什么入口没了）
    assert faces["plugins"] is True
    # 但贡献点必须全部消失——这是"禁用等于没装"的实质
    assert faces["views"] is False
    assert faces["panels"] is False
    assert faces["providers"] is False


def test_禁用后重新启用贡献点全部恢复(env):
    env("beta", _manifest("beta"))
    (env.root / "disabled.json").write_text(json.dumps({"disabled": ["beta"]}), encoding="utf-8")
    rt.load_all()
    assert not any(v for k, v in _faces("beta").items() if k != "plugins")

    rt.set_enabled("beta", True)

    assert _state_of("beta")[0] == rt.STATE_ENABLED
    assert all(_faces("beta").values())


# ── failed ────────────────────────────────────────────────────────────────

def test_解析失败进failed且贡献点为空(env):
    env("gamma", raw="{ 这不是合法 JSON")
    rt.load_all()

    state, reason = _state_of("gamma")
    assert state == rt.STATE_FAILED
    assert "解析" in reason  # 给用户看的原因必须是真的原因
    faces = _faces("gamma")
    assert faces["plugins"] is True
    assert not any(v for k, v in faces.items() if k != "plugins")


def test_缺必填字段也进failed(env):
    """`provider_endpoint` 缺 `models_ref` 时不能"半注册"——要么全登记要么不进。"""
    broken = _manifest("eps")
    broken["contributions"][1].pop("models_ref")
    env("eps", broken)
    rt.load_all()

    state, reason = _state_of("eps")
    assert state == rt.STATE_FAILED
    assert "models_ref" in reason
    assert not any(v for k, v in _faces("eps").items() if k != "plugins")


# ── incompatible ──────────────────────────────────────────────────────────

def test_api_version不一致进incompatible(env):
    env("delta", _manifest("delta", api_version=99))
    rt.load_all()

    state, reason = _state_of("delta")
    assert state == rt.STATE_INCOMPATIBLE
    assert "api_version" in reason
    faces = _faces("delta")
    assert faces["plugins"] is True
    assert not any(v for k, v in faces.items() if k != "plugins")


# ── 四态互不干扰 ──────────────────────────────────────────────────────────

def test_一个坏插件不影响其它插件(env):
    env("alpha", _manifest("alpha"))
    env("gamma", raw="坏")
    env("delta", _manifest("delta", api_version=99))
    rt.load_all()

    assert _state_of("alpha")[0] == rt.STATE_ENABLED
    assert all(_faces("alpha").values())
    assert _state_of("gamma")[0] == rt.STATE_FAILED
    assert _state_of("delta")[0] == rt.STATE_INCOMPATIBLE


def test_装载报告如实统计四态(env):
    env("alpha", _manifest("alpha"))
    env("beta", _manifest("beta"))
    env("gamma", raw="坏")
    env("delta", _manifest("delta", api_version=99))
    (env.root / "disabled.json").write_text(json.dumps({"disabled": ["beta"]}), encoding="utf-8")

    report = rt.load_all()

    counts = report["counts"]
    assert counts["enabled"] >= 1   # alpha（内置插件也会计入）
    assert counts["disabled"] == 1
    assert counts["failed"] == 1
    assert counts["incompatible"] == 1
