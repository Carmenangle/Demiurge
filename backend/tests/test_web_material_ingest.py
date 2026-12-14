"""M1.3 受控下载安全链测试：候选校验、域名策略、provenance、data URI 豁免。"""
import base64

import pytest

from app.services import image_store, web_material_candidates

# 1x1 PNG（合法魔数）
_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


def _fake_urlopen(data: bytes, history: list | None = None):
    class _Resp:
        def read(self, max_bytes: int = -1):  # noqa: N802
            if history is not None:
                history.append(max_bytes)
            return data

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def _open(url, timeout=30):
        return _Resp()

    return _open


def test_候选注册表_登记查询淘汰(monkeypatch):
    web_material_candidates._CANDIDATES.clear()
    web_material_candidates.register_candidates(
        [{"full_url": "https://a.example/1.png", "source_url": "https://a.example/page"}],
        query="女仆装", provider="bing-images",
    )
    assert web_material_candidates.is_candidate("https://a.example/1.png")
    meta = web_material_candidates.candidate_meta("https://a.example/1.png")
    assert meta["query"] == "女仆装"
    assert meta["provider"] == "bing-images"
    assert meta["source_url"] == "https://a.example/page"
    # 未登记 / 空 URL
    assert not web_material_candidates.is_candidate("https://a.example/2.png")
    assert not web_material_candidates.is_candidate("")
    # TTL 过期后不再是候选
    web_material_candidates._CANDIDATES["https://a.example/1.png"]["registered_at"] -= (
        web_material_candidates._CANDIDATE_TTL_SECONDS + 1
    )
    assert not web_material_candidates.is_candidate("https://a.example/1.png")
    web_material_candidates._CANDIDATES.clear()


def test_save_web_material_未登记url被拒(monkeypatch, tmp_path):
    """受控核心：不是搜索候选的 http(s) URL 一律拒绝，不接受任意 URL 落盘。"""
    monkeypatch.setattr(image_store, "_from_src", lambda *a, **k: (_PNG, "png"))
    with pytest.raises(Exception) as ei:
        image_store.save_web_material(str(tmp_path), "https://evil.example/x.png")
    assert "候选列表" in str(ei.value)
    assert not list(tmp_path.glob("*.png"))


def test_save_web_material_候选url可保存且带provenance(monkeypatch, tmp_path):
    web_material_candidates._CANDIDATES.clear()
    web_material_candidates.register_candidates(
        [{"full_url": "https://img.example/1.png", "source_url": "https://img.example/page"}],
        query="女仆装", provider="bing-images",
    )
    monkeypatch.setattr(
        image_store, "_from_src",
        lambda *a, **k: (_PNG, "png"),
    )
    res = image_store.save_web_material(str(tmp_path), "https://img.example/1.png")
    assert res["filename"].endswith(".png")
    assert res["query"] == "女仆装"
    # provenance 落盘
    prov = image_store._load_provenance(image_store.web_materials_dir(str(tmp_path)))
    assert res["filename"] in prov
    assert prov[res["filename"]]["source_url"] == "https://img.example/page"
    assert prov[res["filename"]]["detected_ext"] == "png"
    assert prov[res["filename"]]["size"] == len(_PNG)
    # list 带 provenance
    listed = image_store.list_web_materials(str(tmp_path))
    assert listed[0]["query"] == "女仆装"
    assert listed[0]["source_url"] == "https://img.example/page"
    web_material_candidates._CANDIDATES.clear()


def test_save_web_material_http域名白名单(monkeypatch, tmp_path):
    web_material_candidates._CANDIDATES.clear()
    web_material_candidates.register_candidates([{"full_url": "http://img.example/1.png"}])
    monkeypatch.setattr(image_store, "_from_src", lambda *a, **k: (_PNG, "png"))
    # 默认：http 明文拒绝（未配置白名单）
    with pytest.raises(Exception) as ei:
        image_store.save_web_material(str(tmp_path), "http://img.example/1.png")
    assert "http" in str(ei.value).lower()
    # 配置白名单后放行
    monkeypatch.setenv("WEB_MATERIAL_ALLOWED_DOMAINS", "img.example")
    res = image_store.save_web_material(str(tmp_path), "http://img.example/1.png")
    assert res["filename"].endswith(".png")
    # 白名单外域名仍拒绝（先登记候选，确保是域名策略拦截而非候选校验）
    web_material_candidates.register_candidates([{"full_url": "http://img.example/2.png"}])
    monkeypatch.setenv("WEB_MATERIAL_ALLOWED_DOMAINS", "other.example")
    with pytest.raises(Exception) as ei2:
        image_store.save_web_material(str(tmp_path), "http://img.example/2.png")
    assert "白名单" in str(ei2.value)
    web_material_candidates._CANDIDATES.clear()


