# Local AI Frontend - ComfyUI 锁定扩展
# 纯 web 扩展，不注册任何节点；通过 extra_model_paths 外挂加载，不改 ComfyUI 本体。
from pathlib import Path

from aiohttp import web
from server import PromptServer

WEB_DIRECTORY = "./js"
NODE_CLASS_MAPPINGS = {}
NODE_DISPLAY_NAME_MAPPINGS = {}

SCOPED_ENTRY_SCRIPT = '<script src="/extensions/laf_lock/scoped_object_info.js"></script>'


def inject_scoped_entry(html: str) -> str:
    module_at = html.find('<script type="module"')
    if module_at < 0:
        raise ValueError("ComfyUI entry has no module script")
    return html[:module_at] + SCOPED_ENTRY_SCRIPT + html[module_at:]


@web.middleware
async def scoped_lock_entry(request: web.Request, handler):
    query = request.rel_url.query
    if (
        request.path != "/"
        or query.get("laf_lock") != "1"
        or query.get("laf_full") == "1"
        or not any(value.strip() for value in query.getall("laf_type", []))
    ):
        return await handler(request)
    html = (Path(PromptServer.instance.web_root) / "index.html").read_text(encoding="utf-8")
    return web.Response(
        text=inject_scoped_entry(html),
        content_type="text/html",
        headers={"Cache-Control": "no-store, must-revalidate"},
    )


middlewares = PromptServer.instance.app.middlewares
if scoped_lock_entry not in middlewares:
    middlewares.insert(0, scoped_lock_entry)


__all__ = ["NODE_CLASS_MAPPINGS", "NODE_DISPLAY_NAME_MAPPINGS", "WEB_DIRECTORY"]
