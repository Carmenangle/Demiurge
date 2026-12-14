"""MCP 服务器配置端点：列表/保存/测试。前端设置页「MCP」用。"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app.services import mcp_store, mcp_client, mcp_capability

router = APIRouter()

# MCP 受控能力化（2026-11-17）：动态能力提供者的安装点在 main.lifespan（2026-11-18
# 从本模块导入期移入——路由模块不该有装配副作用，且导入期安装使「启用的 stdio
# 服务器」在任何能力面查询时即被拉起进程，触发面比「发消息时」更宽）。


class McpServer(BaseModel):
    id: str = ""
    name: str
    type: str = "stdio"          # stdio | sse | http（streamable）
    command: str = ""            # stdio 用
    args: list[str] = []         # stdio 用
    url: str = ""                # sse 用
    enabled: bool = True
    source: str = "local"
    trust: str = "user_managed"


@router.get("")
def list_servers() -> list[McpServer]:
    return [McpServer(**s) for s in mcp_store.load_servers()]


@router.post("")
def save_servers(servers: list[McpServer]) -> list[McpServer]:
    saved = mcp_store.save_servers([s.model_dump() for s in servers])
    mcp_client.invalidate_cache()   # 配置变了，下次重新加载工具
    return [McpServer(**s) for s in saved]


class ProbeRequest(BaseModel):
    server: McpServer


@router.post("/test")
def test_server(req: ProbeRequest) -> dict:
    """测试连通性并列出该服务器暴露的工具名。"""
    return mcp_client.probe_server(req.server.model_dump())


# ===== Smithery 市场：浏览/搜索并一键添加 MCP 服务器 =====

@router.get("/smithery/search")
def smithery_search(q: str = "", page: int = 1, page_size: int = 20) -> dict:
    """搜索 Smithery 注册表的 MCP 服务器。registry 直连可达，不走代理。"""
    from app.services import smithery_client
    return smithery_client.search_servers(q, page, page_size, api_key=_smithery_key())


@router.get("/smithery/server/{qualified_name:path}")
def smithery_server(qualified_name: str) -> dict:
    """取某 Smithery 服务器详情（连接方式/配置项/工具列表）。"""
    from app.services import smithery_client
    return smithery_client.get_server(qualified_name, api_key=_smithery_key())


class AddSmitheryRequest(BaseModel):
    qualified_name: str
    display_name: str = ""


@router.post("/smithery/add")
def smithery_add(req: AddSmitheryRequest) -> list[McpServer]:
    """把一个 Smithery 服务器加入本地 MCP 配置（streamable http）。

    2026-11-18：qualifiedName 过白名单才拼 URL；key 不进 URL——连接期由 mcp_client
    对 source=smithery: 的服务器运行时注入 Authorization header。
    """
    from app.services import smithery_client
    if not mcp_capability.is_valid_qualified_name(req.qualified_name):
        raise HTTPException(status_code=400,
                            detail="qualifiedName 含非法字符（? # 空白 .. 等）。")
    url = smithery_client.connection_url(req.qualified_name)
    servers = mcp_store.load_servers()
    servers.append({
        "name": req.display_name or req.qualified_name,
        "type": "http",          # streamable http
        "url": url,
        "enabled": False,
        "source": f"smithery:{req.qualified_name}",
        "trust": "external_unreviewed",
    })
    saved = mcp_store.save_servers(servers)
    mcp_client.invalidate_cache()
    return [McpServer(**s) for s in saved]


def _smithery_key() -> str:
    """从 user_state.json 的 settings 读全局 Smithery API Key。

    2026-09-17 T6.3 收敛：原内联自读改为属主薄壳（读法/容错/strip 以
    `repo_meta.setting_str_from_state` 为准）；本壳保留供测试与既有调用点引用。
    """
    from app.services.repo_meta import setting_str_from_state
    return setting_str_from_state("smitheryKey")
