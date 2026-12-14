# DIFF · v0.3 插件运行时 M0 架子 + M2 档位消费面

> 用户定案：「不做 DSH 兼容层，先把能兼容各类插件的架子搭起来」，随后「做 M2」。
> 本轮做 **M0（装载 + 校验 + 四态 + 贡献点登记表）** 与 **M2（`needs_model` 被消费）**；
> 其余贡献点（`provider_endpoint` / `turn_stage` / `media_renderer` / …）仍**不消费**。
> 设计与边界见 [RESULT.md](RESULT.md)（Phase 1 审计）＋ `ARCHITECTURE.md`「v0.3 插件运行时」同节。

## 为什么改（对应哪条问题）

| 起因 | 落点 |
|---|---|
| Phase 1 审计证明 `dsh-xdpool` 这类 DSH 插件**不能直接加载**（Cordis/ESM、任意 JS 前端、直读凭据），且 `PluginManifest` / `plugin_runtime` / `PLUGIN_API_VERSION` 在本仓库 **0 行实现** | 先补「装载器 + manifest 契约 + 四态」，让「安装插件」这件事从不存在变成可校验 |
| v0.3 贡献点表（`01-插件模型与运行时.md` §二）**没有 LLM provider 类**，正是 `dsh-xdpool` 判「无落点」的根因 | 增补 `provider_endpoint`（`auth` 只接受 `user_state`），给「外部 OpenAI 兼容网关」一个唯一合法落点，而不是让插件自带网络栈 |
| 装载器若落 `services/`，`builtin_plugins` 与它同包，合同必须开 `ignore_imports` | 落 `app/` 根（先例 `app/data_layout.py`），换两条 import-linter 合同**零豁免** |

## 改了什么

新增（后端）：

| 文件 | 内容 |
|---|---|
| `backend/app/plugin_runtime.py` | 装载器与注册表属主：`PLUGIN_API_VERSION=1`、`PluginManifest` / `Contribution`、四态、`load_all()`（幂等，内置 + 扫 `DATA_DIR/plugins/*/plugin.json`）、`set_enabled()`、`disabled.json` 读写、贡献点登记表、`build_manifest()` / `validate_handlers()`、`load_builtins()`、`reset_for_tests()` |
| `backend/app/builtin_plugins/__init__.py` | `builtin_manifests()` 纯函数（import 期零副作用；不用模块尾 `register_plugin()`） |
| `backend/app/builtin_plugins/demo_provider.py` | 内置自检桩 `demo-provider`：1×`provider_endpoint` + 1×`ui_decl` + 1×`data_pack` + 1×`turn_stage`，用于验证合法声明与权限交叉校验 |
| `backend/app/routers/plugins.py` | `GET /`、`GET /{id}`、`POST /reload`、`POST /{id}/enable|disable`（薄路由，判定全在装载器） |
| `backend/app/generated/plugin_manifest.json` | 生成物（随源码发布） |
| `backend/tests/test_plugin_runtime.py` | **14 例**装载合同 |
| `scripts/generate_plugin_manifest.py` | 生成器 + `--check` 门禁（先 `validate_handlers()` 再字节比对） |

改动（后端）：`backend/app/main.py`（lifespan 加 `plugin_runtime.load_all()`；import + `include_router(plugins.router, prefix="/api/plugins")`）、`backend/.importlinter`（+2 条合同，18→20）、`backend/mypy_files.txt`（+4 个文件，302→306）、`backend/app/data_layout.py`（`_USERDATA` 登记 `plugins` → 产物档；不登记则 `test_data_layout` 红——它是「后端往 DATA_DIR 写未登记条目」的口袋闸）。

新增（前端）：`frontend/src/views/settings/PluginsPanel.tsx`、`frontend/src/views/settings/PluginsPanel.test.tsx`（5 例）、`frontend/src/api/plugins.ts`。
改动（前端）：`frontend/src/views/settings/SettingsView.tsx`（NAV 扩展组加「插件」+ 面板挂载）、`frontend/src/types/index.ts`（`PluginState` / `PluginSummary` / `PluginLoadReport` / `PluginContribution`）。

