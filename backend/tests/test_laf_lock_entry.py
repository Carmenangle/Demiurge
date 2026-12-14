import asyncio
import importlib.util
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest
from aiohttp.test_utils import make_mocked_request


@pytest.fixture
def lock_module(monkeypatch, tmp_path):
    (tmp_path / "index.html").write_text(
        '<html><head><script type="module" src="./assets/main.js"></script></head></html>',
        encoding="utf-8",
    )
    server = ModuleType("server")
    server.PromptServer = SimpleNamespace(
        instance=SimpleNamespace(web_root=str(tmp_path), app=SimpleNamespace(middlewares=[])),
    )
    monkeypatch.setitem(sys.modules, "server", server)
    path = Path(__file__).resolve().parents[2] / "comfyui-ext" / "laf_lock" / "__init__.py"
    spec = importlib.util.spec_from_file_location("laf_lock_entry_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_module_registers_middleware_on_comfy_app(lock_module):
    middlewares = lock_module.PromptServer.instance.app.middlewares
    assert middlewares[0] == lock_module.scoped_lock_entry
    assert middlewares.count(lock_module.scoped_lock_entry) == 1


def test_lock_entry_injects_script_before_comfy_module(lock_module):
    request = make_mocked_request(
        "GET", "/?laf_lock=1&laf_type=EmptyLatentImage", headers={"Host": "127.0.0.1:8188"},
    )
    response = asyncio.run(lock_module.scoped_lock_entry(request, None))
    assert response.status == 200
    assert response.content_type == "text/html"
    assert response.headers["Cache-Control"] == "no-store, must-revalidate"
    script_at = response.text.index("/extensions/laf_lock/scoped_object_info.js")
    module_at = response.text.index('<script type="module"')
    assert script_at < module_at


@pytest.mark.parametrize("url", [
    "/",
    "/?laf_type=EmptyLatentImage",
    "/?laf_full=1&laf_type=EmptyLatentImage",
    "/?laf_lock=1",
    "/?laf_lock=1&laf_type=%20",
])
def test_non_scoped_entries_keep_native_response(lock_module, url):
    request = make_mocked_request("GET", url, headers={"Host": "127.0.0.1:8188"})
    native = object()
    calls = []

    async def handler(_request):
        calls.append(_request)
        return native

    assert asyncio.run(lock_module.scoped_lock_entry(request, handler)) is native
    assert calls == [request]


def test_entry_without_module_fails_loudly(lock_module):
    with pytest.raises(ValueError, match="no module script"):
        lock_module.inject_scoped_entry("<html><head></head></html>")
