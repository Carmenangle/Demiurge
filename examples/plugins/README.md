# 外部插件包样例

这里的每个子目录都是一个**可直接安装的外部插件包**（`DATA_DIR/plugins/<id>/plugin.json`）。

它们是**样例**，不是产品功能：M0 的插件运行时只做**装载 + 校验 + 四态**，**不消费任何贡献点**。
装上之后你能看到它出现在「设置 → 扩展 → 插件」里、处于什么状态、声明了什么，但不会有任何实际行为。

## xdpool-relay

把外部 XD Pool LAN relay（OpenAI 兼容网关）声明为本项目的外部 provider 落点：

- `provider_endpoint`：`http://127.0.0.1:18326/v1`，`auth: "user_state"`（凭据只由核心从
  `user_state.json` 代取，**插件不得自带密钥读取路径**）；
- `ui_decl`：`settings.plugins`（声明式 UI 贡献，外部插件**零任意 JS**）；
- `needs_model:chat`：声明需要的模型档位。

> 端口用 18326 而不是 relay 默认的 8326：本机 8326 已被 DSH 主进程占用（见
> `docs/handoff-2026-11-29-xdpool-plugin-compat/RESULT.md`）。

## 安装

```bash
# 1) 装到 DATA_DIR/plugins/（先校验后复制，坏包不落地）
python scripts/install_plugin.py install examples/plugins/xdpool-relay

# 2) 让运行中的后端重扫（或重启后端）
curl -X POST http://127.0.0.1:8010/api/plugins/reload

# 3) 看四态：设置 → 扩展 → 插件，或
python scripts/install_plugin.py list
```

卸载：

```bash
python scripts/install_plugin.py remove xdpool-relay
```

## 自己写一个

最小插件包只有一个文件：

```json
{
  "id": "my-plugin",
  "label": "我的插件",
  "version": "0.1.0",
  "api_version": 1,
  "permissions": ["provider:my-plugin"],
  "contributions": [
    { "kind": "provider_endpoint", "id": "my-plugin", "base_url": "http://127.0.0.1:9000/v1",
      "auth": "user_state", "models_ref": "my_plugin:list_models" }
  ]
}
```

规则（装载器会在安装期与装载期各校验一次）：

- `api_version` 必须等于 `PLUGIN_API_VERSION`（当前 **1**），不等判 `incompatible`；
- 每条贡献点都要在 `permissions` 里有对应声明（`turn_stage:<phase>` / `view:<key>` /
  `data:<pack_type>` / `capability:<operation>` / `provider:<插件 id>` / `media_renderer:<media>`），
  外部插件**缺一个就拒载**；
- `*_ref` 必须是 `模块:函数` 形式。M0 **只校验格式，不 import**；
- 前端只能用 `ui_decl` 声明，**不允许任意 JS**；
- 凭据只能声明由核心代取（`auth: "user_state"`），插件不许自己读密钥。