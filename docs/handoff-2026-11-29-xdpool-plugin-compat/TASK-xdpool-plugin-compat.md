# TASK · dsh-xdpool 兼容性验证与最小接入

> 交给 Demiurge 实施会话。先只读审计，再做最小接入；不要一上来改核心。
> 目标仓库：`<REPO>`（Windows / Python 3.13 / Node 22）。
> 外部依赖：本机 DSH EAC 已安装、已登录、XD Pool 插件已启用。
> 本文件不含 API Key、不含本机绝对路径、不含作品专名。

---

## 0. 一句话结论（先看这个，避免走错方向）

| 路径 | 判断 | 本轮做什么 |
|---|---|---|
| 把 `dsh-xdpool` 当作 Demiurge v0.3 插件**直接加载** | **不可行**。它是 Cordis/DSH 运行时插件，不是 Demiurge `PluginManifest` 包；Demiurge 目前也没有 `plugin_runtime.py` 实现 | 只做契约对照，记录为 negative case |
| 把 XD Pool 的 **LAN relay** 当作 OpenAI 兼容 provider 接入 Demiurge | **可行，优先做**。relay 暴露 `/v1/models` 与 `/v1/chat/completions`，有独立 key，Demiurge 现有 `openai_compatible` 通道可直接用 | Phase 2 实测 |
| 把 `vendor/channel-pack/pack.js` 复制进 Demiurge 后端 | **不建议**。它是 DSH 专用 bundle，依赖 Cordis/credentials/settings/webServer，且升级会漂移 | 只做风险记录 |
| 写一个 Demiurge 侧 `xdpool_relay` 适配插件 | **可选，Phase 4**。只在 relay 实测通过且产品确实需要时做；必须走 relay，不得直连 DSH 内部 | 先不写代码 |

**本轮交付的核心不是“把插件塞进 Demiurge”，而是回答两个问题：**

1. 这个真实 DSH 插件对 Demiurge v0.3 插件合同暴露了哪些不兼容点？
2. 在不改 Demiurge 核心的前提下，能否用它的 OpenAI 兼容网关先跑通真实对话、流式、视觉和工具调用？

---

## 1. 背景与边界

### 1.1 外部插件事实（已核实）

`dsh-xdpool@3.0.7`：

- `license: MIT`，作者 XDTrees。
- `engines.dsh: ">=0.1.5-rc.1 <0.3.0"`；本机 DSH 为 `0.2.0-rc.2`。
- `package.json` 声明 `dsh.bundle.patch = ./cordis.patch.yml`，`dsh.client.platform = web`。
- `cordis.patch.yml` 只做一件事：插入 `llm-xdpool` 这个 Cordis 插件条目。
- 运行时依赖：`ctx.settings` / `ctx.credentials` / `ctx.webServer` / `ctx.llm` / `ctx.logger` / `ctx.effect`。
- 自带前端 `lib/client.js`，通过 DSH client 注入机制加载。
- 账号/状态落在 `$DSH_HOME/.xdpool/` 与 `$DSH_HOME/channel-pack/`。
- 对外可用接缝：
  - 进程内 loopback shim（随机端口，进程内 secret，不可外部复用）；
  - 可选 LAN relay（插件默认 `127.0.0.1:8326`；**本机 8326 已被 `dsh-our-free-model` 的网关占用**，所以本文统一改用 `127.0.0.1:18326`，不要直接照插件默认值填）。

### 1.2 Demiurge 现状（已核实）

- 已有通用 OpenAI 兼容 provider：
  - `backend/app/schemas/ai_provider.py`
  - `backend/app/services/ai_provider_service.py`
  - `backend/app/services/llm.py`（`normalize_base_url`、`build_model`）
  - `backend/app/routers/ai_providers.py`
  - 前端 `frontend/src/pages/AIProviders/index.tsx`
