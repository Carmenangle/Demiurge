# RESULT · dsh-xdpool 兼容性验证

> 状态：**Phase 1（只读审计）完成**。Phase 2（relay 最小接入）/ Phase 3（测试矩阵）**未执行**。
> 本轮未改 Demiurge 代码、未改 DSH 插件、未开启 relay、未创建 provider、未产生任何 key。
> 报告不含绝对路径、不含账号标识、不含 key。

---

## 0. 结论速览

| 问题 | 本轮答案 |
|---|---|
| 能否把 `dsh-xdpool` 当 Demiurge v0.3 插件直接加载 | **不行**。它是 Cordis/Node ESM 运行时插件；Demiurge 侧 `PluginManifest` / `plugin_runtime` / `PLUGIN_API_VERSION` 至今**没有任何实现**（全仓 grep 0 命中，`backend/app` 下无 `plugin*` 文件）。这是路线不兼容，不是谁有缺陷 |
| 能否用它的 OpenAI 兼容网关当下游 provider | **可行，且已找到本机可用入口**：插件自身 `relay.enabled=false` 但 `modelsMode=pool`（不筛模型）、`catalogSource=live`、33 个模型在线。风险只在接入路径与端口 |
| 接入 Demiurge 的正确入口 | **不是**「AI 供应商配置」页（`ai_providers` 表只做 CRUD，无任何对话链读取），**而是**「⚙ 设置 → 模型 → 对话模型（+ API）」，真源是前端 `settings.chatModels` + 后端 `user_state.json` |
| 本轮是否该动代码 | 不该。Phase 1 只留证据；唯一必须先改的外部前提是**端口**（8326 已被本机 DSH 进程占用） |
| 是否进入 Phase 4（写 `xdpool_relay` 适配插件） | 尚无理由。relay 已能被现有 `openai_compatible` 通道消费；Phase 4 只在 relay 实测通过后、且确有产品需求时再议 |

---

## 1. 环境事实（本轮实测）

| 项 | 值 | 取证方式 |
|---|---|---|
| Demiurge commit | `813e1051aed91c3612c15171e22324d649998271`（2026-11-27 22:36 +0800） | `git log -1` |
| Demiurge 工作区 | 已有多处未提交改动（`git status --porcelain` 截断到前 20 行仍全是 `M`，含 `ARCHITECTURE.md`、`backend/app/**`） | `git status --porcelain`，**本轮未触碰任何一项** |
| DSH 运行时 | `@deepseek-ai/dsh` **0.2.0-rc.2** | `dsh-desktop/node_modules/@deepseek-ai/dsh/package.json` |
| DSH 桌面外壳 | `dsh-desktop` 6.0.1 | 同上目录 `package.json` |
| 插件 | `dsh-xdpool` **3.0.7**，`license: MIT`，作者 XDTrees | 包 `package.json` |
| 插件运行态 | `ok: true`、`accounts: 2`、`catalogSource: "live"`、`models: 33` | 只读 GET `/plugins/dsh-xdpool/status` |
| 模型样本 | 含 `deepseek-v4.1-flash`、`hy4flash-free`、`hy4std`、`glm-5.4`、`kimi-k3-1` 等（33 个） | 同上 |
| relay 状态 | `enabled=false`、`listening=false`、`host=127.0.0.1`、`port=8326`、`key` **未生成（空）** | 只读 GET `/plugins/dsh-xdpool/relay` |
| 网关模型共享策略 | `modelsMode: "pool"`（＝不筛模型）、`candidates: 18` | 同上 |
| 8326 端口 | **已被占用**：本机 DSH 进程（`node eac-cli.js --profile web-desktop --host 127.0.0.1 --port 50364`，PID 27704）在监听 | `Get-NetTCPConnection -State Listen` + `Win32_Process.CommandLine` |
| 18326 / 18327 / 18328 | 空闲 | 同一次端口扫描 |
| 插件数据目录 | `$DSH_HOME/.xdpool/`（`accounts.json` 12,836B、`aggregate.json`、`startup.log` 17,136B）、`$DSH_HOME/channel-pack/` | 目录列举 |

> 与交接文档的一处偏差：交接文档写「8326 被 `dsh-our-free-model` 的网关占用」。实测占用者是**本机 DSH 主进程本身**（其进程内监听了 8326）。结论不变——8326 不可用，必须改到 18326。附带后果：该端口由 DSH 进程持有，改端口时**不能**通过重启 DSH 之外的任何手段释放它。

