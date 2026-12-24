"""代理模式：用户显式选择 direct / system / proxy，默认直连（2026-12-06）。

## 用户定案

> 不是改成代理优先，代理不通时自动回退直连，而是判断用户用的是不是代理，
> 是代理就用代理，不是就是直连……默认直连

所以这里测的是**确定性**：选了什么就走什么，不猜、不自动探测、不偷偷回退。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import buddy_sender  # noqa: E402


def test_默认直连即使系统有代理():
    """没配置时默认 direct：系统代理开着也不走。"""
    with mock.patch.dict(os.environ, {"FREEPOOL_PROXY_MODE": ""}), \
         mock.patch.object(buddy_sender, "_config_path",
                           return_value=Path("Z:/__none__/proxy.json")):
        assert buddy_sender.load_proxy_config()["mode"] == "direct"
        assert buddy_sender._upstream_proxy("direct") == ""


def test_继承全局才用系统代理():
    """选 system 时去读系统代理（用 mock 固定，免得依赖机器实际设置）。"""
    import requests

    with mock.patch.object(requests.utils, "getproxies",
                           return_value={"https": "http://sys-proxy:7890"}), \
         mock.patch.object(buddy_sender, "load_proxy_config",
                           return_value={"mode": "system", "url": ""}):
        assert buddy_sender._upstream_proxy("system") == "http://sys-proxy:7890"


def test_指定代理用填的地址():
    with mock.patch.dict(os.environ, {"FREEPOOL_PROXY_MODE": ""}), \
         mock.patch.object(buddy_sender, "_config_path",
                           return_value=Path("Z:/__none__/proxy.json")), \
         mock.patch.object(buddy_sender, "load_proxy_config",
                           return_value={"mode": "proxy", "url": "http://10.0.0.1:3128"}):
        assert buddy_sender._upstream_proxy("proxy") == "http://10.0.0.1:3128"


def test_三种模式名固定():
    assert buddy_sender.PROXY_MODES == ("direct", "system", "proxy")
    assert buddy_sender.MODE_LABELS["direct"] == "直连"
    assert buddy_sender.MODE_LABELS["system"] == "继承全局"
    assert buddy_sender.MODE_LABELS["proxy"] == "指定代理"


def test_非法模式一律按直连():
    """配置坏了也不能意外走代理（宁可偏保守）。"""
    with mock.patch.dict(os.environ, {"FREEPOOL_PROXY_MODE": "bogus"}), \
         mock.patch.object(buddy_sender, "_config_path",
                           return_value=Path("Z:/__none__/proxy.json")):
        assert buddy_sender.load_proxy_config()["mode"] == "direct"


def test_不再隐式trust_env():
    """源码里不许出现 `trust_env = True`（否则 direct 也会被系统代理劫持）。"""
    source = Path(__file__).resolve().parent / "buddy_sender.py"
    offenders = [
        number for number, line in enumerate(
            source.read_text(encoding="utf-8").splitlines(), 1)
        if not line.strip().startswith("#") and line.strip() == "session.trust_env = True"
    ]
    assert not offenders, f"这些行又把 trust_env 打开了：{offenders}"


if __name__ == "__main__":
    failures = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"PASS {name}")
            except AssertionError as exc:
                failures += 1
                print(f"FAIL {name}: {exc}")
    print()
    print("全部通过" if not failures else f"{failures} 条失败")
