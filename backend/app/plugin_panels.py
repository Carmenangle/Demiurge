"""插件面板的**声明式 UI 模型**（v0.4）：插件声明页面结构，核心负责渲染。

## 为什么要有它

用户在 Demiurge 里点开一个插件，看到的应该是"这个插件能干什么、我现在是什么状态、
下一步该点哪个按钮"——而不是几个裸按钮（v0.3 的 `PluginSectionView` 就是这样，太弱）。

但红线是**插件前端零任意 JS**：插件不能带 React 组件。所以这里定义一套**声明式控件**：
插件交的是数据（我要一个统计条、一个分组列表、一排按钮），核心把它渲染成界面。

## 三条设计原则

1. **只描述"长什么样"，不描述"怎么算"**。控件要么绑到**核心已知的数据**
   （插件四态、网关进程状态、模型列表…），要么绑到插件声明的**只读数据源**
   （`panel.data_url`，核心代取）。**绝不允许**插件在声明里写表达式或脚本。
2. **动作是白名单**。`action` 只能是核心认识的那几个（启动网关/探测模型/登录…），
   插件声明"这里放一个按钮，点了做 X"，核心决定 X 到底怎么执行。
3. **未知控件降级而不是崩**。插件写了个核心不认识的 `type` ⇒ 渲染成一行说明文字，
   带上原始类型名便于排查；**绝不**因为插件写错就让整个页面白屏。

## 控件清单（`WIDGETS`）

| type | 用途 | 关键字段 |
|---|---|---|
| `stats` | 顶部统计条（账号数/已连/积分…） | `items: [{label, value?/value_from, hint?}]` |
| `list` | 分组列表（渠道 → 账号） | `groups` **或** `from: "源名"` |
| `cards` | 卡片网格（账号卡/模型卡） | `items` **或** `from: "源名"` |
| `actions` | 一排动作按钮 | `items: [{id, label, action, tone?}]` |
| `code` | 等宽文本块（客户端配置 JSON） | `text?/text_from`, `copy?: bool` |
| `hint` | 一段说明 | `text` |
| `divider` | 分隔线 | — |

## 数据绑定（v0.5）

只声明"我要一个统计条、一个列表"还不够——里面得有**真数字**。所以控件可以绑到**数据源**：

```json
"data_sources": {
  "pool": { "url": "http://127.0.0.1:18326/admin/panel-data", "headers": {"Authorization": "Bearer ..."} }
}
```

控件里写 `from: "pool"` 或 `value_from: "pool.accounts"`，**核心去读那份数据再填**。

🔴 **三条硬约束**（这是守住红线的地方）：

1. **数据源地址由插件声明，核心代取**。前端永远不直接连插件，避免"插件拿着浏览器的身份做事"。
2. **路径是只读取值，不是表达式**。`"pool.accounts.total"` 是点分键路径，**不解析运算符**——
   没有 `+`、没有函数调用、没有 `[]` 索引。这样"绑定"不可能变成"脚本"。
3. **取不到就显示占位而不是崩**。路径不存在、数据源超时、返回非 JSON，都渲染成 `—`
   并在同一行给一句原因；**绝不**让一个坏数据源把整个页面打成白屏。

这个表**是合同的一部分**：新增控件要同时改这里、前端渲染器与测试。
"""
from __future__ import annotations

import re
from typing import Any

#: 控件类型 → 必填字段。与模块 docstring 的表保持一致（有测试锁）。
#:
#: ⚠ 「**任一**必填字段满足即可」：`list`/`cards` 可以内联 `groups`/`items`，
#: 也可以用 `from` 绑数据源——只有两者都没有才算非法。早先按"全部必填"判断，
#: 导致绑数据源的列表被当成坏控件静默丢掉（2026-11-30 踩到）。
WIDGETS: dict[str, tuple[str, ...]] = {
    "stats": ("items",),
    "list": ("groups", "from"),
    "cards": ("items", "from"),
    "actions": ("items",),
    # 下拉选择（2026-12-06 用户要求「连接代理的下拉式选项」）。
    # 形态：`{type:"select", id, label, options:[{value,label}], value, action}`
    # 选中后前端调 `action`（必须在 ACTIONS 白名单里），把 value 交给核心。
    "select": ("id", "label", "options", "value", "value_from", "action", "hint"),
    "code": ("text", "text_from"),
    "hint": ("text",),
    "divider": (),
}