---

## 2. 兼容性矩阵（Phase 1 交付物 A）

判定口径：**不兼容 = 契约面不存在或冲突**；**可做边界 = 只能以进程外服务接入**。

| 维度 | dsh-xdpool 实际（证据） | Demiurge v0.3 目标（证据） | 判定 |
|---|---|---|---|
| 包身份 | npm 包 + `dsh.bundle.patch: ./cordis.patch.yml`；`main: lib/index.js`；`exports` 暴露 `.` / `./client` / `./cordis.patch.yml`（包 `package.json`） | `plugin.json` / `PluginManifest` + `api_version`（`docs/plugin-v03/01-插件模型与运行时.md:3-33`） | **不兼容** |
| 运行时 | Cordis DI + Node ESM：`lib/index.js:1-18` import `node:crypto`/`node:http`/`node:net`/`node:child_process`、`@deepseek-ai/dsh-llm`、`@earendil-works/pi-ai`、`@deepseek-ai/schemastery`；`lib/index.js:37937` `const inject = ["llm", "settings"]` | Python 服务 + 注册表（`docs/plugin-v03/00-总览.md:36-63`） | **不兼容** |
| 贡献点 | 只做三件事：`ctx.llm.registerAdapter` 注册 provider（`lib/index.js:39302-39365`）、`ctx.llm.registerConfigurableProviders`（:39388）、`ctx.llm.registerModelDiscovery`（:39481）、`ctx.webServer.register` **59 处** HTTP 路由、`dsh.client.inject` 注入前端卡片 | 7 类贡献点：`agent_route` / `capability` / `agent_loop` / `media_renderer` / `turn_stage` / `data_pack` / `binding_ui` / `view` / `ui_decl`（`01-插件模型与运行时.md:35-46`） | **不兼容**；且 v0.3 **没有 "LLM provider" 贡献点**，此插件没有可落点 |
| 凭据 | `ctx.inject(["credentials", "commands"], …)`（`lib/index.js:39195`）；账号写入 `$DSH_HOME/.xdpool/accounts.json`（12,836B，实测存在）；`cordis.patch.yml` 注释明确「复用 WorkBuddy 桌面 App 自己的登录文件」 | 密钥只进 gitignored 的 `user_state.json`，插件只声明 `needs_model`，不得直读密钥（`08-红线与风险.md:10`、`00-总览.md:77`） | **红线冲突**（插件直读外部登录态，v0.3 明令禁止） |
| 前端 | `dsh.client.inject` 五个宿主包 + `platform: web`；`lib/client.js:12` 是 `window.__ModuleLoader__.load({…})` 包起来的 **1.13MB 任意 JS bundle**（`client.js` 21,432 行） | 外部插件前端**只允许 `ui_decl` 声明式贡献，零任意 JS**（`01-插件模型与运行时.md:51-54`、`08-红线与风险.md:36`） | **红线冲突** |
| 生命周期 | Cordis patch 插入 `llm-xdpool` + DSH profile `bundles` 数组（实测 `profiles/web-desktop/package.json` 的 `dsh.profile.bundles` 含 `dsh-xdpool`） | PluginRegistry 四态 `enabled/disabled/failed/incompatible` + 禁用清单 `disabled.json`（`01:56-75`） | **不兼容** |
| 配置 | `ctx.settings.installSection(XDPOOL_SETTINGS_NS, …)`（`lib/index.js:38370`）+ 插件自有文件 `$DSH_HOME/.xdpool/*`、`$DSH_HOME/channel-pack/*` | 插件 manifest + 数据目录白名单（`01:93-107`） | **不兼容** |
| 网络 | 两条接缝：进程内 loopback shim（`lib/index.js:35460-35553`：Host/Origin 必须 loopback、Bearer 校验、只服务 `/v1/models` + `/v1/chat/completions`，其余 404）；独立 LAN relay（`lib/index.js:36829-37157`：白名单仅 `RELAY_FORWARDED_PATHS`(:36865)、默认端口 8326(:36867)、host 仅 `127.0.0.1`/`0.0.0.0`(:36875)、`timingSafeEqual` 比 key(:36894)、508 防环(:37052)、key 为 32B base64url(:37155)） | 核心不提供通用代理；外部服务走 provider（交接文档 §1.2 与 §2.3「网络」行） | **relay 可作为进程外边界**（唯一可用路径）；shim 不可复用（进程内 secret，`relay.ts` 首段注释 :36835-36847 明确写明这个分离就是安全模型） |
| 版本 | `engines.dsh: ">=0.1.5-rc.1 <0.3.0"`（本机 0.2.0-rc.2 落在窗口内，实测可运行） | `PLUGIN_API_VERSION = 1`（`01:111`） | **两套版本轴，不可混用**（DSH 主版本 ≠ Demiurge 插件 api_version） |
| 许可证 | MIT | 允许依赖但要保留版权（交接文档 §2.3 许可证行） | **可做外部进程依赖** |