def test_save_web_material_dataURI豁免候选校验(monkeypatch, tmp_path):
    """data URI（画布拖放本地文件）不要求搜索候选，但仍走魔数校验。"""
    monkeypatch.setattr(image_store, "_from_src", lambda *a, **k: (_PNG, "png"))
    uri = "data:image/png;base64," + base64.b64encode(_PNG).decode()
    res = image_store.save_web_material(str(tmp_path), uri, "", "本地图.png")
    assert res["filename"].endswith(".png")
    assert res["title"] == "本地图.png"
    # 非图片字节仍被魔数拒绝
    monkeypatch.setattr(image_store, "_from_src", lambda *a, **k: (b"not-an-image", "png"))
    with pytest.raises(Exception) as ei:
        image_store.save_web_material(str(tmp_path), uri, "", "坏.png")
    assert "魔数" in str(ei.value) or "格式" in str(ei.value)


def test_save_web_material_私网url被拒(monkeypatch, tmp_path):
    """SSRF：私网 URL 即使登记候选也被 validate_media_url 拦截（在下载前）。"""
    web_material_candidates._CANDIDATES.clear()
    web_material_candidates.register_candidates([{"full_url": "http://169.254.169.254/latest/meta-data"}])
    monkeypatch.setattr(image_store, "_from_src", lambda *a, **k: (_PNG, "png"))
    with pytest.raises(Exception) as ei:
        image_store.save_web_material(str(tmp_path), "http://169.254.169.254/latest/meta-data")
    assert "私网" in str(ei.value) or "拒绝" in str(ei.value)
    web_material_candidates._CANDIDATES.clear()


def test_灵感卡图片_thread快照可保存(monkeypatch, tmp_path):
    """重启后候选列表丢失：src 若在本会话快照灵感卡 images 里，仍可保存。"""
    web_material_candidates._CANDIDATES.clear()
    # 快照：灵感卡含该图
    from app.services import chat_snapshot
    monkeypatch.setattr(chat_snapshot, "SNAP_DIR", tmp_path)
    chat_snapshot.save("thread-x", [{
        "id": "card-1", "role": "assistant", "text": "", "inspiration": {
            "title": "t", "content": "c", "sources": [], "selected": [],
            "images": [{"full_url": "https://img.example/old.png", "source_url": "https://img.example/page"}],
        },
    }])
    monkeypatch.setattr(image_store, "_from_src", lambda *a, **k: (_PNG, "png"))
    monkeypatch.setenv("WEB_MATERIAL_ALLOWED_DOMAINS", "img.example")
    res = image_store.save_web_material(
        str(tmp_path), "https://img.example/old.png", thread_id="thread-x",
    )
    assert res["filename"].endswith(".png")
    assert res["query"] == ""
    web_material_candidates._CANDIDATES.clear()


# ===== 2026-10-16：图站 CDN 下载通路（用户实测 403 修复的回归锁） =====

def test_image_host_download_routes_via_material_sources(monkeypatch):
    """cdn.donmai.us 等图站 host 必须走 fetch_image_bytes（带 Referer/UA 的 curl 通路）。

    用户实测「下载失败 403 Forbidden」＝旧 httpx 直连无 Referer 被 CDN 防盗链拒绝。
    """
    from app.services import material_sources

    seen: dict = {}

    def fake_fetch(url, proxy=""):
        seen["url"] = url
        seen["proxy"] = proxy
        return b"\x89PNG-fake", "image/png"

    monkeypatch.setattr(material_sources, "fetch_image_bytes", fake_fetch)
    data = image_store._download_external_url(
        "https://cdn.donmai.us/original/ef/93/x.jpg")
    assert data == b"\x89PNG-fake"
    assert seen["url"].startswith("https://cdn.donmai.us/")