文档：`ARCHITECTURE.md`（新节「v0.3 插件运行时（PluginRegistry · M0 架子落地）」）、`docs/tech-manual/README.md`（模块地图登记 18）、`docs/tech-manual/G-contracts-release/16-contracts-and-gates.md`（18→20 条、3.3 增插件清单小节、门禁命令、红线 6b）、新增 `docs/tech-manual/G-contracts-release/18-plugin-runtime.md`、`docs/memory/plugin-runtime-v03-m0-2026-11-29.md`、`docs/memory/topic-contracts-and-baselines.md`（末尾登记一行）、根 `MEMORY.md`（§0 主线 + §1 主题行）。

## 回归命令与结果

| 命令 | 结果 |
|---|---|
| `cd backend && python -m pytest -q tests/test_plugin_runtime.py` | **14 passed** |
| `cd backend && python -m pytest -q tests/test_plugin_runtime.py tests/test_contracts.py tests/test_db_schema_gate.py` | **43 passed** |
| `cd backend && python -m pytest -q`（全量） | **7110 passed / 3 failed / 6 skipped（22:57）**——3 failed 全属既存：`test_release_preflight` 两条是本机 `privacy_denylist.txt` 命中 `ARCHITECTURE.md:4048` / `rag_store.py:1546` / `test_prune_no_url_records.py:3` 的**既有**专名（与「资产库裂图修复」在途刀同源，MEMORY §0 已登记）；`test_data_layout::test_every_backend_data_dir_entry_is_classified` **是本刀引入**（`DATA_DIR/plugins` 未登记），已补 `data_layout._USERDATA` 并复绿（30 passed / 5 skipped） |
| `cd backend && python -m pytest -q tests/test_data_layout.py tests/test_plugin_runtime.py` | **30 passed / 5 skipped**（修 data_layout 后） |
| `cd backend && python -m ruff check app/` | **All checks passed** |
| `cd backend && python -m mypy '@mypy_files.txt'` | **Success: no issues found in 306 source files** |
| `cd backend && python -m mypy app/data_layout.py app/plugin_runtime.py app/builtin_plugins/*.py app/routers/plugins.py` | **Success**（data_layout 调整后复跑） |
| `cd backend && lint-imports` | **20 kept, 0 broken**（含新增两条） |
| `python scripts/generate_plugin_manifest.py --check` | **plugin manifest OK：1 个内置插件** |
| `python scripts/generate_uninstall_hooks.py` | 写出 `uninstall-hooks.nsh` **469 行**，与既有文件一致（`plugins` 归产物档 ⇒ 删除面不含它，钩子内容未变） |
| `cd frontend && npx vitest run src/views/settings/PluginsPanel.test.tsx` | **5 passed** |
| `cd frontend && npm test`（全量） | **3059 passed / 3 failed**——3 failed 全是既存形态锁（`api/ai.facade` 域模块 export 全集、`useAudioTracks`/`useSessionLoad` 行数上界），对应工作区在途改动（`frontend/src/api/ai/*`、`ChatView.tsx` 均为本刀之外的就地修改）；本轮 `PluginsPanel` 5 例在每次跑批中都通过。注：首两轮跑批分别出现 4/6 failed，其中 `SettingsView.test.tsx` 的超时属并发抖动（该文件本刀未改） |
| `cd frontend && npx tsc -p tsconfig.json --noEmit` | 0 错 |
| `cd frontend && npm run build` | **✓ built in 11.27s**（仅既有 chunk 体积警告） |
| `git diff --check` | **exit 0**（仅既有 autocrlf 提示） |

运行态自检（`LAF_DATA_DIR` 指到临时目录，TestClient 以回环对端打真实中间件链）：
`GET /api/plugins/` → 200、`demo-provider` 为 `enabled` 且 4 条贡献点；`GET /api/plugins/demo-provider` → 200；
`POST /{id}/disable` → 200 `disabled` 且**登记表清空**（`disabled.json` 写入）；`POST /{id}/enable` → 恢复；
`POST /reload` → `{enabled:1,...}`；未知 id → **404**。

## 本轮增量（2026-11-29 收尾：让「装一个插件」可复现）