#: 允许的动作（白名单）。插件只能声明"放一个会做 X 的按钮"，X 必须是核心认识的。
#:
#: 🔴 **这是安全边界**：动作由核心实现，插件不能借此执行任意代码。
ACTIONS = (
    "gateway.start",      # 拉起插件自带网关进程
    "gateway.stop",       # 停止网关进程
    "gateway.status",     # 查询进程状态
    "gateway.models",     # 探测模型
    "gateway.health",     # 探活
    "gateway.channels",   # 读渠道归属
    "gateway.refresh_models",  # 从上游拉全量模型目录
    "gateway.probe_models",    # **真实探测**每个模型现在能不能用（2026-12-01）
    "gateway.toggle_model",    # 开/关某个模型（需要 item id）
    # 设置上游代理模式（2026-12-06 用户要求「连接代理的下拉式选项」）。
    # 值域 direct / system / proxy；由插件写进自己的 proxy.json。
    "gateway.set_proxy",
    "gateway.login",      # 发起渠道登录（由插件进程实现）
    "channel.login",      # 按条目 id 登录某个渠道（行内按钮用）
    "channel.paste",      # 粘贴凭据登录（打开粘贴框）
    # 删掉号池里的一个账号（2026-12-01 用户要求"每个账号对应的删除按钮"）。
    # 🔴 **不可逆**：凭据会一并从号池移除。所以前端必须先弹确认框，
    # 且插件的删除端点只接受本机来源（面板打不到带 admin key 的路径）。
    "account.delete",
    # 与 XD Pool 互通（2026-12-01 用户疑问暴露：同步端点早就存在，
    # 但**没有 UI 入口**，用户只能自己猜"是不是同步了"）。
    "xdpool.sync",     # 双向：导入 + 导出
    "xdpool.import",   # 只把对端账号导进来
    "xdpool.export",   # 只把本端凭据写回去
    # 从 DSH 凭据库（`.credentials.yaml`）导入账号（2026-12-01）。
    # CodeArts 的凭据只在那里，`.xdpool/accounts.json` 里没有。
    "credentials.preview",  # 预览能导哪些（dry_run，不写入）
    "credentials.import",   # 真的导入
    # ── 额度与凭据（2026-12-03 用户报障「刷新凭证功能还是没有」）──
    #
    # 🔴 这一组的**端点早就实现了**（`/admin/refresh-quota` /
    # `/admin/claim-quota` / `/admin/refresh-credentials`），核心侧
    # `plugin_gateway_host` 也全都封好了，但**面板入口一直缺**：
    # 用户只能在「渠道分组」里逐家点，没有"对全部账号"的按钮，
    # 于是看起来就是"没有这个功能"。
    #
    # 三个动作的语义严格分开，不许合并成一个"刷新"：
    # - `quota.refresh`：查上游额度（会消耗少量额度）；**不改凭据**；
    # - `quota.claim`：领取每日/一次性额度（真的会发请求给上游）；
    # - `credentials.refresh`：用 refresh_token 换新 access_token（不重登）。
    "quota.refresh",
    "quota.claim",
    "credentials.refresh",
    # ── 账号行级动作（2026-12-03，对齐 xdpool 账号行按钮集）──
    # xdpool 每个账号行都是「测试 / 优先 / 刷新凭据 / 删除」。
    # `account.probe` / `account.refresh` / `account.delete` 早有，
    # 这里补「优先 / 领取」两个 —— 少了它们，账号行就只有一半按钮。
    "account.priority",
    "account.claim",
)

#: 动作 → 默认按钮文案（插件可覆盖）。
ACTION_LABELS = {
    "gateway.start": "启动网关",
    "gateway.stop": "停止",
    "gateway.status": "刷新状态",
    "gateway.models": "探测模型",
    "gateway.health": "检测连接",
    "gateway.channels": "读渠道归属",
    "gateway.refresh_models": "刷新模型目录",
    "gateway.probe_models": "探测可用性",
    "gateway.toggle_model": "启用/停用",
    "gateway.set_proxy": "代理模式",
    "gateway.login": "登录",
    "channel.login": "登录",
    "channel.paste": "粘贴凭据",
    "account.delete": "删除",
    # 与 XD Pool 互通（2026-12-01）。
    "xdpool.sync": "双向同步",
    "xdpool.import": "只导入",
    "xdpool.export": "只导出",
    # DSH 凭据库导入（2026-12-01）。
    "credentials.preview": "查看可导入",
    "credentials.import": "导入凭据",
    # 额度与凭据（2026-12-03）。
    "quota.refresh": "刷新额度",
    "quota.claim": "一键领取全部",
    "credentials.refresh": "刷新凭证",
    # 账号行级（2026-12-03）。
    "account.priority": "优先",
    "account.claim": "领取",
}

