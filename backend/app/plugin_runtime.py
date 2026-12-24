"""插件运行时（v0.3 插件化 M0 架子）：manifest 装载 + 权限交叉校验 + 四态 + 贡献点登记表。

设计真源：`docs/plugin-v03/01-插件模型与运行时.md`；落地合同见 `ARCHITECTURE.md`
「v0.3 插件运行时（PluginRegistry · M0 架子落地）」一节。

**M0 只做装载与校验**：不迁移任何现有接线、不执行任何贡献点的业务逻辑、不把贡献点
挂进既有注册表（那是 M1–M4）。它提供的是「一个插件能不能装、装上之后处于什么态、
它声明了哪些贡献点」这一层事实。

**M2 起有两处被真消费**（其余贡献点仍是声明）：
- `needs_model` → `plugin_requirements()`（档位缺口视图）；
- `provider_endpoint` → `plugin_providers()`（网关清单）+ `probe_provider_models/health`
  （**核心代探**：`models_ref`/`health_ref` 只当声明，发请求的是核心自己的客户端，
  插件代码一行都不执行）。

**为什么住在 `app/` 根而不进 `services/`**（与 `data_layout` 同一理由）：装载器与业务
service 平面必须**双向**互不依赖，落 `app/` 根能让两条 import-linter 合同都无需豁免；
若住 `services/`，`builtin_plugins` 与装载器同包，合同就得开 `ignore_imports`，强度下降。

边界（`backend/.importlinter` 两条合同强制）：
- 本模块**不得** import 任何业务 service（`app.services.*`）——只装载与校验；
- 业务 services **不得** import 本模块；注册只由 `app/builtin_plugins` 单向进行。

**外部代码不执行（M0 边界）**：`source=user|external` 的插件只做**格式**校验，绝不
`importlib` 加载其入口模块或贡献点引用——M0 还没有能力沙箱与权限签发，import 未知代码
等于任意代码执行。真正的加载发生在 M2（能力插件装载）并必须过 `capability_sandbox`。
"""
from __future__ import annotations

import hashlib
import importlib
import json
import logging
import re
import shutil
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import requests

from app import plugin_gateway_keys as plugin_gateway_keys_mod
from app import plugin_panels as plugin_panels_mod
from app.config import DATA_DIR

_LOG = logging.getLogger("uvicorn.error")

#: 插件网关探测的超时（秒）。插件不能靠"慢慢回"卡住设置页；两个端点各一次、共最多两跳。
_PROBE_TIMEOUT = 5.0

#: 插件 API 版本。核心升级时旧插件判 `incompatible`，不阻断其它插件与核心启动。
PLUGIN_API_VERSION = 1

SOURCE_BUILTIN = "builtin"
SOURCE_USER = "user"
SOURCE_EXTERNAL = "external"
SOURCES = (SOURCE_BUILTIN, SOURCE_USER, SOURCE_EXTERNAL)

STATE_ENABLED = "enabled"
STATE_DISABLED = "disabled"
STATE_FAILED = "failed"
STATE_INCOMPATIBLE = "incompatible"

#: 贡献点判别联合（`kind` 判别）。与 01 篇 §二 一致，另有本项目增补的 `provider_endpoint`。
KINDS = (
    "agent_route", "capability", "agent_loop", "media_renderer", "turn_stage",
    "data_pack", "binding_ui", "view", "ui_decl", "provider_endpoint",
)

#: 每种贡献点的必填字段（缺一即拒载）。M0 只校验，不消费。
REQUIRED_FIELDS: dict[str, tuple[str, ...]] = {
    "agent_route": ("route", "node_ref"),
    "capability": ("operation",),
    "agent_loop": ("name", "provider_ref"),
    "media_renderer": ("media", "format", "factory_ref"),
    "turn_stage": ("phase", "stage_ref"),
    "data_pack": ("pack_type",),
    "binding_ui": ("target",),
    "view": ("view_key", "entry"),
    "ui_decl": ("surface",),
    "provider_endpoint": ("base_url", "auth", "models_ref"),
}

#: 取值必须是「模块:函数」的字段。
REF_FIELDS = (
    "node_ref", "provider_ref", "factory_ref", "stage_ref",
    "models_ref", "health_ref", "entry", "on_load", "on_unload",
)

#: 贡献点 → 必须声明的权限（`<前缀>:<值>`）。None = 不参与交叉校验。
CONTRIBUTION_PERMISSION: dict[str, tuple[str, str] | None] = {
    "agent_route": None,
    "capability": ("capability", "operation"),
    "agent_loop": None,
    "media_renderer": ("media_renderer", "media"),
    "turn_stage": ("turn_stage", "phase"),
    "data_pack": ("data", "pack_type"),
    "binding_ui": None,
    "view": ("view", "view_key"),
    "ui_decl": ("view", "surface"),
    "provider_endpoint": ("provider", "id"),
}

_PERMISSION_PREFIXES = ("capability", "needs_model", "turn_stage", "media_renderer",
                        "view", "data", "provider")
_PROVIDER_AUTH = ("user_state",)

#: `needs_model:<档位>` 的合法档位。**词法真源与 `capability_registry.NEEDS_MODELS` 必须一致**——
#: 不能 import 那个模块（import-linter 合同禁止装载器依赖业务 service），所以这里自带一份，
#: 并由 `tests/test_plugin_runtime.py` 的跨模块一致性用例锁住两边相等。漂移即红。
NEEDS_MODEL_TIERS = ("chat", "image", "video", "audio", "embed")

_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
_REF_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.]*:[A-Za-z_][A-Za-z0-9_]*$")
#: 视图标识（`view.view_key` / `view.entry`）：小写字母数字加 `._-`，最长 64。
#: 它会进 hash 与导航 key，所以必须收紧——不许 `/`、空格、引号、大写unicode。
_VIEW_ENTRY_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")

_PLUGINS_DIRNAME = "plugins"
_DISABLED_FILENAME = "disabled.json"

_LOCK = threading.RLock()
_PLUGINS: dict[str, "PluginRecord"] = {}
_CONTRIBUTIONS: dict[str, list[Contribution]] = {}
_BUILTINS: dict[str, PluginManifest] = {}


@dataclass(frozen=True)
class Contribution:
    """一条贡献点声明。`payload` 保留原始字段，消费端按 kind 取自己关心的键。"""

    kind: str
    payload: dict[str, Any] = field(default_factory=dict)

    def get(self, key: str, default: Any = None) -> Any:
        return self.payload.get(key, default)

    def to_dict(self) -> dict[str, Any]:
        return {"kind": self.kind, **self.payload}


@dataclass(frozen=True)
class PluginManifest:
    """插件唯一身份真源。内置插件在代码内声明，外部插件来自 `plugin.json`。"""

    id: str
    label: str
    version: str
    api_version: int
    source: str = SOURCE_BUILTIN
    description: str = ""
    permissions: tuple[str, ...] = ()
    contributions: tuple[Contribution, ...] = ()
    #: 可选入口「模块:函数」。M0 只对 builtin 做可导入校验，外部插件不加载。
    entry: str = ""

    def to_manifest(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "label": self.label,
            "version": self.version,
            "api_version": self.api_version,
            "source": self.source,
            "description": self.description,
            "permissions": list(self.permissions),
            "entry": self.entry,
            "contributions": [c.to_dict() for c in self.contributions],
        }


@dataclass
class PluginRecord:
    manifest: PluginManifest | None
    state: str
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        manifest = self.manifest
        return {
            "id": manifest.id if manifest else "",
            "label": manifest.label if manifest else "",
            "version": manifest.version if manifest else "",
            "api_version": manifest.api_version if manifest else 0,
            "source": manifest.source if manifest else "",
            "description": manifest.description if manifest else "",
            "permissions": list(manifest.permissions) if manifest else [],
            "contributions": [c.to_dict() for c in manifest.contributions] if manifest else [],
            "state": self.state,
            "reason": self.reason,
        }


# ── manifest 校验（纯逻辑，单测可直接打）──────────────────────────────────────

