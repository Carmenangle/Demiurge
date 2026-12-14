# HANDOFF · FreePool 账号池插件

> 交接日期：2026-12-01  
> 适用仓库：Demiurge（当前工作区，未提交改动）  
> 状态：**P0-1~P0-4、P1-1、P1-3 已全部修复（2026-12-01 第二轮，见 §10）。**
> **端到端仍未打通**——没有任何渠道完成"真实登录 → 持久化入池 → 模型目录 → 真实聊天"。
> 且**所有渠道 `chat_ready=false`**：现在能存账号，不能用账号聊天。这是如实状态，不是缺陷。

---

## 10. 第二轮修复结果（2026-12-01，本节为最新真相）

### 10.0 先纠正一条交接遗漏（比原来的 P0 更重）

§1.2 把号池里 13 个账号写成"4 个非 `SECRET_*` 条目 + 9 个测试凭据"。实测**那 4 个也是假的**：

```text
codearts   base=http://127.0.0.1:61168/v1  key=demo
qoder      base=http://127.0.0.1:61169/v1  key=demo
trae       base=http://127.0.0.1:61170/v1  key=demo
workbuddy  base=http://127.0.0.1:61171/v1  key=demo
```

四个端口无人监听，真实 `/v1/chat/completions` 返回 `502 ... [WinError 10061]`。
⇒ **当时 13 个账号没有一个是真实登录来的**，而面板显示"13 个可用账号 / 25 个模型可调用"。
这比空号池更糟：空号池用户会去登录，假账号用户会以为已经好了。

已按「回环地址 + 端口无监听 + `demo` 类演示 key」三判据同时成立才删，**号池现为 0 个账号**，
`gw_key` 保留（删了会让所有已配置的对话模型当场失效）。备份在 `data/state.backup-*.json`。

### 10.1 六项缺陷的处置

| 编号 | 原问题 | 现状 |
|---|---|---|
| P0-1 | 非 CodeArts 登录结果丢失却显示成功 | ✅ 已修。`LOGIN_CHANNEL` 在 start 时登记；新增 `plugins/freepool/credentials.py` 按渠道声明凭据形态（bearer/aksk/cookie/session/apikey）；**认不出形态就返回空并拒绝报成功**；只有真写进 STORE 才回 `persisted:true` |
| P0-2 | Raccoon 两步短信无接线 | ✅ 已修。新增 `POST /api/plugins/providers/{id}/login/step`（`step=phone\|code`），贯通插件→宿主→路由→前端四层，`masked_phone` 透传 |
| P0-3 | 粘贴按钮点了没反应 | ✅ 已修。`panel_data()` 下发 `paste_channels`；`plugin_panels()` 交出数据源原始值 `data`；前端按 action 分派，按钮文案改为「粘贴凭据」 |
| P0-4 | 9 个 `SECRET_*` 测试账号 | ✅ 已清（含上面 4 个假上游）。号池归零，`gw_key` 未动 |
| P1-1 | Loomy `bind_skip` 签名路径错 | ✅ 已修。`auth_headers()` 的 path 参数化，两处调用各传自己那条路径 |
| P1-3 | 停止测试竞态 | ✅ 已修。**启动代号**机制（拉起/停止各 +1，后台线程写状态前确认代号未过期）；连跑 5 轮稳定 |

### 10.2 必须守住的口径

1. **`status:"done"` ≠ "账号已入池"**。看 `persisted`。
2. **保存成功 ≠ 可聊天**。响应带 `chat_ready` 与 `note`；目前全部 `false`。
   `test_所有渠道都不谎报可聊天` 把它机器化了——真要开某个渠道，改它对应的 spec 并把该测试改成例外清单。
3. **手机号/验证码只转发**，不落盘、不记录、不回显。
4. 不要为了"看起来完整"把 `chat_ready` 改成 true。

### 10.3 仍待完成（这才是下一步）

1. **零个渠道走通真实全链路**。§5 第五步的验收清单一次都没执行，需要用户提供真实账号
   （Agent 不代收验证码、不发起付费聊天）。