M0 架子搭完时，「外部插件能装」只由测试夹具证明过，仓库里没有任何**可安装的样例包**，也没有安装手段。补三样：

| 新增 | 内容 |
|---|---|
| `examples/plugins/xdpool-relay/plugin.json` | 真实外部插件包样例：`provider_endpoint`（`127.0.0.1:18326/v1` + `auth:user_state`）+ `ui_decl`；端口避开本机 8326（DSH 主进程占用） |
| `examples/plugins/README.md` | 怎么装、装完为什么"没反应"、自己写插件的最小包与硬规则 |
| `scripts/install_plugin.py` | `install` / `remove` / `list`：**先校验后复制**（坏包不落地、不留半成品目录）、只读 `plugin.json` 不 import 包内代码、`remove` 顺手清禁用记录 |

配套：`plugin_runtime.parse_manifest_file()` 成为 manifest 解析的**单一入口**（装载器与安装器共用，避免两份解析漂移）；测试 +8 例（样例包有效性、安装→装载→enabled、坏包不落地、`--force` 语义、卸载清记录、安装不登记运行时、`list` 真实四态、打印数据目录）。

**本轮踩到并已修的三个坑**（都进了手册「历史陷阱」）：

1. `DATA_DIR/plugins` 未登记 `data_layout` ⇒ 全量 `test_data_layout` 红（已补，产物档）。
2. CLI 是独立进程，父进程改 `rt.DATA_DIR` **传不进去**；首次演练因此把样例装进了真实 `backend/data`（靠 `remove` 清掉，现已确认 `backend/data/plugins` 为空）。→ 三个子命令现在都打印「数据目录」，演练必须给**子进程**传 `LAF_DATA_DIR`。
3. `list` 曾把「本进程没装载过」显示成「未装载（后端需重扫）」——会把排查方向带偏。装载是确定性的，`list` 现在自己 `load_all()` 再比对。

**回归**：`test_plugin_runtime.py` **22 passed**；`test_data_layout.py` + `test_contracts.py` 定向 **60 passed / 5 skipped**；ruff 绿；`mypy '@mypy_files.txt'` **306 文件 Success**；`mypy scripts/install_plugin.py` Success；`generate_plugin_manifest.py --check` OK；`lint-imports` 20 kept。实机演练（隔离 `LAF_DATA_DIR`）：`list`（空）→ `install` → reload 后 `xdpool-relay: enabled` → 重复 `install` 被拒（exit 1）→ `remove` → reload 后视图只剩 `demo-provider`。

## M2：`needs_model` 从「声明」变成「被消费」

用户选定范围 A（只接 `needs_model`，不动对话链、不碰 provider 表、不执行插件代码）。

**落点是一条平行的只读视图，不是改能力清单**：

| 改动 | 内容 |
|---|---|
| `app/plugin_runtime.py` | 新增 `NEEDS_MODEL_TIERS`（词法自带一份，因装载器不许 import services）＋ `_tiers_of()` ＋ `plugin_requirements(configured_models)`；`_permission_errors` 增加**档位词法校验**（`needs_model:telepathy` 现在拒载，此前只校验「前缀:值」存在） |
| `app/routers/plugins.py` | 新增 `GET /requirements?configured_models=…`，**注册在 `/{plugin_id}` 之前**（否则被当成插件 id） |
| `frontend/src/lib/pluginTiers.ts` | 设置 → 已配置档位（卡存在且 `modelName` 非空），纯逻辑 + 6 例单测 |
| `frontend/src/views/settings/PluginsPanel.tsx` | 拉缺口并渲染「需要但尚未配置的模型档位」＋顶部汇总；启停/重扫后重算缺口 |
| `frontend/src/types/index.ts` · `api/plugins.ts` | `PluginRequirementEntry` / `PluginRequirements` + `listPluginRequirements` |

**为什么不动 `with_availability`**（关键设计判断）：插件不是能力。把插件伪造成 capability 会污染
`operation` 空间，且 `plan_validator` 会拿插件条目去匹配能力。正确做法是**判据同源、载体平行**：
同一批档位词法、同一个 configured 集合、同样"未满足即标缺口"，但走独立视图。
消费方（fabric / plan_compiler / fabric_loop / plans）行为逐字不变，已用这四套测试守住。

