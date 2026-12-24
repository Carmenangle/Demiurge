"""插件管理路由（v0.3 插件化 M0 + M2 消费面）。

路由保持薄：全部判定在 `app.plugin_runtime`（装载器与注册表属主）。这里只负责 HTTP
语义（404 与返回整形），**不做**权限判定、不读 manifest、不碰 DATA_DIR。

M2 新增只读视图 `GET /requirements`：把插件声明的 `needs_model` 与当前已配置档位比对，
标出缺口。它**不修改**任何插件状态，也不影响 `capability_registry.with_availability`。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException

from app import plugin_gateway_host, plugin_runtime

router = APIRouter()


@router.get("/")
def list_plugins() -> list[dict[str, Any]]:
    """全部插件及其四态（`enabled / disabled / failed / incompatible`）。"""
    return plugin_runtime.list_plugins()


@router.get("/providers")
def plugin_providers() -> list[dict[str, Any]]:
    """插件声明可用的外部网关（`provider_endpoint` 贡献点，M2 消费面）。

    与 `/requirements` 一样必须排在 `/{plugin_id}` **之前**。
    **不含任何密钥**：`auth:"user_state"` 表示密钥由核心代取，插件与这份响应都拿不到它。
    """
    return plugin_runtime.plugin_providers()


@router.get("/views")
def plugin_views() -> list[dict[str, Any]]:
    """插件声明的视图（`view` 贡献点，M3）：核心据此在左侧导航注入入口。

    **零任意 JS**：这里只交出声明式导航项，不交出可执行入口；`entry` 不被 import。
    """
    return plugin_runtime.plugin_views()


@router.get("/panels")
def plugin_panels(plugin_id: str = "") -> list[dict[str, Any]]:
    """插件声明的**声明式面板**（v0.4）：页面结构 + 控件，由核心渲染。

    插件交的是数据，不是组件/脚本；控件与动作都在白名单内（见 `app/plugin_panels.py`）。
    """
    return plugin_runtime.plugin_panels(plugin_id)


@router.post("/providers/{provider_id}/start")
def start_plugin_gateway(provider_id: str) -> dict[str, Any]:
    """拉起插件**自带的**网关进程（M5）。登录/号池都在那个进程里，核心只负责拉起与探活。"""
    return plugin_gateway_host.ensure_running(provider_id)


@router.post("/providers/{provider_id}/stop")
def stop_plugin_gateway(provider_id: str) -> dict[str, Any]:
    """停止插件网关进程（只杀核心自己拉起的那个 pid，幂等）。"""
    return plugin_gateway_host.stop(provider_id)


@router.get("/providers/{provider_id}/process")
def plugin_gateway_status(provider_id: str) -> dict[str, Any]:
    """插件网关进程状态：`running / starting / stopped / failed(原因)`。"""
    return plugin_gateway_host.status(provider_id)


@router.get("/providers/{provider_id}/models")
def probe_provider_models(provider_id: str) -> dict[str, Any]:
    """兼容早期无凭据的模型目录读取。"""
    return plugin_runtime.probe_provider_models(provider_id)


@router.post("/providers/{provider_id}/models")
def probe_provider_models_with_credentials(provider_id: str, body: dict[str, Any]) -> dict[str, Any]:
    """**核心代探**该网关的模型列表（M2-3）。

    `models_ref` 是插件的**声明**，真正发 HTTP 的是核心（插件代码不执行）。
    `api_key` 由前端从**用户自己那张模型卡**带过来——插件始终拿不到密钥。
    """
    return plugin_runtime.probe_provider_models(provider_id, str(body.get("api_key") or ""))


@router.post("/providers/{provider_id}/refresh-models")
def refresh_plugin_models(provider_id: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
    """让插件从各账号上游**拉全量模型目录**（v0.6）。

    为什么要它：`/v1/models` 与路由只认真实声明过的模型（避免一个号被用于没验证过的模型），
    但用户在面板上需要看到**上游全部模型**才能一次挑好。这个动作就是"把目录刷全"。
    具体怎么拉由**插件进程**决定（它最清楚自己的上游协议），核心只做转发。

    2026-12-01：支持只刷一个渠道 —— `{"channel": "trae"}`（不传 = 全部）。
    用户要求每个渠道分组上都有「刷新模型」按钮，只刷那个渠道更快也更不容易失败。
    """
    channel = str((body or {}).get("channel") or "").strip()
    return plugin_gateway_host.refresh_models(provider_id, channel)


@router.post("/providers/{provider_id}/accounts/{account_id}/delete")
def delete_provider_account(provider_id: str, account_id: str) -> dict[str, Any]:
    """删掉号池里的一个账号（2026-12-01）。

    🔴 **不可逆**：凭据一并从号池移除，恢复只能重新登录该渠道。
    前端必须先弹二次确认（面板条目里的 `actionConfirm` 就是那句文案）。
    核心只转发，删不删由插件决定。
    """
    return plugin_gateway_host.delete_account(provider_id, account_id)


@router.post("/providers/{provider_id}/check-health")
def check_provider_health(provider_id: str) -> dict[str, Any]:
    """检查所有账号的凭据健康（2026-12-01）。

    **只读本地信息**（`expires_at` / `blocked`），不发网络请求，
    所以可以随时调用、零消耗。要真确认"能不能用"是 `probe-models`。

    三态分明：`ok` / `expired`（可续期）/ `invalid`（必须重登）。
    混成一个"错误"会让用户对着可修复的过期去做无用的重新登录。
    """
    return plugin_gateway_host.check_health(provider_id)


@router.post("/providers/{provider_id}/refresh-credentials")
def refresh_provider_credentials(provider_id: str, body: dict[str, Any]) -> dict[str, Any]:
    """给账号续期凭据（2026-12-01）：`{"account_id": "x"}` / `{"channel": "qoder"}` / `{}`。

    🔴 **续期 ≠ 重新登录**：用 `refresh_token` 换新 `access_token`，
    用户不需要做任何事。插件侧会跳过 `invalid`（refresh token 也废了）
    的账号——再续也只是又一个 401。

    `channel`（2026-12-01 用户要求「每个渠道的一键刷新凭证」）：
    传了就续期该渠道下所有未失效账号。
    """
    account_id = str(body.get("account_id") or "").strip()
    channel = str(body.get("channel") or "").strip()
    return plugin_gateway_host.refresh_credentials(provider_id, account_id, channel)


@router.post("/providers/{provider_id}/credentials/import")
def import_provider_credentials(provider_id: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
    """从 DSH 凭据库（`.credentials.yaml`）导入账号（2026-12-01）。

    用户问「CodeArts 该怎么办」——答案在这里：CodeArts 的凭据只在
    `<DSH_HOME>/.credentials.yaml` 的 `refs` 段，不在 `.xdpool/accounts.json`。

    `{"dry_run": true}` 先预览能导哪些，`{"channels": ["codearts"]}` 限定渠道。

    🔴 回复不含凭据，只有计数与名字；对端文件**只读不写**。
    """
    body = body or {}
    channels = [str(c) for c in (body.get("channels") or []) if str(c).strip()]
    refs = [str(r) for r in (body.get("refs") or []) if str(r).strip()]
    return plugin_gateway_host.import_credentials(
        provider_id,
        dry_run=bool(body.get("dry_run")),
        channels=channels,
        refs=refs,
    )


@router.post("/providers/{provider_id}/xdpool/sync")
def sync_provider_xdpool(provider_id: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
    """与 XD Pool 互通（2026-12-01）：`{"direction": "import"|"export"|"both"}`。

    用户疑问暴露的问题：这个同步端点**早就存在**，但没有任何 UI 入口，
    所以用户只能猜"是不是同步过了"。现在备份页有「双向同步 / 只导入 / 只导出」。

    🔴 **同步不会删账号**：合并是「按 id 取并集」，在任一端删掉的号
    另一端仍会保留 —— 刻意的，避免误删你在别处登录的账号。
    """
    direction = str((body or {}).get("direction") or "both").strip()
    if direction not in ("import", "export", "both"):
        return {"ok": False, "reason": f"不认识的 direction：{direction}"}
    return plugin_gateway_host.sync_xdpool(provider_id, direction)


@router.post("/providers/{provider_id}/refresh-quota")
def refresh_provider_quota(provider_id: str) -> dict[str, Any]:
    """刷新所有账号的额度（2026-12-01）。

    用户报障：「用户都不知道免费额度什么时候就结束了」。
    这个端点让额度变成可见的、可随时刷新的数字。
    核心只转发，查哪些渠道由插件决定（不支持的渠道保留空串，不写 0）。
    """
    return plugin_gateway_host.refresh_quota(provider_id)


@router.post("/providers/{provider_id}/claim-quota")
def claim_provider_quota(provider_id: str, body: dict[str, Any]) -> dict[str, Any]:
    """给某渠道（或全部）领取今日额度（2026-12-01）：`{"channel": "buddy"}`。

    🔴 结果要逐条看：`claimed` / `skipped` / `failed`。
    有些渠道（如 ZCode，领取强制阿里云验证码）**不能**自动领，
    插件会如实计入 `skipped` 并附原因，而不是假装成功。
    """
    channel = str(body.get("channel") or "").strip()
    return plugin_gateway_host.claim_quota(provider_id, channel)


@router.post("/providers/{provider_id}/models/enable-all")
def enable_all_provider_models(provider_id: str, body: dict[str, Any]) -> dict[str, Any]:
    """批量启用某渠道的全部模型（2026-12-01）：`{"channel": "buddy"}`。"""
    channel = str(body.get("channel") or "").strip()
    return plugin_gateway_host.bulk_models(provider_id, channel, True)


@router.post("/providers/{provider_id}/account-priority")
def set_provider_account_priority(
    provider_id: str, body: dict[str, Any],
) -> dict[str, Any]:
    """把某账号设为该渠道首选（2026-12-03）：`{"account_id": "x"}`。

    对齐 xdpool 的账号行「优先」按钮。核心只转发，
    「谁该排前面」的语义由插件决定（号池按 `priority` 升序）。
    """
    account_id = str(body.get("account_id") or "").strip()
    return plugin_gateway_host.set_account_priority(provider_id, account_id)


@router.post("/providers/{provider_id}/account-claim")
def claim_provider_account(provider_id: str, body: dict[str, Any]) -> dict[str, Any]:
    """对单个账号领取额度（2026-12-03）：`{"account_id": "x"}`。

    与渠道级 `claim-quota` 分开：这里要把**这个号**的结论原样交回，
    包括 `already`（今天已领）这种正常状态 —— 它不是错误。
    """
    account_id = str(body.get("account_id") or "").strip()
    return plugin_gateway_host.claim_account(provider_id, account_id)


@router.post("/providers/{provider_id}/models/disable-all")
def disable_all_provider_models(provider_id: str, body: dict[str, Any]) -> dict[str, Any]:
    """批量停用某渠道的全部模型（2026-12-01）：`{"channel": "buddy"}`。

    🔴 与启用不同，这是"看不见"的操作（模型从可选中消失），
    前端必须先确认。
    """
    channel = str(body.get("channel") or "").strip()
    return plugin_gateway_host.bulk_models(provider_id, channel, False)


@router.post("/providers/{provider_id}/probe-models")
def probe_provider_models_now(provider_id: str, body: dict[str, Any]) -> dict[str, Any]:
    """探测模型**当前**可用性（2026-12-01）：`{"models": ["a","b"]}`（可省略）。

    为什么要有它：用户报障「不知道免费模型什么时候就结束了、倍率变了没有」。
    这个端点**真的发一次最小请求**去验，把结论摊给用户看。

    ⚠️ 会消耗少量额度（每个模型几个 token），所以只在用户点按钮时调用，
    不做后台轮询。核心只转发，探测实现在插件进程（要 WASM 签名）。
    """
    models = body.get("models")
    if models is not None and not isinstance(models, list):
        return {"ok": False, "reason": "models 必须是数组"}
    return plugin_gateway_host.probe_models(
        provider_id, [str(m) for m in models] if models else None)


@router.post("/providers/{provider_id}/toggle-model")
def toggle_plugin_model(provider_id: str, body: dict[str, Any]) -> dict[str, Any]:
    """开关某个模型（v0.7）：`{"model": "x", "enabled": true}`。

    只改"这个号要不要接这个模型"，不碰凭据；影响面由插件侧实现决定。
    """
    model = str(body.get("model") or "").strip()
    if not model:
        return {"ok": False, "reason": "缺 model"}
    return plugin_gateway_host.toggle_model(provider_id, model, bool(body.get("enabled", True)))


@router.post("/providers/freepool/routing-policy")
def freepool_routing_policy(body: dict[str, Any]) -> dict[str, Any]:
    return plugin_gateway_host.freepool_routing_policy(body)


@router.post("/providers/{provider_id}/proxy-mode")
def set_plugin_proxy_mode(provider_id: str, body: dict[str, Any]) -> dict[str, Any]:
    """设置上游代理模式（2026-12-06 用户要求的下拉选项）。

    `{"mode": "direct" | "system" | "proxy", "url": "http://host:port"}`。

    🔴 **默认 `direct`（直连）**。用户定案：不猜、不自动继承系统代理，
    由用户显式选择——"是代理就用代理，不是就直连"。
    """
    mode = str(body.get("mode") or "").strip()
    if not mode:
        return {"ok": False, "reason": "缺 mode"}
    return plugin_gateway_host.set_proxy_mode(
        provider_id, mode, str(body.get("url") or ""))


@router.post("/providers/{provider_id}/login/start")
def start_provider_login(provider_id: str, body: dict[str, Any]) -> dict[str, Any]:
    """渠道登录第一步（v0.8）：`{"channel": "codearts"}` → 返回登录 URL。

    为什么是两步：核心不能阻塞 3 分钟等用户登完（界面会卡死），
    而浏览器只在点击后的短暂手势窗口内允许开窗。所以先拿 URL 立刻开窗，再轮询结果。
    """
    channel = str(body.get("channel") or "").strip()
    if not channel:
        return {"ok": False, "reason": "缺 channel"}
    return plugin_gateway_host.start_login(provider_id, channel)


@router.post("/providers/{provider_id}/login/paste")
def paste_provider_credential(provider_id: str, body: dict[str, Any]) -> dict[str, Any]:
    """粘贴凭据登录（v0.12）：`{"channel": "accio", "payload": "..."}`。

    9 个没有开放 OAuth 的渠道走这里：用户在浏览器登录后复制 cookie/token 粘进来。
    核心只转发，**不落盘、不记录 payload**。
    """
    channel = str(body.get("channel") or "").strip()
    payload = str(body.get("payload") or "")
    if not channel:
        return {"ok": False, "reason": "缺 channel"}
    if not payload.strip():
        return {"ok": False, "reason": "没有粘贴任何内容"}
    return plugin_gateway_host.paste_credential(provider_id, channel, payload)


@router.post("/providers/{provider_id}/login/step")
def submit_provider_login_step(provider_id: str, body: dict[str, Any]) -> dict[str, Any]:
    """两步式登录的中间步（P0-2）：`{"session": "...", "step": "phone", "phone": "..."}`
    或 `{"session": "...", "step": "code", "code": "..."}`。

    为什么需要它：Raccoon 这类渠道不是"开个网页等回调"就完事，中间必须由用户提供
    手机号、再提供验证码。缺这个路由时前端只能把 `need_phone` 当普通 pending
    轮询到超时，用户看到的是"卡住了"。

    🔴 手机号与验证码是凭据级内容：只转发、不落盘、不记录、不回显。
    """
    session = str(body.get("session") or "").strip()
    step = str(body.get("step") or "phone").strip()
    if not session:
        return {"ok": False, "reason": "缺 session"}
    if step == "phone":
        value = str(body.get("phone") or "").strip()
        if not value:
            return {"ok": False, "reason": "缺 phone"}
    elif step == "code":
        value = str(body.get("code") or "").strip()
        if not value:
            return {"ok": False, "reason": "缺 code"}
    else:
        return {"ok": False, "reason": f"不认识的步骤：{step}"}
    return plugin_gateway_host.login_step(
        provider_id, session, step, value, str(body.get("captcha_param") or ""),
    )


@router.get("/providers/{provider_id}/login/status")
def provider_login_status(provider_id: str, session: str = "") -> dict[str, Any]:
    """渠道登录第二步：轮询结果。`session` 来自 start 的返回。"""
    if not session:
        return {"ok": False, "status": "unknown", "reason": "缺 session"}
    return plugin_gateway_host.login_status(provider_id, session)


@router.get("/providers/{provider_id}/health")
def probe_provider_health(provider_id: str) -> dict[str, Any]:
    """探活该网关（先 `/healthz`，退 `/models`；两档都失败才报不健康）。"""
    return plugin_runtime.probe_provider_health(provider_id)


@router.get("/providers/{provider_id}/channels")
def provider_channels(provider_id: str) -> dict[str, Any]:
    """**核心代读**该网关的「渠道 → 模型」（M3 第二段）。

    DSH 的 `/v1/models` 是扁平列表、没有渠道归属；真实映射在 `/channels` + `/aggregate` 两处，
    由核心合并（**插件代码不执行**，格式按 `channels_format` 分支解析，目前只支持 `xdpool`）。
    脱敏：不取账号昵称/凭据/积分，只留渠道 id/name/org 与模型 id。
    """
    return plugin_runtime.provider_channels(provider_id)


@router.get("/renderers")
def plugin_renderers() -> list[dict[str, Any]]:
    """插件声明的媒体渲染器（M4）。`executable=false` = 只声明、不会真的出图（外部插件）。"""
    return plugin_runtime.plugin_renderers()


@router.get("/turn-stages")
def plugin_turn_stages() -> list[dict[str, Any]]:
    """插件想在回合管线哪个阶段插一手（M4，**只登记不执行**）。"""
    return plugin_runtime.plugin_turn_stages()


@router.get("/agent-routes")
def plugin_agent_routes() -> list[dict[str, Any]]:
    """插件想加的 Agent 路由（M4，**只登记不执行**；路由校验永远在核心）。"""
    return plugin_runtime.plugin_agent_routes()


@router.get("/gateway-key")
def plugin_gateway_key(base_url: str = "") -> dict[str, Any]:
    """建对话模型卡时该填哪把 key（2026-12-04 用户报「模型能选但用不了」）。

    ## 问题

    插件面板「添加到对话模型」建的卡 `apiKey` 是空串（设计上不让插件碰密钥），
    而号池网关的 `/v1/*` **要求网关 key**。于是：

    - 「探测模型」能成功（它走核心代取口令）；
    - 真发对话 → `401 网关 key 无效`。

    用户看到"模型能选、就是发不出去"，很难联想到是卡上少了 key。

    ## 口径

    **只对回环地址返回**（`127.0.0.1` / `localhost` / `::1`），
    外部网关一律返回空串 —— 那类 key 只有用户自己知道，核心没有也不该有。
    返回的是"访问本机插件网关的口令"，不是上游凭据，**插件仍然拿不到模型密钥**。

    必须挂在 `/{plugin_id}` **之前**，否则会被当成插件 id 吃掉。
    """
    return {"key": plugin_runtime.gateway_api_key_for(base_url)}


@router.get("/requirements")
def plugin_requirements(configured_models: str = "") -> dict[str, Any]:
    """插件声明的模型档位缺口（M2 消费面）。

    必须挂在 `/{plugin_id}` **之前**，否则 `requirements` 会被当成插件 id 吃掉。
    `configured_models` 由前端按当前模型配置传（逗号分隔）；缺省 = 一个都没配，
    于是所有声明了 `needs_model` 的插件都显示缺口——这是诚实的默认值，
    比"猜用户配了什么"安全。
    """
    tiers = {item.strip() for item in configured_models.split(",") if item.strip()}
    return plugin_runtime.plugin_requirements(tiers)


@router.get("/{plugin_id}")
def get_plugin(plugin_id: str) -> dict[str, Any]:
    plugin = plugin_runtime.get_plugin(plugin_id)
    if plugin is None:
        raise HTTPException(status_code=404, detail="插件不存在")
    return plugin


@router.post("/reload")
def reload_plugins() -> dict[str, Any]:
    """重扫 `DATA_DIR/plugins` 并重建运行时视图（幂等；加载器挂在这条与 lifespan 上）。"""
    return plugin_runtime.load_all()


@router.post("/{plugin_id}/enable")
def enable_plugin(plugin_id: str) -> dict[str, Any]:
    return _toggle(plugin_id, True)


@router.post("/{plugin_id}/disable")
def disable_plugin(plugin_id: str) -> dict[str, Any]:
    return _toggle(plugin_id, False)


def _toggle(plugin_id: str, enabled: bool) -> dict[str, Any]:
    try:
        return plugin_runtime.set_enabled(plugin_id, enabled)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