2. **上游对话协议全部未实现**：Cookie≠Bearer、CodeArts 是华为云 Signature V4、
   各私有协议（TRAE/Qoder/豆包/Loomy…）都没有请求实现。这是"能存不能用"的根本原因。
3. Raccoon 滑块 `captcha_param` 只在协议层预留，UI 未做。
4. 前端全量 vitest 的 4 个既存失败文件（`ai.facade` / `useAudioTracks` / `useSessionLoad` /
   `SettingsView`）与 FreePool 无关，未动。

### 10.4 本轮验证

```text
插件 pytest                281 passed（原 227；新增 credentials 37 + persist 13 + loomy 4）
后端插件定向               114 passed（原 111；新增 P1-3 竞态 3 例），连跑 5 轮稳定
前端插件定向                98 passed / 10 files
后端 ruff app/             All checks passed
mypy 改动文件              Success: no issues found in 4 source files
lint-imports               20 kept, 0 broken
前端 tsc --noEmit          exit 0
前端 npm run build         exit 0
```

四条红测均精确报红（去掉 bearer 主字段提取、去掉粘贴文案分支、`bind_skip` 不传路径、
去掉启动代号检查），确认测试抓得住回归，不是"跑通就算"。

真机端到端（运行中的插件进程）：面板 9 条粘贴规格 → 粘贴 → 账号 0→1 → 面板统计同步 →
读盘确认 `credential_kind` 与快照 → `public_view` 无泄漏 → **重启插件后账号仍在** →
无 key 访问 `/v1/models` 回 401。探针账号用完按 id 删除，号池回到 0。

> 详细的根因、设计与踩坑见 `docs/memory/freepool-login-persist-2026-12-01.md`，
> 手册展开在 `docs/tech-manual/G-contracts-release/18-plugin-runtime.md` §M6。

---

## 0. 先读这一页：当前结论

FreePool 的目标是：用户登录渠道账号 → 凭据进入插件自有号池 → 插件进程对外提供 OpenAI 兼容网关 → Demiurge 当普通对话模型使用。

目前已实现：

- Demiurge 插件装载器、四态、贡献点校验与声明式面板；
- 插件网关进程的拉起、就绪探测、停止；
- FreePool 的进程入口、号池持久化、OpenAI 兼容网关；
- 24 个渠道目录；
- 13 个渠道 id 的“开始登录”适配器（11 个模块）；
- 9 个渠道的粘贴凭据解析框架；
- 直接访问 `#/freepool/panel` 时的空栏目崩溃修复。

**尚未实现 / 已被代码证伪：**

1. **非 CodeArts 的 OAuth 登录结果没有真正入池**，但前端可能显示“登录成功”。
2. **Raccoon 只能创建 `need_phone` 会话**，没有提交手机号/验证码的 HTTP 链路与 UI。
3. **`channel.paste` 行按钮没有接线**，点击不会打开粘贴弹窗；弹窗所需的渠道提示也未送进面板数据。
4. **Loomy 的 `bind_skip` 使用了错误的签名路径**，仍按 `bind/auth` 签名。
5. 粘贴成功只代表**凭据已保存**，不代表对应上游协议已经能用于聊天。
6. 运行数据中仍有 **9 个 `SECRET_*` 测试凭据账号**，没有真实登录成功的证据。

因此，上一会话“22/24 可操作”“技术全部就绪”的结论过强。正确口径是：

> **能发起部分登录流程；能解析并保存部分粘贴凭据；尚无任何渠道完成“真实登录 → 持久化入池 → 模型目录 → 真实聊天”的全链路验收。**

---

## 1. 工作区与运行态快照

### 1.1 工作区纪律

- 仓库已有**大量与本任务无关的未提交改动**，包括 `ARCHITECTURE.md`、AI/编排/前端等文件。
- 本交接只新增本文，**没有提交、推送、回滚或清理任何既有改动**。
- 下个会话不要执行 `git reset --hard`、`git checkout --` 或“顺手整理工作区”。
- 密钥只允许存在于被 Git 忽略的运行态文件，禁止写进源码、日志、测试快照和本文。