def parse_contribution(raw: Any) -> Contribution:
    """把一条原始声明规整成 `Contribution`；kind 非法或字段缺失立即抛 ValueError。"""
    if not isinstance(raw, dict):
        raise ValueError(f"贡献点必须是对象：{raw!r}")
    kind = str(raw.get("kind") or "").strip()
    if kind not in KINDS:
        raise ValueError(f"未知贡献点 kind {kind!r}（允许：{', '.join(KINDS)}）")
    payload = {k: v for k, v in raw.items() if k != "kind"}
    missing = [f for f in REQUIRED_FIELDS[kind] if not str(payload.get(f) or "").strip()]
    if missing:
        raise ValueError(f"{kind} 缺必填字段：{', '.join(missing)}")
    for name in REF_FIELDS:
        value = payload.get(name)
        if value is None:
            continue
        if kind == "view" and name == "entry":
            # `view.entry` 是**前端视图标识**（如 "xdpool.panel"），不是 Python 函数引用：
            # 视图由核心渲染，插件只声明它属于自己，entry 永不被 import。故豁免「模块:函数」校验，
            # 只要求它是安全的标识符（禁止路径/引号/空白，防插进导航或 hash 时被注入）。
            if not _VIEW_ENTRY_RE.match(str(value)):
                raise ValueError(f"view.entry 必须是视图标识（[a-z0-9._-]）：{value!r}")
            continue
        if not _REF_RE.match(str(value)):
            raise ValueError(f"{kind}.{name} 必须是「模块:函数」形式：{value!r}")
    if kind == "view" and not _VIEW_ENTRY_RE.match(str(payload.get("view_key") or "")):
        raise ValueError(f"view.view_key 必须是 [a-z0-9._-]：{payload.get('view_key')!r}")
    if kind == "provider_endpoint":
        auth = str(payload.get("auth") or "")
        if auth not in _PROVIDER_AUTH:
            # 红线：插件不得自带密钥读取路径，凭据只能声明由核心从 user_state 代取。
            raise ValueError(f"provider_endpoint.auth 只允许 {'/'.join(_PROVIDER_AUTH)}：{auth!r}")
        if not str(payload.get("base_url") or "").startswith(("http://", "https://")):
            raise ValueError("provider_endpoint.base_url 必须是 http(s) URL")
        channels_url = str(payload.get("channels_url") or "").strip()
        if channels_url and not channels_url.startswith(("http://", "https://")):
            raise ValueError("provider_endpoint.channels_url 必须是 http(s) URL")
        # 只认已知格式：核心按格式分支解析，不允许插件自带解析规则。
        fmt = str(payload.get("channels_format") or "").strip()
        # `simple`（2026-12-01）：`GET {channels_url}/channels` 直接返回
        # `{channels: [{id, name, models: [...]}]}` —— 插件自己已经算好归属，
        # 核心不需要再猜。号池这类"自己就是权威"的插件用它。
        if fmt and fmt not in ("xdpool", "simple"):
            raise ValueError(f"provider_endpoint.channels_format 只支持 xdpool/simple：{fmt!r}")
        if channels_url and not fmt:
            raise ValueError("声明了 channels_url 就必须同时声明 channels_format")
        # 自带网关进程（M5）：插件**以自己的进程**提供号池/登录，核心只负责拉起与探活。
        # 🔴 这不是"执行插件代码"——进程边界在核心之外，红线（外部插件代码不在核心进程内
        # 执行）依然成立；但它确实是"启动一个可执行文件"，所以约束必须更硬：
        cmd = str(payload.get("command") or "").strip()
        if cmd:
            if not str(payload.get("ready_url") or "").strip():
                # 没有就绪探测点就没法判断"起没起来"，会变成起了不管的黑洞。
                raise ValueError("声明了 command 就必须声明 ready_url（用于判断进程是否就绪）")
            args = payload.get("args")
            if args is not None and not isinstance(args, list):
                raise ValueError("provider_endpoint.args 必须是数组")
            if not str(payload.get("ready_url") or "").startswith(("http://", "https://")):
                raise ValueError("provider_endpoint.ready_url 必须是 http(s) URL")
    if kind == "turn_stage" and payload.get("phase") not in ("assemble", "writeback", "maintenance"):
        raise ValueError(f"turn_stage.phase 非法：{payload.get('phase')!r}")
    return Contribution(kind=kind, payload=payload)


def validate_manifest(manifest: PluginManifest) -> list[str]:
    """返回校验错误清单（空 = 通过）。纯函数，不碰盘、不 import 任何模块。"""
    errors: list[str] = []
    if not _ID_RE.match(manifest.id or ""):
        errors.append(f"id 非法（须 [a-z0-9-]，≤64 字符）：{manifest.id!r}")
    if not str(manifest.label or "").strip():
        errors.append("label 不能为空")
    if not str(manifest.version or "").strip():
        errors.append("version 不能为空")
    if manifest.api_version != PLUGIN_API_VERSION:
        errors.append(f"api_version {manifest.api_version} 与核心 PLUGIN_API_VERSION "
                      f"{PLUGIN_API_VERSION} 不一致")
    if manifest.source not in SOURCES:
        errors.append(f"source 非法：{manifest.source!r}（允许：{', '.join(SOURCES)}）")
    errors.extend(_permission_errors(manifest))
    errors.extend(_cross_check_errors(manifest))
    return errors


def _permission_errors(manifest: PluginManifest) -> list[str]:
    errors: list[str] = []
    for perm in manifest.permissions:
        text = str(perm or "").strip()
        if ":" not in text:
            errors.append(f"权限必须写成「前缀:值」：{text!r}")
            continue
        prefix, _, value = text.partition(":")
        if prefix not in _PERMISSION_PREFIXES:
            errors.append(f"未知权限前缀 {prefix!r}（允许：{', '.join(_PERMISSION_PREFIXES)}）")
        elif not value.strip():
            errors.append(f"权限缺少取值：{text!r}")
        elif prefix == "needs_model" and value not in NEEDS_MODEL_TIERS:
            # M2：档位现在是**被消费的**（plugin_requirements 据此判缺口），词法错了会静默永远满足。
            errors.append(f"未知 needs_model 档位 {value!r}（允许：{'/'.join(NEEDS_MODEL_TIERS)}）")
    return errors


def _declared_permission(manifest: PluginManifest, contribution: Contribution) -> bool:
    spec = CONTRIBUTION_PERMISSION.get(contribution.kind)
    if spec is None:
        return True
    prefix, key = spec
    if prefix == "provider":
        # provider_endpoint 的权限写作 provider:<插件 id>，避免插件冒充别的网关。
        wanted = f"provider:{manifest.id}"
    else:
        wanted = f"{prefix}:{contribution.get(key)}"
    return wanted in manifest.permissions


def _cross_check_errors(manifest: PluginManifest) -> list[str]:
    """permissions 与 contributions 交叉校验：贡献了却没声明权限 ⇒ 拒载。

    `source=builtin` 在迁移期只警告不阻断（既有内置插件还没补齐权限声明）；
    `user`/`external` 强制。
    """
    errors: list[str] = []
    for contribution in manifest.contributions:
        spec = CONTRIBUTION_PERMISSION.get(contribution.kind)
        if spec is None or _declared_permission(manifest, contribution):
            continue
        prefix, key = spec
        wanted = f"provider:{manifest.id}" if prefix == "provider" else f"{prefix}:{contribution.get(key)}"
        message = f"贡献了 {contribution.kind} 却没声明权限 {wanted}"
        if manifest.source == SOURCE_BUILTIN:
            _LOG.warning("插件 %s：%s（迁移期只警告）", manifest.id, message)
        else:
            errors.append(message)
    return errors


def _check_ref_importable(ref: str) -> None:
    """内置插件的引用必须「可导入可调用」（复用 capability_registry 的既有口径）。"""
    module_name, _, attr = ref.partition(":")
    module = importlib.import_module(module_name)
    target = getattr(module, attr, None)
    if target is None:
        raise ValueError(f"引用 {ref} 的 {attr} 在 {module_name} 中不存在")
    if not callable(target):
        raise ValueError(f"引用 {ref} 不可调用")


# ── 装载 ────────────────────────────────────────────────────────────────────

def plugins_dir() -> Path:
    return DATA_DIR / _PLUGINS_DIRNAME


def disabled_path() -> Path:
    return plugins_dir() / _DISABLED_FILENAME


def read_disabled() -> set[str]:
    """读禁用清单；损坏时按「空清单」处理（宁可少禁一个，也不让启动失败）。"""
    path = disabled_path()
    if not path.is_file():
        return set()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:  # noqa: BLE001 [EXC-留痕] 清单损坏只告警，禁用态回退为空
        _LOG.warning("插件禁用清单损坏，按空清单处理：%s", exc)
        return set()
    items = data.get("disabled") if isinstance(data, dict) else data
    if not isinstance(items, list):
        return set()
    return {str(item).strip() for item in items if str(item).strip()}


def write_disabled(ids: set[str]) -> None:
    path = disabled_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"disabled": sorted(ids)}
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


