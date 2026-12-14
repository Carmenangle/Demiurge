"""插件运行时（v0.3 M0 架子）的装载合同。

钉住的是「架子」本身，不含任何业务接线：
- 内置清单装载即 enabled，贡献点进登记表；
- api_version 不一致判 incompatible，**不阻断**其它插件；
- 权限交叉校验对外部插件强制（贡献了 turn_stage 却没声明权限 ⇒ 拒载）；
- 外部插件**不执行代码**：引用指向不存在的模块也照常 enabled（M0 边界）；
- 单插件坏掉只产出一条 failed，不影响其它插件与核心；
- 禁用清单幂等，禁用即摘除贡献点、不删文件；
- manifest 引用「可导入可调用」由 `validate_handlers` 门禁覆盖。

DATA_DIR 在 fixture 里被 monkeypatch 到 tmp_path，**不碰真实数据目录**。
"""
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


def _write_plugin(root: Path, folder: str, manifest: dict | str) -> Path:
    directory = root / "plugins" / folder
    directory.mkdir(parents=True, exist_ok=True)
    text = manifest if isinstance(manifest, str) else json.dumps(manifest, ensure_ascii=False)
    (directory / "plugin.json").write_text(text, encoding="utf-8")
    return directory


def _plugin(plugin_id: str, *, api_version: int = 1, permissions=None,
            contributions=None, source: str = "user") -> dict:
    return {
        "id": plugin_id,
        "label": plugin_id,
        "version": "0.1.0",
        "api_version": api_version,
        "permissions": list(permissions or []),
        "contributions": list(contributions or []),
    }


def _states() -> dict[str, str]:
    return {row["id"]: row["state"] for row in rt.list_plugins()}


def test_内置插件装载即启用且贡献点进登记表(env):
    report = rt.load_all()

    assert report["counts"]["enabled"] >= 1
    states = _states()
    assert states["demo-provider"] == "enabled"
    kinds = {contribution.kind for contribution in rt.contributions()}
    assert {"provider_endpoint", "ui_decl", "data_pack", "turn_stage"} <= kinds


def test_api_version不一致判不兼容且不阻断其它插件(env):
    _write_plugin(env, "old-plugin", _plugin("old-plugin", api_version=0))

    report = rt.load_all()

    states = _states()
    assert states["old-plugin"] == "incompatible"
    assert states["demo-provider"] == "enabled"
    assert report["counts"]["incompatible"] == 1
    # 不兼容插件的贡献点不得进入登记表
    assert all("old-plugin" not in json.dumps(c.payload) for c in rt.contributions())


def test_外部插件缺权限声明被拒载(env):
    _write_plugin(env, "sneaky", _plugin(
        "sneaky",
        contributions=[{"kind": "turn_stage", "phase": "writeback",
                        "stage_ref": "app.plugin_runtime:build_manifest"}],
    ))

    rt.load_all()

    assert _states()["sneaky"] == "failed"
    reason = next(p["reason"] for p in rt.list_plugins() if p["id"] == "sneaky")
    assert "turn_stage:writeback" in reason


def test_外部插件声明权限后正常装载(env):
    _write_plugin(env, "typed", _plugin(
        "typed",
        permissions=["turn_stage:writeback"],
        contributions=[{"kind": "turn_stage", "phase": "writeback",
                        "stage_ref": "app.plugin_runtime:build_manifest"}],
    ))

    rt.load_all()

    assert _states()["typed"] == "enabled"


def test_外部插件不执行代码_引用不存在模块仍启用(env):
    """M0 边界：外部插件的 ref 只做格式校验，绝不 importlib 加载。"""
    _write_plugin(env, "ghost-ref", _plugin(
        "ghost-ref",
        contributions=[{"kind": "agent_route", "route": "ghost",
                        "node_ref": "no.such.module_for_plugin_test:fn"}],
    ))

    rt.load_all()

    assert _states()["ghost-ref"] == "enabled"


def test_坏manifest只产生一条failed不影响其它插件(env):
    _write_plugin(env, "broken", "{这个 JSON 坏了")

    rt.load_all()

    states = _states()
    assert states["broken"] == "failed"
    assert states["demo-provider"] == "enabled"


def test_非法贡献点字段被拒载(env):
    _write_plugin(env, "bad-phase", _plugin(
        "bad-phase",
        permissions=["turn_stage:whenever"],
        contributions=[{"kind": "turn_stage", "phase": "whenever",
                        "stage_ref": "app.plugin_runtime:build_manifest"}],
    ))

    rt.load_all()

    assert _states()["bad-phase"] == "failed"


