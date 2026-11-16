"""资产库导入：元信息解析（ComfyUI / A1111 / 视频容器）与导入服务/路由。

隔离纪律：DB_PATH 指向 tmp（conftest 未隔离）；rag_store._store 换 FakeStore；
缩略图换空实现——测试不碰真实 Chroma/嵌入端点，也不跑 ffmpeg。
"""
from __future__ import annotations

import io
import json

import pytest
from PIL import Image, PngImagePlugin

from app import db as app_db
from app.routers import rag as rag_router
from app.services import (asset_import, asset_index_queue, asset_library,
                          asset_store, jobs, media_metadata, rag_store, repo_meta,
                          thumbnail_store)
from app.services.rag_backend import EmbedConfig


@pytest.fixture()
def db(tmp_path, monkeypatch):
    monkeypatch.setattr(app_db, "DB_PATH", tmp_path / "app.db")
    app_db.init_db()
    return app_db


class FakeStore:
    def __init__(self) -> None:
        self.docs: dict[str, dict] = {}
        self.deleted: list[list[str]] = []

    def add_documents(self, documents, ids=None):
        for doc, doc_id in zip(documents, ids or []):
            self.docs[doc_id] = {"content": doc.page_content, "metadata": dict(doc.metadata)}

    def delete(self, ids=None):
        self.deleted.append(list(ids or []))
        for doc_id in ids or []:
            self.docs.pop(doc_id, None)

    def get(self, ids=None, where=None):  # noqa: ARG002 - _inherit_existing_fields 只按 id 取
        if ids:
            doc = self.docs.get(ids[0])
            return {"ids": [ids[0]] if doc else [],
                    "documents": [doc["content"]] if doc else [],
                    "metadatas": [doc["metadata"]] if doc else []}
        return {"ids": [], "documents": [], "metadatas": []}


@pytest.fixture()
def store(monkeypatch):
    fake = FakeStore()
    monkeypatch.setattr(rag_store, "_store", lambda collection, cfg: fake)
    # 缩略图不在本刀测试面内，且视频假字节会拉 ffmpeg ⇒ 统一置空
    monkeypatch.setattr(thumbnail_store, "ensure_thumb", lambda path: None)
    return fake


@pytest.fixture()
def enqueued(monkeypatch):
    """拦下路由交给后台的索引字段（后台线程不在用例里跑，免得异步污染 FakeStore）。"""
    calls: list[tuple[str, list[dict]]] = []

    def fake_enqueue(repo_id, records):
        calls.append((repo_id, list(records)))
        return len(records)

    monkeypatch.setattr(asset_index_queue, "enqueue", fake_enqueue)
    return calls


_COMFY_GRAPH = {
    "1": {"class_type": "CLIPTextEncode",
          "inputs": {"text": "masterpiece, 1girl, <lora:styleA:0.7>", "clip": ["2", 0]}},
    "2": {"class_type": "UNETLoader", "inputs": {"unet_name": "animagine.safetensors"}},
    "3": {"class_type": "LoraLoaderModelOnly",
          "inputs": {"lora_name": "styleA.safetensors", "model": ["2", 0], "strength_model": 0.7}},
    "4": {"class_type": "Seed (rgthree)", "inputs": {"seed": 123456}},
    "5": {"class_type": "KSamplerAdvanced",
          "inputs": {"positive": ["1", 0], "negative": ["6", 0], "steps": 28, "cfg": 5.5,
                     "sampler_name": "euler_ancestral", "scheduler": "normal",
                     "noise_seed": ["4", 0], "denoise": 1.0, "model": ["3", 0],
                     "latent_image": ["7", 0]}},
    "6": {"class_type": "CLIPTextEncode", "inputs": {"text": "bad hands"}},
    "7": {"class_type": "EmptyLatentImage", "inputs": {"width": 832, "height": 1216, "batch_size": 1}},
}


def _png_bytes(info: dict[str, str], size=(64, 96)) -> bytes:
    meta = PngImagePlugin.PngInfo()
    for key, value in info.items():
        meta.add_text(key, value)
    buf = io.BytesIO()
    Image.new("RGB", size, (32, 32, 32)).save(buf, format="PNG", pnginfo=meta)
    return buf.getvalue()


# ===== 解析器（纯函数）=====

def test_a1111_parameters_正负拆分与参数归一():
    parsed = media_metadata.parse_a1111_parameters(
        "1girl, solo\nNegative prompt: lowres, bad hands\n"
        "Steps: 30, Sampler: DPM++ 2M, Schedule type: Karras, CFG scale: 7, "
        "Seed: 42, Size: 512x768, Model: anything-v5, Denoising strength: 0.4"
    )
    assert parsed["source"] == "a1111"
    assert parsed["prompt"] == "1girl, solo"
    assert parsed["negativePrompt"] == "lowres, bad hands"
    assert parsed["params"] == {
        "steps": 30, "sampler": "DPM++ 2M", "scheduler": "Karras", "cfg": 7.0,
        "seed": 42, "width": 512, "height": 768, "model": "anything-v5", "denoise": 0.4,
    }