- `normalize_base_url()` 会自动补 `/v1`；base_url 填 `http://127.0.0.1:18326` 或 `.../v1` 都可。
- `llm.py` 对 localhost/内网 URL 已显式 `trust_env=False`，避免 Windows 系统代理把本地请求转给 Clash。
- v0.3 插件化仍是**设计稿**：`docs/plugin-v03/00-总览.md` 明确写“设计稿待审核（未实施）”；当前仓库没有 `plugin_runtime.py` / `PluginManifest` 实现。

### 1.3 明确不做

- 不把 DSH 的 `node_modules/dsh-xdpool` 复制进 Demiurge。
- 不做 Cordis 兼容层，不为一个插件引入整套 DSH 运行时。
- 不让 Demiurge 读取 WorkBuddy/DSH 的凭据文件。
- 不把 relay key 写进源码、测试、日志、文档、run_trace。
- 不改 DSH 插件代码来“适配 Demiurge”；DSH 侧问题只报告，不擅自改。

---

## 2. 兼容性审计（Phase 1，只读）

### 2.1 先定位外部包（不要把绝对路径写进报告）

PowerShell：

```powershell
$DshHome = Join-Path $env:LOCALAPPDATA 'Deepseek Harness EAC\dpx\dsh-environments\eac-beta\dsh-home'
$Profile = Join-Path $DshHome 'profiles\web-desktop'
$Pkg = Join-Path $Profile 'node_modules\dsh-xdpool'
Write-Output $Pkg
Get-Content (Join-Path $Pkg 'package.json') -Raw
Get-Content (Join-Path $Pkg 'cordis.patch.yml') -Raw
```

只读检查：

```powershell
Get-Content (Join-Path $Pkg 'README.md') -TotalCount 120
Select-String -Path (Join-Path $Pkg 'lib\index.js') -Pattern 'register\(|webServer\.register|createProvider|shim|relay' | Select-Object -First 40
```

不要通读 `lib/index.js`（约 4 万行）；按关键词定位即可。

### 2.2 必读的 Demiurge 合同

- `CONTEXT.md`
- `AGENTS.md`
- `docs/plugin-v03/00-总览.md`
- `docs/plugin-v03/01-插件模型与运行时.md`
- `docs/plugin-v03/08-红线与风险.md`
- `backend/app/services/ai_provider_service.py`
- `backend/app/services/llm.py`
- `backend/app/routers/ai_providers.py`

### 2.3 兼容性矩阵（交付物 A）

逐项填“实际 / Demiurge v0.3 目标 / 判定 / 证据”：

| 维度 | dsh-xdpool 实际 | Demiurge v0.3 目标 | 判定 |
|---|---|---|---|
| 包身份 | npm 包 + `dsh.bundle.patch` | `plugin.json` / `PluginManifest` + `api_version` | 不兼容 |
| 运行时 | Cordis DI、Node ESM | Python 服务 + 注册表 | 不兼容 |
| 贡献点 | 插入 `llm-xdpool`、注册 web 路由、注入 client UI | `agent_route` / `capability` / `media_renderer` / `turn_stage` / `view` / `ui_decl` / `data_pack` | 无“LLM provider”贡献点 |
| 凭据 | 读 DSH credentials / WorkBuddy 登录态 | 密钥只进 `user_state.json`，插件只声明 `needs_model` | 红线冲突 |
| 前端 | 任意 `client.js` | 外部插件只允许 `ui_decl`，零任意 JS | 红线冲突 |
| 生命周期 | Cordis patch + DSH profile bundle | PluginRegistry 四态 + 禁用清单 | 不兼容 |
| 配置 | DSH settings + `.xdpool` / `channel-pack` 文件 | 插件 manifest + 数据目录白名单 | 不兼容 |
| 网络 | 进程内 shim + 可选 LAN relay | 核心不提供通用代理；外部服务走 provider | relay 可作为边界 |
| 版本 | `engines.dsh <0.3.0` | `PLUGIN_API_VERSION=1` | 两套版本轴，不可混用 |
| 许可证 | MIT | 允许依赖，但要保留版权 | 可做外部进程依赖 |

