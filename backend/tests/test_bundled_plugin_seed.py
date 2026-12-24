"""随包出厂插件的播种（2026-12-06：手机端独立运行账号池）。

为什么单独一条链：Android 上没有可执行的 python CLI，账号池这类"自带网关进程"的插件
在手机上只能跑在核心进程里，而进程内宿主**只对随包出厂的那一份**放行（红线收口，
见 `plugin_runtime` 的 `.bundled.json` 登记表）。播种错了不会报错、只会"界面里什么都没有"，
所以四条边界都钉死：

- 首次播种：代码进 `DATA_DIR/plugins/<id>`、登记表写下指纹、`is_bundled` 为真；
- 🔴 **不碰 `data/`**：号池凭据是用户数据，播种只动代码；
- 🔴 **不覆盖用户自装的那一份**（登记表里没有它 ⇒ 原样跳过），否则升级 APK 会把用户
  自己升级过的插件打回去；
- 幂等：指纹没变不重复写。
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from app import plugin_runtime as rt


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(rt, "DATA_DIR", tmp_path)
    rt.reset_for_tests()
    yield tmp_path
    rt.reset_for_tests()


def _manifest(plugin_id: str, version: str = "0.3.0") -> dict:
    return {
        "id": plugin_id,
        "label": f"出厂 {plugin_id}",
        "version": version,
        "api_version": rt.PLUGIN_API_VERSION,
        "permissions": [],
        "contributions": [],
    }


def _make_bundle(root: Path, plugin_id: str = "freepool", version: str = "0.3.0") -> Path:
    bundle = root / "bundle" / plugin_id
    (bundle / "adapters").mkdir(parents=True, exist_ok=True)
    (bundle / "plugin.json").write_text(
        json.dumps(_manifest(plugin_id, version), ensure_ascii=False), encoding="utf-8")
    (bundle / "serve.py").write_text("VERSION = %r\n" % version, encoding="utf-8")
    (bundle / "adapters" / "__init__.py").write_text("", encoding="utf-8")
    # 出厂包里**不该**带用户数据；即便带了，播种也必须跳过
    (bundle / "data").mkdir(parents=True, exist_ok=True)
    (bundle / "data" / "state.json").write_text('{"accounts": ["bundle"]}', encoding="utf-8")
    return bundle


@pytest.fixture()
def bundle_env(env, monkeypatch):
    bundle = _make_bundle(env)
    monkeypatch.setattr(rt, "bundled_source_dir", lambda: bundle.parent)
    return bundle


def test_首次播种写代码与登记表(bundle_env, env):
    seeded = rt.seed_bundled_plugins()

    assert seeded == ["freepool"]
    target = env / "plugins" / "freepool"
    assert (target / "serve.py").is_file()
    assert (target / "adapters" / "__init__.py").is_file()
    assert rt.is_bundled("freepool") is True
    registry = rt.read_bundled_registry()
    assert registry["freepool"]["version"] == "0.3.0"
    assert len(registry["freepool"]["fingerprint"]) == 64


def test_播种不复制出厂包里的data(bundle_env, env):
    rt.seed_bundled_plugins()

    assert not (env / "plugins" / "freepool" / "data").exists()


def test_播种不覆盖用户自装的那一份(bundle_env, env):
    user_dir = env / "plugins" / "freepool"
    user_dir.mkdir(parents=True)
    (user_dir / "plugin.json").write_text(
        json.dumps(_manifest("freepool", "9.9.9")), encoding="utf-8")
    (user_dir / "serve.py").write_text("VERSION = 'user'\n", encoding="utf-8")

    seeded = rt.seed_bundled_plugins()

    assert seeded == []
    assert "9.9.9" in (user_dir / "plugin.json").read_text(encoding="utf-8")
    assert (user_dir / "serve.py").read_text(encoding="utf-8") == "VERSION = 'user'\n"
    # 用户自装的那一份**不登记**，因此拿不到进程内宿主的放行
    assert rt.is_bundled("freepool") is False


def test_再播种保留号池数据并更新代码(bundle_env, env, monkeypatch):
    rt.seed_bundled_plugins()
    target = env / "plugins" / "freepool"
    (target / "data").mkdir(parents=True)
    (target / "data" / "state.json").write_text('{"accounts": ["mine"]}', encoding="utf-8")

    # 出厂包换版：指纹变了 ⇒ 重播，但 data/ 一个字节都不能动
    monkeypatch.setattr(rt, "bundled_source_dir", lambda: _make_bundle(env, version="0.4.0").parent)
    seeded = rt.seed_bundled_plugins()

    assert seeded == ["freepool"]
    assert "0.4.0" in (target / "serve.py").read_text(encoding="utf-8")
    assert (target / "data" / "state.json").read_text(encoding="utf-8") == '{"accounts": ["mine"]}'
    assert rt.read_bundled_registry()["freepool"]["version"] == "0.4.0"


def test_指纹未变时不重复播种(bundle_env):
    assert rt.seed_bundled_plugins() == ["freepool"]
    assert rt.seed_bundled_plugins() == []


def test_坏manifest只跳过不抛(env, monkeypatch):
    bundle = env / "bundle"
    broken = bundle / "broken"
    broken.mkdir(parents=True)
    (broken / "plugin.json").write_text("{ not json", encoding="utf-8")
    monkeypatch.setattr(rt, "bundled_source_dir", lambda: bundle)

    assert rt.seed_bundled_plugins() == []
    assert not (env / "plugins" / "broken").exists()


def test_登记表不干扰插件扫描(bundle_env, env):
    """`.bundled.json` 是 `plugins/` 下的一个文件，装载器只扫子目录，不能把它当插件。"""
    rt.seed_bundled_plugins()

    rt.load_all()
    ids = {item["id"] for item in rt.list_plugins()}

    assert "freepool" in ids
    assert not any(name.startswith(".bundled") for name in ids)
