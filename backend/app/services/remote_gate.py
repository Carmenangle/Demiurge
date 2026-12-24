"""L2 联机同库：远程客户端能力闸（单一属主）。

语义：`LAF_ALLOW_REMOTE=1` 放开的是「网络可达性」（request_guard 三道闸），不是
「能力面」。PC 后端带着无鉴权的进程控制 / 任意路径读写端点（`app.main` 回环门禁的
存在理由），一旦对远端可达就必须收敛能力面。判定按「客户端是否回环」二分：
**PC 本机行为逐字不变**；远端按下面的路由类表放行/收敛。

三件套合同（缺一即拒，L2 定案 2026-10-26）：
  `LAF_ALLOW_REMOTE=1` ＋ `LAF_LOCAL_TOKEN`（令牌鉴权，local_auth）＋ Tailscale Serve
  （https 传输）。**裸 `LAF_ALLOW_REMOTE`（未设令牌）＝远端一律 403**——宁可拒服务，
  也不把含密钥与进程控制的接口裸奔到局域网。

路由类表（单一真源；改这里必须同步 G/16 与 test_remote_gate）：
- DENY（远程 403）：进程控制（comfyui start/stop/restart）、PC 路径配置
  （comfyui/config）、节点管理（node-manager，含 clone+pip 安装面）、模型下载
  （models）、GGUF 导入（gguf）、visual-ci（PC 开发工具）、离线资源包导出/导入
  （config）、输出路径审计/迁移（assets/output-path，任意目录枚举 + 整树拷贝原语）。
- ALLOW-EXACT（DENY 前缀里的唯一例外）：`config/pull`——联机同库的在线同步源。
  路由体内恒 `include_secrets=False`，签名不接受 include_secrets，密钥不出 PC。
- SCOPE（远程时收敛到数据根）：任意路径读写端点——`comfyui/local-view`（读，query
  参数 path，中间件可查）与 `comfyui/save-local`（写，body 的 output_dir，路由体内
  调 `ensure_write_scope`——中间件读不到 JSON body）。允许根＝`DATA_DIR` 与已配置的
  作品根（`repo_meta.output_dir_from_state()`，即 user_state 的 settings.outputDir）。
  PC 本机「读任意本地路径」的设计红线
  （local_view docstring）不受影响：jail 只发生在远程分支。
- 其余端点（剧情/资产/预设/聊天/health/…）：远程可用——L2 的本意就是手机消费
  PC 数据真源。

usage_sync（写回 user_state.json 的 outputDir）注意：改路径配置走前端设置页的
user-state 端点，不属 comfyui/config，仍远程可用——但作品根变了 SCOPE 允许根随之
变化，属用户自担的配置行为。
"""
from __future__ import annotations

from pathlib import Path

from app import config
from app.services import repo_meta, request_guard

INTERLOCK_DETAIL = (
    "远端访问需要 LAF_LOCAL_TOKEN（裸 LAF_ALLOW_REMOTE 一律拒绝；"
    "三件套＝ALLOW_REMOTE + 令牌 + Tailscale Serve）"
)

_DENY_PREFIXES = (
    "/api/comfyui/start",
    "/api/comfyui/stop",
    "/api/comfyui/restart",
    "/api/comfyui/config",
    # 保存 ComfyUI 地址会顺带登记白名单主机＝放宽 SSRF 面；主机簿本身也不能给远程读。
    # 闸按路径判、不分方法（config 的 GET/POST 与 hosts 的 GET/POST 一律 PC 独占）。
    "/api/comfyui/hosts",
    "/api/node-manager",
    "/api/models",
    "/api/gguf",
    # Listing and testing stdio servers are part of the PC configuration surface.
    "/api/mcp",
    "/api/plugins/gateway-key",
    "/api/visual-ci",
    # 离线资源同步：导出会把 PC 的模型密钥、作品与素材打进 zip，属 PC 独占能力。
    "/api/config",
    # 输出路径审计/迁移（2026-11-29 审计 R4 P3-2）：old_dir/new_dir 每请求任意，
    # audit 枚举「任意含 _repo.json 标记的子树」全部文件（清单+字节数）＝远程目录枚举
    # oracle，migrate 则等于任意目录间整树拷贝原语。属 PC 独占的路径配置操作，
    # 与 comfyui/config 同类：不收敛到允许根，直接不给远程。
    "/api/assets/output-path",
)
# DENY 前缀里的唯一例外：在线同步拉包（恒不含密钥）。精确匹配，不做前缀放行。
ALLOW_EXACT = ("/api/config/pull",)
SCOPED_READ = "/api/comfyui/local-view"
_SCOPED_WRITE = "/api/comfyui/save-local"