**期望结论**：直接加载判定为“不兼容”，且这不是 Demiurge 的实现缺陷；它验证了 v0.3 红线的必要性（外部插件不得任意 JS、不得直接拿凭据）。不要为了让这个插件“能装”而放宽红线。

---

## 3. Relay 最小接入（Phase 2）

### 3.1 前置检查

```bash
curl -sS http://127.0.0.1:50364/plugins/dsh-xdpool/status
```

要求：

- `ok: true`
- `accounts` 非空
- `catalogSource: "live"`（fallback 也可继续，但要在报告注明）
- `models` 中有 `deepseek-v4.1-flash` / `hy4flash-free` 等可用模型

### 3.2 开启 relay（需要用户确认）

先确认端口空闲。**不要假设 8326 可用**：本机 8326 已被 `dsh-our-free-model` 的网关监听（即使该插件已停用，旧监听也可能残留），XD Pool relay 默认端口会直接撞车。

```powershell
Get-NetTCPConnection -LocalPort 18326 -ErrorAction SilentlyContinue |
  Select-Object LocalAddress,LocalPort,State,OwningProcess
```

没有输出才继续。若 18326 也被占用，顺延到 18327 / 18328，并在所有 URL 中保持一致。

优先走 XD Pool 卡片 →「网关」页面：

- 监听地址：`127.0.0.1`（默认，不选 `0.0.0.0`）
- 端口：`18326`
- 开启后复制生成的 key

如果走接口，先确认当前状态：

```bash
curl -sS http://127.0.0.1:50364/plugins/dsh-xdpool/relay
```

开启（把返回的 key 只放进当前 shell 环境变量，不落盘）：

```bash
curl -sS -X POST http://127.0.0.1:50364/plugins/dsh-xdpool/relay \
  -H 'Content-Type: application/json' \
  -d '{"enabled":true,"host":"127.0.0.1","port":18326}'
```

然后：

```bash
export XDPOOL_RELAY_KEY='<从响应或卡片复制，禁止写入仓库>'
```

测试结束必须关闭 relay 并确认端口不再监听：

```bash
curl -sS -X POST http://127.0.0.1:50364/plugins/dsh-xdpool/relay \
  -H 'Content-Type: application/json' \
  -d '{"enabled":false}'
```

### 3.3 协议冒烟（先不经过 Demiurge）

```bash
curl -sS http://127.0.0.1:18326/v1/models \
  -H "Authorization: Bearer $XDPOOL_RELAY_KEY"
```

预期：`object: "list"`，`data` 中有 `buddy:` / `qoder:` / `qodercn:` / `trae:` 等前缀的模型 id。

非流式：

```bash
curl -sS http://127.0.0.1:18326/v1/chat/completions \
  -H "Authorization: Bearer $XDPOOL_RELAY_KEY" \
  -H 'Content-Type: application/json' \
  -d '{"model":"buddy:deepseek-v4.1-flash","messages":[{"role":"user","content":"只回复 OK"}],"stream":false}'
```

流式：

```bash
curl -N http://127.0.0.1:18326/v1/chat/completions \
  -H "Authorization: Bearer $XDPOOL_RELAY_KEY" \
  -H 'Content-Type: application/json' \
  -d '{"model":"buddy:deepseek-v4.1-flash","messages":[{"role":"user","content":"数到三"}],"stream":true}'
```

### 3.4 接入 Demiurge

UI 路径：设置 → 对话模型 → AI 供应商配置。

| 字段 | 值 |
|---|---|
| 名称 | `XD Pool Relay` |
| URL | `http://127.0.0.1:18326/v1` |
| API Key | `$XDPOOL_RELAY_KEY` |
| 默认模型 | `buddy:deepseek-v4.1-flash` |
| 模型列表 | 先点“获取模型列表”；失败再手动填 `buddy:deepseek-v4.1-flash` |