def test_provider_endpoint拒绝自带密钥路径(env):
    _write_plugin(env, "own-key", _plugin(
        "own-key",
        permissions=["provider:own-key"],
        contributions=[{"kind": "provider_endpoint", "id": "own-key",
                        "base_url": "http://127.0.0.1:1/v1", "auth": "env_file",
                        "models_ref": "app.plugin_runtime:build_manifest"}],
    ))

    rt.load_all()

    assert _states()["own-key"] == "failed"


def test_同一id重复装载判failed(env):
    _write_plugin(env, "demo-provider", _plugin("demo-provider"))

    rt.load_all()

    assert _states()["demo-provider"] == "failed"
    assert "重复" in next(p["reason"] for p in rt.list_plugins() if p["id"] == "demo-provider")


def test_禁用摘除贡献点且可幂等恢复(env):
    rt.load_all()
    before = len(rt.contributions("ui_decl"))
    assert before >= 1

    snapshot = rt.set_enabled("demo-provider", False)
    assert snapshot["state"] == "disabled"
    # ⚠️ 不能断言"ui_decl 为空"：`liquid-glass` 插件也贡献 ui_decl
    # （2026-12-01 加的内置主题插件）。正确的断言是**它自己那条没了**。
    remaining = rt.contributions("ui_decl")
    assert before - len(remaining) >= 1
    assert all(
        "demo" not in str(getattr(one, "plugin_id", "") or "")
        for one in remaining
    )
    # 再禁一次：幂等，不报错
    assert rt.set_enabled("demo-provider", False)["state"] == "disabled"

    restored = rt.set_enabled("demo-provider", True)
    assert restored["state"] == "enabled"
    assert len(rt.contributions("ui_decl")) == before
    # 禁用清单本身不删插件文件：重扫仍然看得见它
    assert rt.load_all()["counts"]["enabled"] >= 1


def test_禁用清单随重扫生效(env):
    _write_plugin(env, "user-pack", _plugin("user-pack"))
    rt.load_all()
    rt.set_enabled("user-pack", False)

    report = rt.load_all()

    assert _states()["user-pack"] == "disabled"
    assert report["counts"]["disabled"] >= 1


def test_未知插件启停抛ValueError(env):
    rt.load_all()
    with pytest.raises(ValueError):
        rt.set_enabled("no-such-plugin", True)


def test_禁用清单损坏按空清单处理(env):
    directory = env / "plugins"
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "disabled.json").write_text("{坏掉的 JSON", encoding="utf-8")

    report = rt.load_all()

    assert report["counts"]["enabled"] >= 1
    assert _states()["demo-provider"] == "enabled"


def test_内置引用可导入可调用():
    rt.load_builtins()

    assert rt.validate_handlers() == []
    assert rt.build_manifest()["api_version"] == rt.PLUGIN_API_VERSION


# ── 外部插件包：安装 → 装载 → 卸载全链路（用仓库里的真实样例包）──────────────