### 1.2 交接时实测

| 检查 | 结果 |
|---|---|
| `GET /api/health` | `200 {"status":"ok","running_jobs":0}` |
| `GET http://127.0.0.1:18326/ready` | `200 {"ok":true,"accounts":13}` |
| `GET /api/plugins/panels` | `200`，返回 8 个声明式面板 |
| FreePool pytest | **227 passed** |
| FreePool Ruff | **All checks passed** |
| 后端插件定向测试（首次） | **111 passed** |
| 后端插件定向测试（复跑） | **110 passed / 1 failed**，见 §7 |
| 前端定向测试 | **23 passed / 4 files** |

运行数据文件：`backend/data/plugins/freepool/data/state.json`（相对仓库根）。

其中 13 个账号：

- 4 个非 `SECRET_*` 条目：`codearts`、`qoder`、`trae`、`workbuddy`；
- **9 个明确的 `SECRET_*` 测试凭据条目**：`accio`、`baizhi`、`astudio`、`autoclaw-cn`、`monkeycode`、`monkeycode-intl`、`magicrew`、`magicrew-intl`、`autoclaw`。

这 13 个条目**不能**被表述为“13 个真实账号”。交接时没有完成真实浏览器登录，也没有执行真实聊天验收。

---

## 2. 已落地文件地图

### 2.1 Demiurge 宿主

| 文件 | 职责 |
|---|---|
| `backend/app/plugin_runtime.py` | manifest 装载、四态、贡献点登记与校验、插件视图/面板/provider 投影 |
| `backend/app/builtin_plugins/` | 内置插件清单纯函数 |
| `backend/app/plugin_gateway_host.py` | 插件进程拉起、就绪探测、停止、管理面转发 |
| `backend/app/plugin_panels.py` | 声明式控件模型、数据绑定、动作白名单 |
| `backend/app/routers/plugins.py` | `/api/plugins/*` HTTP 面 |
| `backend/app/generated/plugin_manifest.json` | 内置插件清单生成物 |
| `scripts/generate_plugin_manifest.py` | 清单生成与漂移检查 |
| `scripts/install_plugin.py` | 外部插件安装/卸载/列举 |
| `backend/tests/test_plugin_runtime.py` | 装载、四态、权限、贡献点 |
| `backend/tests/test_plugin_gateway_host.py` | 进程生命周期 |
| `backend/tests/test_plugin_panels.py` | 面板声明、动作白名单、数据绑定 |
| `backend/tests/test_plugin_four_states.py` | 四态与失败隔离 |

### 2.2 Demiurge 前端

| 文件 | 职责 |
|---|---|
| `frontend/src/api/plugins.ts` | 插件 API 封装 |
| `frontend/src/lib/pluginViews.ts` | 插件 section 导航注入 |
| `frontend/src/lib/pluginViewsSync.test.ts` | 导航同步回归 |
| `frontend/src/lib/pluginProviderCard.ts` | provider → 标准 API 模型卡 |
| `frontend/src/lib/pluginTiers.ts` | 模型档位推导 |
| `frontend/src/lib/pluginChannelGroups.ts` | 渠道分组展示 |
| `frontend/src/lib/channelLogos.ts` | 渠道 logo / 强调色 |
| `frontend/src/modes/PluginSectionView.tsx` | 插件使用面、登录/粘贴状态、面板动作 |
| `frontend/src/modes/PluginPanelView.tsx` | 声明式面板渲染器 |
| `frontend/src/modes/LoginPopup.tsx` | 浏览器登录提示卡 |
| `frontend/src/modes/PasteCredentialDialog.tsx` | 粘贴凭据弹窗 |
| `frontend/src/modes/SectionPlaceholder.tsx` | 内置 section 占位；已修未知插件 section 崩溃 |
| `frontend/src/modes/SectionPlaceholder.test.tsx` | 上述崩溃的 4 条回归 |
| `frontend/src/modes/PluginRowAction.test.tsx` | 行内按钮到上层回调的接线测试 |
| `frontend/src/modes/PluginPanelView.test.tsx` | 面板渲染测试 |
| `frontend/src/views/settings/PluginsPanel.tsx` | 设置中的插件管理面 |