def test_a1111_提取_lora标签():
    parsed = media_metadata.parse_a1111_parameters(
        "1girl, <lora:styleA:0.7>, <lora:styleB>\nSteps: 20, Sampler: Euler, CFG scale: 4, Seed: 1"
    )
    assert parsed["params"]["loraNames"] == ["styleA", "styleB"]


def test_comfyui_graph_解析提示词模型_lora与采样参数():
    parsed = media_metadata.parse_comfyui_graph(json.dumps(_COMFY_GRAPH))
    assert parsed["source"] == "comfyui"
    assert parsed["prompt"] == "masterpiece, 1girl, <lora:styleA:0.7>"
    assert parsed["negativePrompt"] == "bad hands"
    params = parsed["params"]
    assert params["model"] == "animagine.safetensors"
    assert params["loraNames"] == ["styleA.safetensors"]
    assert params["seed"] == 123456          # Seed (rgthree) 值节点经连线解析
    assert params["steps"] == 28
    assert params["cfg"] == 5.5
    assert params["sampler"] == "euler_ancestral"
    assert (params["width"], params["height"]) == (832, 1216)


def test_extract_image_metadata_以文件实际像素覆盖latent尺寸():
    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory() as tmp:
        target = Path(tmp) / "a.png"
        target.write_bytes(_png_bytes({"prompt": json.dumps(_COMFY_GRAPH)}))
        meta = media_metadata.extract_image_metadata(target)
    assert (meta["width"], meta["height"]) == (64, 96)
    assert (meta["params"]["width"], meta["params"]["height"]) == (64, 96)


# ===== 导入服务 =====

def test_导入png_落盘并提取元信息(db, store, tmp_path):
    files = io.BytesIO(_png_bytes({"prompt": json.dumps(_COMFY_GRAPH)}))
    result = asset_import.import_media(str(tmp_path), "r1", "我的图.png", files)
    item = result["item"]
    assert result["duplicate"] is False
    assert item["mediaType"] == "image"
    assert item["source"] == "import"
    assert item["prompt"] == "masterpiece, 1girl, <lora:styleA:0.7>"
    assert item["modelName"] == "animagine.safetensors"
    assert item["loraNames"] == ["styleA.safetensors"]
    gen = item["sourceMeta"]["generation"]
    assert gen["source"] == "comfyui"
    assert gen["negativePrompt"] == "bad hands"
    assert gen["params"]["seed"] == 123456
    assert item["sourceMeta"]["originalName"] == "我的图.png"
    assert item["sourceMeta"]["byteSize"] > 0
    # 落盘位置：<作品>/pictures/原文件名.png
    saved = tmp_path / "r1" / "pictures" / "我的图.png"
    assert saved.is_file()
    # 嵌入不在导入请求里做：只交出待补索引字段（后台队列批量补写）
    assert store.docs == {}
    index = result["index"]
    assert index["prompt"] == "masterpiece, 1girl, <lora:styleA:0.7>"
    assert index["media_type"] == "image"
    assert index["source"] == "import"
    assert index["model_name"] == "animagine.safetensors"
    assert json.loads(index["source_meta"])["originalName"] == "我的图.png"


def test_导入视频走videos目录且保留提取参数(db, store, tmp_path, monkeypatch):
    monkeypatch.setattr(asset_import.media_metadata, "extract_video_metadata", lambda path: {
        "kind": "video", "format": "MP4", "width": 832, "height": 1504, "duration": 10.2,
        "source": "container", "prompt": "slow pan, rain", "negativePrompt": "",
        "params": {"durationSeconds": 10.2, "width": 832, "height": 1504, "fps": 24.0,
                   "encoder": "Lavf61"},
    })
    result = asset_import.import_media(str(tmp_path), "r1", "片段.mp4", io.BytesIO(b"\x00" * 128))
    item = result["item"]
    assert item["mediaType"] == "video"
    assert item["prompt"] == "slow pan, rain"
    assert item["sourceMeta"]["generation"]["params"]["fps"] == 24.0
    assert (tmp_path / "r1" / "videos" / "片段.mp4").is_file()


def test_重名不同内容不覆盖已有文件(db, store, tmp_path):
    first = _png_bytes({"parameters": "1girl\nSteps: 20, Sampler: Euler, CFG scale: 4, Seed: 1"})
    second = _png_bytes({"parameters": "1boy\nSteps: 20, Sampler: Euler, CFG scale: 4, Seed: 2"})
    asset_import.import_media(str(tmp_path), "r1", "same.png", io.BytesIO(first))
    asset_import.import_media(str(tmp_path), "r1", "same.png", io.BytesIO(second))
    names = sorted(p.name for p in (tmp_path / "r1" / "pictures").iterdir())
    assert names == ["same.png", "same_2.png"]