补充两行（不在交接表内，但影响 Phase 2 判断）：

| 维度 | 实际 | 判定 |
|---|---|---|
| relay 的模型可见性 | `lanModelsOf()`（`lib/index.js:38559-38562`）在 `modelsMode === "pool"` 时返回 `undefined` ⇒ 经 relay 的 `/v1/models` **不过滤**、`/v1/chat/completions` 不做模型白名单（`lib/index.js:35880-35886` 仅在 `allowed !== undefined` 时 403 `model_not_shared`）。本机当前正是 `pool` 模式 | 可用；但**一旦用户在网关页改成勾选模式，`/v1/models` 只会返回勾选子集，未勾选模型直接 403** |
| 模型 id 形态 | `POOL_MODEL_PREFIX = "buddy:"`（`lib/index.js:34765`），`/v1/models` 返回 `{id, object:"model", created:0, owned_by}`（:35530-35541） | 模型名必须带前缀（`buddy:deepseek-v4.1-flash`），与交接文档一致 |

**期望结论成立**：直接加载判定为「不兼容」，且这**不是 Demiurge 的实现缺陷**——当前仓库连 v0.3 的加载器都没有（`docs/plugin-v03/00-总览.md:3` 自述「设计稿待审核（未实施）」）。恰好反证了 v0.3 两条红线的必要性：不得任意 JS、不得直读凭据。

---

## 3. Demiurge 侧接缝实测（只读，不改）

### 3.1 交接文档 3.5 提到的两个接缝 —— 一个成立、一个比文档描述的更微妙

**(1) `test_provider` 不传 key：成立，但 UI 上根本没有这个按钮。**

- 后端确实硬编码空 key：`backend/app/routers/ai_providers.py:58` → `discover_models(provider.base_url, "")`。对 relay 必然 401（relay 的 `keyMatches` 对空串直接 `return false`，`lib/index.js:36895`）。
- 但前端**没有**「测试供应商」入口：`frontend/src/pages/AIProviders/index.tsx` 只有「获取模型列表 / 保存供应商 / 删除」；`frontend/src/api/aiProviders.ts` 也没有 `testProvider` 函数。也就是说这条接缝只有直接打 API 才会命中，Phase 3 的 D2 用例不会自然触发它。
- 另发现：该页**只能新增和删除，不能编辑已有 provider**（`index.tsx:102-115`），而 `PUT /{id}` 要求整包 `api_key`（`ai_provider_service.py:178-193`）——一旦做编辑路径，空 key 会把已存 key 覆盖为空。这是比「测试按钮 401」更值得先记的风险。

**(2) 模型发现不走本地直连：成立，且当前测试基线完全没有这条用例。**

- `backend/app/services/ai_provider_service.py:85` 是裸 `requests.get(url, headers=headers, timeout=10)`，未设 `trust_env=False`；`ollama_capabilities`（:57）同病。
- 对比对话链：`backend/app/services/llm.py:98-103` 对 `_is_local_url()` 命中者显式 `httpx.Client(trust_env=False)`，`_is_local_url` 定义在 :129-151（含 `localhost`/`127.0.0.1`/`::1`/`10.*`/`192.168.*`/`172.16-31.*`）。
- `backend/tests/test_ai_provider_discover.py` 共 10 个用例函数（14 个用例，含 parametrize），全部 monkeypatch 掉 `svc.requests.get`，**无任何 trust_env / 代理断言**（对照：`test_image_gen.py:76`、`test_translate.py:54`、`test_web_search.py:340` 都有同族断言）。→ 若 Phase 2 真被系统代理劫持，现有门禁不会红。