**只算 `enabled`**：禁用摘的是贡献点；若禁用后插件仍挂在缺口里，等于禁用没生效。

**回归**：`test_plugin_runtime.py` **29 passed**（新增 7：词法同源、非法档位拒载、满足了/没配缺口、
禁用不产生需求、失败不产生需求、未声明档位不出现、路由不被 id 吃掉）；能力消费方四套
**158 passed**；ruff / mypy 306 / lint-imports 20 kept / `manifest --check` 全绿；前端
`PluginsPanel` 9 例 + `pluginTiers` 6 例通过，tsc 0 错。

**变异红检**（确认断言抓得住）：去掉 `enabled` 过滤 → 精确红 1 条；去掉档位词法校验 → 精确红 1 条；还原后 29 全绿。

**实机端到端**（隔离数据目录 + 安装器装样例包 + TestClient 回环）：没配档位 ⇒
`ok:false, missing:['chat']`，两个插件都标缺口；`configured_models=chat` ⇒ `ok:true`；
禁用 `xdpool-relay` ⇒ 它从缺口视图消失（`plugins` 只剩 `demo-provider`）。

**仍未做**：`provider_endpoint` 依然只是登记项——装上 `xdpool-relay` 也不会真的把对话发到
`127.0.0.1:18326`。要真用上外部网关，需要把 `provider_endpoint` 接进模型配置面（当初的 B 方案），
那要动 `settings.chatModels` 与前端选卡，且需要真实 relay 才能端到端验。

## M2 第二段：`provider_endpoint` 真能用（用户「继续做这个插件」）

上一轮结束时 `xdpool-relay` 装上也只是登记项。这一段把它接通到最后一步——**对话真的发到那个网关**，
但**不新增模型来源、不改对话链**。

| 改动 | 内容 |
|---|---|
| `app/plugin_runtime.py` | `plugin_providers()`：只输出 enabled 插件的 `provider_endpoint`（`{id, base_url, default_model, auth, plugin_id, plugin_label}`），**响应里无任何凭据字段** |
| `app/routers/plugins.py` | `GET /providers`，同样排在 `/{plugin_id}` 之前 |
| `frontend/src/lib/pluginProviderCard.ts` | `pluginProviderToChatModel()` + `isProviderAlreadyAdded()`：网关 → **标准 `api` 模型卡** |
| `frontend/src/views/settings/PluginsPanel.tsx` | 每个 `provider_endpoint` 下加「添加到对话模型」按钮（已添加则置灰） |
| `frontend/src/views/settings/SettingsView.tsx` | `handleAddPluginProvider` 把它追加进 `draft.chatModels` 并设为当前选中 |
| `examples/plugins/xdpool-relay/plugin.json` | 补可选 `default_model: buddy:deepseek-v4.1-flash` |

**为什么不新增 `ChatModelSource`**：三分来源（api/ollama/local）贯穿迁移、手机同步白名单、
ModelsPanel 的来源切换 UI；为"插件网关"再加一类等于把这一整片改一遍，收益只是卡片上多个标签。
降级成普通 api 卡后，对话链 / 代理判定 / 模型列表**全部零改动**。

**三个写死取值**（各有真实失败背书）：`openai_compatible`（claude 档会挂 `cache_control` 让 relay 400）、
`proxyMode="off"`（回环网关被系统代理接管会送去 Clash）、`apiKey=""`（插件拿不到密钥，也不替用户搬）。

**端到端验证（假网关，本机起 HTTP 服务）**：
```
装 xdpool-relay（base_url 指向假网关）→ plugin_providers()
  → 转卡 {source:api, baseUrl:…:59767/v1, modelName:buddy:deepseek-v4.1-flash,
          proxyMode:off, providerProfile:openai_compatible}
  → POST /api/ai/chat (use_rag=false) → 200，流式 laf-chat-stream → OK → [DONE]
假网关实收: {"path":"/v1/chat/completions","model":"buddy:deepseek-v4.1-flash",
            "auth":"Bearer user-filled-key","msg_count":2}
```