def _repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _installer():
    """按路径加载 scripts/install_plugin.py（它不是 package，也不能被 pytest 直接 import）。"""
    import importlib.util

    path = _repo_root() / "scripts" / "install_plugin.py"
    spec = importlib.util.spec_from_file_location("install_plugin_cli", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _example_pack() -> Path:
    return _repo_root() / "examples" / "plugins" / "xdpool-relay"


def test_仓库样例插件包通过全部校验(env):
    """样例包必须是**能装的真包**，否则文档里教人的安装路径就是坏的。"""
    manifest = rt.parse_manifest_file(_example_pack() / "plugin.json")

    assert manifest.id == "xdpool-relay"
    assert manifest.api_version == rt.PLUGIN_API_VERSION
    assert rt.validate_manifest(manifest) == []
    assert [c.kind for c in manifest.contributions] == [
        "provider_endpoint", "ui_decl", "view", "media_renderer", "turn_stage", "agent_route",
    ]


def test_安装样例包后装载为enabled且provider_endpoint进登记表(env):
    installer = _installer()

    assert installer.cmd_install(_example_pack(), force=False) == 0
    installed = env / "plugins" / "xdpool-relay"
    assert (installed / "plugin.json").is_file()

    rt.load_all()

    assert _states()["xdpool-relay"] == "enabled"
    endpoints = [c for c in rt.contributions("provider_endpoint") if c.get("id") == "xdpool-relay"]
    assert endpoints and endpoints[0].get("auth") == "user_state"


def test_不合法插件包拒绝安装且不落地(env):
    """权限交叉校验在**安装前**就拒：不留半成品目录，也不等它变成 failed。"""
    installer = _installer()
    pack = env / "src" / "sneaky"
    pack.mkdir(parents=True)
    (pack / "plugin.json").write_text(json.dumps(_plugin(
        "sneaky",
        contributions=[{"kind": "turn_stage", "phase": "writeback",
                        "stage_ref": "app.plugin_runtime:build_manifest"}],
    ), ensure_ascii=False), encoding="utf-8")

    assert installer.cmd_install(pack, force=False) == 1
    assert not (env / "plugins" / "sneaky").exists()


def test_同名插件需force才覆盖(env):
    installer = _installer()
    assert installer.cmd_install(_example_pack(), force=False) == 0
    assert installer.cmd_install(_example_pack(), force=False) == 1
    assert installer.cmd_install(_example_pack(), force=True) == 0


def test_卸载删目录并清掉禁用记录(env):
    installer = _installer()
    assert installer.cmd_install(_example_pack(), force=False) == 0
    rt.load_all()
    rt.set_enabled("xdpool-relay", False)
    assert "xdpool-relay" in rt.read_disabled()

    assert installer.cmd_remove("xdpool-relay") == 0

    assert not (env / "plugins" / "xdpool-relay").exists()
    assert "xdpool-relay" not in rt.read_disabled()
    # 与 install 同口径：CLI 只动磁盘，运行中的视图要重扫才更新。
    assert _states()["xdpool-relay"] == "disabled"
    rt.load_all()
    assert "xdpool-relay" not in _states()


def test_安装不登记运行时_必须先重扫才可见(env):
    """安装器只管落盘：不重扫就看不到——CLI 与运行中的进程不各自维护一份视图。"""
    installer = _installer()
    rt.load_all()
    assert "xdpool-relay" not in _states()

    assert installer.cmd_install(_example_pack(), force=False) == 0
    assert "xdpool-relay" not in _states()  # 没重扫 ⇒ 仍不可见

    rt.load_all()
    assert _states()["xdpool-relay"] == "enabled"


def test_list命令报告真实四态(env, capsys):
    """2026-11-29 踩过：`list` 曾把「本进程没装载过」显示成「未装载（后端需重扫）」，
    把排查方向带偏。装载是确定性的，`list` 自己装一次再比对即可给出真实四态。"""
    installer = _installer()
    assert installer.cmd_install(_example_pack(), force=False) == 0

    def _row(out: str) -> str:
        # 只看以插件 id 开头的那一行：install 的输出会把测试临时目录路径带进来，
        # 而路径里恰好可能含测试名里的字样（用整段 stdout 断言会假红）。
        return next(line for line in out.splitlines() if line.startswith("xdpool-relay"))

    installer.cmd_list()
    row = _row(capsys.readouterr().out)
    assert "enabled" in row
    assert "未装载" not in row

    rt.load_all()
    rt.set_enabled("xdpool-relay", False)
    installer.cmd_list()
    assert "disabled" in _row(capsys.readouterr().out)


def test_安装器打印实际使用的数据目录(env, capsys):
    """装错地方（源码 backend/data vs 运行中后端的 LAF_DATA_DIR）不能靠猜。"""
    installer = _installer()
    assert installer.cmd_install(_example_pack(), force=False) == 0

    out = capsys.readouterr().out
    assert "数据目录" in out
    assert str(env / "plugins") in out


# ── M2：把 needs_model 接进可判定视图 ──────────────────────────────────────

def test_档位词法与能力注册表同源(env):
    """两份词法不能各写各的（装载器不许 import services，所以只能靠这条锁防漂移）。"""
    from app.services import capability_registry

    assert tuple(rt.NEEDS_MODEL_TIERS) == tuple(capability_registry.NEEDS_MODELS)


def test_未知档位被拒载(env):
    _write_plugin(env, "bad-tier", _plugin("bad-tier", permissions=["needs_model:telepathy"]))

    rt.load_all()

    assert _states()["bad-tier"] == "failed"
    reason = next(p["reason"] for p in rt.list_plugins() if p["id"] == "bad-tier")
    assert "telepathy" in reason


def test_配好档位即满足_没配则列出缺口(env):
    rt.load_all()

    unmet = rt.plugin_requirements(set())
    assert unmet["ok"] is False
    assert unmet["missing"] == ["chat"]
    entry = next(item for item in unmet["plugins"] if item["id"] == "demo-provider")
    assert entry["needs_model"] == ["chat"]
    assert entry["missing_model"] == ["chat"]
    assert entry["satisfied"] is False

    met = rt.plugin_requirements({"chat"})
    assert met["ok"] is True
    assert met["missing"] == []
    assert next(i for i in met["plugins"] if i["id"] == "demo-provider")["satisfied"] is True


def test_禁用的插件不产生需求(env):
    """禁用摘的是贡献点；若它还挂在缺口里，等于禁用没生效。"""
    rt.load_all()
    assert rt.plugin_requirements(set())["missing"] == ["chat"]

    rt.set_enabled("demo-provider", False)

    view = rt.plugin_requirements(set())
    assert view["plugins"] == []
    assert view["missing"] == []
    assert view["ok"] is True


def test_失败插件不产生需求(env):
    _write_plugin(env, "half-done", _plugin(
        "half-done",
        permissions=["needs_model:image"],
        contributions=[{"kind": "turn_stage", "phase": "whenever",
                        "stage_ref": "app.plugin_runtime:build_manifest"}],
    ))

    rt.load_all()

    assert _states()["half-done"] == "failed"
    assert "image" not in rt.plugin_requirements(set())["missing"]


def test_未声明档位的插件不出现在缺口视图里(env):
    _write_plugin(env, "no-model", _plugin("no-model"))

    rt.load_all()

    ids = [item["id"] for item in rt.plugin_requirements(set())["plugins"]]
    assert "no-model" not in ids


def test_requirements路由不被插件id吃掉(env):
    """`/requirements` 必须排在 `/{plugin_id}` 之前，否则会被当成一个叫 requirements 的插件。"""
    from fastapi.testclient import TestClient

    from app import main

    rt.load_all()
    client = TestClient(main.app, base_url="http://127.0.0.1:8010", client=("127.0.0.1", 51234))

    response = client.get("/api/plugins/requirements?configured_models=chat")

    assert response.status_code == 200
    payload = response.json()
    assert payload["ok"] is True
    assert payload["configured_models"] == ["chat"]


# ── M2 第二段：provider_endpoint 摊成「可添加的外部网关」 ──────────────────

def test_网关清单只含启用的插件且不带任何密钥(env):
    installer = _installer()
    assert installer.cmd_install(_example_pack(), force=False) == 0
    rt.load_all()

    providers = rt.plugin_providers()

    relay = next(p for p in providers if p["id"] == "xdpool-relay")
    assert relay["base_url"] == "http://127.0.0.1:18326/v1"
    assert relay["default_model"] == "buddy:deepseek-v4.1-flash"
    assert relay["auth"] == "user_state"
    assert relay["plugin_id"] == "xdpool-relay"
    # 红线：这条视图里绝不能出现任何凭据字段。
    assert not {"api_key", "key", "token", "authorization"} & set(relay)


def test_禁用插件后网关清单里就没有它了(env):
    installer = _installer()
    assert installer.cmd_install(_example_pack(), force=False) == 0
    rt.load_all()
    assert any(p["id"] == "xdpool-relay" for p in rt.plugin_providers())

    rt.set_enabled("xdpool-relay", False)

    # 只断言它自己消失：内置 demo-provider 也声明了 provider_endpoint，仍应留在清单里。
    assert all(p["id"] != "xdpool-relay" for p in rt.plugin_providers())


def test_没有provider_endpoint的插件不进网关清单(env):
    _write_plugin(env, "only-stage", _plugin(
        "only-stage",
        permissions=["turn_stage:assemble"],
        contributions=[{"kind": "turn_stage", "phase": "assemble",
                        "stage_ref": "app.plugin_runtime:build_manifest"}],
    ))

    rt.load_all()

    assert all(p["plugin_id"] != "only-stage" for p in rt.plugin_providers())


def test_providers路由不被插件id吃掉(env):
    from fastapi.testclient import TestClient

    from app import main

    installer = _installer()
    assert installer.cmd_install(_example_pack(), force=False) == 0
    rt.load_all()
    client = TestClient(main.app, base_url="http://127.0.0.1:8010", client=("127.0.0.1", 51234))

    response = client.get("/api/plugins/providers")

    assert response.status_code == 200
    ids = [row["id"] for row in response.json()]
    assert "xdpool-relay" in ids
    # 路由没被 `/{plugin_id}` 吃掉：真吃掉会返回 404 或单个对象（不是清单）。
    assert "demo-provider" in ids


# ── M2 第三段：核心代探 models_ref / health_ref（插件代码不执行）───────────

def _stub_get(monkeypatch, handler):
    """替换探测用的 Session：记录每次请求 + 当时的 trust_env（这是安全断言的关键）。"""
    calls: list[dict] = []

    class _Session:
        trust_env = True

        def get(self, url, **kwargs):
            calls.append({"url": url, "trust_env": self.trust_env, **kwargs})
            return handler(url, kwargs)

        def close(self):
            return None

    monkeypatch.setattr(rt, "_probe_client", lambda base_url: _Session())
    return calls


class _Resp:
    def __init__(self, payload=None, status=200):
        self._payload = payload
        self.status_code = status

    def json(self):
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload


def test_探测模型列表成功并带回模型id(env, monkeypatch):
    installer = _installer()
    assert installer.cmd_install(_example_pack(), force=False) == 0
    rt.load_all()
    calls = _stub_get(monkeypatch, lambda url, kw: _Resp(
        {"object": "list", "data": [{"id": "buddy:deepseek-v4.1-flash"}, {"id": "hy4flash-free"}]}))

    result = rt.probe_provider_models("xdpool-relay", "user-key")

    assert result["ok"] is True
    assert result["models"] == ["buddy:deepseek-v4.1-flash", "hy4flash-free"]
    assert calls[0]["url"] == "http://127.0.0.1:18326/v1/models"
    assert calls[0]["headers"]["Authorization"] == "Bearer user-key"


def test_探测回环网关必须不读系统代理(env, monkeypatch):
    """Windows 系统代理会把 127.0.0.1 请求转给 Clash ⇒ 超时/502（对话链同口径）。

    直接测 `_probe_client`（**不 patch**）：`trust_env` 是 Session 属性、不是请求参数，
    写成 `requests.get(trust_env=…)` 会 TypeError，而 patch 掉 requests 的单测抓不到这个错。
    """
    for url in ("http://127.0.0.1:18326/v1", "http://localhost:8000/v1",
                "http://[::1]:9000/v1", "http://0.0.0.0:1/v1"):
        session = rt._probe_client(url)
        try:
            assert session.trust_env is False, url
        finally:
            session.close()


def test_探测公网网关仍保留系统代理(env):
    """非回环地址保留 trust_env（有些网关必须走代理才通），与对话链同判据。"""
    session = rt._probe_client("https://gateway.example.com/v1")
    try:
        assert session.trust_env is True
    finally:
        session.close()


def test_探测请求带短超时且不复用连接(env, monkeypatch):
    installer = _installer()
    assert installer.cmd_install(_example_pack(), force=False) == 0
    rt.load_all()
    calls = _stub_get(monkeypatch, lambda url, kw: _Resp({"data": []}))

    rt.probe_provider_models("xdpool-relay", "")

    assert calls[0]["timeout"] == rt._PROBE_TIMEOUT
    assert calls[0]["allow_redirects"] is False


def test_探测失败如实带回原因而不是猜(env, monkeypatch):
    installer = _installer()
    assert installer.cmd_install(_example_pack(), force=False) == 0
    rt.load_all()
    _stub_get(monkeypatch, lambda url, kw: _Resp({}, status=401))

    result = rt.probe_provider_models("xdpool-relay", "bad-key")

    assert result["ok"] is False
    assert "401" in result["reason"]
    assert result["models"] == []


def test_探测连不上时ok为假(env, monkeypatch):
    installer = _installer()
    assert installer.cmd_install(_example_pack(), force=False) == 0
    rt.load_all()

    def boom(url, kw):
        raise rt.requests.ConnectionError("connection refused")

    _stub_get(monkeypatch, boom)

    result = rt.probe_provider_models("xdpool-relay", "")
    assert result["ok"] is False
    assert "connection refused" in result["reason"]


def test_探活先试healthz失败再退models(env, monkeypatch):
    installer = _installer()
    assert installer.cmd_install(_example_pack(), force=False) == 0
    rt.load_all()
    seen: list[str] = []

    def handler(url, kw):
        seen.append(url)
        if url.endswith("/healthz"):
            return _Resp({}, status=404)
        return _Resp({"data": []})

    _stub_get(monkeypatch, handler)

    result = rt.probe_provider_health("xdpool-relay")

    assert result["ok"] is True
    # base_url 是 .../v1：healthz 退到根，第二跳回到 /v1/models
    assert seen == ["http://127.0.0.1:18326/healthz", "http://127.0.0.1:18326/v1/models"]


def test_探活两档都失败才算不健康(env, monkeypatch):
    installer = _installer()
    assert installer.cmd_install(_example_pack(), force=False) == 0
    rt.load_all()

    def boom(url, kw):
        raise rt.requests.ConnectionError("refused")

    _stub_get(monkeypatch, boom)

    result = rt.probe_provider_health("xdpool-relay")
    assert result["ok"] is False
    assert "refused" in result["reason"]


def test_探测未知网关直接报错不联网(env, monkeypatch):
    rt.load_all()
    calls = _stub_get(monkeypatch, lambda url, kw: _Resp({"data": []}))

    assert rt.probe_provider_models("nope", "")["ok"] is False
    assert rt.probe_provider_health("nope")["ok"] is False
    assert calls == []


# ── M3 第一段：view 贡献点 → 左侧导航入口（零任意 JS）─────────────────────

def test_仓库样例插件的视图声明带导航项(env):
    installer = _installer()
    assert installer.cmd_install(_example_pack(), force=False) == 0
    rt.load_all()

    views = rt.plugin_views()

    view = next(v for v in views if v["view_key"] == "xdpool.panel")
    assert view["section"] == "xdpool"
    assert view["label"] == "XD Pool"
    assert view["order"] == 60
    assert view["plugin_id"] == "xdpool-relay"
    # 红线：只交出声明式导航项，不交出任何可执行入口。
    assert view["entry"] == "xdpool.panel"


def test_禁用插件后视图声明消失(env):
    installer = _installer()
    assert installer.cmd_install(_example_pack(), force=False) == 0
    rt.load_all()
    assert any(v["view_key"] == "xdpool.panel" for v in rt.plugin_views())

    rt.set_enabled("xdpool-relay", False)

    assert all(v["view_key"] != "xdpool.panel" for v in rt.plugin_views())


def test_没有nav的视图不上导航(env):
    _write_plugin(env, "page-only", _plugin(
        "page-only",
        permissions=["view:page-only.panel"],
        contributions=[{"kind": "view", "view_key": "page-only.panel", "entry": "page-only.panel"}],
    ))

    rt.load_all()

    view = next(v for v in rt.plugin_views() if v["view_key"] == "page-only.panel")
    assert view["section"] == ""  # nav 缺省 ⇒ 不占导航位
    assert view["label"] == "page-only.panel"


def test_视图标识非法被拒载(env):
    """view_key/entry 会进 hash 与导航 key：禁止路径、空格、引号。"""
    _write_plugin(env, "evil", _plugin(
        "evil",
        permissions=["view:evil"],
        contributions=[{"kind": "view", "view_key": "../../etc/passwd", "entry": "x"}],
    ))

    rt.load_all()

    assert _states()["evil"] == "failed"
    assert all(v["view_key"] != "../../etc/passwd" for v in rt.plugin_views())


def test_views路由不被插件id吃掉(env):
    from fastapi.testclient import TestClient

    from app import main

    installer = _installer()
    assert installer.cmd_install(_example_pack(), force=False) == 0
    rt.load_all()
    client = TestClient(main.app, base_url="http://127.0.0.1:8010", client=("127.0.0.1", 51234))

    response = client.get("/api/plugins/views")

    assert response.status_code == 200
    keys = [row["view_key"] for row in response.json()]
    assert "xdpool.panel" in keys


# ── M3 第二段：渠道归属（/channels + /aggregate 合并，DSH 实测形状）──────────

def _install_relay(env):
    installer = _installer()
    assert installer.cmd_install(_example_pack(), force=False) == 0
    rt.load_all()


def test_号池渠道与聚合provider是两套体系不跨表拼(env, monkeypatch):
    """🔴 实测形状（dsh-xdpool 3.0.7）：channels 与 aggregate.providers 的 id 完全不重叠。

    早先实现按 id 硬拼，结果 24 个渠道全挂空模型、71 个 provider 被误当"渠道"。
    这条锁住分开返回的分组语义。
    """
    _install_relay(env)

    def handler(url, kw):
        if url.endswith("/channels"):
            return _Resp({"state": "ready", "channels": [
                {"id": "trae", "name": "TRAE", "org": "字节跳动", "loginKind": "browser", "ownedByPool": False},
                {"id": "buddy", "name": "WorkBuddy 国内版", "org": "腾讯", "loginKind": "browser", "ownedByPool": True},
            ]})
        if url.endswith("/status"):
            return _Resp({"shim": {"running": True, "baseUrl": "http://127.0.0.1:51078"},
                          "models": [{"id": "hy4std"}, {"id": "glm-5.4"}]})
        if url.endswith("/aggregate"):
            return _Resp({"providers": [
                {"id": "anthropic", "name": "Anthropic", "format": "anthropic-messages",
                 "models": ["claude-opus-4"]},
                {"id": "baidu", "name": "Baidu Qianfan", "format": "openai-chat",
                 "models": ["deepseek-v4-pro", "glm-5.2"]},
            ]})
        return _Resp({}, status=404)

    _stub_get(monkeypatch, handler)

    result = rt.provider_channels("xdpool-relay")

    assert result["ok"] is True
    # 组一：号池渠道，不挂 aggregate 的模型
    assert [c["id"] for c in result["channels"]] == ["trae", "buddy"]
    assert all(c["models"] == [] for c in result["channels"])
    # 组二：聚合 provider 独立成列
    assert [p["id"] for p in result["providers"]] == ["anthropic", "baidu"]
    assert next(p for p in result["providers"] if p["id"] == "baidu")["models"] == [
        "deepseek-v4-pro", "glm-5.2",
    ]
    # 号池侧的模型与对外通道单独给
    assert result["pool_models"] == ["hy4std", "glm-5.4"]
    assert result["shim_base_url"] == "http://127.0.0.1:51078"


def test_渠道带回四种登录形态与号池自持标记(env, monkeypatch):
    """实测 24 个渠道有 browser/paste/apikey/oauth 四种登录方式，不能丢。"""
    _install_relay(env)

    def handler(url, kw):
        if url.endswith("/channels"):
            return _Resp({"channels": [
                {"id": "trae", "name": "TRAE", "org": "", "loginKind": "browser", "ownedByPool": False},
                {"id": "monkeycode", "name": "MonkeyCode", "org": "", "loginKind": "paste", "ownedByPool": False},
                {"id": "baizhi", "name": "百智云", "org": "", "loginKind": "apikey", "ownedByPool": False},
                {"id": "marvis", "name": "腾讯 Marvis", "org": "", "loginKind": "oauth", "ownedByPool": False},
                {"id": "buddy", "name": "WorkBuddy 国内版", "org": "腾讯", "loginKind": "browser", "ownedByPool": True},
            ]})
        return _Resp({})

    _stub_get(monkeypatch, handler)

    channels = rt.provider_channels("xdpool-relay")["channels"]

    kinds = {c["id"]: c["login_kind"] for c in channels}
    assert kinds == {
        "trae": "browser", "monkeycode": "paste", "baizhi": "apikey",
        "marvis": "oauth", "buddy": "browser",
    }
    assert next(c for c in channels if c["id"] == "buddy")["owned_by_pool"] is True


def test_聚合provider也脱敏且只留声明字段(env, monkeypatch):
    """provider 侧同样不许透出凭据；字段集合写死，新增字段必须显式决策。"""
    _install_relay(env)

    def handler(url, kw):
        if url.endswith("/channels"):
            return _Resp({"channels": []})
        if url.endswith("/aggregate"):
            return _Resp({"providers": [{
                "id": "anthropic", "name": "Anthropic", "format": "anthropic-messages",
                "category": "apikey", "configured": True,
                "models": ["claude-opus-4"],
                "apiKey": "sk-secret", "keyCount": 3, "authUrl": "https://x/keys",
            }]})
        return _Resp({})

    _stub_get(monkeypatch, handler)

    row = rt.provider_channels("xdpool-relay")["providers"][0]

    assert set(row) == {"id", "name", "category", "format", "configured", "models", "model_count"}
    assert "sk-secret" not in str(row)


def test_渠道归属不取任何账号敏感字段(env, monkeypatch):
    """渠道清单里即使带了昵称/凭据/积分，也一个字都不能透出去。"""
    _install_relay(env)

    def handler(url, kw):
        if url.endswith("/channels"):
            return _Resp({"channels": [{
                "id": "buddy", "name": "WorkBuddy", "org": "",
                "loginKind": "browser", "ownedByPool": True,
                "nickname": "Shiina Mahiru", "token": "secret", "credits": {"total": 185},
            }]})
        return _Resp({})

    _stub_get(monkeypatch, handler)

    row = rt.provider_channels("xdpool-relay")["channels"][0]

    assert set(row) == {"id", "name", "org", "login_kind", "owned_by_pool", "models", "model_count"}
    assert "Shiina Mahiru" not in str(row)
    assert "secret" not in str(row)


def test_aggregate读不到时退化为只有渠道(env, monkeypatch):
    _install_relay(env)

    def handler(url, kw):
        if url.endswith("/channels"):
            return _Resp({"channels": [{"id": "buddy", "name": "WorkBuddy", "org": ""}]})
        raise rt.requests.ConnectionError("aggregate down")

    _stub_get(monkeypatch, handler)

    result = rt.provider_channels("xdpool-relay")

    assert result["ok"] is True
    assert result["channels"][0]["models"] == []


def test_渠道清单读不到时如实报错(env, monkeypatch):
    _install_relay(env)

    def boom(url, kw):
        raise rt.requests.ConnectionError("refused")

    _stub_get(monkeypatch, boom)

    result = rt.provider_channels("xdpool-relay")

    assert result["ok"] is False
    assert "refused" in result["reason"]


def test_未声明channels_url直接说明而不是假装成功(env):
    _write_plugin(env, "no-channels", _plugin(
        "no-channels",
        permissions=["provider:no-channels"],
        contributions=[{"kind": "provider_endpoint", "id": "no-channels",
                        "base_url": "http://127.0.0.1:1/v1", "auth": "user_state",
                        "models_ref": "x:y"}],
    ))
    rt.load_all()

    result = rt.provider_channels("no-channels")

    assert result["ok"] is False
    assert "channels_url" in result["reason"]


def test_未知渠道格式被拒载(env):
    """核心按 format 分支解析：不认识就拒装，不让插件自带解析规则。"""
    _write_plugin(env, "weird-format", _plugin(
        "weird-format",
        permissions=["provider:weird-format"],
        contributions=[{"kind": "provider_endpoint", "id": "weird-format",
                        "base_url": "http://127.0.0.1:1/v1", "auth": "user_state",
                        "models_ref": "x:y", "channels_url": "http://127.0.0.1:1/x",
                        "channels_format": "custom"}],
    ))

    rt.load_all()

    assert _states()["weird-format"] == "failed"


def test_声明channels_url必须同时声明format(env):
    _write_plugin(env, "half-decl", _plugin(
        "half-decl",
        permissions=["provider:half-decl"],
        contributions=[{"kind": "provider_endpoint", "id": "half-decl",
                        "base_url": "http://127.0.0.1:1/v1", "auth": "user_state",
                        "models_ref": "x:y", "channels_url": "http://127.0.0.1:1/x"}],
    ))

    rt.load_all()

    assert _states()["half-decl"] == "failed"


# ── M4：media_renderer / turn_stage / agent_route（执行权在核心）────────────

def test_内置插件的渲染器标记为可执行(env):
    rt.load_all()

    renderers = rt.plugin_renderers()

    demo = next(r for r in renderers if r["format"] == "demo-placeholder")
    assert demo["executable"] is True
    assert demo["media"] == "image"
    assert demo["source"] == "builtin"


def test_外部插件的渲染器只声明不执行(env):
    """红线：渲染器是可执行函数，外部插件代码不执行。"""
    installer = _installer()
    assert installer.cmd_install(_example_pack(), force=False) == 0
    rt.load_all()

    relay = next(r for r in rt.plugin_renderers() if r["format"] == "xdpool-preview")
    assert relay["executable"] is False
    assert relay["source"] == "user"

    # executable_only 只给内置：外部那个不得出现在接线面里
    executable = rt.plugin_renderers(executable_only=True)
    assert all(r["executable"] for r in executable)
    assert all(r["format"] != "xdpool-preview" for r in executable)


def test_回合阶段声明按阶段序排列且外部不可执行(env):
    installer = _installer()
    assert installer.cmd_install(_example_pack(), force=False) == 0
    rt.load_all()

    stages = rt.plugin_turn_stages()

    assert [s["phase"] for s in stages] == ["assemble", "maintenance"]
    external = next(s for s in stages if s["phase"] == "maintenance")
    assert external["plugin_id"] == "xdpool-relay"
    assert external["executable"] is False
    assert external["order"] == 50


def test_路由声明可见但外部不可执行(env):
    installer = _installer()
    assert installer.cmd_install(_example_pack(), force=False) == 0
    rt.load_all()

    routes = rt.plugin_agent_routes()

    relay = next(r for r in routes if r["route"] == "xdpool")
    assert relay["executable"] is False
    assert relay["node_ref"] == "xdpool_relay:node"


def test_禁用插件后三类声明都消失(env):
    installer = _installer()
    assert installer.cmd_install(_example_pack(), force=False) == 0
    rt.load_all()
    assert any(r["format"] == "xdpool-preview" for r in rt.plugin_renderers())

    rt.set_enabled("xdpool-relay", False)

    assert all(r["format"] != "xdpool-preview" for r in rt.plugin_renderers())
    assert all(s["plugin_id"] != "xdpool-relay" for s in rt.plugin_turn_stages())
    assert all(r["plugin_id"] != "xdpool-relay" for r in rt.plugin_agent_routes())


def test_内置渲染器能被真注册进插画渲染表(env):
    """M4 第一段的真实接线：main 只注册内置，注册后 available_formats 里能看到它。

    ⚠ 必须走真实时序：`load_all()` 先建运行时视图，再接线。只调 `load_builtins()`
    时 `_PLUGINS` 是空的，`plugin_renderers()` 会返回空表、一个都不注册（见该函数 docstring）。
    """
    from app import main
    from app.services import scene_illustration

    rt.load_all()
    registered = main._install_plugin_renderers()

    assert registered >= 1
    assert "demo-placeholder" in scene_illustration.available_formats()
    renderer = scene_illustration.get_renderer("demo-placeholder")
    assert callable(renderer)
    # 示例渲染器返回 data URI（不联网、不冒充真图）
    assert str(renderer(None)).startswith("data:image/png;base64,")