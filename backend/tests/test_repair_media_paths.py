"""「少一层 media 类型目录」历史记录的路径校正（2026-11-29）。

用户实锤：错误导入留下的记录把 `image_url` 写成 `<作品>/<name>.png`，真实文件在
`<作品>/pictures/<name>.png`。这类记录两头不一致——

- `local_path_of()` 带类型目录回退 ⇒ 判「文件还在」⇒ 清理裂图一条不删（**点了没反应**）；
- `local-view` 端点按记录里的原路径直读 ⇒ 404 ⇒ 列表**满屏裂图**。

本例锁的是治本修法：把记录校正到真实路径，两端口径重新对齐。
"""
from __future__ import annotations

from app.services import asset_store, rag_store, view_urls


def _put(row: dict) -> None:
    asset_store.upsert_asset(row)


def _local_view(path) -> str:
    return view_urls.local_view(str(path))


def test_陈旧路径被校正到类型子目录(tmp_path, monkeypatch):
    """核心回归：记录少一层 pictures ⇒ 校正后指向真实文件，且 id 按新 URL 重算。"""
    work = tmp_path / "作品甲"
    pictures = work / "pictures"
    pictures.mkdir(parents=True)
    real = pictures / "a.png"
    real.write_bytes(b"png")

    old_url = _local_view(work / "a.png")          # 少一层：真实文件不在这里
    doc_id = rag_store.generation_doc_id("repo-a", old_url)
    _put({"id": doc_id, "repo_id": "repo-a", "image_url": old_url,
          "prompt": "提示词", "tags": ["tagx"], "created_at": 5})

    # 前置：原路径确实不可用（这是裂图的直接原因）
    assert not (work / "a.png").is_file()
    # 且清理侧因为回退命中而判「文件还在」⇒ 一条不删（这就是「点清理没反应」）
    assert rag_store.stale_media_path(old_url) == real

    r = rag_store.repair_stale_media_paths(["repo-a"], None)
    assert r["repaired"] == 1 and r["skipped"] == 0

    expected_url = _local_view(real)
    expected_id = rag_store.generation_doc_id("repo-a", expected_url)
    row = asset_store.get_row(expected_id)
    assert row is not None, "记录应已迁到按新 URL 算出的 id"
    assert row["image_url"] == expected_url
    # 旧 id 必须消失，否则同一条资产会有两份记录
    assert asset_store.get_row(doc_id) is None
    # 元数据不丢：提示词/标签/创建时间原样带过来
    assert row["prompt"] == "提示词"
    assert row["created_at"] == 5
    # 标签行跟着迁移（否则标签搜索会漏掉这张图）
    from app.db import get_connection
    conn = get_connection()
    try:
        new_tags = [r["tag"] for r in conn.execute(
            "select tag from asset_tags where asset_id = ?", (expected_id,))]
        old_tags = [r["tag"] for r in conn.execute(
            "select tag from asset_tags where asset_id = ?", (doc_id,))]
    finally:
        conn.close()
    assert new_tags == ["tagx"]
    assert old_tags == []
    # 新 URL 必须真的能落到文件上（前端 local-view 才取得到）
    assert rag_store.local_path_of(expected_url).is_file()


def test_正常记录原样不动(tmp_path):
    """零回归锁：路径本来就对的记录不该被误改（也不该被当成陈旧）。"""
    pictures = tmp_path / "作品乙" / "pictures"
    pictures.mkdir(parents=True)
    real = pictures / "ok.png"
    real.write_bytes(b"png")
    url = _local_view(real)
    doc_id = rag_store.generation_doc_id("repo-b", url)
    _put({"id": doc_id, "repo_id": "repo-b", "image_url": url, "prompt": "p", "created_at": 1})

    assert rag_store.stale_media_path(url) is None
    r = rag_store.repair_stale_media_paths(["repo-b"], None)
    assert r["repaired"] == 0
    assert asset_store.get_row(doc_id) is not None


def test_确实丢失的记录不被当成路径写歪(tmp_path):
    """防误判：文件真没了（父目录在、pictures 下也没有）⇒ 不归「可校正」，留给清理裂图判定。"""
    work = tmp_path / "作品丙"
    (work / "pictures").mkdir(parents=True)
    url = _local_view(work / "gone.png")
    _put({"id": rag_store.generation_doc_id("repo-c", url), "repo_id": "repo-c",
          "image_url": url, "prompt": "p", "created_at": 1})

    assert rag_store.stale_media_path(url) is None
    assert rag_store.repair_stale_media_paths(["repo-c"], None)["repaired"] == 0


def test_dry_run_只判定不落库(tmp_path):
    """前端「先给我看会改哪些」：dry_run 不得写库。"""
    pictures = tmp_path / "作品丁" / "pictures"
    pictures.mkdir(parents=True)
    (pictures / "d.png").write_bytes(b"png")
    old_url = _local_view(tmp_path / "作品丁" / "d.png")
    doc_id = rag_store.generation_doc_id("repo-d", old_url)
    _put({"id": doc_id, "repo_id": "repo-d", "image_url": old_url, "prompt": "p", "created_at": 1})

    r = rag_store.repair_stale_media_paths(["repo-d"], None, dry_run=True)
    assert r["repaired"] == 1
    row = asset_store.get_row(doc_id)
    assert row is not None and row["image_url"] == old_url, "dry_run 不得改库"


def test_新路径已被占用则不制造重复记录(tmp_path):
    """同一文件已有正确记录时，旧记录只跳过、不硬改 id（否则两条记录指向同一文件）。"""
    work = tmp_path / "作品戊"
    pictures = work / "pictures"
    pictures.mkdir(parents=True)
    real = pictures / "e.png"
    real.write_bytes(b"png")

    good_url = _local_view(real)
    good_id = rag_store.generation_doc_id("repo-e", good_url)
    _put({"id": good_id, "repo_id": "repo-e", "image_url": good_url, "prompt": "good", "created_at": 2})

    old_url = _local_view(work / "e.png")
    _put({"id": rag_store.generation_doc_id("repo-e", old_url), "repo_id": "repo-e",
          "image_url": old_url, "prompt": "old", "created_at": 1})

    r = rag_store.repair_stale_media_paths(["repo-e"], None)
    assert r["skipped"] == 1 and r["repaired"] == 0
    assert asset_store.get_row(good_id)["prompt"] == "good"
    # 全库仍然只有两条记录，没有因为 id 冲突丢掉或复制任何一条
    assert asset_store.count_assets(["repo-e"]) == 2


def test_绝对回环URL被归一为根相对(tmp_path):
    """历史落盘带 origin 的记录在校正时收敛成根相对（view_urls 同一条教义）。"""
    pictures = tmp_path / "作品己" / "pictures"
    pictures.mkdir(parents=True)
    (pictures / "f.png").write_bytes(b"png")

    rel_old = _local_view(tmp_path / "作品己" / "f.png")
    abs_url = "http://127.0.0.1:8010" + rel_old
    _put({"id": rag_store.generation_doc_id("repo-f", abs_url), "repo_id": "repo-f",
          "image_url": abs_url, "prompt": "p", "created_at": 1})

    rag_store.repair_stale_media_paths(["repo-f"], None)
    rows = [r for r in asset_store.iter_export_rows() if r["repo_id"] == "repo-f"]
    assert len(rows) == 1
    assert rows[0]["image_url"].startswith("/api/comfyui/local-view?"), rows[0]["image_url"]