#: 这些动作**必须二次确认**（不可逆或会丢数据）。
DESTRUCTIVE_ACTIONS = ("account.delete",)


def _clean_group_actions(raw: Any) -> list[dict[str, str]]:
    """清洗分组级按钮列表（2026-12-01）。

    形状 `[{action, label, tone?, hint?}]`，**顺序即界面顺序**
    （用户要求「刷新凭证」在「一键领取」左侧）。

    🔴 只做形状清洗，不校验动作是否在白名单里 —— 那是前端分派时的事
    （前端收到未知 action 会忽略，不会执行任何东西）。这里放宽是为了
    让插件能加新动作而不必改核心；安全性靠"前端只认自己实现的那些"。
    """
    out: list[dict[str, str]] = []
    for one in raw or []:
        if not isinstance(one, dict):
            continue
        action = str(one.get("action") or "").strip()
        if not action:
            continue
        row = {"action": action, "label": str(one.get("label") or action)}
        tone = str(one.get("tone") or "").strip()
        if tone:
            row["tone"] = tone
        hint = str(one.get("hint") or "").strip()
        if hint:
            row["hint"] = hint
        out.append(row)
    return out


def _clean_items(rows: Any, *, allowed: tuple[str, ...]) -> list[dict[str, Any]]:
    """规整一组条目：只保留 `allowed` 里允许的字段，其余丢弃。

    为什么白名单而不是黑名单：插件多写的字段会一路带到前端，变成"界面里出现奇怪东西"
    的隐性来源。只留认识的，新字段想显示就得先在 `allowed` 里显式登记。
    """
    out: list[dict[str, Any]] = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        item = {key: row[key] for key in allowed if key in row}
        if item:
            out.append(item)
    return out