如果走 API，完整前缀是 `/api`：

```bash
curl -sS -X POST http://127.0.0.1:8010/api/ai/providers/ \
  -H 'Content-Type: application/json' \
  -d "{\"name\":\"XD Pool Relay\",\"base_url\":\"http://127.0.0.1:18326/v1\",\"api_key\":\"$XDPOOL_RELAY_KEY\",\"provider_type\":\"openai_compatible\",\"default_model\":\"buddy:deepseek-v4.1-flash\",\"enabled\":true,\"models\":[\"buddy:deepseek-v4.1-flash\"]}"
```

### 3.5 已知的两个 Demiurge 侧接缝（先测，不要先改）

1. **“测试供应商”不传 key**
   - `backend/app/routers/ai_providers.py:58`：
     ```python
     result = ai_provider_service.discover_models(provider.base_url, "")
     ```
   - relay 需要 Bearer；这个按钮会对已保存的 relay provider 报 401。
   - 这是**预期失败**，不是 relay 坏。先记录；若要修，改成从数据库取 `api_key` 后传入，且不要把 key 回传前端。

2. **模型发现不走本地直连**
   - `ai_provider_service.discover_models()` 用 `requests.get(...)` 默认 `trust_env=True`。
   - Windows 系统代理可能把 `127.0.0.1:18326` 转发给 Clash，表现为超时/502。
   - `llm.py:98-103` 对本地 URL 已 `trust_env=False`，但发现模型这条路径没有。
   - 先实测；若失败，再按 `llm._is_local_url` 同样的规则修 `discover_models`，并补一条本地 URL 不读系统代理的测试。

---

## 4. 测试矩阵（Phase 3）

每条都记：命令/操作、请求 id、耗时、HTTP 状态、响应片段、通过/失败、证据文件。

### 4.1 协议层

| ID | 用例 | 预期 | 备注 |
|---|---|---|---|
| P1 | `/v1/models` 带正确 key | 200，返回模型列表 | 记录模型数量与前缀 |
| P2 | 无 key / 错 key | 401 | 不得泄露内部错误 |
| P3 | `/v1/embeddings` | 404 | relay 白名单之外必须拒绝 |
| P4 | 非流式中文短答 | 200，内容非空，`finish_reason` 合理 | 记录 usage |
| P5 | 流式 SSE | 多个 `data:` 块，末尾 `[DONE]` | 检查增量拼接 |
| P6 | 客户端中途断开 | 上游请求被取消/释放账号 | 记录 relay/shim 日志 |
| P7 | 2–4 路并发 | 无 500、无串话、无 key 泄漏 | 观察账号轮换 |
| P8 | 上游 429/额度耗尽 | relay 轮换账号或返回可读错误 | 可用禁用账号模拟 |
| P9 | DSH 停止 / relay 关闭 | Demiurge 显示可行动错误，不崩溃 | 恢复后能重连 |

### 4.2 Demiurge 业务层

| ID | 用例 | 预期 | 备注 |
|---|---|---|---|
| D1 | 设置页保存 relay provider | 保存成功，列表可见 | 不把 key 写日志 |
| D2 | 获取模型列表 | 成功；失败时显示可手动输入 | 关注 3.5 的两个接缝 |
| D3 | 普通聊天流式 | 前端逐字显示，结束无残留“生成中” | 记录首字/总时长 |
| D4 | 角色扮演一回合 | 正文、隐藏提示词、维护事务正常 | 不需要跑全量 6k 测试 |
| D5 | 视觉输入 | 发一张本地图片，模型能描述 | 用 `buddy:deepseek-v4.1-flash`；失败先查 DSH 的 `imageModelIds` |
| D6 | 工具调用 | 模型返回 `tool_calls` 或完成工具链 | 模型不支持则记“能力不支持”，不算 relay 失败 |
| D7 | 长上下文 | 接近模型窗口时正常；超限错误可读 | 不要用极端请求烧额度 |
| D8 | 停止生成 | 前端停止后后端不再收尾，连接释放 | 复用现有取消路径 |
| D9 | 重启 Demiurge 后端 | provider 配置保留，key 不丢 | 检查 DB/日志 |
| D10 | 关闭 DSH 再开 | 先报错，后恢复；无需重启 Demiurge | 记录恢复时间 |