def test_同字节文件不重复落盘且复用原记录(db, store, tmp_path):
    data = _png_bytes({"parameters": "1girl\nSteps: 20, Sampler: Euler, CFG scale: 4, Seed: 1"})
    first = asset_import.import_media(
        str(tmp_path), "r1", "0001.png", io.BytesIO(data))
    # 同一请求内（同一次 ImportSession）与跨请求都要认出来
    session = asset_import.ImportSession()
    second = asset_import.import_media(
        str(tmp_path), "r1", "0001.png", io.BytesIO(data), session=session)
    assert first["duplicate"] is False
    assert second["duplicate"] is True
    assert second["index"] is None
    assert second["item"]["id"] == first["item"]["id"]
    assert second["item"]["prompt"] == "1girl"
    names = sorted(p.name for p in (tmp_path / "r1" / "pictures").iterdir())
    assert names == ["0001.png"]


def test_异名同字节_各自导入不并档(db, store, tmp_path):
    """源训练集里本来就有「同图不同号」：0827 与 0824 字节相同、提示词各不同
    （2026-11-16 用户报障「训练集 2793 张只导进 2791」）。异名同字节照常导入、
    各自保留；重拖整个文件夹时两份都按「同名同字节」认出来，仍是幂等。"""
    data = _png_bytes({"parameters": "1girl\nSteps: 20, Sampler: Euler, CFG scale: 4, Seed: 1"})
    first = asset_import.import_media(
        str(tmp_path), "r1", "0824.png", io.BytesIO(data), sidecar_prompt="hair over one eye")
    second = asset_import.import_media(
        str(tmp_path), "r1", "0827.png", io.BytesIO(data), sidecar_prompt="leaf wreath")
    assert first["duplicate"] is False
    assert second["duplicate"] is False
    assert second["item"]["id"] != first["item"]["id"]
    # 各自保留自己的提示词（字节相同、训练用途不同）
    assert first["item"]["prompt"] == "hair over one eye"
    assert second["item"]["prompt"] == "leaf wreath"
    base = tmp_path / "r1" / "pictures"
    assert sorted(p.name for p in base.iterdir()) == [
        "0824.png", "0824.txt", "0827.png", "0827.txt"]
    # 重拖：同名同字节都认出来，不堆 _2 副本、不改提示词
    session = asset_import.ImportSession()
    again = [
        asset_import.import_media(
            str(tmp_path), "r1", "0824.png", io.BytesIO(data),
            sidecar_prompt="hair over one eye", session=session),
        asset_import.import_media(
            str(tmp_path), "r1", "0827.png", io.BytesIO(data),
            sidecar_prompt="leaf wreath", session=session),
    ]
    assert [r["duplicate"] for r in again] == [True, True]
    assert [r["item"]["id"] for r in again] == [first["item"]["id"], second["item"]["id"]]
    assert sorted(p.name for p in base.iterdir()) == [
        "0824.png", "0824.txt", "0827.png", "0827.txt"]


def test_同字节但记录在回收站_重拖即恢复可见(db, store, tmp_path):
    """用户删了图再拖回来：复用盘上文件、清软删标记，并交代后台补回向量。"""
    data = _png_bytes({"parameters": "1girl\nSteps: 20, Sampler: Euler, CFG scale: 4, Seed: 1"})
    first = asset_import.import_media(str(tmp_path), "r1", "a.png", io.BytesIO(data))
    doc_id = first["item"]["id"]
    asset_store.soft_delete(doc_id)
    again = asset_import.import_media(str(tmp_path), "r1", "a.png", io.BytesIO(data))
    assert again["duplicate"] is True
    assert again["revived"] is True
    assert asset_store.get_row(doc_id)["deleted_at"] is None
    assert again["index"]["replace"] is True
    assert again["index"]["prompt"] == "1girl"
    assert again["item"]["prompt"] == "1girl"
    names = sorted(p.name for p in (tmp_path / "r1" / "pictures").iterdir())
    assert names == ["a.png"]


def test_文件被删而记录在回收站_重导入后记录恢复可见(db, store, tmp_path):
    """删记录时连图一起删了：重导落盘后 upsert 保留 deleted_at 会留下「盘上有、列表无」
    的半状态（2026-11-16 用户报障 2793）；显式导入必须把记录拉回可见区。"""
    data = _png_bytes({"parameters": "1girl\nSteps: 20, Sampler: Euler, CFG scale: 4, Seed: 1"})
    first = asset_import.import_media(str(tmp_path), "r1", "a.png", io.BytesIO(data))
    doc_id = first["item"]["id"]
    base = tmp_path / "r1" / "pictures"
    asset_store.soft_delete(doc_id)
    (base / "a.png").unlink()
    (base / "a.txt").write_text("1girl", encoding="utf-8")
    again = asset_import.import_media(
        str(tmp_path), "r1", "a.png", io.BytesIO(data), sidecar_prompt="1girl")
    assert again["duplicate"] is False
    assert again["revived"] is True
    assert asset_store.get_row(doc_id)["deleted_at"] is None
    assert again["index"]["replace"] is True
    # 同内容的同名 txt 已在盘上 ⇒ 不再堆出 a_2.txt
    names = sorted(p.name for p in base.iterdir())
    assert names == ["a.png", "a.txt"]