**回归**：`test_plugin_runtime.py` **33 passed**（+4：清单只含启用且无密钥字段、禁用后消失、
无 `provider_endpoint` 的插件不进清单、`/providers` 路由不被 id 吃掉）；对话链定向
（`test_llm` / `test_llm_usage` / `test_chat_stream_protocol`）+ 能力消费方 **210 passed**；
ruff / mypy 306 / lint-imports 20 kept / manifest --check 全绿；前端 `PluginsPanel` 12 + `pluginProviderCard` 9 +
`pluginTiers` 6 = **27 passed**，tsc 0 错。

**踩点**：内置 `demo-provider` 也声明了 `provider_endpoint`，所以 `/providers` 是**两项**——
第一版断言写成"只有 xdpool-relay"当场红，这属于断言写窄、不是实现错。

## M2 第三段：`models_ref` / `health_ref` 由核心代探

用户要求「照那个插件在 DSH 上怎么落实的就怎么做」。DSH 那边插件自己跑代码探测；Demiurge 的红线是
**外部插件代码不执行**，所以采取等价能力面、执行权在核心：

| 改动 | 内容 |
|---|---|
| `app/plugin_runtime.py` | `probe_provider_models(id, api_key)`、`probe_provider_health(id)`、`_probe_client()` |
| `app/routers/plugins.py` | `GET /providers/{id}/models`、`GET /providers/{id}/health` |
| `frontend/src/api/plugins.ts` | 两个探测封装 |
| `frontend/src/views/settings/PluginsPanel.tsx` | 「检测连接」「探测模型」按钮 + 就地展示结果 |

四条口径：`models_ref`/`health_ref` **只是声明**（核心不 importlib）；`api_key` **只来自用户那张模型卡**
（`apiKeyFor(baseUrl)`），插件与 `/providers` 视图都不持有；代理口径与对话链同源（回环 `trust_env=False`、
公网保留、5s 超时）；**探活不带 key**（不需要就不给）。

**真机发现的真 bug（单测抓不到）**：`trust_env` 是 `Session` 属性，不是 `requests.get()` 参数——
`requests.get(url, trust_env=False)` 直接抛 `TypeError: Session.request() got an unexpected keyword
argument 'trust_env'`。单测 patch 了 `requests.get` 所以全程绿，**只有真请求才炸**。
修法：`_probe_client()` 建 `Session`、设 `session.trust_env` 再 `session.get()`；
单测相应改成 patch `rt._probe_client`（返回带 `trust_env` 的假 Session），
回环/公网判定**单独直测 `_probe_client`**（不 patch）。

**真机验证（假网关同时提供 /healthz 与 /v1/models）**：
```
探活   → 200 {"ok": true, "source": ".../healthz", "latency_ms": 18}
模型   → 200 {"ok": true, "models": [buddy:…, hy4flash-free, glm-5.4], "latency_ms": 18}
未知 id → 200 {"ok": false, "reason": "没有这个插件网关：nope"}（不联网）
网关实收 → [{"path":"/healthz","auth":null},
            {"path":"/v1/models","auth":"Bearer user-filled-key"}]
```
key 只出现在 models 请求上，healthz 不带 —— 证明"不需要就不给"。

**回归**：`test_plugin_runtime.py` **42 passed**（+9 探测）；变异红检 2/2（`trust_env` 恒 True、
探活不退化 models 各精确红 1 条）；ruff / mypy 306 / lint-imports 20 kept 全绿；
前端 `PluginsPanel` 15 + `pluginProviderCard` 9 + `pluginTiers` 6 = **30 passed**，tsc 0 错。

## 渠道卡：一张卡 = 一个渠道 + 卡内模型目录（用户定案 A）

用户指出三件事，这段解决最核心的一件：**同 key/url 下多模型不该变成一堆散卡**。