def parse_panel(raw: Any) -> dict[str, Any] | None:
    """校验并规整一个面板声明。非法返回 None（调用方记一条 failed，不阻断其它面板）。"""
    if not isinstance(raw, dict):
        return None
    panel_id = str(raw.get("id") or "").strip()
    title = str(raw.get("title") or "").strip()
    if not panel_id or not title:
        return None
    widgets: list[dict[str, Any]] = []
    for widget in raw.get("widgets") or []:
        if not isinstance(widget, dict):
            continue
        kind = str(widget.get("type") or "").strip()
        required = WIDGETS.get(kind)
        if required is None:
            # 未知控件保留一行"不认识"，让用户看到而不是静默吞掉。
            widgets.append({"type": "hint", "text": f"（核心不认识这个控件：{kind}）"})
            continue
        if required and all(widget.get(field) is None for field in required):
            # 「**任一**必填字段满足即可」：`list`/`cards` 内联 `groups`/`items` 或用 `from`
            # 绑数据源都算合法，**全都缺**才跳过。早先写成 `any(... is None)`（等于要求全给），
            # 把绑数据源的面板整块丢掉了（2026-11-30 踩到）。
            continue
        clean: dict[str, Any] = {"type": kind}
        if kind == "stats":
            items = _clean_items(
                widget.get("items"), allowed=("label", "value", "hint", "tone", "value_from"))
            clean["items"] = items
        elif kind == "list":
            # 两种来源：内联 groups，或 from 绑到数据源（核心取回后由前端展开）。
            if widget.get("from"):
                clean["from"] = str(widget["from"])
            groups = []
            for group in widget.get("groups") or []:
                if not isinstance(group, dict):
                    continue
                groups.append({
                    "title": str(group.get("title") or ""),
                    "count": group.get("count"),
                    "items": _clean_items(
                        group.get("items"),
                        # `actionLabel` / `actionTone` / `actionConfirm`：
                        # 行内按钮的文案、视觉权重与二次确认语（2026-12-01 新增，
                        # 用于账号删除）。**没登记就会被静默丢弃**——
                        # 表现为"插件说有按钮，界面却不显示"。
                        # `quota` / `quota_supported` / `probe` / `probeLabel`：
                        # 账号行的额度与检测按钮（2026-12-01）。
                        # `checkbox`：模型行的启用方框（用户要求"方框打勾即可"）。
                        allowed=("id", "label", "hint", "tone", "icons", "action",
                                 "actionLabel", "actionTone", "actionConfirm",
                                 "quota", "quota_supported", "probe", "probeLabel",
                                 "checkbox",
                                 # 方框的动作（2026-12-01）：模型行的开关只走方框，
                                 # 不再挂 `action`（那会让前端渲染出多余按钮）。
                                 "checkboxAction",
                                 # 模型类别（2026-12-01）：conversations/drawing/
                                 # video/music/ppt。面板据此标出每个模型是干什么的。
                                 "kind",
                                 # 凭据健康（2026-12-01）：失效标红 + 续期按钮。
                                 "health", "healthDetail", "refresh",
                                 "refreshLabel", "refreshReason",
                                 # 账号行级领取 / 优先 / 孤儿（2026-12-03）。
                                 # 🔴 用户要求"照着 xdpool 做"：xdpool 的每个账号行都带
                                 # 「测试 / 优先 / 刷新凭据 / 删除」。少了这几个字段，
                                 # 插件的按钮**有也不会显示**（本函数是白名单清洗）。
                                 "claim", "claimLabel", "claimReason",
                                 "priority", "priorityLabel", "alreadyFirst",
                                 "orphaned", "orphanReason")),
                    # 分组级批量动作（2026-12-01）：一键领取 / 一键启用停用。
                    # 这些是**分组**字段而非条目字段，要单独放行——
                    # 漏了会让整个批量按钮消失。
                    # `collapsible` / `defaultOpen`：模型清单默认折叠省空间。
                    **{
                        key: group[key] for key in (
                            "groupAction", "groupActionLabel", "groupActionHint",
                            "bulkEnable", "bulkDisable",
                            # 🔴 `channel`：真实渠道 id（2026-12-01）。
                            # 标题是显示名（"TRAE"），channel 是 `"trae"`；
                            # 不放行的话前端拿不到真 id，批量操作会因
                            # 大小写不匹配而报"没有这个渠道的账号"。
                            "channel",
                        ) if group.get(key)
                    },
                    # 🔴 `groupActions`（2026-12-01 用户要求）：
                    # 分组级按钮**列表**，顺序即界面顺序。
                    # 早先只支持单个 `groupAction`，放不下
                    # 「刷新凭证 + 一键领取」两个按钮。
                    **({
                        "groupActions": _clean_group_actions(group.get("groupActions")),
                    } if isinstance(group.get("groupActions"), list) else {}),
                    **{
                        key: bool(group[key]) for key in (
                            "collapsible", "defaultOpen",
                        ) if group.get(key) is not None
                    },
                    # 「刷新模型」（2026-12-01）：模型分组的主动刷新入口。
                    **{
                        key: str(group[key]) for key in (
                            "refreshModels", "refreshModelsLabel",
                            "refreshModelsHint",
                        ) if group.get(key)
                    },
                })
            if groups:
                clean["groups"] = groups
        elif kind == "cards":
            if widget.get("from"):
                clean["from"] = str(widget["from"])
            clean["items"] = _clean_items(
                widget.get("items"),
                # `channels` / `rates`（2026-12-01）：模型卡要标出"哪个渠道、倍率多少"。
                # 用户原话：「模型是哪个渠道的,倍率是多少都没有交代」。
                # 没登记就会被白名单丢在这里 —— 界面上只剩一个光秃秃的模型名。
                allowed=("id", "title", "badge", "lines", "tone", "toggle",
                         "progress", "action", "available", "free",
                         "channels", "rates"))
            # 分组形态（2026-12-01）：`from` 指向的可以是
            # `[{title, count, items}]` 而不是扁平数组 —— 用户要求
            # 「不同渠道的要区分开」。分组里同样要放行上面那些字段。
            groups = []
            for group in widget.get("groups") or []:
                if not isinstance(group, dict):
                    continue
                groups.append({
                    "title": str(group.get("title") or ""),
                    **({"channel": str(group["channel"])} if group.get("channel") else {}),
                    "count": int(group.get("count") or 0),
                    **({"hint": str(group["hint"])} if group.get("hint") else {}),
                    "items": _clean_items(
                        group.get("items"),
                        allowed=("id", "title", "badge", "lines", "tone", "toggle",
                                 "progress", "action", "available", "free",
                                 "channels", "rates")),
                })
            if groups:
                clean["groups"] = groups
        elif kind == "actions":
            actions = []
            for item in widget.get("items") or []:
                if not isinstance(item, dict):
                    continue
                action = str(item.get("action") or "").strip()
                if action not in ACTIONS:
                    # 未知动作不渲染成按钮——避免用户点了个什么都不做的按钮。
                    continue
                actions.append({
                    "id": str(item.get("id") or action),
                    "label": str(item.get("label") or ACTION_LABELS.get(action, action)),
                    "action": action,
                    "tone": str(item.get("tone") or ""),
                })
            clean["items"] = actions
        elif kind == "code":
            clean["text"] = str(widget.get("text") or "")
            if widget.get("text_from"):
                clean["text_from"] = str(widget["text_from"])
            clean["copy"] = bool(widget.get("copy", True))
        elif kind == "hint":
            clean["text"] = str(widget.get("text") or "")
            clean["tone"] = str(widget.get("tone") or "")
        widgets.append(clean)
    return {"id": panel_id, "title": title, "widgets": widgets}