def test_同尺寸不同内容不误判重复(db, store, tmp_path):
    first = _png_bytes({"parameters": "1girl\nSteps: 20, Sampler: Euler, CFG scale: 4, Seed: 1"})
    second = _png_bytes({"parameters": "1boy\nSteps: 20, Sampler: Euler, CFG scale: 4, Seed: 1"})
    asset_import.import_media(str(tmp_path), "r1", "a.png", io.BytesIO(first))
    again = asset_import.import_media(str(tmp_path), "r1", "a.png", io.BytesIO(second))
    assert again["duplicate"] is False
    assert len(list((tmp_path / "r1" / "pictures").iterdir())) == 2


def test_不支持的扩展名抛ValueError(db, store, tmp_path):
    with pytest.raises(ValueError, match="不支持的文件类型"):
        asset_import.import_media(str(tmp_path), "r1", "notes.txt", io.BytesIO(b"x"))


def test_语义索引失败不影响已导入记录(db, tmp_path, monkeypatch):
    def boom(repo_id, cfg, items):
        raise RuntimeError("embedding down")

    monkeypatch.setattr(rag_store, "index_generations", boom)
    monkeypatch.setattr(thumbnail_store, "ensure_thumb", lambda path: None)
    data = _png_bytes({"parameters": "1girl\nSteps: 20, Sampler: Euler, CFG scale: 4, Seed: 1"})
    result = asset_import.import_media(str(tmp_path), "r1", "a.png", io.BytesIO(data))
    asset_index_queue.enqueue("r1", [result["index"]])
    asset_index_queue.drain_for_tests()
    # 文件与主表记录早已落好；后台补索引失败只留痕
    assert asset_store.get_row(result["item"]["id"]) is not None
    failed = [j for j in jobs.snapshot()
              if j["kind"] == "semantic_index" and j["status"] == "failed"]
    assert failed and "embedding down" in failed[0]["error"]


def test_索引队列按64条分批且登记进度(db, monkeypatch):
    chunks: list[int] = []

    def fake_index(repo_id, cfg, items):
        chunks.append(len(items))
        return len(items)

    monkeypatch.setattr(rag_store, "index_generations", fake_index)
    monkeypatch.setattr(rag_store, "embed_config_from_state", lambda: EmbedConfig())
    records = [{"prompt": f"p{i}", "image_url": f"/v/p{i}.png"} for i in range(130)]
    assert asset_index_queue.enqueue("r1", records) == 130
    asset_index_queue.drain_for_tests()
    assert chunks == [64, 64, 2]
    done = [j for j in jobs.snapshot()
            if j["kind"] == "semantic_index" and j["status"] == "done"]
    assert done and done[0]["done"] == 130


# ===== 路由 =====

def _route_client():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    app = FastAPI()
    app.include_router(rag_router.router, prefix="/api/rag")
    return TestClient(app)


def test_导入路由_多文件与单文件失败并存(db, store, enqueued, tmp_path, monkeypatch):
    monkeypatch.setattr(repo_meta, "output_dir_from_state", lambda: str(tmp_path))
    png = _png_bytes({"parameters": "1girl\nSteps: 20, Sampler: Euler, CFG scale: 4, Seed: 1"})
    client = _route_client()
    resp = client.post(
        "/api/rag/assets/import",
        data={"repo_id": "r1", "output_dir": str(tmp_path)},
        files=[("files", ("ok.png", png, "image/png")),
               ("files", ("bad.bin", b"hello", "application/octet-stream"))],
    )
    assert resp.status_code == 200
    body = resp.json()
    assert len(body["items"]) == 1
    assert body["items"][0]["item"]["prompt"] == "1girl"
    assert body["items"][0]["duplicate"] is False
    assert body["duplicates"] == 0
    assert body["errors"] == [{"name": "bad.bin", "error": "不支持的文件类型：.bin"}]
    # 索引字段整批交给后台队列，请求内不等嵌入
    assert len(enqueued) == 1
    assert enqueued[0][0] == "r1"
    assert [r["prompt"] for r in enqueued[0][1]] == ["1girl"]


def test_导入路由_未配置仓库文件夹拒绝(db, store, tmp_path, monkeypatch):
    monkeypatch.setattr(repo_meta, "output_dir_from_state", lambda: "")
    client = _route_client()
    resp = client.post(
        "/api/rag/assets/import",
        data={"repo_id": "r1", "output_dir": str(tmp_path)},
        files=[("files", ("a.png", b"x", "image/png"))],
    )
    assert resp.status_code == 400
    assert "仓库文件夹" in resp.json()["detail"]


# ===== 同名 txt 提示词（2026-11-16）：只在同一批内配对 =====

def test_导入服务_sidecar提示词优先且内嵌值保留(db, store, tmp_path):
    result = asset_import.import_media(
        str(tmp_path), "r1", "a.png",
        io.BytesIO(_png_bytes({"parameters": "1girl\nSteps: 20, Sampler: Euler, CFG scale: 4, Seed: 1"})),
        sidecar_prompt="侧车提示词, 1girl",
    )
    item = result["item"]
    assert result["promptFromSidecar"] is True
    assert item["prompt"] == "侧车提示词, 1girl"
    gen = item["sourceMeta"]["generation"]
    assert gen["embeddedPrompt"] == "1girl"
    # txt 随图存档（UTF-8 归一）
    assert (tmp_path / "r1" / "pictures" / "a.txt").read_text(encoding="utf-8") == "侧车提示词, 1girl"