| 改动 | 内容 |
|---|---|
| `stores/settings.ts` | `ChatModel` 加可选 `models: {id,label?}[]`（模型目录）+ 纯函数 `normalizeChatModelCatalog()`；迁移对每张卡都过一遍 |
| `views/settings/ModelsPanel.tsx` | 对话卡（`isChat` 分支）改成「渠道卡」：目录徽章可点切换、可移除；拉到的列表点选即**加入目录并切为当前** |
| `lib/pluginProviderCard.ts` | `pluginProviderToChatModel()` 把 `default_model` 收成单项目录；新增 `mergeProviderModels()` 幂等合并探测结果且**不动当前选中** |
| `SettingsView.tsx` / `PluginsPanel.tsx` | 「全部加入目录」：把探测到的模型一次灌进该网关那张卡 |

🔴 **不变量**：`modelName` 仍是"当前选中的那个"且必须始终在目录里——对话链只读 `modelName`，
所以**对话链零改动**；一致性由 `normalizeChatModelCatalog()` 单点收口（旧卡造目录 / 当前模型不在目录
就补进去 / modelName 空而目录非空取第一个）。

**不新增 `ChatModelSource`**：三分来源贯穿迁移、手机同步白名单、来源切换 UI，加一类要改一整片。

**回归**：`settings.test.ts` **60 passed**（+6 目录不变量）；`ModelsPanel.test.tsx` **8 passed**（+4 渠道卡）；
`pluginProviderCard.test.ts` **14 passed**（+5 合并）；`PluginsPanel.test.tsx` **17 passed**（+2 全部加入目录）；
tsc 0 错；`npm run build` ✓ 1.68s。
前端全量 **3162 passed / 3 failed**（3 条是既有形态锁：`api/ai.facade` export 全集 + 两个行数上界）；
同批还有 3 条 `SettingsView.test.tsx` 超时，单跑 5 passed —— 并发抖动（该文件每条用例本身就要 2~2.4s）。

**踩点**：改 chat 分支时 `old_string` 与 image/video 分支逐字相同（`ModelCard` 内两个分支渲染同一段 markup），
`edit` 报 matched 2 times。最后用「尾部紧跟 `Provider Profile`」这个唯一差异锚定才改对。
另：**中韩文源码不要用 PowerShell here-string 拼**（一次尝试直接中断、没写入），一次 `Get-Content` 显示乱码
只是 GBK 解码假象（用 `[IO.File]::ReadAllText(..., UTF8)` 读是完好的）。

## M3 第一段：插件在左侧导航拥有入口（用户「先做 1」）

用户指出：DSH 那个插件会往根功能栏塞自己的入口、点进去是完整面板；我们的插件只有设置里一小块，
「对项目无作用」。这段补上导航入口。

| 改动 | 内容 |
|---|---|
| `app/plugin_runtime.py` | `plugin_views()`：只摊 enabled 插件的 `view` 贡献点 → `{section,label,order,view_key,entry}` |
| `app/routers/plugins.py` | `GET /api/plugins/views`（排在 `/{plugin_id}` 之前） |
| `lib/viewRouting.ts` | `NAV_SECTIONS`/`SECTION_SUBNAV` 从硬编码常量改为**活引用 + `registerPluginNavSection()`**；`NavSection` 放宽为 `BuiltinNavSection \| (string & {})`；新增 `isPluginNavSection()`；`resetPluginNavSections()` 供测试 |
| `lib/pluginViews.ts` | `registerPluginViews()`（纯逻辑）+ `bootstrapPluginViews()`（启动拉取，**永不抛错**） |
| `main.tsx` | 首屏前 `await bootstrapPluginViews()`——注入晚于首屏会让栏目在用户眼前「多出来一格」 |
| `modes/PluginSectionView.tsx` | 插件栏目点进去的**使用面**：四态、外部网关、档位缺口、探测结果 |
| `AppBody.tsx` | `isPluginNavSection(section)` ⇒ 渲染插件页，不再落 `SectionPlaceholder` |

**红线延续：零任意 JS。** `view.entry` 只是「这个视图属于哪个插件」的标识，**前端永不 import**；
页面由核心渲染。插件交出来的是数据，不是组件。

**`view.entry` 的校验口径变化**：它原是 `模块:函数`（`REF_FIELDS` 通用规则），但视图标识形如
`xdpool.panel`，故对 `view.entry` 豁免并改用更紧的 `_VIEW_ENTRY_RE`（`[a-z0-9][a-z0-9._-]{0,63}`）——
它会进 hash 与导航 key，必须挡住 `/`、空格、引号。`view_key` 同规则。