# ── 随包出厂插件（2026-12-06：手机端独立运行账号池） ──────────────────────────
#
# 背景：Android 上 APK 只带 `libpython3.13.so`，**没有可执行的 python CLI**，
# `plugin_gateway_host` 的"插件以自己的进程运行"在手机上起不来。要让账号池在手机上
# 独立跑，只能在核心进程内起网关——这直接撞到本模块开头那条红线
# （外部插件代码不在核心进程内执行）。
#
# 收口口径（2026-12-06 用户拍板）：红线针对的是**用户自行安装的第三方插件**；
# 随 APK 出厂、与 App 同一签名的插件是另一档信任。因此单独登记、单独放行：
#   · `_bundled_plugins/` 是打包时同步进源码树的出厂插件包（桌面开发树里通常不存在）；
#   · 首次启动把包的**代码**播种进 `DATA_DIR/plugins/<id>`，并在 `.bundled.json` 写下指纹；
#   · `plugin_gateway_host` 的进程内分支**只认** `.bundled.json` 里登记过的 id。
# 🔴 登记表只由本模块写，`install_plugin.py` 永不写——用户自己装一份同名插件拿不到这条路。

#: 出厂插件包的来源目录名（与 `app/` 同级）。
_BUNDLED_DIRNAME = "_bundled_plugins"
#: 出厂登记表文件名（放在 `plugins/` 内；装载器只扫子目录，不会把它当插件）。
BUNDLED_REGISTRY_FILENAME = ".bundled.json"
#: 参与指纹与播种的代码后缀。`data/`、测试、缓存一律不碰。
_BUNDLED_SUFFIXES = (".py", ".json", ".wasm", ".md")


def bundled_source_dir() -> Path:
    """出厂插件包的来源目录；不存在（桌面开发树）时播种直接空转。

    为什么先 `import`：打包后 Chaquopy 把 `src/main/python` 编成 `app.imy`（zip + pyc），
    `Path(__file__).parent.parent / "_bundled_plugins"` 只是个不存在的合成路径。出厂包由
    `build.gradle.kts` 的 `extractPackages("_bundled_plugins")` 解压成**真实目录**，
    导入它拿 `__file__` 才是可靠定位。
    """
    try:
        package = importlib.import_module(_BUNDLED_DIRNAME)
    except Exception:  # noqa: BLE001 [EXC-留痕] 桌面没有这个包，退化成同级路径
        package = None
    origin = getattr(package, "__file__", None)
    if origin:
        return Path(origin).resolve().parent
    return Path(__file__).resolve().parent.parent / _BUNDLED_DIRNAME


def bundled_registry_path() -> Path:
    return plugins_dir() / BUNDLED_REGISTRY_FILENAME


def read_bundled_registry() -> dict[str, dict[str, Any]]:
    """读出厂登记表；损坏时按空表处理（宁可少放行一个，也不让启动失败）。"""
    path = bundled_registry_path()
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:  # noqa: BLE001 [EXC-留痕] 登记表损坏只告警
        _LOG.warning("出厂插件登记表损坏，按空表处理：%s", exc)
        return {}
    items = data.get("plugins") if isinstance(data, dict) else None
    if not isinstance(items, dict):
        return {}
    return {str(key): value for key, value in items.items() if isinstance(value, dict)}


def is_bundled(plugin_id: str) -> bool:
    """该插件是不是**随包出厂、由本模块播种**的那一份。

    进程内宿主的唯一放行判据（`plugin_gateway_host._start_inproc`）。用户自己装一份
    同名插件时登记表里没有它 ⇒ 仍然只有"独立子进程"那条路（手机上没有 ⇒ 如实失败）。
    """
    return plugin_id in read_bundled_registry()


def _bundled_fingerprint(root: Path) -> str:
    """出厂包的代码指纹（相对路径 + 字节；不含 `data/`、测试与缓存）。"""
    digest = hashlib.sha256()
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.suffix not in _BUNDLED_SUFFIXES:
            continue
        rel = path.relative_to(root)
        if rel.parts[0] in ("data", "__pycache__") or path.name.startswith("test_"):
            continue
        digest.update(rel.as_posix().encode("utf-8"))
        digest.update(b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()


def _copy_bundled_code(source: Path, target: Path) -> int:
    """把出厂包的**代码**复制到 target；`data/`（用户号池）一个字节都不碰。"""
    copied = 0
    for path in sorted(source.rglob("*")):
        if not path.is_file() or path.suffix not in _BUNDLED_SUFFIXES:
            continue
        rel = path.relative_to(source)
        if rel.parts[0] in ("data", "__pycache__") or path.name.startswith("test_"):
            continue
        dest = target / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, dest)
        copied += 1
    return copied