def test_gbk提示词文件可读():
    assert asset_import.read_prompt_sidecar(io.BytesIO("中文提示词".encode("gbk"))) == "中文提示词"
    assert asset_import.read_prompt_sidecar(io.BytesIO("\ufeff带BOM".encode("utf-8"))) == "带BOM"


def test_导入路由_同名txt作提示词并随图存档(db, store, enqueued, tmp_path, monkeypatch):
    monkeypatch.setattr(repo_meta, "output_dir_from_state", lambda: str(tmp_path))
    png = _png_bytes({"parameters": "embedded prompt\nSteps: 20, Sampler: Euler, CFG scale: 4, Seed: 1"})
    client = _route_client()
    resp = client.post(
        "/api/rag/assets/import",
        data={"repo_id": "r1", "output_dir": str(tmp_path)},
        files=[("files", ("0001.png", png, "image/png")),
               ("files", ("0001.txt", "侧车提示词, 1girl".encode("utf-8"), "text/plain"))],
    )
    body = resp.json()
    assert body["errors"] == []
    assert body["promptSidecars"] == 1
    assert body["sidecarMisses"] == 0
    item = body["items"][0]["item"]
    assert item["prompt"] == "侧车提示词, 1girl"
    assert item["sourceMeta"]["generation"]["embeddedPrompt"] == "embedded prompt"
    assert (tmp_path / "r1" / "pictures" / "0001.txt").read_text(encoding="utf-8") == "侧车提示词, 1girl"


def test_导入路由_重名两批txt不会串到前一批(db, store, enqueued, tmp_path, monkeypatch):
    monkeypatch.setattr(repo_meta, "output_dir_from_state", lambda: str(tmp_path))
    client = _route_client()
    first = client.post(
        "/api/rag/assets/import",
        data={"repo_id": "r1", "output_dir": str(tmp_path)},
        files=[("files", ("0001.png",
                          _png_bytes({"parameters": "第一批提示词\nSteps: 20, Sampler: Euler, CFG scale: 4, Seed: 1"}),
                          "image/png"))],
    ).json()
    first_item = first["items"][0]["item"]
    assert first["promptSidecars"] == 0

    second = client.post(
        "/api/rag/assets/import",
        data={"repo_id": "r1", "output_dir": str(tmp_path)},
        files=[("files", ("0001.png",
                          _png_bytes({"parameters": "second embedded\nSteps: 20, Sampler: Euler, CFG scale: 4, Seed: 2"}),
                          "image/png")),
               ("files", ("0001.txt", "第二批提示词".encode("utf-8"), "text/plain"))],
    ).json()
    second_item = second["items"][0]["item"]
    assert second["promptSidecars"] == 1
    assert second_item["prompt"] == "第二批提示词"
    # 第一批记录逐字不变（txt 不按磁盘同名回贴）
    assert asset_store.get_row(first_item["id"])["prompt"] == "第一批提示词"
    # 落盘：图重名改成 0001_2.png，txt 跟着改成 0001_2.txt，旧 txt 没有被覆盖
    names = sorted(p.name for p in (tmp_path / "r1" / "pictures").iterdir())
    assert names == ["0001.png", "0001_2.png", "0001_2.txt"]


def test_导入路由_没配到图的txt被忽略(db, store, enqueued, tmp_path, monkeypatch):
    monkeypatch.setattr(repo_meta, "output_dir_from_state", lambda: str(tmp_path))
    png = _png_bytes({"parameters": "1girl\nSteps: 20, Sampler: Euler, CFG scale: 4, Seed: 1"})
    client = _route_client()
    body = client.post(
        "/api/rag/assets/import",
        data={"repo_id": "r1", "output_dir": str(tmp_path)},
        files=[("files", ("a.png", png, "image/png")),
               ("files", ("other.txt", "没有同名图".encode("utf-8"), "text/plain"))],
    ).json()
    assert body["errors"] == []
    assert body["promptSidecars"] == 0
    assert body["sidecarMisses"] == 1
    assert body["items"][0]["item"]["prompt"] == "1girl"


# ===== 服务端归组（2026-11-16）：客户端超时/断开也不留「文件在、没进组」半状态 =====

def test_导入路由_group_id由服务端直接归组(db, store, enqueued, tmp_path, monkeypatch):
    monkeypatch.setattr(repo_meta, "output_dir_from_state", lambda: str(tmp_path))
    group = asset_library.create_group("训练集")["group"]
    png = _png_bytes({"parameters": "1girl\nSteps: 20, Sampler: Euler, CFG scale: 4, Seed: 1"})
    client = _route_client()
    body = client.post(
        "/api/rag/assets/import",
        data={"repo_id": "r1", "output_dir": str(tmp_path), "group_id": group["id"]},
        files=[("files", ("0001.png", png, "image/png"))],
    ).json()
    assert body["errors"] == []
    assert body["grouped"] == 1
    # 组里 1 张；仓库文件夹的「未归组」口径不含它（移动语义）
    counts = {g["id"]: g["count"] for g in asset_store.list_groups()}
    assert counts[group["id"]] == 1
    assert asset_store.folder_summaries(["r1"])["r1"]["count"] == 0