### 4.3 安全与卫生

- relay 只绑 `127.0.0.1`；除非用户明确要求，不测 `0.0.0.0`。
- 任何日志、Trace、pytest 输出、截图中不得出现完整 relay key。
- 不在 `docs/`、测试夹具、`.env.example` 中写真实 key。
- 测试结束关闭 relay；删除临时 provider 或至少禁用，避免后台误用。
- 不把 `node_modules/dsh-xdpool` 加入 Demiurge 依赖。

---

## 5. 交付物

在 `docs/handoff-2026-11-29-xdpool-plugin-compat/` 下新增：

1. **`RESULT.md`**
   - 环境：Demiurge commit / DSH 版本 / 插件版本 / 模型 id。
   - 兼容性矩阵（Phase 1）。
   - 测试矩阵结果（Phase 3），逐条 pass/fail。
   - 失败证据：命令、HTTP 状态、响应片段（脱敏）。
   - 结论：relay 是否可作为 Demiurge 的正式 provider；是否建议进入 Phase 4。

2. **`DIFF.md`**（仅当本轮改了 Demiurge 代码）
   - 改了哪个文件、为什么、对应哪条失败。
   - 回归命令与结果。
   - 没改什么、为什么。

3. **`OPEN-QUESTIONS.md`**（可选）
   - 需要用户拍板的：是否保留 relay provider、是否修 `test_provider`、是否做 Phase 4 适配插件。

---

## 6. 验收标准

- [ ] 完成兼容性矩阵，所有“不兼容”项都有文件/行号或包字段证据。
- [ ] relay 冒烟通过：`/v1/models`、非流式、流式各至少 1 次成功。
- [ ] Demiurge 设置页成功保存 provider，并完成 1 次真实聊天流式。
- [ ] 视觉输入至少 1 次成功；失败时给出 DSH 侧根因，而不是只报“模型不支持”。
- [ ] 记录“测试供应商”401 与本地代理风险的实际结果。
- [ ] 测试结束 relay 关闭，端口不监听；无 key 泄漏。
- [ ] 若改代码：Ruff、import-linter、mypy、定向 pytest、`git diff --check` 全过；前端改动另跑 `npm test` / `npm run build`。
- [ ] `RESULT.md` 能让下一个会话不复盘就知道“能不能用、怎么用、哪里不能”。

---

## 7. 停止条件（遇到就停，不要硬修）

1. relay 无法开启，或 `/v1/models` 持续 401/404：先报告，不要改 DSH 插件。
2. 需要读取 DSH 进程内 secret 才能接入：停止；这说明选错了路径。
3. 需要放宽 Demiurge 的“外部插件不得任意 JS / 不得直接拿凭据”红线：停止；记录为 negative case。
4. 需要把 `pack.js` 复制进核心才能跑：停止；改用 relay 或放弃。
5. 出现 key 泄漏、任意路径转发、非 loopback 监听：立即停止并清理。

---

## 8. 交接口令

> 先读 `docs/plugin-v03/00-总览.md`、`01-插件模型与运行时.md`、`08-红线与风险.md`，再按本文件 Phase 1 做只读审计。
> 不要先改代码；先把“直接加载不可行”的证据补齐，再用 relay 做 Phase 2。
> relay key 只进当前 shell / Demiurge provider 配置，不进仓库。
> 最终只需回答：**能不能用、怎么用、哪里不能、要不要进入 Phase 4。**
