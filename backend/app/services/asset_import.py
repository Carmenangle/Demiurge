"""资产库导入：把用户拖入/选中的图片·视频落盘到作品目录，并提取内嵌元信息。

与生成链的区别只在「文件从哪来」：落盘位置（`<作品>/pictures|videos`）、
资产记录形状、缩略图、列表读路径都与生成产物共用同一套（asset_store + rag_store）。
元信息解析规则单点属主在 `media_metadata`，本模块只做「解析结果 → 记录字段」的映射：

- prompt / negativePrompt → 记录 prompt（负面提示词与生成参数进 `source_meta.generation`）
- model → model_name；loraNames → lora_names（与生成链同字段，详情面板直接显示）
- 其余参数（steps/sampler/cfg/seed/fps/duration…）→ `source_meta.generation.params`

同名 `.txt` 提示词（2026-11-16）：配对由路由层在**同一批导入内**按文件名完成，本模块只收
`sidecar_prompt` 文本——txt 非空时作提示词（优先于内嵌元信息，内嵌值留在
`generation.embeddedPrompt`），并随图存一份同名 txt（图被改名成 `x_2` 时 txt 也存成 `x_2.txt`）。
⛔ 禁止按磁盘扫描找 txt：那样后一批的 `0001.txt` 会套到前一批的 `0001.png` 上。

重拖更新（2026-11-20 用户定案）：同名同字节命中已有记录时，txt 非空且与主表 prompt 不同
⇒ **仅更新提示词**（写列 + 建一版快照可切回 + 标待补索引 + 磁盘 txt 原位重写），图文件、
缩略图、标签、描述一律不动；txt 相同/缺失/为空 ⇒ 仍静默跳过（幂等，不建版不重嵌）。
⛔ 匹配键保持「同名 + 同字节」：异名同字节不触发更新（0827/0824 定案），否则 0824 的新 txt
会刷到 0827 上。⛔ 比较对象是主表 prompt 列（真源）不是磁盘 txt（版本切回后副本会滞后）。

入库顺序：先 `asset_store.upsert_asset`（主表是真源，列表读它），路由层再把这批的
`index` 字段整批交给 `rag_store.index_generations` 补向量（批量嵌入；失败不影响导入成功）。

去重（2026-11-16）：**同名同字节不再重复落盘**——先写临时文件并算 sha1，目标目录里已有
**同名**且内容相同的文件就复用那条文件和记录（重拖整个训练集文件夹时只补缺的图，不会
堆出 `_2` 副本）。⛔ 异名同字节≠重复：源训练集里存在「同图不同号」（0827 与 0824 字节相同、
提示词各不同），按字节一律吞掉会丢一张，所以异名同字节照常导入、各自保留（2026-11-16 用户
报障「0827/1497 遗漏」后定的口径）。
回收站（2026-11-16 用户报障「删了再重导却没回来」）：**显式重导入＝显式恢复**——
同路径命中回收站记录时清 `deleted_at` 让记录回到可见区，向量交给后台队列按原字段补回；
文件被删而记录还在回收站时，重导落盘后同样复活该记录（此前 upsert 保留 deleted_at，
出现「盘上有图、列表里却在回收站」的半状态）。

同名冲突（2026-11-16 用户定案）：**同名同内容静默跳过**（同一张图）；
只有「文件名相同、内容不同」才走 `on_conflict` 策略——
`ask` 返回冲突交给前端弹窗（跳过／覆盖／另存副本／取消），`overwrite` 原位替换，
`rename` 追加 `_2/_3`（旧行为）。同一次请求内自己刚写入的同名文件不算冲突，直接改名。
覆盖是用户显式选择：文件、主表记录、同名 txt、缩略图、向量都按这次拖入的为准
（提示词取新 txt／新内嵌值，旧 txt 在新图没有提示词时删除）。
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path
from typing import BinaryIO

from app.services import (
    asset_store,
    image_store,
    media_metadata,
    pathnames,
    rag_store,
    repo_meta,
    thumbnail_store,
    view_urls,
)

_CHUNK = 1024 * 1024
_SIDECAR_LIMIT = 1024 * 1024


def read_prompt_sidecar(fileobj: BinaryIO, limit: int = _SIDECAR_LIMIT) -> str:
    """同名 .txt 提示词 → 文本（UTF-8 优先、GBK 兜底；坏字节替换不抛，绝不拖垮整批导入）。"""
    data = fileobj.read(limit)
    for encoding in ("utf-8-sig", "gbk"):
        try:
            return data.decode(encoding).strip()
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace").strip()


def _unique_dest(base: Path, stem: str, suffix: str) -> Path:
    """保留原文件名的落盘路径；重名时追加 _2/_3…，不覆盖已有文件。"""
    candidate = base / f"{stem}{suffix}"
    if not candidate.exists():
        return candidate
    for index in range(2, 1000):
        candidate = base / f"{stem}_{index}{suffix}"
        if not candidate.exists():
            return candidate
    return base / f"{stem}_{os.urandom(4).hex()}{suffix}"


def _write_stream(fileobj: BinaryIO, dest: Path) -> tuple[int, str]:
    """流式落盘（视频可能数百 MB，不整块读内存），返回 (字节数, sha1)。"""
    digest = hashlib.sha1()
    size = 0
    with open(dest, "wb") as out:
        while True:
            chunk = fileobj.read(_CHUNK)
            if not chunk:
                break
            digest.update(chunk)
            out.write(chunk)
            size += len(chunk)
    return size, digest.hexdigest()


def _file_sha1(path: Path) -> str:
    digest = hashlib.sha1()
    with open(path, "rb") as src:
        while True:
            chunk = src.read(_CHUNK)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


class ImportSession:
    """一次导入请求的共享上下文：仓库根只解析一次 + 已有媒体索引（同字节去重）。

    `repo_folder` 每次调用都要读 user_state 再写 `_repo.json`（实测 ~12ms/张）；
    2000 张的整目录导入若按文件重复解析，白烧 20 多秒。去重索引按文件大小分桶，
    同尺寸才读 sha1——2000 张的目录只 stat 一遍，哈希开销可忽略。
    只索引媒体文件（txt 侧车不参与去重）。
    """

    def __init__(self) -> None:
        self._roots: dict[tuple[str, str], Path] = {}
        self._dirs: dict[str, dict[int, list[Path]]] = {}
        # 本请求亲手写下的路径：同批出现「同名不同内容」时不算与库内文件冲突，直接改名
        self._written: set[str] = set()

    def root(self, output_dir: str, repo_id: str) -> Path:
        key = (output_dir, repo_id)
        root = self._roots.get(key)
        if root is None:
            root = repo_meta.repo_folder(output_dir, repo_id)
            self._roots[key] = root
        return root

    def _bucket(self, base: Path) -> dict[int, list[Path]]:
        key = str(base)
        bucket = self._dirs.get(key)
        if bucket is None:
            bucket = {}
            try:
                # os.scandir：Windows 上 is_file()/stat() 直接用 FindFirstFile 缓存，
                # 2791 媒体 / 5583 条目的 pictures/ 扫一遍：pathlib 冷 4.8s、热 1.0s → 29/36ms。
                with os.scandir(base) as entries:
                    for entry in entries:
                        try:
                            if entry.name.startswith("."):
                                continue
                            # 先按扩展名筛，txt/.thumbs 不进 stat；media_kind 不支持时返回空串（判 falsy）
                            if not media_metadata.media_kind(os.path.splitext(entry.name)[1].lower()):
                                continue
                            if not entry.is_file():
                                continue
                            bucket.setdefault(entry.stat().st_size, []).append(Path(entry.path))
                        except OSError:
                            continue
            except FileNotFoundError:
                pass
            self._dirs[key] = bucket
        return bucket

    def match(self, base: Path, size: int, digest: str) -> Path | None:
        for path in self._bucket(base).get(size, []):
            try:
                if _file_sha1(path) == digest:
                    return path
            except OSError:
                continue
        return None

    def register(self, base: Path, path: Path, size: int, digest: str) -> None:
        self._bucket(base).setdefault(size, []).append(path)
        self._written.add(str(path))

    def written_this_request(self, path: Path) -> bool:
        return str(path) in self._written


def _refresh_duplicate_prompt(hit: Path, row: dict, sidecar_prompt: str) -> tuple[dict, bool]:
    """同名同字节命中已有记录时的 txt 支路（2026-11-20 用户定案：图一致、txt 不一致＝仅更新提示词）。

    txt 非空且与主表 prompt 不同 ⇒ 写列 + 建版 + 标待补（asset_store.update_prompt），
    磁盘同名 txt 原位重写（图名没变）；图文件/缩略图/标签/描述不动。相同/空 txt ⇒ 不动。
    ⛔ 比较对象是主表 prompt 列（真源）不是磁盘 txt：版本切回后磁盘副本会滞后。
    返回 (最新行, 是否真的更新了)。
    """
    sidecar = (sidecar_prompt or "").strip()
    if not sidecar or not asset_store.update_prompt(str(row["id"]), sidecar):
        return row, False
    (hit.parent / f"{hit.stem}.txt").write_text(sidecar, encoding="utf-8")
    return asset_store.get_row(str(row["id"])) or row, True


def import_media(
    output_dir: str,
    repo_id: str,
    filename: str,
    fileobj: BinaryIO,
    *,
    sidecar_prompt: str = "",
    session: ImportSession | None = None,
    on_conflict: str = "rename",
) -> dict:
    """导入单个媒体文件 → {item, duplicate, revived, promptFromSidecar}。

    文件类型不支持抛 ValueError（路由层转 400，其余文件照常导入）。
    `sidecar_prompt` 是同批里与它同名的 txt 内容（由路由配对），非空时作提示词。
    `session` 是同一请求内共享的上下文（仓库根缓存 + 去重索引）；缺省时自建。
    语义索引不在这里交字段副本：主表行写完即置 `indexed_at=0`（待补），由
    asset_index_queue 按主表游标补齐——副本与真源劈叉过（2026-11-17）。
    同字节文件已存在 ⇒ `duplicate=True`，复用原记录/原文件，不再落一份副本。
    `on_conflict` 只在「同名、内容不同」时生效：`ask` 返回 `{conflict: True}` 不落盘；
    `overwrite` 原位替换（文件/记录/txt/缩略图/向量，见模块 docstring）；`rename` 追加 `_2`。
    """
    if not output_dir:
        raise ValueError("未配置「仓库文件夹」")
    name = Path(filename or "").name
    suffix = Path(name).suffix.lower()
    kind = media_metadata.media_kind(suffix)
    if not kind:
        raise ValueError(f"不支持的文件类型：{suffix or '（无扩展名）'}")

    policy = on_conflict if on_conflict in ("ask", "overwrite", "rename") else "rename"
    index = session if session is not None else ImportSession()
    root = index.root(output_dir, repo_id)
    base = image_store.media_dir(root, kind)
    tmp = base / f".import-{os.urandom(6).hex()}.tmp"
    overwritten = False
    stem = pathnames.safe_dir(Path(name).stem, fallback="import")[:80]
    candidate = base / f"{stem}{suffix}"
    try:
        byte_size, digest = _write_stream(fileobj, tmp)
        hit = index.match(base, byte_size, digest)
        # **同名同字节**才算重复：源训练集里本来就有「同图不同号」（0827 与 0824 字节相同、
        # 提示词各不同），按字节一律吞掉会丢一张。match 可能先命中别的名字，所以同名文件
        # 存在且字节一致时优先认它；异名同字节照常导入、各自保留。
        if hit is not None and hit.name != name and candidate.exists():
            try:
                if _file_sha1(candidate) == digest:
                    hit = candidate
            except OSError:
                pass
        if hit is not None and hit.name == name:
            hit_url = view_urls.local_view(str(hit))
            hit_row = asset_store.get_row(rag_store.generation_doc_id(repo_id, hit_url))
            if hit_row is not None and hit_row.get("deleted_at") is None:
                # 图同字节：txt 非空且不同 ⇒ 仅更新提示词；否则静默跳过（不重复落盘）
                tmp.unlink()
                row, prompt_updated = _refresh_duplicate_prompt(hit, hit_row, sidecar_prompt)
                return {
                    "item": asset_store._row_to_item(row),
                    "duplicate": True,
                    "revived": False,
                    "promptFromSidecar": False,
                    "promptUpdated": prompt_updated,
                }
            if hit_row is not None:
                # 记录在回收站、文件还在：用户把同一份文件重新拖进来＝显式恢复。
                # 复用盘上文件，清软删标记；向量在删除时已摘掉 ⇒ 标待补，交索引队列重建。
                tmp.unlink()
                asset_store.restore(str(hit_row["id"]))
                asset_store.mark_unindexed([str(hit_row["id"])])
                row = asset_store.get_row(str(hit_row["id"])) or hit_row
                row, prompt_updated = _refresh_duplicate_prompt(hit, row, sidecar_prompt)
                return {
                    "item": asset_store._row_to_item(row),
                    "duplicate": True,
                    "revived": True,
                    "promptFromSidecar": False,
                    "promptUpdated": prompt_updated,
                }
            # 文件在、记录不在（彻底删除过但文件留下）⇒ 走下面的冲突流程，由用户决定
        if candidate.exists() and not index.written_this_request(candidate):
            if policy == "ask":
                tmp.unlink()
                return {"conflict": True, "name": name, "existingName": candidate.name}
            if policy == "overwrite":
                dest = candidate
                overwritten = True
            else:
                dest = _unique_dest(base, stem, suffix)
        else:
            # 同批自己刚写入的同名文件不算「与库内冲突」，直接按旧行为改名
            dest = _unique_dest(base, stem, suffix)
        os.replace(tmp, dest)
        if overwritten:
            # 字节换了，旧缩略图作废（下次读时按新文件重建）
            thumbnail_store.remove_thumb(dest)
        index.register(base, dest, byte_size, digest)
    finally:
        if tmp.exists():
            tmp.unlink()

    meta = (media_metadata.extract_video_metadata(dest) if kind == "video"
            else media_metadata.extract_image_metadata(dest))
    params = meta.get("params") if isinstance(meta.get("params"), dict) else {}
    embedded_prompt = str(meta.get("prompt") or "").strip()
    sidecar = (sidecar_prompt or "").strip()
    prompt = sidecar or embedded_prompt
    negative = str(meta.get("negativePrompt") or "").strip()
    model = str(params.get("model") or "").strip()
    loras = [str(n).strip() for n in (params.get("loraNames") or []) if str(n).strip()]

    image_url = view_urls.local_view(str(dest))
    created_at = int(time.time() * 1000)
    generation = {
        "source": str(meta.get("source") or ""),
        "negativePrompt": negative,
        "params": params,
    }
    if sidecar and embedded_prompt and sidecar != embedded_prompt:
        generation["embeddedPrompt"] = embedded_prompt
    txt_path = base / f"{dest.stem}.txt"
    if sidecar:
        # 提示词随图存档：图重名改成 0001_2.png 时 txt 也落成 0001_2.txt。
        # 盘上已有同内容的同名 txt（删了图再重导）就不再堆一份 `_2.txt`。
        if not overwritten and txt_path.exists() and (
                txt_path.read_text(encoding="utf-8", errors="replace").strip() == sidecar):
            pass
        else:
            target_txt = txt_path if overwritten else _unique_dest(base, dest.stem, ".txt")
            target_txt.write_text(sidecar, encoding="utf-8")
    elif overwritten:
        # 覆盖以这次拖入的文件夹为准：新图没有提示词 ⇒ 旧 txt 不再对应，清掉
        txt_path.unlink(missing_ok=True)
    source_meta = json.dumps({
        "generation": generation,
        "originalName": name,
        "byteSize": byte_size,
        "importedAt": created_at,
    }, ensure_ascii=False)
    doc_id = rag_store.generation_doc_id(repo_id, image_url)
    record = {
        "id": doc_id,
        "repo_id": repo_id,
        "kind": "generation",
        "media_type": kind,
        "source": "import",
        "image_url": image_url,
        "thumb_url": thumbnail_store.thumb_url_for(image_url),
        "prompt": prompt,
        "description": "",
        "tags": [],
        "template_name": "",
        "model_name": model,
        "lora_names": ",".join(loras),
        "created_at": created_at,
        "source_meta": source_meta,
    }
    if overwritten:
        # 覆盖是用户显式选择：非空 coalesce 不适用，空提示词也要如实落库
        asset_store.replace_asset(record)
    else:
        asset_store.upsert_asset(record)
    row = asset_store.get_row(doc_id)
    revived = bool(row and row.get("deleted_at") is not None)
    if revived:
        # 文件被删过、记录还在回收站：重导落盘后要让它回到可见区。
        # upsert 自身保留 deleted_at（防重入复活），只有这里——显式导入——才恢复。
        asset_store.restore(doc_id)
        asset_store.mark_unindexed([doc_id])   # 软删时向量已摘除 ⇒ 待补
        row = asset_store.get_row(doc_id) or row
    return {
        "item": asset_store._row_to_item(row) if row else record,
        "duplicate": False,
        "revived": revived,
        "promptFromSidecar": bool(sidecar),
        "promptUpdated": False,
    }