def test_导入路由_group_id不存在时先404且不落文件(db, store, tmp_path, monkeypatch):
    monkeypatch.setattr(repo_meta, "output_dir_from_state", lambda: str(tmp_path))
    client = _route_client()
    resp = client.post(
        "/api/rag/assets/import",
        data={"repo_id": "r1", "output_dir": str(tmp_path), "group_id": "grp-missing"},
        files=[("files", ("0001.png", _png_bytes({}), "image/png"))],
    )
    assert resp.status_code == 404
    assert "组不存在" in resp.json()["detail"]
    assert not (tmp_path / "r1" / "pictures").exists()


# ===== 同字节去重（2026-11-16）：重拖整个文件夹只补缺的图 =====

def test_导入路由_重复投放只补缺图且重复项照样归组(db, store, enqueued, tmp_path, monkeypatch):
    monkeypatch.setattr(repo_meta, "output_dir_from_state", lambda: str(tmp_path))
    client = _route_client()
    png_a = _png_bytes({"parameters": "A\nSteps: 20, Sampler: Euler, CFG scale: 4, Seed: 1"})
    png_b = _png_bytes({"parameters": "B\nSteps: 20, Sampler: Euler, CFG scale: 4, Seed: 2"})
    png_c = _png_bytes({"parameters": "C\nSteps: 20, Sampler: Euler, CFG scale: 4, Seed: 3"})
    first = client.post(
        "/api/rag/assets/import",
        data={"repo_id": "r1", "output_dir": str(tmp_path)},
        files=[("files", ("a.png", png_a, "image/png")),
               ("files", ("b.png", png_b, "image/png"))],
    ).json()
    group = asset_library.create_group("训练集")["group"]
    second = client.post(
        "/api/rag/assets/import",
        data={"repo_id": "r1", "output_dir": str(tmp_path), "group_id": group["id"]},
        files=[("files", ("a.png", png_a, "image/png")),
               ("files", ("b.png", png_b, "image/png")),
               ("files", ("c.png", png_c, "image/png"))],
    ).json()
    assert second["errors"] == []
    assert second["duplicates"] == 2
    assert [it["duplicate"] for it in second["items"]] == [True, True, False]
    # 重复项复用原记录 id，新图用新 id；三项都归入目标组
    assert {it["item"]["id"] for it in second["items"][:2]} == {
        it["item"]["id"] for it in first["items"]}
    assert second["items"][2]["item"]["id"] not in {
        it["item"]["id"] for it in first["items"]}
    assert second["grouped"] == 3
    # 磁盘上只有 3 个文件，没有 _2 副本
    names = sorted(p.name for p in (tmp_path / "r1" / "pictures").iterdir())
    assert names == ["a.png", "b.png", "c.png"]
    # 重复项不重复排队索引：第二次只排 c.png
    assert [r["prompt"] for r in enqueued[-1][1]] == ["C"]


def test_导入路由_重拖回收站内的图_回执恢复数并补索引(db, store, enqueued, tmp_path, monkeypatch):
    monkeypatch.setattr(repo_meta, "output_dir_from_state", lambda: str(tmp_path))
    client = _route_client()
    png = _png_bytes({"parameters": "A\nSteps: 20, Sampler: Euler, CFG scale: 4, Seed: 1"})
    first = client.post(
        "/api/rag/assets/import",
        data={"repo_id": "r1", "output_dir": str(tmp_path)},
        files=[("files", ("a.png", png, "image/png"))],
    ).json()
    doc_id = first["items"][0]["item"]["id"]
    asset_store.soft_delete(doc_id)
    second = client.post(
        "/api/rag/assets/import",
        data={"repo_id": "r1", "output_dir": str(tmp_path)},
        files=[("files", ("a.png", png, "image/png"))],
    ).json()
    assert second["errors"] == []
    assert second["duplicates"] == 1
    assert second["revived"] == 1
    assert asset_store.get_row(doc_id)["deleted_at"] is None
    # 复活要补回向量：队列里若只排 a.png 一条，且带 replace（旧向量先删）
    assert [r["prompt"] for r in enqueued[-1][1]] == ["A"]
    assert enqueued[-1][1][0]["replace"] is True