### 3.2 交接文档 3.4 的接入路径与实现不符（**Phase 2 必须先纠正**）

交接文档说「设置 → 对话模型 → AI 供应商配置」，实际是两套互不相通的东西：

- **真正被对话链消费的是** 前端 `settings.chatModels`：`frontend/src/views/ChatView.tsx:232-245` 取 `baseUrl` / `apiKey` / `modelName` / `providerProfile` / `proxyMode` 直接发给 `/api/ai/agent`。写入/编辑在 `frontend/src/views/settings/ModelsPanel.tsx`（`chatModels` 列表 + `+ API`）。
- **`ai_providers` 表只做 CRUD**：全仓 `ai_providers` 共 17 处命中，全部是 `ai_provider_service` 自己的增删改查、`gguf_importer.register_provider` 写入、`main.py:221` 路由挂载、`mypy_files.txt`、schema 测试与交接文档自身。**没有任何对话链读这张表**。
- 结论：在「AI 供应商配置」页保存 `XD Pool Relay` 后，聊天**不会**自动用它；正确路径是在「设置 → 模型 → 对话模型 → + API」里建一条 chatModel（URL `http://127.0.0.1:18326/v1`，模型名 `buddy:deepseek-v4.1-flash`）。

顺带三个对 Phase 2 有利的事实：

- **本地代理风险已被前端挡掉一层**：`frontend/src/lib/modelProxy.ts:51-59` 对 loopback 端点强制返回空 proxy，所以后端 `build_model` 会走 `_is_local_url` → `trust_env=False`（`llm.py:98-103`）。但该判定只认 `localhost`/`127.0.0.1`/`[::1]`（`modelProxy.ts:25-32`），**不含 `192.168.*`**——这再次说明 relay 只能绑 `127.0.0.1`，不要拿内网 IP 当 base_url。
- **密钥真源已符合 v0.3 方向**：前端 localStorage 写盘前 `stripSecrets` 清空 `apiKey`（`frontend/src/stores/settings.ts:1238-1266`），真值只落后端 `user_state.json`，启动水合回填。D9「重启后 key 不丢」由后端保证，不是前端缓存。
- **但 `ai_providers` 那条路径是红线冲突**：`backend/app/db.py:230` `api_key text not null default ''`，供应商密钥明文入库；与「密钥只进 `user_state.json`」冲突。走 chatModels 路线可避开，走 provider 表路线正是 v0.3 要禁止的形态。

### 3.3 一个需要在 Phase 3 前就想好的协议约束

- 若把 chatModel 的 `providerProfile` 设成 `claude_compatible`（或模型名含 `claude`），`llm.py:443-471`（`_inject_prompt_cache`）会给请求体加 Anthropic 风格 `cache_control` 块；relay **原样透传** body（`lib/index.js:37102` `req.pipe(upstream)`），上游 `chat/completions` 大概率 400。→ relay 必须用 `openai_compatible`。
- relay 只转发 `POST /v1/chat/completions`、`GET /v1/models` 两条（`lib/index.js:36865`），其余（含 `/v1/embeddings`、shim 自带的 `/healthz`）由 relay 在**读 body 之前**回 404 `relay_no_route`（:37064-37068）。交接文档 P3 的预期可直接沿用。

---

## 4. 重要旁证：本机插件产物已被手工修补过（非本轮改动）

列举插件目录时发现 5 个 `.bak-pre-*` 备份文件：

```
lib/index.js.bak-pre-adoptfix
lib/client.js.bak-pre-mirrorfix
lib/client.js.bak-pre-openfix
vendor/channel-pack/pack.js.bak-pre-qoderfallback
vendor/channel-pack/pack.js.bak-pre-qoderremote
```

只读比对（同一位置逐行 + 尾部按行偏移对齐）：

| 文件 | 与备份的行差 | 首个不同行 | 尾部 200 行（按偏移对齐） | 形态判断 |
|---|---|---|---|---|
| `lib/index.js` | +16 行 | 38952 | 全一致 | 尾部一处局部改写 + 行号顺延 |
| `vendor/channel-pack/pack.js` | +2 行 | 35097 | 全一致 | 同上 |
| `lib/client.js` | +21 行 | 10433 | 全一致 | 同上 |