### 2.3 FreePool 插件

插件源目录：`plugins/freepool/`。运行副本位于宿主数据目录 `DATA_DIR/plugins/freepool/`。

| 文件 | 职责 |
|---|---|
| `plugin.json` | provider_endpoint、view、8 个声明式面板 |
| `serve.py` | 独立进程 HTTP 服务：网关面 + 管理面 + 登录 start/status/paste |
| `pool.py` | 账号模型、优先级、轮换、故障转移、模型目录 |
| `gateway.py` | `/v1/models`、`/v1/chat/completions`、SSE 转发 |
| `adapters/` | 11 个登录模块 + 通用粘贴解析 |
| `data/state.json` | 运行态凭据与网关 key，**禁止提交或写入文档** |

启动边界：

- 默认只监听 `127.0.0.1:18326`；
- 插件进程由 Demiurge 拉起，核心不 import 插件代码；
- 网关 key 与上游凭据只存在插件运行态文件；
- 管理 key 不落盘。

---

## 3. 渠道与登录能力清单

### 3.1 目录口径

`serve.py::CHANNEL_CATALOG` 共 **24 个渠道**：

- `browser`：16 个
- `paste`：6 个
- `apikey`：1 个
- `oauth`：1 个

### 3.2 已登记“开始登录”的渠道

`serve.py::LOGIN_ADAPTERS` 覆盖 **13 个渠道 id / 11 个模块**：

| 渠道 id | 模块 | 当前状态 |
|---|---|---|
| `codearts` | `adapters/codearts.py` | 有 start/status；入池函数按 CodeArts AK/SK 设计 |
| `trae` | `adapters/trae.py` | 有 start/status；**入池未接通** |
| `doubao` | `adapters/doubao.py` | 有 start/status；**入池未接通** |
| `buddy` | `adapters/buddy.py` | 有 start/status；**入池未接通** |
| `workbuddy` | `adapters/buddy.py` | 同上 |
| `qoder` | `adapters/qoder.py` | 有 start/status；**入池未接通** |
| `qodercn` | `adapters/qoder.py` | 同上 |
| `minimax` | `adapters/minimax.py` | 有 start/status；**入池未接通** |
| `cline` | `adapters/cline.py` | 有 start/status；**入池未接通** |
| `zcode` | `adapters/zcode.py` | 有 start/status；**入池未接通** |
| `lobsterai` | `adapters/lobsterai.py` | 有 start/status；**入池未接通** |
| `loomy` | `adapters/loomy.py` | 有扫码/绑定；**签名路径错误，且入池未接通** |
| `raccoon` | `adapters/raccoon.py` | 只能创建 `need_phone`；后续流程未接通 |

未登记开始登录的 3 个 browser 渠道：`gemini`、`magicrew`、`magicrew-intl`。

### 3.3 粘贴渠道

`adapters/paste.py::PASTE_CHANNELS` 覆盖 9 个渠道：

- Cookie：`accio`、`astudio`、`autoclaw`、`autoclaw-cn`、`monkeycode`、`monkeycode-intl`、`magicrew`、`magicrew-intl`
- API Key：`baizhi`

注意目录分组与粘贴表不是一一对应：

- 目录把 `baizhi` 标为 `apikey`；
- 目录把 `magicrew` / `magicrew-intl` 标为 `browser`；
- 目录把 `accio`、`astudio`、`autoclaw*`、`monkeycode*` 标为 `paste`。

因此不能从目录分组推断按钮是否可用，必须看实际动作与适配器。

---

## 4. 已确认的阻塞缺陷（按优先级）

### P0-1：非 CodeArts 登录结果丢失，却可能显示成功

证据：