def parse_panels(raw: Any) -> list[dict[str, Any]]:
    """校验一组面板；单个非法只跳过它，不影响其它（与"单插件失败不阻断核心"同一条不变量）。"""
    out: list[dict[str, Any]] = []
    for item in raw or []:
        parsed = parse_panel(item)
        if parsed is not None:
            out.append(parsed)
    return out


# ── 数据绑定（v0.5）────────────────────────────────────────────────────────

#: 数据源名：小写字母数字加 `_-`。它会出现在控件字段里，收紧以免拼出奇怪的路径。
_SOURCE_NAME = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
#: 取值路径：点分键，每段只允许字母数字/下划线/连字符。**不允许** `[]`、运算符、函数调用。
_PATH_RE = re.compile(r"^[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)*$")
#: 单次取数的超时（秒）。数据源是插件本机进程，慢过这个就不要等它了。
DATA_TIMEOUT = 5.0


#: 数据源的结构：`{url, headers}`。headers 是平铺的字符串表。
DataSource = dict[str, Any]


def parse_data_sources(raw: Any) -> dict[str, DataSource]:
    """校验数据源声明：`{名字: {url, headers?}}`。

    只接受 `http(s)` 地址；名字或地址非法的整条跳过（不阻断其它源）。
    """
    out: dict[str, DataSource] = {}
    if not isinstance(raw, dict):
        return out
    for name, spec in raw.items():
        key = str(name or "").strip()
        if not _SOURCE_NAME.match(key) or not isinstance(spec, dict):
            continue
        url = str(spec.get("url") or "").strip()
        if not url.startswith(("http://", "https://")):
            continue
        raw_headers = spec.get("headers")
        headers: dict[str, str] = {}
        if isinstance(raw_headers, dict):
            for header_key, header_value in raw_headers.items():
                if isinstance(header_key, str) and isinstance(header_value, (str, int, float)):
                    headers[header_key] = str(header_value)
        out[key] = {"url": url, "headers": headers}
    return out


def read_path(data: Any, path: str) -> Any:
    """按点分路径取值：`a.b.0.c`。

    🔴 **这是取值不是求值**：只支持"按名字逐层取"，不认运算符、不调用函数、
    不执行任何代码。路径非法或中途缺失一律返回 `None`（调用方渲染成 `—`）。
    """
    if not path or not _PATH_RE.match(path):
        return None
    current: Any = data
    for segment in path.split("."):
        if isinstance(current, dict):
            if segment not in current:
                return None
            current = current[segment]
        elif isinstance(current, list):
            try:
                index = int(segment)
            except ValueError:
                return None
            if index < 0 or index >= len(current):
                return None
            current = current[index]
        else:
            return None
    return current


def bind_value(value: Any) -> str:
    """把一个取到的值渲染成界面文字。

    规则：`None` ⇒ `—`（**不显示 "None"**，那看着像 bug）；布尔 ⇒ 是/否；
    数字原样；dict/list ⇒ JSON 片段（调试用，正常面板不该绑对象）。
    """
    if value is None:
        return "—"
    if isinstance(value, bool):
        return "是" if value else "否"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, str):
        return value
    try:
        import json

        return json.dumps(value, ensure_ascii=False)[:200]
    except (TypeError, ValueError):
        return str(value)[:200]