def test_导入路由_异名同字节各自入库且重拖幂等(db, store, enqueued, tmp_path, monkeypatch):
    """训练集缺图事故（0827/0824 字节相同、提示词不同）：异名同字节要各自入库；
    再次拖入同一文件夹时两份都跳过，不堆副本。"""
    monkeypatch.setattr(repo_meta, "output_dir_from_state", lambda: str(tmp_path))
    client = _route_client()
    png_0824 = _png_bytes({"parameters": "A\nSteps: 20, Sampler: Euler, CFG scale: 4, Seed: 1"})
    # 字节完全相同的另一张：只有文件名与提示词不同（真实训练集里 0827 ≡ 0824）
    first = client.post(
        "/api/rag/assets/import",
        data={"repo_id": "r1", "output_dir": str(tmp_path)},
        files=[("files", ("0824.png", png_0824, "image/png")),
               ("files", ("0824.txt", "hair over one eye".encode(), "text/plain")),
               ("files", ("0827.png", png_0824, "image/png")),
               ("files", ("0827.txt", "leaf wreath".encode(), "text/plain"))],
    ).json()
    assert first["errors"] == []
    assert first["duplicates"] == 0
    assert [it["duplicate"] for it in first["items"]] == [False, False]
    prompts = sorted(it["item"]["prompt"] for it in first["items"])
    assert prompts == ["hair over one eye", "leaf wreath"]
    base = tmp_path / "r1" / "pictures"
    assert sorted(p.name for p in base.iterdir()) == [
        "0824.png", "0824.txt", "0827.png", "0827.txt"]
    # 重拖同一文件夹：两份都按同名同字节跳过（幂等）
    second = client.post(
        "/api/rag/assets/import",
        data={"repo_id": "r1", "output_dir": str(tmp_path)},
        files=[("files", ("0824.png", png_0824, "image/png")),
               ("files", ("0827.png", png_0824, "image/png"))],
    ).json()
    assert second["duplicates"] == 2
    assert [it["duplicate"] for it in second["items"]] == [True, True]
    assert sorted(p.name for p in base.iterdir()) == [
        "0824.png", "0824.txt", "0827.png", "0827.txt"]


# ===== 同名冲突策略（2026-11-16 用户定案）：内容相同静默跳过，同名不同内容由用户四选一 =====

def _prompt_png(prompt: str, seed: int = 1) -> bytes:
    return _png_bytes({"parameters": f"{prompt}\nSteps: 20, Sampler: Euler, CFG scale: 4, Seed: {seed}"})


def test_ask策略_同名不同内容不落盘且不动库内记录(db, store, tmp_path):
    first = asset_import.import_media(
        str(tmp_path), "r1", "same.png", io.BytesIO(_prompt_png("first", 1)),
        sidecar_prompt="首次提示词")
    result = asset_import.import_media(
        str(tmp_path), "r1", "same.png", io.BytesIO(_prompt_png("second", 2)),
        session=asset_import.ImportSession(), on_conflict="ask")
    assert result["conflict"] is True
    assert result["existingName"] == "same.png"
    assert "item" not in result and "index" not in result
    # 一个文件都没多：库里同名文件与记录逐字未动
    names = sorted(p.name for p in (tmp_path / "r1" / "pictures").iterdir())
    assert names == ["same.png", "same.txt"]
    assert (tmp_path / "r1" / "pictures" / "same.txt").read_text(encoding="utf-8") == "首次提示词"
    row = asset_store.get_row(first["item"]["id"])
    assert row["prompt"] == "首次提示词"


def test_overwrite策略_原位替换并刷新提示词与向量标记(db, store, tmp_path):
    first = asset_import.import_media(
        str(tmp_path), "r1", "same.png", io.BytesIO(_prompt_png("old", 1)),
        sidecar_prompt="旧提示词")
    second_bytes = _prompt_png("new", 2)
    second = asset_import.import_media(
        str(tmp_path), "r1", "same.png", io.BytesIO(second_bytes),
        sidecar_prompt="新提示词", session=asset_import.ImportSession(),
        on_conflict="overwrite")
    assert second["duplicate"] is False
    assert second["promptFromSidecar"] is True
    # 同一路径原位替换：没有 _2 副本；txt 也原位刷新
    names = sorted(p.name for p in (tmp_path / "r1" / "pictures").iterdir())
    assert names == ["same.png", "same.txt"]
    assert (tmp_path / "r1" / "pictures" / "same.png").read_bytes() == second_bytes
    assert (tmp_path / "r1" / "pictures" / "same.txt").read_text(encoding="utf-8") == "新提示词"
    # 同 id 复用、提示词已刷新；旧向量需要先删再写
    assert second["item"]["id"] == first["item"]["id"]
    assert asset_store.get_row(first["item"]["id"])["prompt"] == "新提示词"
    assert second["index"]["replace"] is True


def test_overwrite策略_新图无提示词时清掉旧txt(db, store, tmp_path):
    first = asset_import.import_media(
        str(tmp_path), "r1", "same.png", io.BytesIO(_prompt_png("old", 1)),
        sidecar_prompt="旧提示词")
    asset_import.import_media(
        str(tmp_path), "r1", "same.png", io.BytesIO(_png_bytes({})),
        session=asset_import.ImportSession(), on_conflict="overwrite")
    # 覆盖以这次拖入的文件夹为准：新图没有提示词 ⇒ 旧 txt 与记录里的旧提示词都清掉
    assert not (tmp_path / "r1" / "pictures" / "same.txt").exists()
    row = asset_store.get_row(first["item"]["id"])
    assert row["prompt"] == ""