- `serve.py:459` 定义 `LOGIN_CHANNEL`，但没有任何写入点；
- `serve.py:813-820` 在 `done` 时通过 `LOGIN_CHANNEL.get(session_id, "")` 找渠道；取不到就跳过入池；
- `serve.py:491-514` 的 `upsert_pool_account()` 只接受 `access_key_id` + `secret_access_key` + `security_token`，这是 CodeArts 凭据形态；
- 其它适配器返回 `access_token`、`session` 等字段，不会被保存；
- `_public_credential()` 的 `has_credential` 也只检查 `access_key_id`；
- `LoginPopup.tsx:131-134` 无条件显示“账号已加入号池”。

**后果**：用户完成登录 → 前端显示成功 → 服务端丢弃会话与凭据 → 号池没有账号。这是数据丢失级缺陷。

**修复要求**：

1. 在 start 时登记 `LOGIN_CHANNEL[session] = channel`；
2. 为不同凭据形态定义明确的持久化适配，不要把 CodeArts 字段当通用合同；
3. 只有账号确实写入 `STORE` 后才返回成功；
4. `done` 响应与 UI 必须能区分“已持久化”和“仅拿到临时凭据”；
5. 增加真实失败路径测试：非 CodeArts 的 `done` 必须落盘，重启后仍存在。

### P0-2：Raccoon 两步短信流程没有 HTTP/UI 接线

适配器已实现：

- `start_login()` → `need_phone`
- `submit_phone()` → `need_code`
- `submit_code()` → `done`

但宿主没有承接：

- `serve.py` 的 `do_POST()` 只有 `/admin/login/start`、`/admin/login/paste`，没有 phone/code 提交端点；
- `plugin_gateway_host.py` 没有对应转发方法；
- `routers/plugins.py` 没有对应路由；
- `frontend/src/api/plugins.ts` 没有对应 API；
- `PluginSectionView.tsx` 把 `need_phone` 当普通 `pending`，只轮询 200 次后报超时；
- `LoginPopup` 只有 `pending/done/failed` 三态，没有手机号/验证码输入；
- `/admin/login/status` 的响应只剩 `{"ok":true,"status":...}`，`masked_phone` 被丢弃。

**修复要求**：start → need_phone → 提交手机号 → need_code → 提交验证码 → done，全链路补端点、类型、UI 和测试；验证码不得记录、不得回显。

### P0-3：粘贴按钮没有打开弹窗

证据：

- `plugin_panels.ACTIONS` 白名单包含 `channel.paste`；
- `serve.py::panel_data()` 会给粘贴渠道条目写 `action="channel.paste"`；
- `PluginSectionView.tsx:399-403` 的 `onRowAction` 只处理 `channel.login`；
- 全文件没有任何 `setPaste({...})` 的打开调用；
- `PasteCredentialDialog` 需要的 `kind/hint/loginPage` 没有进入当前面板数据；
- `paste.channel_specs()` 已实现，但 `panel_data()` 没有输出这份清单。

**后果**：6 个目录标记为 paste 的渠道，行按钮看起来可点，实际什么都不做。

**修复要求**：行动作按 `channel.paste` 打开弹窗；把渠道规格随面板数据下发；测试点击后弹窗出现且字段正确。

### P0-4：运行态残留 9 个测试凭据账号

这些账号的 key 以 `SECRET_` 开头，属于测试数据，不应留在真实号池。

- 不要直接删除整个 `state.json`，因为其中还混有其它账号与网关 key；
- 先确认备份，再按精确渠道/id 删除这 9 个条目；
- 本文不记录账号 id、key 或网关 key；
- 清理后重新检查 `/ready` 的账号数与面板展示。

### P1-1：Loomy 第二个请求的签名路径错误

证据：

- `adapters/loomy.py:99-107` 的 `auth_headers(body)` 固定使用 `BIND_AUTH_PATH`；
- `bind_third_account()` 调用它签 `/login/thirdAccount/bind/auth`，正确；
- `bind_skip()` 在 `:261-270` 也调用同一个函数，但实际请求路径是 `/login/thirdAccount/bind/skip`。