def fetch_sources(sources: dict[str, DataSource], *, plugin_id: str = "") -> dict[str, Any]:
    """**核心代取**各数据源（一次只读它们的 JSON）。

    失败一律降级成 `None`（面板里显示 `—`），并把原因收集到 `errors` ——
    **绝不因为某个数据源挂了就让整个面板报错**（用户看到的应该是"这一块没数据"，
    而不是整个页面打不开）。

    代理口径与其它本机探测一致：回环地址不读系统代理。
    """
    import requests
    from app import plugin_gateway_keys
    from urllib.parse import urlsplit

    out: dict[str, Any] = {}
    errors: dict[str, str] = {}
    for name, spec in sources.items():
        url = spec["url"]
        host = url.split("//", 1)[-1].split("/", 1)[0].split(":", 1)[0]
        loopback = host in ("127.0.0.1", "localhost", "::1", "0.0.0.0")
        session = requests.Session()
        session.trust_env = not loopback
        extra: dict[str, str] = {
            str(key): str(value) for key, value in (spec.get("headers") or {}).items()
        }
        try:
            if plugin_id == "freepool" and urlsplit(url).path == "/admin/panel-data":
                extra.update(plugin_gateway_keys.admin_headers(url))
            response = session.get(url, headers=extra,
                                   timeout=DATA_TIMEOUT, allow_redirects=False)
            if response.status_code >= 400:
                errors[name] = f"HTTP {response.status_code}"
                out[name] = None
                continue
            out[name] = response.json()
        except (requests.RequestException, ValueError) as exc:
            errors[name] = str(exc)[:160]
            out[name] = None
        finally:
            session.close()
    return {"data": out, "errors": errors}


def resolve_widget(widget: dict[str, Any], sources: dict[str, Any]) -> dict[str, Any]:
    """把控件里的 `from` / `*_from` 绑定换成真实值（就地返回副本）。

    `sources` 是**已经取回**的数据：`{源名: 解析后的 JSON}`。取不到就是 `None`。
    绑定失败**不抛错**：把值填成 `—` 并留一条 `unresolved` 说明，
    让用户看得到"这个位置本该有数据但没取到"，而不是一片空白。
    """
    resolved = dict(widget)
    kind = resolved.get("type")

    def lookup(path: str) -> tuple[Any, str]:
        name, _, rest = path.partition(".")
        if not name:
            return None, path
        return read_path(sources.get(name), rest) if rest else sources.get(name), path

    if kind == "stats":
        items = []
        for item in resolved.get("items") or []:
            row = dict(item)
            bind = str(row.pop("value_from", "") or "")
            if bind:
                value, _ = lookup(bind)
                row["value"] = bind_value(value)
                if value is None:
                    row["hint"] = row.get("hint") or "暂无数据"
            items.append(row)
        resolved["items"] = items
    elif kind == "select":
        # 下拉当前值绑定真实数据源（2026-12-06）：`pool.proxy.mode`
        # 保存后刷新面板能显示实际模式，而不是永远显示写死的默认值。
        bind = str(resolved.pop("value_from", "") or "")
        if bind:
            value, _ = lookup(bind)
            if value is not None:
                resolved["value"] = bind_value(value)
    elif kind in ("list", "cards"):
        bind = str(resolved.pop("from", "") or "")
        if bind:
            value, _ = lookup(bind)
            # list 期望 `[{title, items}]`；cards 有两种形态（2026-12-01）：
            #   - 扁平 `[{title, ...}]`  → `items`
            #   - 分组 `[{title, count, items: [...]}]` → `groups`
            #
            # 🔴 早先 cards 的 `from` 一律塞进 `items`，于是模型页的分组
            # 被当成"一堆卡片"渲染 —— 用户看到的就是所有渠道混在一起
            # （「不同渠道的要区分开」就是报这个）。判据：列表里是否有元素
            # 自带 `items` 数组，有就是分组形态。
            if isinstance(value, list):
                looks_grouped = bool(value) and all(
                    isinstance(one, dict) and isinstance(one.get("items"), list)
                    for one in value
                )
                if kind == "list":
                    resolved["groups"] = value
                elif looks_grouped:
                    resolved["groups"] = value
                    resolved["items"] = []
                else:
                    resolved["items"] = value
            else:
                resolved["groups" if kind == "list" else "items"] = []
                resolved["unresolved"] = bind
    elif kind == "code":
        bind = str(resolved.pop("text_from", "") or "")
        if bind:
            value, _ = lookup(bind)
            resolved["text"] = value if isinstance(value, str) else bind_value(value)
    return resolved


def resolve_panel(panel: dict[str, Any], sources: dict[str, Any]) -> dict[str, Any]:
    """整块面板的绑定解析。"""
    return {
        **panel,
        "widgets": [resolve_widget(widget, sources) for widget in panel.get("widgets") or []],
    }