def test_image_host_download_enforces_size_limit(monkeypatch):
    from app.services import material_sources

    monkeypatch.setattr(material_sources, "fetch_image_bytes",
                        lambda url, proxy="": (b"x" * 32, "image/jpeg"))
    with pytest.raises(image_store.ComfyError, match="上限"):
        image_store._download_external_url("https://cdn.donmai.us/original/a.jpg",
                                           max_bytes=16)


def test_non_image_host_keeps_httpx_path(monkeypatch):
    """非图站 host 保持原 httpx 逐跳校验通路（不误改通用下载）。"""
    calls: list[str] = []

    class _Client:
        def __init__(self, *a, **kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def get(self, url):
            calls.append(url)

            class _R:
                status_code = 200

                def iter_bytes(self):
                    yield b"DATA"

                def raise_for_status(self):
                    return None
            return _R()

    monkeypatch.setattr(image_store.httpx, "Client", _Client)
    data = image_store._download_external_url("https://example.com/img.png")
    assert data == b"DATA"
    assert calls == ["https://example.com/img.png"]


# ===== 素材详情「打开文件夹地址」：jail + 降级（2026-12-04）=====


def test_resolve_web_material_path_jail与降级(tmp_path):
    """filename 必须收窄在 _web_materials/ 内；../ 逃逸与不存在文件一律 None。"""
    d = image_store.web_materials_dir(str(tmp_path))
    d.mkdir(parents=True, exist_ok=True)
    real = d / "20261018_test.jpeg"
    real.write_bytes(_PNG)

    assert image_store.resolve_web_material_path(str(tmp_path), "20261018_test.jpeg") == real
    # 路径逃逸：传绝对路径 / ../ 都只取 name，落回 _web_materials 内的同名文件
    assert image_store.resolve_web_material_path(str(tmp_path), "../../evil.jpeg") is None
    assert image_store.resolve_web_material_path(str(tmp_path), str(tmp_path / "20261018_test.jpeg")) == real
    # 不存在 / 空值降级
    assert image_store.resolve_web_material_path(str(tmp_path), "missing.jpeg") is None
    assert image_store.resolve_web_material_path(str(tmp_path), "") is None
    assert image_store.resolve_web_material_path("", "20261018_test.jpeg") is None


def test_web_material_open_folder_路由_jail与降级(monkeypatch, tmp_path):
    """路由：works_root 校验 → jail → reveal；不存在返回 ok=false 不弹 explorer。"""
    from app.routers import comfyui

    d = image_store.web_materials_dir(str(tmp_path))
    d.mkdir(parents=True, exist_ok=True)
    real = d / "ok.jpeg"
    real.write_bytes(_PNG)

    monkeypatch.setattr(comfyui.repo_meta, "works_root_violation", lambda _o: None)
    seen = []
    monkeypatch.setattr(
        "app.services.collection_artifacts.reveal_in_folder",
        lambda path, *, select=True: seen.append((path, select)) or True,
    )

    res = comfyui.web_material_open_folder(
        comfyui.WebMaterialOpenFolderRequest(output_dir=str(tmp_path), filename="ok.jpeg")
    )
    assert res["ok"] is True
    assert res["path"] == str(real)
    assert seen == [(real, True)]

    # 不存在的文件：ok=false，不调 explorer
    seen.clear()
    res2 = comfyui.web_material_open_folder(
        comfyui.WebMaterialOpenFolderRequest(output_dir=str(tmp_path), filename="gone.jpeg")
    )
    assert res2 == {"ok": False, "path": ""}
    assert seen == []

    # 路径逃逸：../ 解析回 _web_materials 内的同名（不存在）→ 降级
    res3 = comfyui.web_material_open_folder(
        comfyui.WebMaterialOpenFolderRequest(output_dir=str(tmp_path), filename="../ok.jpeg")
    )
    assert res3["ok"] is True
    assert res3["path"] == str(real)