def is_remote(host: str) -> bool:
    return not request_guard.is_loopback_client(host)


def _allowed_roots() -> list[Path]:
    """SCOPE 允许根：DATA_DIR ＋ 已配置的作品根（未配置/读失败只剩 DATA_DIR）。

    作品根只经 `repo_meta.output_dir_from_state()` 读——它才是 `settings.outputDir`
    的属主读点；user_state.json 顶层没有 outputDir，绕过去读会把作品根漏掉，
    远程 save-local 写作品根一律 403。
    """
    roots = [Path(config.DATA_DIR)]
    try:
        raw = repo_meta.output_dir_from_state().strip()
    except Exception:  # noqa: BLE001 — user_state 缺失/坏 JSON：退 DATA_DIR，不挡判定
        raw = ""
    if raw:
        roots.append(Path(raw))
    return roots


def path_in_scope(raw: str) -> bool:
    """路径是否落在允许根内（resolve 后判前缀；解析失败＝不在域内）。"""
    try:
        target = Path(raw).expanduser().resolve()
    except (OSError, ValueError):
        return False
    return any(
        target == root.resolve() or root.resolve() in target.parents
        for root in _allowed_roots()
    )


def verdict(path: str, local_view_path: str | None, *, token_enabled: bool) -> str | None:
    """远程请求的放行判定：None＝放行；str＝403 文案。

    `local_view_path` 只在 path 命中 _SCOPED_READ 时由中间件从 query 提取；
    save-local 的写路径走 `ensure_write_scope`（body 中间件读不到）。
    """
    if not token_enabled:
        return INTERLOCK_DETAIL
    if path in ALLOW_EXACT:
        return None
    if path.startswith(_DENY_PREFIXES):
        return f"端点 {path} 属 PC 独占能力，远程不可用（remote_gate）"
    if path == SCOPED_READ:
        raw = local_view_path or ""
        if raw and not path_in_scope(raw):
            return "远程仅可读取数据目录与作品根内的文件（remote_gate path scope）"
    return None


def ensure_write_scope(client_host: str, output_dir: str) -> None:
    """save-local 的远程写路径闸（路由体内调用，PC 本机 no-op）。

    抛 ValueError（路由层转 403）；令牌互锁不在此查——中间件已按全路径先行拦截。
    """
    if not is_remote(client_host):
        return
    if not path_in_scope(output_dir):
        raise ValueError(
            "远程保存仅允许写入数据目录与作品根（remote_gate path scope）")


def ensure_path_scope(client_host: str, *raw_paths: str) -> None:
    """任意路径参数端点的远程域闸（2026-11-29 审计 R2 P3；读/写通用，本机回环 no-op）。

    与 `ensure_write_scope` 同一允许根（DATA_DIR ＋ 已配置作品根）：远程请求携带的
    每请求路径参数（如 wallpapers upload 的 `dir`、store/migrate 的 from/to）resolve 后
    必须落在允许根内，否则远程客户端可向/从任意目录写读。空串跳过（＝未指定，走默认）。
    抛 ValueError（路由层转 403）；本机不做任何收敛——PC 任意路径红线不受影响。
    """
    if not is_remote(client_host):
        return
    for raw in raw_paths:
        if raw and not path_in_scope(raw):
            raise ValueError(
                "远程仅可访问数据目录与作品根内的路径（remote_gate path scope）")