def seed_bundled_plugins() -> list[str]:
    """把随包出厂的插件播种进 `DATA_DIR/plugins/`（首次启动 / 出厂包更新时）。

    幂等：指纹没变就什么都不做。四条边界：

    1. **不覆盖用户装的那一份**：目录已存在但登记表里没有它 ⇒ 判为用户自装，原样跳过
       （否则升级 APK 会把用户自己升级过的插件打回去）；
    2. **不碰 `data/`**：号池凭据是用户数据，任何情况下都不复制、不删除；
    3. **坏包只跳过**：manifest 不合法只记日志，不让核心启动失败；
    4. **与内置插件撞 id 时内置优先**：出厂包不落地。

    ⚠ 已知边界：按文件覆盖，不删除"新包里已移除"的旧文件。出厂包只增不改文件名时无影响；
    真要删文件，得靠换 id 或用户 `install_plugin.py remove`。
    """
    source_root = bundled_source_dir()
    if not source_root.is_dir():
        return []
    registry = read_bundled_registry()
    seeded: list[str] = []
    changed = False
    for package in sorted(source_root.iterdir()):
        if not package.is_dir() or package.name.startswith((".", "_")):
            continue
        manifest_file = package / "plugin.json"
        if not manifest_file.is_file():
            continue
        try:
            manifest = parse_manifest_file(manifest_file, source=SOURCE_USER)
        except (OSError, ValueError, json.JSONDecodeError) as exc:  # noqa: BLE001 [EXC-留痕] 坏包只跳过
            _LOG.warning("出厂插件 %s 的 plugin.json 无法解析，跳过：%s", package.name, exc)
            continue
        if manifest.id in _BUILTINS:
            _LOG.warning("出厂插件 %s 与内置插件 id 冲突，跳过播种", manifest.id)
            continue
        target = plugins_dir() / manifest.id
        recorded = registry.get(manifest.id)
        fingerprint = _bundled_fingerprint(package)
        if target.exists() and recorded is None:
            _LOG.info("插件目录 %s 已存在且非出厂播种，保留用户那一份", target)
            continue
        if recorded is not None and str(recorded.get("fingerprint") or "") == fingerprint:
            continue
        plugins_dir().mkdir(parents=True, exist_ok=True)
        copied = _copy_bundled_code(package, target)
        registry[manifest.id] = {
            "fingerprint": fingerprint,
            "version": manifest.version,
        }
        changed = True
        seeded.append(manifest.id)
        _LOG.warning("出厂插件 %s v%s 已播种（%d 个代码文件）",
                     manifest.id, manifest.version, copied)
    if changed:
        bundled_registry_path().write_text(
            json.dumps({"plugins": registry}, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
    return seeded


def register_builtin(manifest: PluginManifest) -> None:
    """内置插件登记（`app/builtin_plugins` 包唯一调用方）。重复 id 立即报错。"""
    if manifest.id in _BUILTINS:
        raise ValueError(f"内置插件 id 重复：{manifest.id}")
    manifest = _with_source(manifest, SOURCE_BUILTIN)
    errors = validate_manifest(manifest)
    fatal = [e for e in errors if "没声明权限" not in e]
    if fatal:
        raise ValueError(f"内置插件 {manifest.id} 非法：{'；'.join(fatal)}")
    _BUILTINS[manifest.id] = manifest


def _with_source(manifest: PluginManifest, source: str) -> PluginManifest:
    if manifest.source == source:
        return manifest
    return PluginManifest(
        id=manifest.id, label=manifest.label, version=manifest.version,
        api_version=manifest.api_version, source=source,
        description=manifest.description, permissions=manifest.permissions,
        contributions=manifest.contributions, entry=manifest.entry,
    )


def _manifest_from_json(raw: Any, source: str) -> PluginManifest:
    if not isinstance(raw, dict):
        raise ValueError("plugin.json 必须是对象")
    contributions = tuple(parse_contribution(item) for item in (raw.get("contributions") or []))
    permissions = tuple(str(p) for p in (raw.get("permissions") or []))
    try:
        api_version = int(raw.get("api_version"))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        api_version = 0
    return PluginManifest(
        id=str(raw.get("id") or ""),
        label=str(raw.get("label") or ""),
        version=str(raw.get("version") or ""),
        api_version=api_version,
        source=source,
        description=str(raw.get("description") or ""),
        permissions=permissions,
        contributions=contributions,
        entry=str(raw.get("entry") or ""),
    )


def _load_one(manifest: PluginManifest) -> PluginRecord:
    """校验并登记一个插件；失败只影响自己，返回 failed 记录而不是抛给调用方。"""
    errors = validate_manifest(manifest)
    if manifest.api_version != PLUGIN_API_VERSION:
        return PluginRecord(manifest, STATE_INCOMPATIBLE, "；".join(errors))
    if errors:
        return PluginRecord(manifest, STATE_FAILED, "；".join(errors))
    if manifest.source == SOURCE_BUILTIN:
        try:
            if manifest.entry:
                _check_ref_importable(manifest.entry)
            for contribution in manifest.contributions:
                for name in REF_FIELDS:
                    ref = contribution.get(name)
                    if ref:
                        _check_ref_importable(ref)
        except Exception as exc:  # noqa: BLE001 [EXC-留痕] 引用失效只判该插件 failed，不影响其它插件
            _LOG.warning("插件 %s 引用校验失败：%s", manifest.id, exc)
            return PluginRecord(manifest, STATE_FAILED, f"引用不可用：{exc}")
    return PluginRecord(manifest, STATE_ENABLED)


def _load_builtin_manifests() -> None:
    """把内置清单登记进 `_BUILTINS`。幂等；**延迟 import** 以避免与清单包的循环导入。"""
    from app.builtin_plugins import builtin_manifests

    for manifest in builtin_manifests():
        if manifest.id not in _BUILTINS:
            register_builtin(manifest)


def load_all(*, base_dir: Path | None = None) -> dict[str, Any]:
    """装载全部插件：内置（编译期已登记）+ 外部目录扫描；返回装载报告。

    幂等：重复调用先清空运行时视图再重建。禁用清单在装载时生效（禁用 ⇒ 不进登记表）。
    单插件失败记 `failed` 并继续——**不得**让一个坏插件挡住核心启动。
    """
    with _LOCK:
        _PLUGINS.clear()
        _CONTRIBUTIONS.clear()
        _load_builtin_manifests()
        disabled = read_disabled()
        for plugin_id in sorted(_BUILTINS):
            manifest = _BUILTINS[plugin_id]
            if plugin_id in disabled:
                _PLUGINS[plugin_id] = PluginRecord(manifest, STATE_DISABLED, "在禁用清单中")
                continue
            record = _load_one(manifest)
            _PLUGINS[plugin_id] = record
            if record.state == STATE_ENABLED:
                _index_contributions(manifest)
        for dirname, external, parse_error in _scan_external(
                base_dir if base_dir is not None else plugins_dir()):
            if external is None:
                placeholder = PluginManifest(
                    id=dirname.lower(), label=dirname, version="", api_version=0,
                    source=SOURCE_USER,
                )
                _PLUGINS[placeholder.id] = PluginRecord(placeholder, STATE_FAILED, parse_error)
                continue
            if external.id in _PLUGINS:
                _PLUGINS[external.id] = PluginRecord(
                    external, STATE_FAILED, "插件 id 与已装载插件重复")
                continue
            record = PluginRecord(external, STATE_DISABLED, "在禁用清单中") \
                if external.id in disabled else _load_one(external)
            _PLUGINS[external.id] = record
            if record.state == STATE_ENABLED:
                _index_contributions(external)
        report = {
            "api_version": PLUGIN_API_VERSION,
            "counts": _count_states(),
            "plugins": [record.to_dict() for record in _sorted_records()],
        }
        _LOG.info("插件装载完成：%s", report["counts"])
        return report


def parse_manifest_file(path: Path, *, source: str = SOURCE_USER) -> PluginManifest:
    """读一个 `plugin.json` 并规整成 manifest（**只解析不登记、不 import 任何东西**）。

    安装器与装载器共用这一处解析：两份实现一定会漂移，而 manifest 是唯一身份真源。
    解析失败抛 ValueError / OSError，由调用方决定是"拒装"还是"记一条 failed"。
    """
    if source not in SOURCES:
        raise ValueError(f"source 非法：{source!r}")
    raw = json.loads(path.read_text(encoding="utf-8"))
    return _manifest_from_json(raw, source)


def _scan_external(directory: Path) -> list[tuple[str, PluginManifest | None, str]]:
    """扫 `DATA_DIR/plugins/<id>/plugin.json`，返回 (目录名, manifest|None, 解析错误)。

    目录不存在/为空是正常态（零插件 = 零贡献）。坏 manifest 只产出**一条 failed**，
    不阻断其余插件，也不让启动失败。
    """
    found: list[tuple[str, PluginManifest | None, str]] = []
    if not directory.is_dir():
        return found
    for child in sorted(directory.iterdir()):
        if not child.is_dir() or child.name.startswith((".", "_")):
            continue
        manifest_file = child / "plugin.json"
        if not manifest_file.is_file():
            # 目录里只有 disabled.json 之类的运行态文件，不算插件。
            continue
        try:
            found.append((child.name, parse_manifest_file(manifest_file, source=SOURCE_USER), ""))
        except (OSError, ValueError, json.JSONDecodeError) as exc:  # noqa: BLE001 [EXC-留痕] 坏 manifest 只记一条 failed，不阻断其余插件
            _LOG.warning("插件目录 %s 的 plugin.json 无法解析：%s", child.name, exc)
            found.append((child.name, None, f"plugin.json 无法解析：{exc}"))
    return found


def _index_contributions(manifest: PluginManifest) -> None:
    for contribution in manifest.contributions:
        _CONTRIBUTIONS.setdefault(contribution.kind, []).append(contribution)


def _count_states() -> dict[str, int]:
    counts = {STATE_ENABLED: 0, STATE_DISABLED: 0, STATE_FAILED: 0, STATE_INCOMPATIBLE: 0}
    for record in _PLUGINS.values():
        counts[record.state] = counts.get(record.state, 0) + 1
    return counts


def _sorted_records() -> list[PluginRecord]:
    return [_PLUGINS[k] for k in sorted(_PLUGINS)]


# ── 查询 / 启停 ─────────────────────────────────────────────────────────────

def list_plugins() -> list[dict[str, Any]]:
    with _LOCK:
        return [record.to_dict() for record in _sorted_records()]


def get_plugin(plugin_id: str) -> dict[str, Any] | None:
    with _LOCK:
        record = _PLUGINS.get(plugin_id)
        return record.to_dict() if record else None


def contributions(kind: str = "") -> list[Contribution]:
    """运行时登记表视图。`kind` 为空时返回全部（按 kind 排序，稳定的遍历顺序）。"""
    with _LOCK:
        if kind:
            return list(_CONTRIBUTIONS.get(kind, []))
        out: list[Contribution] = []
        for name in sorted(_CONTRIBUTIONS):
            out.extend(_CONTRIBUTIONS[name])
        return out


def _tiers_of(manifest: PluginManifest) -> list[str]:
    """manifest 声明的模型档位（`needs_model:<tier>` → tier），保持声明顺序去重。"""
    tiers: list[str] = []
    for perm in manifest.permissions:
        prefix, _, value = str(perm or "").strip().partition(":")
        if prefix == "needs_model" and value and value not in tiers:
            tiers.append(value)
    return tiers


def plugin_providers() -> list[dict[str, Any]]:
    """**M2 的第二段消费面**：把 enabled 插件的 `provider_endpoint` 摊成「可添加的外部网关」。

    这是「插件声明的网关能真被用上」的唯一入口。刻意只输出**声明**、不碰凭据：
    `auth:"user_state"` 的语义是"密钥由核心从 user_state 代取"，所以这里既不给 key、
    也不生成 key——前端拿这份清单去建一张标准 `api` 模型卡，key 仍由用户在模型卡上填。
    插件**永远拿不到**密钥，这是红线在 M2 的落点。

    `default_model` 是可选声明（`plugin.json` 里没写就留空），前端据此预填模型名；
    没有它也能添加，只是用户得自己填模型。
    """
    with _LOCK:
        records = list(_sorted_records())
    out: list[dict[str, Any]] = []
    for record in records:
        manifest = record.manifest
        if record.state != STATE_ENABLED or manifest is None:
            continue
        for contribution in manifest.contributions:
            if contribution.kind != "provider_endpoint":
                continue
            out.append({
                "plugin_id": manifest.id,
                "plugin_label": manifest.label,
                "id": str(contribution.get("id") or manifest.id),
                "base_url": str(contribution.get("base_url") or ""),
                "default_model": str(contribution.get("default_model") or ""),
                "auth": str(contribution.get("auth") or ""),
                # M3 第二段：渠道归属的来源（可选）。声明了才能按渠道分组。
                "channels_url": str(contribution.get("channels_url") or ""),
                "channels_format": str(contribution.get("channels_format") or ""),
                # M5：插件自带网关进程（可选）。声明了核心才负责拉起与探活。
                "command": str(contribution.get("command") or ""),
                "args": list(contribution.get("args") or []),
                "ready_url": str(contribution.get("ready_url") or ""),
            })
    return out


def _find_provider(provider_id: str) -> dict[str, Any] | None:
    for item in plugin_providers():
        if item["id"] == provider_id:
            return item
    return None


def _probe_client(base_url: str) -> requests.Session:
    """探测用的 Session：回环地址强制不读系统代理。

    为什么必须用 Session 而不是 `requests.get(trust_env=…)`：`trust_env` 是 **Session 属性**，
    不是请求参数——2026-11-29 真机实测 `requests.get(..., trust_env=False)` 直接抛
    `TypeError: Session.request() got an unexpected keyword argument 'trust_env'`。
    单测 monkeypatch 了 `requests.get`，这个错只有真请求才会暴露。

    `trust_env=True` 在 Windows 下读 WinINET 系统代理，会把 `127.0.0.1:<relay 端口>` 的请求
    转给 Clash，表现为超时/502（`llm._is_local_url` 对对话链早已禁用它，这里同口径）。
    """
    host = ""
    rest = (base_url or "").split("//", 1)[-1]
    if rest.startswith("["):
        host = rest.split("]", 1)[0].lstrip("[")
    else:
        host = rest.split("/", 1)[0].split(":", 1)[0]
    loopback = host in ("localhost", "127.0.0.1", "::1", "0.0.0.0")
    session = requests.Session()
    session.trust_env = not loopback
    return session


def _probe_get(url: str, base_url: str, headers: dict[str, str] | None = None) -> requests.Response:
    """单次探测请求（每次独立 Session，用完即关）。"""
    session = _probe_client(base_url)
    try:
        return session.get(url, timeout=_PROBE_TIMEOUT, allow_redirects=False, headers=headers or {})
    finally:
        session.close()


def _get_json(url: str, base_url: str) -> Any:
    """读一个 JSON 端点；失败抛 requests.RequestException / ValueError，由调用方降级。"""
    response = _probe_get(url, base_url)
    if response.status_code != 200:
        raise ValueError(f"{url} 返回 {response.status_code}")
    return response.json()


def _read_simple_channels(provider: dict[str, Any], channels_base: str,
                          started: float) -> dict[str, Any]:
    """读 `simple` 格式的渠道清单（2026-12-01）。

    ## 格式约定

    `GET {channels_base}/channels` 返回：

    ```json
    {"channels": [{"id": "trae", "name": "TRAE", "models": ["glm-5.3", ...]}]}
    ```

    **归属由插件给出**，核心只做校验与脱敏 —— 不像 `xdpool` 那样要
    核心去拼 `/channels` + `/status` + `/aggregate` 三张表。

    ## 为什么加这个格式

    用户要求对话模型按**渠道**分组（「不是 127.0.0.1，而是 trae…再是
    workbuddy 国际版」）。而号池本来就知道每个模型属于哪个渠道，
    `xdpool` 那套适配对它没有必要，强行套反而容易拼错。

    ## 安全口径

    与其它通道一致：只取 id/name/models，**不碰凭据与账号信息**；
    读不到就如实报错，不假装成功。

    鉴权：走与「探测模型」同一套口径 —— **回环地址由核心代取网关口令**
    （`_resolve_gateway_key`）。号池的 `/channels` 与 `/v1/models`
    用同一把 key，两边可见性必须一致。
    """
    token = _resolve_gateway_key(provider, channels_base, "")
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    try:
        response = _probe_get(f"{channels_base}/channels", channels_base, headers)
        if response.status_code != 200:
            raise ValueError(f"{channels_base}/channels 返回 {response.status_code}")
        raw = response.json()
    except (requests.RequestException, ValueError) as exc:
        return {"ok": False, "reason": f"读渠道清单失败：{str(exc)[:160]}",
                "channels": [], "providers": []}

    rows = raw.get("channels") if isinstance(raw, dict) else None
    if not isinstance(rows, list):
        return {"ok": False, "reason": "渠道清单格式不对（缺 channels 数组）",
                "channels": [], "providers": []}

    channels: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        channel_id = str(row.get("id") or "").strip()
        if not channel_id or channel_id in seen:
            continue
        seen.add(channel_id)
        models = [str(m) for m in (row.get("models") or []) if str(m).strip()]
        # 显示名（2026-12-03）：插件可以额外给一个与 `models` **一一对应**的
        # `model_labels`。`models` 永远是**调用时要发的 id**，绝不能换成显示名
        # （换了上游全部 404）；显示名只是为了界面上别露出 `smodel`/`dfmodel`
        # 这种内部代号。
        raw_labels = row.get("model_labels")
        labels: list[str] = []
        if isinstance(raw_labels, list):
            for index, model in enumerate(models):
                label = ""
                if index < len(raw_labels):
                    label = str(raw_labels[index] or "").strip()
                labels.append(label or model)
        else:
            labels = list(models)
        channels.append({
            "id": channel_id,
            "name": str(row.get("name") or channel_id),
            "org": "",
            "login_kind": "",
            "owned_by_pool": True,
            "models": models,
            # 与 `models` 同序同长：前端按下标对齐取显示名。
            "model_labels": labels,
            "model_count": len(models),
        })

    return {
        "ok": True,
        "reason": "",
        "latency_ms": int((time.monotonic() - started) * 1000),
        "channels": channels,
        # `simple` 格式没有独立的聚合 provider 体系 —— 如实给空表，
        # 不要让前端以为"读到了但没有"。
        "providers": [],
        "status_models": [],
        "shim": {},
    }


def provider_channels(provider_id: str) -> dict[str, Any]:
    """**M3 第二段：渠道归属**——把插件声明的渠道清单摊成「渠道 → 模型」。

    为什么需要它：DSH 的 `/v1/models` 只是**扁平列表**，没有"哪个模型属于哪个渠道"这层归属。

    🔴 **真实数据是两套互不相干的体系**（2026-11-29 实测 dsh-xdpool 3.0.7，别凭印象改）：

    | 体系 | 数据源 | 实测规模 | 说明 |
    |---|---|---|---|
    | **号池渠道** | `/channels` + `/status.models` | 24 个渠道（CodeArts/TRAE/Qoder/豆包…） | 登录后模型进 `status.models`（33 个），经 shim 对外 |
    | **聚合 provider** | `/aggregate.providers[]` | 77 个（Anthropic/Alibaba/Baidu…） | 多为 apikey，各自独立 |

    **两套的 id 完全不重叠**：24 个渠道在 aggregate 里一个都没有，aggregate 的 77 个在 channels 里也没有。
    所以**不能按 id 硬拼**——早先的实现把它们混成一张表，结果 24 个渠道全挂空模型、
    71 个 provider 被误当成"渠道"（2026-11-29 修）。这里改为分开返回两组。

    `status.models` 的 33 个模型只有 12 个能在 aggregate 找到归属，其余 21 个
    （`hy4std`/`glm-5.4`/`kimi-k3-1`…）就是**号池渠道自己的模型**，aggregate 根本不管。

    🔴 **这是 XD Pool 专用格式适配，不是通用协议**：`plugin.json` 里用
    `provider_endpoint.channels_format = "xdpool"` 显式声明才会走这条解析。

    脱敏：账号昵称/凭据/积分一律不取。渠道只留 id/name/org/login_kind/owned_by_pool，
    provider 只留 id/name/category/format/configured 与模型 id。
    """
    provider = _find_provider(provider_id)
    if provider is None:
        return {"ok": False, "reason": f"没有这个插件网关：{provider_id}", "channels": [], "providers": []}
    channels_base = str(provider.get("channels_url") or "").rstrip("/")
    if not channels_base:
        return {"ok": False, "reason": "该网关没有声明渠道清单地址（channels_url）",
                "channels": [], "providers": []}

    started = time.monotonic()
    # `simple` 格式：插件自己给出归属，核心不再拼表（2026-12-01）。
    #
    # 🔴 这个分支必须在下面的"格式校验"**之前**：校验是对 `xdpool`
    # 那套三表拼装说的，`simple` 不走它。早先顺序写反，于是
    # `simple` 在这里就被判"未知格式"挡回去了（改了没生效，查了一轮）。
    if str(provider.get("channels_format") or "") == "simple":
        return _read_simple_channels(provider, channels_base, started)

    if str(provider.get("channels_format") or "") != "xdpool":
        return {"ok": False,
                "reason": f"未知的渠道清单格式：{provider.get('channels_format')!r}（目前只支持 xdpool/simple）",
                "channels": [], "providers": []}

    try:
        raw_channels = _get_json(f"{channels_base}/channels", channels_base)
    except (requests.RequestException, ValueError) as exc:
        return {"ok": False, "reason": f"读渠道清单失败：{str(exc)[:160]}",
                "channels": [], "providers": []}
    # 下面两个都只是"补充信息"：读不到就退化成空，不让整件事失败。
    try:
        raw_status = _get_json(f"{channels_base}/status", channels_base)
    except (requests.RequestException, ValueError):
        raw_status = {}
    try:
        raw_aggregate = _get_json(f"{channels_base}/aggregate", channels_base)
    except (requests.RequestException, ValueError):
        raw_aggregate = {}

    # ── 组一：号池渠道（登录得到的那种）。不跨表拼模型。 ──
    channels: list[dict[str, Any]] = []
    seen_channel: set[str] = set()
    for row in (raw_channels.get("channels") if isinstance(raw_channels, dict) else None) or []:
        if not isinstance(row, dict):
            continue
        cid = str(row.get("id") or "").strip()
        if not cid or cid in seen_channel:
            continue
        seen_channel.add(cid)
        channels.append({
            "id": cid,
            "name": str(row.get("name") or cid),
            "org": str(row.get("org") or ""),
            # 这四个是**真的会因渠道而异**的维度（实测四种登录形态并存），别丢。
            "login_kind": str(row.get("loginKind") or ""),
            "owned_by_pool": bool(row.get("ownedByPool")),
            "models": [],
            "model_count": 0,
        })

    # status.models 是号池这一侧的全部模型；它不带渠道字段，所以只能挂在"号池"这个集合上，
    # 而不是硬塞给某个渠道——那正是早先实现搞错的地方。
    status_models = [
        str(item.get("id"))
        for item in (raw_status.get("models") if isinstance(raw_status, dict) else None) or []
        if isinstance(item, dict) and item.get("id")
    ]

    # ── 组二：聚合 provider（第三方 API，与号池无关，id 空间与渠道不重叠）。 ──
    providers: list[dict[str, Any]] = []
    seen_provider: set[str] = set()
    for row in (raw_aggregate.get("providers") if isinstance(raw_aggregate, dict) else None) or []:
        if not isinstance(row, dict):
            continue
        pid = str(row.get("id") or "").strip()
        if not pid or pid in seen_provider:
            continue
        seen_provider.add(pid)
        models = [str(m) for m in (row.get("models") or []) if str(m).strip()]
        providers.append({
            "id": pid,
            "name": str(row.get("name") or pid),
            "category": str(row.get("category") or ""),
            # 协议真的会不同（实测 openai-chat / anthropic-messages / openai-responses）。
            "format": str(row.get("format") or ""),
            "configured": bool(row.get("configured")),
            "models": models,
            "model_count": len(models),
        })

    shim = raw_status.get("shim") if isinstance(raw_status, dict) else None
    return {
        "ok": True,
        "reason": "",
        "latency_ms": int((time.monotonic() - started) * 1000),
        "channels": channels,
        "providers": providers,
        # 号池侧全部可用模型 + 对外通道：这一侧只有一条 shim 通道。
        "pool_models": status_models,
        "shim_base_url": str(shim.get("baseUrl") or "") if isinstance(shim, dict) else "",
    }


def plugin_renderers(*, executable_only: bool = False) -> list[dict[str, Any]]:
    """**M4 第一段**：`media_renderer` 贡献点摊成渲染器清单。

    🔴 **为什么默认不真注册**：渲染器是一个**可执行函数**（吃 SceneRequest 出图片地址）。
    外部插件代码不执行是 M0 起就立着的红线（没有沙箱前 import 未知代码＝任意代码执行），
    所以这里分两层：

    - `executable_only=True` ⇒ **只返回 builtin 插件**的渲染器（代码是我们自己的，可安全 importlib）；
      接线方（`media_renderers.install()`）只拿这一批去真注册。
    - 默认 ⇒ 返回**全部**声明（含外部），但 `executable=False` 标记，供面板显示
      「这个格式由某插件声明，但它不是内置插件，当前不会真的出图」。

    **降级语义**：外部插件声明了没注册 ⇒ `available_formats()` 里没有它 ⇒ 出图时按「未注册」
    降级（`get_renderer` 返回 None 由调用方跳过），**不会静默假成功**。
    """
    with _LOCK:
        records = list(_sorted_records())
    out: list[dict[str, Any]] = []
    for record in records:
        manifest = record.manifest
        if record.state != STATE_ENABLED or manifest is None:
            continue
        executable = manifest.source == SOURCE_BUILTIN
        if executable_only and not executable:
            continue
        for contribution in manifest.contributions:
            if contribution.kind != "media_renderer":
                continue
            out.append({
                "plugin_id": manifest.id,
                "plugin_label": manifest.label,
                "source": manifest.source,
                "media": str(contribution.get("media") or ""),
                "format": str(contribution.get("format") or ""),
                "factory_ref": str(contribution.get("factory_ref") or ""),
                "executable": executable,
            })
    return out


def plugin_panels(plugin_id: str = "", *, with_data: bool = True) -> list[dict[str, Any]]:
    """**v0.4/v0.5**：插件声明的**声明式面板**（页面结构 + 控件），核心据此渲染。

    与 `plugin_views()` 的关系：`view` 决定"侧栏有没有这一格"，`panels` 决定"点进去看到什么"。
    一个插件可以有多块面板（对应 DSH 那种"账号池 / 网关 / 备份"子页）。

    🔴 红线延续：插件交的是**数据**（我要一个统计条、一个分组列表、一排按钮），
    不是组件、不是脚本。控件与动作都在白名单内（见 `app.plugin_panels`）。

    **v0.5 数据绑定**：`view` 贡献点可带 `data_sources`（插件声明的只读 JSON 端点），
    核心**代取**后把控件里的 `from` / `value_from` / `text_from` 换成真值。
    `with_data=False` 时只返回结构（调试用），不做网络请求。
    """
    with _LOCK:
        records = list(_sorted_records())
    out: list[dict[str, Any]] = []
    for record in records:
        manifest = record.manifest
        if record.state != STATE_ENABLED or manifest is None:
            continue
        if plugin_id and manifest.id != plugin_id:
            continue
        collected: list[dict[str, Any]] = []
        sources: dict[str, dict[str, str]] = {}
        for contribution in manifest.contributions:
            if contribution.kind != "view":
                continue
            collected.extend(plugin_panels_mod.parse_panels(contribution.get("panels")))
            sources.update(plugin_panels_mod.parse_data_sources(contribution.get("data_sources")))
        if not collected:
            continue
        entry: dict[str, Any] = {
            "plugin_id": manifest.id,
            "plugin_label": manifest.label,
            "panels": collected,
        }
        if sources and with_data:
            fetched = plugin_panels_mod.fetch_sources(sources, plugin_id=manifest.id)
            entry["panels"] = [
                plugin_panels_mod.resolve_panel(panel, fetched["data"]) for panel in collected
            ]
            entry["data_errors"] = fetched["errors"]
            # 原始数据源随面板一起交出（v0.13）：有些东西**不是控件**，但界面必须拿到
            # 才能干活——典型是粘贴渠道规格（`paste_channels` 的 kind/hint/login_page，
            # 用来渲染粘贴弹窗）。控件绑定只能把值填进某个控件，塞不进"点按钮时才知道"
            # 的场景，所以这里直给。
            #
            # 🔴 安全口径不变：这份数据**是插件自己声明、核心代取**的只读 JSON，
            # 本来就会被渲染进界面（`resolve_panel` 已把它摊到控件上）；这里只是
            # 多给一个"原样"的入口，没有引入任何新的信任边界。
            entry["data"] = fetched["data"]
        out.append(entry)
    return out


def plugin_turn_stages() -> list[dict[str, Any]]:
    """**M4 第二段**：`turn_stage` 贡献点摊成管线阶段声明（**只登记、不执行**）。

    回合事务（`roleplay_turn`）是三段式写回的核心，任何插件函数插进去都可能破坏
    写回失败关闭语义（08 篇风险 #6）。所以 M4 只做**可见性**：让用户知道某个插件
    想在哪个阶段插一手，由核心决定要不要接线——**不是**自动执行。

    排序按 `phase` 固定序（assemble→writeback→maintenance）再按 order/插件 id，稳定可测。
    """
    order_of = {"assemble": 0, "writeback": 1, "maintenance": 2}
    with _LOCK:
        records = list(_sorted_records())
    out: list[dict[str, Any]] = []
    for record in records:
        manifest = record.manifest
        if record.state != STATE_ENABLED or manifest is None:
            continue
        for contribution in manifest.contributions:
            if contribution.kind != "turn_stage":
                continue
            order = contribution.get("order")
            out.append({
                "plugin_id": manifest.id,
                "plugin_label": manifest.label,
                "source": manifest.source,
                "phase": str(contribution.get("phase") or ""),
                "stage_ref": str(contribution.get("stage_ref") or ""),
                "order": order if isinstance(order, int) else 100,
                # 与 renderer 同口径：外部插件只声明，不执行。
                "executable": manifest.source == SOURCE_BUILTIN,
            })
    out.sort(key=lambda row: (order_of.get(row["phase"], 99), row["order"], row["plugin_id"]))
    return out


def plugin_agent_routes() -> list[dict[str, Any]]:
    """**M4 第三段**：`agent_route` 贡献点摊成路由声明（**只登记、不执行**）。

    路由表决定「谁被调度、能看见哪些工具」，是安全面（00 篇不变量 1：路由校验永远在核心）。
    外部插件只能声明"我想加一个 route"，**不能**自投 node 实现——注册进实际路由表需要
    核心显式接线（M5 讨论），这里只让声明可见、可审。
    """
    with _LOCK:
        records = list(_sorted_records())
    out: list[dict[str, Any]] = []
    for record in records:
        manifest = record.manifest
        if record.state != STATE_ENABLED or manifest is None:
            continue
        for contribution in manifest.contributions:
            if contribution.kind != "agent_route":
                continue
            out.append({
                "plugin_id": manifest.id,
                "plugin_label": manifest.label,
                "source": manifest.source,
                "route": str(contribution.get("route") or ""),
                "node_ref": str(contribution.get("node_ref") or ""),
                "executable": manifest.source == SOURCE_BUILTIN,
            })
    return out


def plugin_views() -> list[dict[str, Any]]:
    """**M3 第一段**：把 `view` 贡献点摊成「可注入左侧导航的插件视图」。

    插件靠这个在根功能栏拥有自己的入口（DSH 那边是 `dsh.client` 注入前端卡片，本项目
    红线是**零任意 JS**，所以只给**声明式导航项**：id/label/icon 提示）。
    真正的页面渲染仍由核心负责——`entry` 只是「这个视图属于哪个插件」的标识，**不被 import**。

    只输出 enabled 插件的声明；`nav` 缺省视为不出现在导航里（只做页面，不占位）。
    """
    with _LOCK:
        records = list(_sorted_records())
    out: list[dict[str, Any]] = []
    for record in records:
        manifest = record.manifest
        if record.state != STATE_ENABLED or manifest is None:
            continue
        for contribution in manifest.contributions:
            if contribution.kind != "view":
                continue
            nav = contribution.get("nav")
            nav = nav if isinstance(nav, dict) else {}
            out.append({
                "plugin_id": manifest.id,
                "plugin_label": manifest.label,
                "view_key": str(contribution.get("view_key") or ""),
                # 导航项三件：分组/标签/排序；`nav` 缺省 = 只注册视图、不上导航。
                "section": str(nav.get("section") or ""),
                "label": str(nav.get("label") or contribution.get("view_key") or ""),
                "order": nav.get("order") if isinstance(nav.get("order"), int) else None,
                "entry": str(contribution.get("entry") or ""),
            })
    return out


def _resolve_gateway_key(provider: dict[str, Any], base_url: str, api_key: str) -> str:
    """决定探测网关要用哪把 key（2026-12-01）。

    ## 为什么需要这个函数

    用户报「账号池启用的模型在对话框模型选项里看不到」。链路是：

    1. 面板「添加到对话模型」→ 建一张卡，模型名取 `default_model`；
    2. 点「探测模型」→ 核心代探 `GET {base}/models`。

    而号池网关**要求网关 key**（`/v1/models` 无 key 返回 401）。
    前端根本不知道这把 key（它由插件生成、只存在插件的 state.json 里），
    所以早先探测必然 401 → 模型列表拉不回来 → 用户只看到一张空卡。

    ## 口径

    - **调用方给了 key 就用它**（用户在自己那张卡上填的优先，
      外部网关永远走这条）；
    - 没给、且目标是**本机回环**的插件网关 → 由核心代取（调插件管理面）。
      这是安全的：回环 + 核心自己持有凭据来源 + 插件本来就在本机。
    - 取不到就返回空串（请求会 401，但至少不会挂）。

    🔴 红线不变：**插件仍然拿不到模型密钥**。这里取的是"访问插件网关的口令"，
    方向相反 —— 核心→插件，而不是插件→上游。
    """
    if api_key:
        return api_key
    # 只对回环地址代取：外部网关的 key 必须由用户提供，核心没有也不该有。
    if not _is_loopback_url(base_url):
        return ""
    gateway_url = base_url[:-3] if base_url.endswith("/v1") else base_url
    try:
        # 插件管理面 `/admin/gateway-key` 只在回环可读，返回网关口令。
        endpoint = f"{gateway_url}/admin/gateway-key"
        response = _probe_get(endpoint, gateway_url, plugin_gateway_keys_mod.admin_headers(endpoint))
        if response.status_code != 200:
            return ""
        payload = response.json()
        return str((payload or {}).get("key") or "")
    except (requests.RequestException, ValueError):
        return ""


def _is_loopback_url(raw: str) -> bool:
    """这个地址指向本机吗（用来决定要不要代取网关口令）。"""
    try:
        from urllib.parse import urlparse

        host = (urlparse(raw).hostname or "").lower()
    except ValueError:
        return False
    return host in ("127.0.0.1", "localhost", "::1", "0.0.0.0")


def gateway_api_key_for(base_url: str) -> str:
    """用户建卡时该填哪把 key（2026-12-04 用户报「账号池模型选了却用不了」）。

    ## 为什么需要这个公开入口

    `_resolve_gateway_key` 只在**探测模型**时用。但用户真正踩的坑是：
    建卡 → 卡上 `apiKey` 是空串 → 对话请求 401 `网关 key 无效`。
    探测能过、聊天不能过，因为**探测走了代取、聊天用的是卡上的空值**。

    所以建卡时也要能拿到同一把口令，否则用户看到"模型能选、就是发不出去"。

    ## 红线（与 `plugin_providers` 的约定一致）

    - **只对回环地址返回**：外部网关的 key 核心没有、也不该有；
    - 返回的是"访问本机插件网关的口令"，方向是 核心→插件，
      不是插件→上游 —— **插件仍然拿不到任何模型密钥**；
    - 取不到就返回空串，前端保持"请用户自己填"，不编造。

    调用方：`GET /api/plugins/gateway-key?base_url=...`（前端建卡时取一次）。
    """
    if not _is_loopback_url(base_url):
        return ""
    base = str(base_url or "").strip().rstrip("/")
    gateway_url = base[:-3] if base.endswith("/v1") else base
    try:
        endpoint = f"{gateway_url}/admin/gateway-key"
        response = _probe_get(endpoint, gateway_url, plugin_gateway_keys_mod.admin_headers(endpoint))
        if response.status_code != 200:
            return ""
        payload = response.json()
        return str((payload or {}).get("key") or "")
    except (requests.RequestException, ValueError):
        return ""


def _gateway_base_key(url: str) -> str:
    """比较网关地址：忽略首尾空白、大小写、尾斜杠与 `/v1` 后缀。"""
    text = str(url or "").strip().rstrip("/").lower()
    return text[:-3] if text.endswith("/v1") else text


def resolve_chat_gateway_key(base_url: str) -> str:
    """聊天调用缺 key 时，为**已声明的本地插件网关**代取网关口令（2026-12-16）。

    `pluginGatewaySync` 自动建卡时按设计把 `apiKey` 留空（由核心调用时代取），
    但此前只有探测/渠道两条路走 `_resolve_gateway_key`，聊天路径原样把空 key
    一路送到 `llm.build_model`（回落 `"not-needed"`）→ 401「网关 key 无效」。

    只认 `plugin_providers()` 里声明的 base_url：本机 Ollama 等普通回环端点
    不该被挨个请求 `/admin/gateway-key`；外部网关也永远不代取。
    """
    wanted = _gateway_base_key(base_url)
    if not wanted:
        return ""
    for provider in plugin_providers():
        if _gateway_base_key(str(provider.get("base_url") or "")) != wanted:
            continue
        if not _is_loopback_url(str(provider.get("base_url") or "")):
            return ""
        return gateway_api_key_for(base_url)
    return ""


# services 不能 import 本模块；通过无依赖注册表把解析函数交给聊天/模型构建侧。
plugin_gateway_keys_mod.register_chat_resolver(resolve_chat_gateway_key)


def probe_provider_models(provider_id: str, api_key: str = "") -> dict[str, Any]:
    """**由核心代探**网关的模型列表（`models_ref` 声明的能力，核心实现）。

    为什么不调用插件声明的那个函数：M0 的红线是**外部插件代码一律不执行**（没有沙箱前
    import 未知代码＝任意代码执行）。`models_ref` 因此只作为「这个网关支持模型发现」的
    声明，真正发请求的是核心自己的客户端——参数、超时、代理策略、鉴权来源全在核心手里。

    鉴权：`auth:"user_state"` 表示 key 由核心代取；这里由**调用方**传入（与对话用的是同一把
    用户自己填的 key），插件始终拿不到它。
    """
    provider = _find_provider(provider_id)
    if provider is None:
        return {"ok": False, "reason": f"没有这个插件网关：{provider_id}", "models": []}
    base_url = str(provider["base_url"]).rstrip("/")
    url = f"{base_url}/models"
    token = _resolve_gateway_key(provider, base_url, api_key)
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    started = time.monotonic()
    try:
        response = _probe_get(url, base_url, headers)
        elapsed = int((time.monotonic() - started) * 1000)
        if response.status_code != 200:
            return {"ok": False, "reason": f"{url} 返回 {response.status_code}",
                    "models": [], "latency_ms": elapsed, "source": url}
        payload = response.json()
        rows = payload.get("data") if isinstance(payload, dict) else payload
        models = []
        for item in rows or []:
            if isinstance(item, str):
                models.append(item)
            elif isinstance(item, dict) and item.get("id"):
                models.append(str(item["id"]))
        return {"ok": True, "reason": "", "models": models, "latency_ms": elapsed, "source": url}
    except (requests.RequestException, ValueError) as exc:
        elapsed = int((time.monotonic() - started) * 1000)
        return {"ok": False, "reason": str(exc)[:200], "models": [], "latency_ms": elapsed, "source": url}


def probe_provider_health(provider_id: str) -> dict[str, Any]:
    """探活：先试 `<base>/healthz`，不通再退到 `/models`（很多网关没有 healthz）。

    两档都失败才算不健康，并如实带回最后一次失败原因——**不猜**「大概是没开」。
    """
    provider = _find_provider(provider_id)
    if provider is None:
        return {"ok": False, "reason": f"没有这个插件网关：{provider_id}"}
    base_url = str(provider["base_url"]).rstrip("/")
    # base_url 通常以 /v1 结尾，healthz 在根上；退一层再拼。
    root = base_url[:-3] if base_url.endswith("/v1") else base_url
    last_reason = ""
    for url in (f"{root}/healthz", f"{base_url}/models"):
        started = time.monotonic()
        try:
            response = _probe_get(url, base_url)
            elapsed = int((time.monotonic() - started) * 1000)
            if response.status_code < 400:
                return {"ok": True, "reason": "", "source": url, "latency_ms": elapsed}
            last_reason = f"{url} 返回 {response.status_code}"
        except requests.RequestException as exc:
            last_reason = f"{url}：{str(exc)[:160]}"
    return {"ok": False, "reason": last_reason or "探测失败"}


def plugin_requirements(configured_models: set[str] | frozenset[str]) -> dict[str, Any]:
    """**M2 的消费面**：把插件声明的 `needs_model` 摊成可判定的缺口视图。

    判据与 `capability_registry.with_availability` **同源同义**：同一批档位词法、同一个
    "已配置档位集合"、同样"未满足 ⇒ 可见地标出缺口"。差别只在载体——插件不是能力，
    塞进能力清单会污染 `operation` 空间并让 `plan_validator` 拿它去匹配能力，
    所以这里给一条**平行的只读视图**，`with_availability` 一个字都不动。

    只统计 `enabled` 的插件：禁用/失败/不兼容的插件不产生需求（否则禁用摘掉贡献点后
    仍会在缺口里挂着，等于禁用没生效）。

    `configured_models` 由调用方给（与计划编译那条链一样来自用户的模型配置），
    插件自己**无权**声明"我配好了"。
    """
    configured = {str(item) for item in configured_models}
    with _LOCK:
        records = list(_sorted_records())
    plugins: list[dict[str, Any]] = []
    missing: list[str] = []
    for record in records:
        manifest = record.manifest
        if record.state != STATE_ENABLED or manifest is None:
            continue
        tiers = _tiers_of(manifest)
        if not tiers:
            continue
        unmet = [tier for tier in tiers if tier not in configured]
        for tier in unmet:
            if tier not in missing:
                missing.append(tier)
        plugins.append({
            "id": manifest.id,
            "label": manifest.label,
            "needs_model": tiers,
            "missing_model": unmet,
            "satisfied": not unmet,
        })
    return {
        "configured_models": sorted(configured),
        "tiers": list(NEEDS_MODEL_TIERS),
        "plugins": plugins,
        "missing": missing,
        "ok": not missing,
    }


def set_enabled(plugin_id: str, enabled: bool) -> dict[str, Any]:
    """启停单个插件：禁用 = 从登记表摘除全部贡献点（幂等，不删文件）。

    返回最新的插件快照；未知 id 抛 ValueError（由路由转 404）。
    """
    with _LOCK:
        record = _PLUGINS.get(plugin_id)
        if record is None:
            raise ValueError(f"未知插件：{plugin_id}")
        disabled = read_disabled()
        if enabled:
            disabled.discard(plugin_id)
        else:
            disabled.add(plugin_id)
        write_disabled(disabled)
        _rebuild_index()
        return _PLUGINS[plugin_id].to_dict()


def _rebuild_index() -> None:
    """按当前禁用清单重建运行时视图（幂等）。"""
    global _PLUGINS
    disabled = read_disabled()
    records: dict[str, PluginRecord] = {}
    for plugin_id in sorted(_PLUGINS):
        record = _PLUGINS[plugin_id]
        manifest = record.manifest
        if manifest is None:
            records[plugin_id] = record
            continue
        if plugin_id in disabled:
            records[plugin_id] = PluginRecord(manifest, STATE_DISABLED, "在禁用清单中")
        elif record.state == STATE_DISABLED:
            records[plugin_id] = _load_one(manifest)
        else:
            records[plugin_id] = record
    _PLUGINS = records
    _CONTRIBUTIONS.clear()
    for record in _PLUGINS.values():
        if record.state == STATE_ENABLED and record.manifest is not None:
            _index_contributions(record.manifest)


def load_builtins() -> None:
    """只登记内置清单，不动运行时视图（`scripts/generate_plugin_manifest.py` 用）。"""
    with _LOCK:
        _load_builtin_manifests()


def build_manifest() -> dict[str, Any]:
    """导出随源码发布的内置插件清单（`scripts/generate_plugin_manifest.py` 用）。"""
    return {
        "api_version": PLUGIN_API_VERSION,
        "kinds": list(KINDS),
        "plugins": [manifest.to_manifest() for manifest in (_BUILTINS[k] for k in sorted(_BUILTINS))],
    }


def validate_handlers() -> list[str]:
    """内置插件贡献点引用的可导入校验（manifest `--check` 门禁用）。"""
    errors: list[str] = []
    for plugin_id in sorted(_BUILTINS):
        manifest = _BUILTINS[plugin_id]
        refs = [manifest.entry] if manifest.entry else []
        refs.extend(
            str(contribution.get(name))
            for contribution in manifest.contributions
            for name in REF_FIELDS
            if contribution.get(name)
        )
        for ref in refs:
            try:
                _check_ref_importable(ref)
            except Exception as exc:  # noqa: BLE001 [EXC-留痕] 门禁汇总所有坏引用，缺一即红
                errors.append(f"{plugin_id}: {ref} 不可用（{exc}）")
    return errors


def reset_for_tests() -> None:
    """清空运行时视图与内置登记（测试隔离用；生产代码不得调用）。"""
    with _LOCK:
        _PLUGINS.clear()
        _CONTRIBUTIONS.clear()
        _BUILTINS.clear()