**三条注入约束**（各有回归）：`home` 不可被占用（创作工作区不归插件）；section id 收紧（进 hash）；
重复注册同栏目只更新文案、不重排不重复插入。

**回归**：`test_plugin_runtime.py` **47 passed**（+5 视图：样例带 nav、禁用后消失、无 nav 不上导航、
非法标识拒载、路由不被 id 吃掉）；`pluginViews.test.ts` **8 passed**；`viewRouting` 等 **44 passed**；
tsc 0 错、`npm run build` ✓ 1.52s；前端全量 **3176 passed / 3 failed**（既有形态锁）。

**真机验证**：装 `xdpool-relay` → `GET /api/plugins/views` 200 →
`{"section":"xdpool","label":"XD Pool","order":60,"view_key":"xdpool.panel"}`。

## M3 第二段：渠道归属（用户「继续做这条」）

先摸清 DSH 真实数据形状，**结论与直觉不同**——三个接口各给一半：

| 端点 | 实测 | 能分渠道吗 |
|---|---|---|
| `/status` `models[]` | 33 个模型，id **不带前缀**、**无渠道字段** | ✗ |
| `/channels` `channels[]` | 24 个渠道（id/name/org），**不带 models** | 只有渠道名 |
| `/aggregate` `providers[]` | 77 个 provider，**71 个各带 models[]** | ✅ 真正的映射 |

（纠正一个早期假设：`buddy:` 前缀不是 `/status` 带的，是 relay 的 `/v1/models` 输出时加的。）

| 改动 | 内容 |
|---|---|
| `app/plugin_runtime.py` | `provider_channels()`：读 `/channels` + `/aggregate` 合并成 `{channels:[{id,name,org,models[]}]}`；`plugin_providers()` 透出 `channels_url`/`channels_format`；`parse_contribution` 校验这两个新字段 |
| `app/routers/plugins.py` | `GET /providers/{id}/channels` |
| `types` / `api/plugins.ts` | `PluginProvider.channels_url/channels_format`、`probePluginProviderChannels()` |
| `stores/settings.ts` | `ChatModelEntry.channel?`（**只用于展示分组**，发给上游的永远只有模型 id），规范化时保留 |
| `lib/pluginProviderCard.ts` | `mergeProviderModels(card, models, channels?)` 顺带写渠道归属；同 id 保留先到渠道 |
| `lib/pluginChannelGroups.ts` | 目录按渠道分段（纯函数），无渠道段置顶、不重排、同段去重 |
| `ModelsPanel.tsx` / `PluginSectionView.tsx` | 渠道卡按渠道分组渲染；插件页加「读渠道清单」 |

**四条口径**：① `channels_format` 只接受 `"xdpool"`，**核心按格式分支解析、不允许插件自带解析规则**（未知格式拒载）；② 声明 `channels_url` 必须同时声明 format；③ **脱敏**——只留 `id/name/org/models`，账号昵称/凭据/积分一个字不取；④ `/aggregate` 读不到 ⇒ 退化"只有渠道没有模型"，`/channels` 读不到才报错。

**真机实测（读真实 DSH 50364）**：**54ms** 拿到 **99 个渠道、其中 71 个带模型**
（`baidu` 7 个 / `anthropic` 3 个 / `bazaarlink` 24 个），脱敏自检零越界字段。
这就是用户要的"同模型不同渠道能分清"。

**回归**：`test_plugin_runtime.py` **54 passed**（+7 渠道：合并、脱敏字段集合、aggregate 降级、
channels 读不到报错、未声明 channels_url 如实说明、未知 format 拒载、声明 url 必须带 format）；
`pluginChannelGroups.test` **6**、`pluginProviderCard.test` **16**、`settings`(含目录不变量) 与 ModelsPanel 全绿；
tsc 0 错、build ✓ 2.41s；前端全量 **3181 passed / 6 failed**（3 条既有形态锁 + 3 条 SettingsView 超时抖动，
单跑 5 passed）。

## M5：插件自带网关进程（用户澄清「这是个插件，装了就等于有了登录账号→号池→当模型用」）