**修复要求**：`auth_headers` 显式接收 path；`bind_skip` 传 `BIND_SKIP_PATH`；补一条断言签名串包含 `/bind/skip` 的测试。

### P1-2：粘贴“保存成功”不等于“可聊天”

`upsert_paste_account()` 把 Cookie/API Key 原样写进 `Account.api_key`，但 `base_url=""`、`models=[]`。当前没有逐渠道上游协议实现，也没有保存后的真实请求验证。

交接中必须把状态写成：

> **已解析并保存凭据；上游可用性未验证。**

不要把它写成“已接入/已登录成功”，除非对应渠道的上游调用与模型发现确实通过。

### P1-3：插件停止测试存在竞态

复跑后端定向测试时，`test_停止后状态回到stopped且可再拉起` 失败：

```text
AssertionError: assert 'running' == 'stopped'
backend/tests/test_plugin_gateway_host.py:245
```

首次同一组测试为 111 passed，复跑为 110 passed / 1 failed。需要检查后台 `_wait_ready` 线程与 `stop()` 的竞态，不能把首次全绿当成稳定通过。

### P2：文档漂移

`docs/tech-manual/G-contracts-release/18-plugin-runtime.md` 与 `ARCHITECTURE.md` 的 M5 说明仍停留在“拉起/探活/停止”，未覆盖后来的声明式面板、登录转发、粘贴与 FreePool 真实限制。

下次实施代码修复时，按 `AGENTS.md` 的“技术手册与记忆双绑定”同步：

- `ARCHITECTURE.md`
- `docs/tech-manual/G-contracts-release/18-plugin-runtime.md`
- 根 `MEMORY.md`
- `docs/memory/topic-*.md`

---

## 5. 下一步推荐实施顺序

### 第一步：先修“假成功”，再扩渠道

1. 修 `LOGIN_CHANNEL` 登记与分渠道凭据持久化；
2. 增加非 CodeArts 登录落盘回归；
3. 修 `LoginPopup` 成功文案，只有持久化成功才显示“已加入号池”。

### 第二步：补 Raccoon 全链路

1. 插件增加提交手机号/验证码端点；
2. 宿主增加转发与路由；
3. 前端增加 API 类型与两步输入 UI；
4. 增加状态机测试：`need_phone → need_code → done`；
5. 真实短信登录由用户执行，Agent 不代收验证码。

### 第三步：修粘贴入口

1. `panel_data()` 输出粘贴渠道规格；
2. `onRowAction` 处理 `channel.paste`；
3. 弹窗显示正确的登录页与复制指引；
4. 增加点击接线测试。

### 第四步：修 Loomy 与停止竞态

1. Loomy 签名 path 参数化；
2. 插件进程 stop/ready 竞态定位与回归；
3. 重跑后端定向测试多次，确认稳定。

### 第五步：清测试数据，做唯一一次完整验收

清理 9 个 `SECRET_*` 账号后，任选一个用户有真实账号的渠道，完整验证：

```text
点击登录
→ 浏览器/设备码/短信完成
→ 服务端持久化成功
→ 面板出现账号
→ 重启插件进程后账号仍在
→ /v1/models 出现真实模型
→ Demiurge 对话模型发起一次真实聊天成功
```

只有这一步通过，才能把状态改为“端到端可用”。

---

## 6. 关键接口与数据流

### 6.1 浏览器登录

```text
PluginPanelView 行按钮
→ PluginSectionView.startLogin(channel)
→ POST /api/plugins/providers/freepool/login/start
→ plugin_gateway_host.start_login()
→ POST http://127.0.0.1:18326/admin/login/start
→ adapter.start_login()
→ 返回 session/url/status
→ 前端开窗 + 轮询
→ GET /api/plugins/providers/freepool/login/status?session=...
→ plugin_gateway_host.login_status()
→ GET http://127.0.0.1:18326/admin/login/status?session=...
→ serve.login_status()
→ done 时尝试 upsert_pool_account()（当前对非 CodeArts 无效）
```

