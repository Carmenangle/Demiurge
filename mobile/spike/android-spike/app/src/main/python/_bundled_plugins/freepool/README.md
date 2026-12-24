# FreePool · 账号池插件（独立进程）

一个**自带号池**的 Demiurge 插件：登录/填 key 拿到账号 → 存进本地号池 → 对外暴露一个
**OpenAI 兼容网关**，Demiurge 把它当普通 provider 用。

## 它是什么 / 不是什么

**是**：
- 独立进程（插件自己的运行时），Demiurge 只负责拉起与探活，不执行本插件代码
- 支持**多账号 / 多渠道**，按优先级轮换、失败自动降级到下一个账号
- 对外只讲 OpenAI Chat Completions 协议（`/v1/models`、`/v1/chat/completions`）
- 号池与凭据全在插件自己的数据目录里，Demiurge 侧永不接触

**不是**：
- ❌ **不内置 browser / oauth 登录**。那 16 个渠道（CodeArts / TRAE / Qoder / 豆包 / Gemini…）
  的扫码与浏览器会话吸收逻辑属于各家私有协议，本插件不逆向、不模拟。
- ✅ 内置 **apikey 适配器**：任何 OpenAI 兼容上游（百智云这种填 key 就能用的、
  官方 API、自建网关）都能直接加进来。

要支持浏览器登录渠道，需在 `adapters/` 下新增一个适配器实现（见该目录 README）——
**先把协议拿准再写**，否则只会造出一个能装不能用、报错又看不懂的东西。

## 快速开始

```bash
# 1) 起网关（默认 127.0.0.1:18326，与你 Demiurge 里的模型卡地址一致）
python plugins/freepool/serve.py

# 2) 加一个上游账号（管理员 key 从启动日志里拿，或启动时用 --admin-key 指定）
curl -X POST http://127.0.0.1:18326/admin/accounts \
  -H "Authorization: Bearer <ADMIN_KEY>" \
  -H "Content-Type: application/json" \
  -d '{"channel":"baizhi","name":"我的百智云","base_url":"https://baizhi.cloud/v1",
       "api_key":"sk-xxx","models":["claude-opus-4"]}'

# 3) 验证
curl http://127.0.0.1:18326/v1/models -H "Authorization: Bearer <GW_KEY>"
```

在 Demiurge 里：设置 → 扩展 → 插件 → 「添加到对话模型」→ 填网关 key → 探测模型。

## 三个密钥，别混

| 名称 | 用途 | 存放 |
|---|---|---|
| `--admin-key` | 管理面（增删账号），**只有本机管用** | 命令行/环境变量，不落盘 |
| 网关 key（`gw_key`） | Demiurge 调 `/v1/*` 时带 | `state.json`（0600） |
| 上游 api_key | 各渠道自己的凭据 | `state.json`（0600），**永不回显** |

管理接口只接受回环来源；网关 key 首次启动自动生成并打印一次。

## 目录

```
serve.py            进程入口（HTTP）
pool.py             号池：账户存储 / 轮换 / 故障转移（纯逻辑，可单测）
gateway.py          OpenAI 兼容面（/v1/models, /v1/chat/completions）
admin.py            管理面（账号 CRUD、健康探测）
adapters/           登录 / 上游适配器（apikey 内置）
state.json          运行时数据（git 不追踪，含密钥）
```

## 与 Demiurge 的接法

`plugin.json` 声明的 `provider_endpoint.command` 指到本目录，Demiurge 会：
拉起进程 → 轮询 `ready_url` → 就绪后当 provider 用；停 Demiurge 时把它一起关掉。