用户要的是：**装了这个插件 = 有了号池**，登录/轮换都在插件自己那儿。红线（外部插件代码不在核心
进程内执行）不能破 ⇒ 落点：**插件以自己的进程运行**，核心只做「拉起 / 探活 / 停止」。

| 改动 | 内容 |
|---|---|
| `app/plugin_runtime.py` | `provider_endpoint` 加可选 `command`/`args`/`ready_url` + 校验（有 command 必给 ready_url） |
| `app/plugin_gateway_host.py`（新） | `ensure_running / status / stop / stop_all`；目录约束、就绪探测、状态机 |
| `app/routers/plugins.py` | `POST /providers/{id}/start|stop`、`GET .../process` |
| `app/main.py` | lifespan 退出时 `stop_all()`，不留孤儿进程 |
| `frontend` | 插件页网关卡片加「启动网关 / 停止 / 状态」与进程状态行 |

**三条边界**：① **不碰登录与令牌**（只处理进程生命周期，从不读插件数据目录、不代存 cookie）；
② **只拉起插件目录内的脚本**（`command` 落在 `DATA_DIR/plugins/<id>/`，或 PATH 上的解释器且 `args[0]`
在目录内）——否则 manifest 就是任意代码投递口；③ **不阻塞核心**（后台线程 + 45s 就绪上限 + 失败如实登记）。

🔴 **两个真 bug，都是"看着对其实错"型**：

1. **进程活着 ≠ 服务就绪**。`running` 只能由"就绪探测通过"给出，不能只看 `Popen.poll() is None`——
   Windows 上刚 fork 的子进程有一小段时间活着但没监听，报 running 会让用户以为网关好了，实际请求全挂。
2. **`failed` 不能被"进程还活着"覆盖回 `starting`**。被判超时的进程还活着（只是没就绪），
   若 status 见 poll 为 None 就改回 starting，超时这个事实永远看不见。

**测试踩点**：别拿"当前没人在听的本机端口"当不可达地址——前一个用例 `shutdown()` 的 HTTPServer
端口可能被本次复用、探测意外成功，用例在别处随机翻车（本次就把 crash 用例判成 running）；
改用 `.invalid` 保留 TLD，必然不解析。

**真机端到端**：装一个自带 `serve.py` 的插件 → `ensure_running` 拉起（PID 41912）→ 就绪后
`state=running` → `GET /v1/models` 真的返回 `{"models":["pool-a","pool-b"]}` → `stop` 后
`state=stopped` 且端口不可访问（ConnectionReset）。

**回归**：`test_plugin_gateway_host.py` **11 passed**（目录越界×2、缺 ready_url 拒载、无进程说明、
真实拉起就绪、超时报失败、进程退出报码、活着未就绪不报 running、重复 ensure 不重拉、停止后可再起、stop 幂等）；
`test_plugin_runtime.py` **60 passed**；ruff / mypy 307 文件 / lint-imports 20 kept 全绿。

## 没改什么（与为什么）

- **没改任何现有接线**：`agent_graph` 路由表、`capability_registry`、`scene_illustration` renderer dict、`agent_plugins`、回合事务，一行未动——M0 的合同是「零插件时行为 = 现状」，改动它们属于 M1–M4。
- **没消费任何贡献点**：`provider_endpoint` 不会让对话用上外部网关，`turn_stage` 不进回合，`ui_decl` 不渲染插件卡。**「装上」≠「生效」**，接网关要等 M2 把登记表接进 provider/模型配置。
- **没有执行外部插件代码**：`source=user|external` 的入口与 `*_ref` 只做格式校验，绝不 `importlib`（无 `capability_sandbox` 前 import 未知代码＝任意代码执行）。
- **没碰 DSH 侧**：`dsh-xdpool` 的 5 个 `.bak-pre-*` 修补件、relay 状态、端口占用，一律只记录不改（见 `RESULT.md` §4）。
- **没有把 `openai_compatible` 的既有接缝一起修**：`test_provider` 不传 key、`discover_models` 缺 `trust_env` 仍是待拍板项，本轮不混入（避免把「架子」和「网关接入」两件事搅在一起）。