### 6.2 粘贴凭据

```text
行按钮 action=channel.paste
→ 【当前断点：没有打开 PasteCredentialDialog】
→ 预期 POST /api/plugins/providers/freepool/login/paste
→ plugin_gateway_host.paste_credential()
→ POST /admin/login/paste
→ paste.build_credential()
→ upsert_paste_account()
→ 返回脱敏字段计数
```

### 6.3 网关

```text
Demiurge 对话模型
→ http://127.0.0.1:18326/v1/chat/completions
→ 校验 gw_key
→ gateway.chat(accounts, payload)
→ 按优先级选择账号并请求上游
→ 流式 SSE 或 JSON 回传
```

---

## 7. 验证命令与结果

以下命令在交接时实际执行过；解释器使用仓库现有 `backend/.venv`。

### 7.1 FreePool 插件

```powershell
cd plugins/freepool
..\..\backend\.venv\Scripts\python.exe -m pytest -q
..\..\backend\.venv\Scripts\python.exe -m ruff check --select E4,E7,E9,F .
```

结果：

```text
227 passed
All checks passed!
```

### 7.2 后端插件定向

```powershell
cd backend
.\.venv\Scripts\python.exe -m pytest -q `
  tests/test_plugin_panels.py `
  tests/test_plugin_runtime.py `
  tests/test_plugin_four_states.py `
  tests/test_plugin_gateway_host.py
```

首次：`111 passed`。复跑：`110 passed / 1 failed`，失败为 §4 P1-3 的停止状态竞态。

### 7.3 前端定向

```powershell
cd frontend
npx vitest run `
  src/modes/PluginRowAction.test.tsx `
  src/modes/SectionPlaceholder.test.tsx `
  src/lib/pluginViews.test.ts `
  src/lib/pluginViewsSync.test.ts
```

结果：

```text
Test Files  4 passed (4)
Tests       23 passed (23)
```

### 7.4 上一会话遗留的前端全量结果（非本次重跑）

上一会话全量 `vitest` 报：

```text
Test Files  4 failed | 282 passed (286)
Tests       6 failed | 3233 passed (3239)
```

失败文件：

- `src/api/ai.facade.test.ts`
- `src/lib/useAudioTracks.test.tsx`
- `src/lib/useSessionLoad.test.tsx`
- `src/views/settings/SettingsView.test.tsx`

其中 `SettingsView` 单独重跑 5/5 通过；`useAudioTracks` 是视图行数上界失败（1932 > 1752）。这些文件不属于 FreePool 交接范围，且工作区本就有大量其它未提交改动。**不要把这几条失败直接归因于 FreePool，也不要在修复 FreePool 时顺手改它们。**

---

## 8. 安全与验收红线

1. **不得把“能打开登录页”说成“登录成功”。**
2. **不得把“适配器返回 done”说成“账号已入池”**，必须检查 `STORE` 持久化结果。
3. **不得把“粘贴保存成功”说成“渠道可聊天”**，除非完成真实上游请求。
4. 不得记录手机号、验证码、Cookie、API Key、网关 key、admin key。
5. 不得为跑通演示而保留 `SECRET_*` 测试账号。
6. 不得执行用户真实登录、发送真实短信或发起付费聊天，除非用户明确授权。
7. 不得覆盖或回滚工作区既有改动。
8. 新修复必须带真实失败路径回归测试；测试通过不等于真实链路通过，两者都要记录。

---

## 9. 下个会话的最短启动路径

1. 先读本文；
2. 读 `AGENTS.md`、`CONTEXT.md`；
3. 读 `ARCHITECTURE.md` 的 M5 段与 `docs/tech-manual/G-contracts-release/18-plugin-runtime.md`；
4. 查看 `git status --short`，确认既有未提交改动仍在；
5. 从 **P0-1 非 CodeArts 登录入池** 开始，不要继续加新渠道；
6. 每完成一项，更新本文的“当前结论”和验证结果。