**没有**做语义级 diff（只看行号与偏移），也没有改动任何文件。结论只到这一层：

- 本机跑的 `dsh-xdpool` **不是纯 npm 产物**，至少三处被就地改过；
- 一旦 `dpx plugin add` / npm 升级，这些修补会被覆盖（或升级被卡在 `ERESOLVE`/版本漂移上）；
- 这是「Phase 2 实测结果是否可复现到别人机器」的最大不确定源。建议 Phase 2 开始前先让用户确认这些修补的来历，再决定「记录并接受」还是「先恢复官方产物」——**不要在没有记录的情况下继续改插件产物**（交接文档 1.3 已明令：DSH 侧问题只报告，不擅自改）。

---

## 5. Phase 2 前置条件（待用户拍板，本轮未执行）

| # | 事项 | 现状 | 需要用户决定 |
|---|---|---|---|
| 1 | relay 端口 | 默认 8326 被本机 DSH 进程占用；18326 空闲 | 确认用 18326（并在网关页/接口里改，不沿用默认值） |
| 2 | relay 绑定地址 | 默认 `127.0.0.1` | 确认保持 loopback；若改 `0.0.0.0` 则 `modelProxy.ts` 的 loopback 直连判定失效，必须另配代理策略 |
| 3 | relay key | 尚未生成（`key` 为空） | 开启后 key 只进当前 shell 环境变量与 Demiurge `user_state.json`，不进仓库/文档/日志 |
| 4 | 接入入口 | 应为 `settings.chatModels`（「设置 → 模型 → 对话模型 → + API」） | 确认采用此路径，而不是 `ai_providers` 表路径（后者明文入库、且对话链不消费） |
| 5 | 插件产物修补 | 存在 5 个 `.bak-pre-*` | 确认来历，决定「接受」还是「恢复官方产物」后再实测 |
| 6 | 是否修 `discover_models` 的 `trust_env` | 未实测（relay 未开） | 先测；失败再按 `llm._is_local_url` 同口径修，并补一条「本地 URL 不读系统代理」的测试 |
| 7 | 是否修 `test_provider` 的 key | 未改 | 优先级低（UI 无此入口）；若修，必须从 DB 取 key 且不回传前端 |

Phase 2 建议的最小动作序列（**待批准后**才做）：改端口 18326 → 开 relay → `GET /v1/models` 冒烟 → 非流式 → 流式 → 在「对话模型」建 chatModel → 1 次真实对话 → 关闭 relay 并确认端口不再监听。

---

## 6. 本轮未做 / 停止点

- 未改任何 Demiurge 代码，未动 `git` 状态（工作区既有改动保持原样）。
- 未开启 relay、未创建 provider、未生成或保存任何 key。
- 未按交接文档 2.1 的保守口径通读 `lib/index.js`（39,314 行）与 `lib/client.js`（21,432 行），只做关键词定位 + 定点阅读。
- 未对 `.bak-pre-*` 修补做语义 diff。
- 未做 Phase 2/3 的任何用例（P1–P9、D1–D10 全部未执行）。

---

## 7. 验收清单对照（交接文档第 6 节）

| 验收项 | 状态 |
|---|---|
| 完成兼容性矩阵，所有「不兼容」项都有文件/行号或包字段证据 | ✅ 本文 §2 |
| relay 冒烟（`/v1/models`、非流式、流式各 1 次） | ⬜ 未做（Phase 2） |
| 设置页保存 provider + 1 次真实聊天流式 | ⬜ 未做（Phase 2；且路径需按 §3.2 纠正） |
| 视觉输入 ≥1 次成功 | ⬜ 未做（Phase 3） |
| 记录「测试供应商」401 与本地代理风险的实际结果 | 🟡 静态证据已记（§3.1）；动态实测待 Phase 2/3 |
| 测试结束 relay 关闭、端口不监听、无 key 泄漏 | ✅ 本轮未开启，端口未被本任务占用 |
| 若改代码：Ruff / import-linter / mypy / pytest / `git diff --check` | ✅ 不适用（本轮无代码改动） |
| `RESULT.md` 能让下一个会话不复盘就知道「能不能用、怎么用、哪里不能」 | ✅ 本文 §0/§3.2/§5 |