def test_ask策略_同批同名不同内容直接改名不弹冲突(db, store, tmp_path):
    session = asset_import.ImportSession()
    first = asset_import.import_media(
        str(tmp_path), "r1", "a.png", io.BytesIO(_prompt_png("first", 1)),
        session=session, on_conflict="ask")
    second = asset_import.import_media(
        str(tmp_path), "r1", "a.png", io.BytesIO(_prompt_png("second", 2)),
        session=session, on_conflict="ask")
    assert "conflict" not in first and "conflict" not in second
    names = sorted(p.name for p in (tmp_path / "r1" / "pictures").iterdir())
    assert names == ["a.png", "a_2.png"]


def test_index_generations_覆盖条目先删旧向量再写(store):
    record = {
        "prompt": "新提示词", "image_url": "/v/p.png", "created_at": 1,
        "media_type": "image", "source": "import", "source_meta": "{}",
        "replace": True,
    }
    old_id = rag_store.generation_doc_id("r1", "/v/p.png")
    store.docs[old_id] = {"content": "旧提示词", "metadata": {}}
    assert rag_store.index_generations("r1", EmbedConfig(), [record]) == 1
    assert store.deleted == [[old_id]]
    assert store.docs[old_id]["content"] == "新提示词"
    # 普通条目（replace 缺省）不删旧向量：批量补索引不影响既有记录
    assert rag_store.index_generations(
        "r1", EmbedConfig(), [{**record, "replace": False}]) == 1
    assert store.deleted == [[old_id]]


def test_导入路由_ask策略回执冲突且不归组(db, store, enqueued, tmp_path, monkeypatch):
    monkeypatch.setattr(repo_meta, "output_dir_from_state", lambda: str(tmp_path))
    group = asset_library.create_group("训练集")["group"]
    first_bytes = _prompt_png("first", 1)
    asset_import.import_media(
        str(tmp_path), "r1", "a.png", io.BytesIO(first_bytes), sidecar_prompt="旧提示词")
    client = _route_client()
    body = client.post(
        "/api/rag/assets/import",
        data={"repo_id": "r1", "output_dir": str(tmp_path),
              "group_id": group["id"], "on_conflict": "ask"},
        files=[("files", ("a.png", _prompt_png("second", 2), "image/png")),
               ("files", ("a.txt", "新提示词".encode("utf-8"), "text/plain"))],
    ).json()
    assert body["items"] == []
    assert body["conflicts"] == [{"name": "a.png", "existingName": "a.png"}]
    assert body["grouped"] == 0
    # 冲突图的 txt 不算「没配到图」；也没有索引要补
    assert body["sidecarMisses"] == 0
    assert enqueued[-1][1] == []
    # 磁盘与组计数都没变
    names = sorted(p.name for p in (tmp_path / "r1" / "pictures").iterdir())
    assert names == ["a.png", "a.txt"]
    assert (tmp_path / "r1" / "pictures" / "a.png").read_bytes() == first_bytes
    # 种子图仍在仓库未归组（冲突没有新增也没有挪动任何记录）
    assert asset_store.folder_summaries(["r1"])["r1"]["count"] == 1


def test_导入路由_overwrite策略原位覆盖并刷新记录(db, store, enqueued, tmp_path, monkeypatch):
    monkeypatch.setattr(repo_meta, "output_dir_from_state", lambda: str(tmp_path))
    client = _route_client()
    first = client.post(
        "/api/rag/assets/import",
        data={"repo_id": "r1", "output_dir": str(tmp_path)},
        files=[("files", ("a.png", _prompt_png("old", 1), "image/png")),
               ("files", ("a.txt", "旧提示词".encode("utf-8"), "text/plain"))],
    ).json()
    new_bytes = _prompt_png("new", 2)
    second = client.post(
        "/api/rag/assets/import",
        data={"repo_id": "r1", "output_dir": str(tmp_path), "on_conflict": "overwrite"},
        files=[("files", ("a.png", new_bytes, "image/png")),
               ("files", ("a.txt", "新提示词".encode("utf-8"), "text/plain"))],
    ).json()
    item = second["items"][0]["item"]
    assert second["items"][0]["duplicate"] is False
    assert item["id"] == first["items"][0]["item"]["id"]
    assert item["prompt"] == "新提示词"
    assert sorted(p.name for p in (tmp_path / "r1" / "pictures").iterdir()) == ["a.png", "a.txt"]
    assert (tmp_path / "r1" / "pictures" / "a.png").read_bytes() == new_bytes
    assert (tmp_path / "r1" / "pictures" / "a.txt").read_text(encoding="utf-8") == "新提示词"
    assert enqueued[-1][1][0]["replace"] is True


def test_导入路由_非法冲突策略400(db, store, tmp_path, monkeypatch):
    monkeypatch.setattr(repo_meta, "output_dir_from_state", lambda: str(tmp_path))
    client = _route_client()
    resp = client.post(
        "/api/rag/assets/import",
        data={"repo_id": "r1", "output_dir": str(tmp_path), "on_conflict": "bogus"},
        files=[("files", ("a.png", _png_bytes({}), "image/png"))],
    )
    assert resp.status_code == 400
    assert "on_conflict" in resp.json()["detail"]
