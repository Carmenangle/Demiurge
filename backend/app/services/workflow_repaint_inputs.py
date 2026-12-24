"""按编号准备重绘素材；不让模型读取整份提示词或搬运图片内容。"""
from __future__ import annotations

import hashlib
import io
import re
from pathlib import Path
from typing import Any

from PIL import Image

from app.services import comfyui_client

_SOURCE = re.compile(r"(?P<prefix>.*?)(?P<index>\d+)_src\.png$", re.I)
_HEADING = re.compile(r"^#{1,6}\s+")
_SECTION = re.compile(r"^##\s+(?:[\w-]*?_)?(\d+)(?:\.(?:png|jpg|jpeg))?(?=\s|$)", re.I)
_NOTE = re.compile(r"^\s*(?:\*\*)?(?:备注|说明|负向(?:提示词)?|negative(?: prompt)?)[:：]", re.I)
MAX_ITEMS = 2_000
_MAX_SECTION = 24_000
_MAX_PROMPT_FILE = 32 * 1024 * 1024
_MAX_PIXELS = 40_000_000
_PREVIEW = 20


def _section_prompts(path: Path, wanted: set[str]) -> dict[str, str]:
    if path.stat().st_size > _MAX_PROMPT_FILE:
        raise ValueError("提示词文档过大，请按批次拆分")
    prompts: dict[str, str] = {}
    duplicate: set[str] = set()
    number: str | None = None
    chunks: list[str] = []
    size = 0

    def finish() -> None:
        if number is not None:
            if number in prompts:
                duplicate.add(number)
            else:
                prompts[number] = "".join(chunks).strip() if size <= _MAX_SECTION else ""

    with path.open(encoding="utf-8-sig") as stream:
        for line in stream:
            if _HEADING.match(line):
                finish()
                hit = _SECTION.match(line)
                candidate = str(int(hit[1])) if hit else None
                number = candidate if candidate in wanted else None
                chunks, size = [], 0
            elif number is not None and (line.strip() == "---" or _NOTE.match(line)):
                finish()
                number = None
            elif number is not None:
                size += len(line)
                if size <= _MAX_SECTION:
                    chunks.append(line)
    finish()
    return {number: prompt for number, prompt in prompts.items() if number not in duplicate and prompt}


def _approved_path(raw: str, *, directory: bool) -> Path:
    path = Path(raw)
    if not path.is_absolute():
        raise ValueError("请提供素材目录和提示词文档的绝对路径")
    resolved = path.resolve(strict=True)
    if (directory and not resolved.is_dir()) or (not directory and not resolved.is_file()):
        raise ValueError("素材目录或提示词文档不存在")
    return resolved


def _image_size(path: Path) -> tuple[int, int]:
    if path.stat().st_size > comfyui_client.MAX_UPLOAD_BYTES:
        raise ValueError(f"{path.name} 超过上传大小限制")
    with Image.open(path) as image:
        if image.format != "PNG" or image.width * image.height > _MAX_PIXELS:
            raise ValueError(f"{path.name} 不是受支持的 PNG 或像素过多")
        return image.size


def _local_file(directory: Path, name: str) -> Path:
    path = directory / name
    if path.resolve().parent != directory or path.is_symlink():
        raise ValueError(f"{name} 指向素材目录之外")
    if not path.is_file():
        raise ValueError(f"缺少 {name}")
    return path


def _input_dirs(directory: Path) -> tuple[Path, Path]:
    """支持平铺和约定的角色子目录；同一批不混用布局、不扫描兄弟目录。"""
    originals, masks = directory / "待处理图", directory / "蒙版图"
    if not any(p.exists() or p.is_symlink() for p in (originals, masks)):
        return directory, directory
    for child in (originals, masks):
        if child.is_symlink() or child.resolve() != child or not child.is_dir():
            raise ValueError(f"备料根需要有效的子目录：{child.name}（不得链接到其他位置）")
    return originals, masks


def collect(source_dir: str, prompt_path: str) -> tuple[list[dict[str, Any]], list[dict]]:
    directory = _approved_path(source_dir, directory=True)
    document = _approved_path(prompt_path, directory=False)
    originals, masks = _input_dirs(directory)
    matched = []
    for path in originals.iterdir():
        hit = _SOURCE.fullmatch(path.name)
        if hit:
            matched.append((int(hit["index"]), path.name, hit["prefix"] + hit["index"]))
            if len(matched) > MAX_ITEMS:
                raise ValueError("素材超过单批上限，请将原图分批放入单独目录")
    matched.sort()
    if not matched:
        raise ValueError("目录内没有按编号命名的 *_src.png")
    prompts = _section_prompts(document, {str(index) for index, _, _ in matched})
    by_index: dict[int, int] = {}
    for index, _, _ in matched:
        by_index[index] = by_index.get(index, 0) + 1
    ready, issues = [], []
    for index, source, stem in matched:
        try:
            if by_index[index] != 1:
                raise ValueError("图号重复，无法唯一匹配提示词")
            image = _local_file(originals, source)
            mask = _local_file(masks, f"{stem}_mask.png")
            size = _image_size(image)
            if _image_size(mask) != size:
                raise ValueError("原图与蒙版尺寸不同")
            if str(index) not in prompts:
                raise ValueError("缺少唯一、非空的编号提示词小节")
            ready.append({"name": stem, "image": image, "mask": mask,
                          "size": size, "prompt": prompts[str(index)]})
        except (Image.DecompressionBombError, OSError, ValueError) as exc:
            issues.append({"name": stem, "ok": False, "detail": str(exc)})
    return ready, issues


def inspect(source_dir: str, prompt_path: str) -> dict:
    """只读预检。原始提示词及图片不出 handler。"""
    ready, issues = collect(source_dir, prompt_path)
    return {"ready": len(ready), "skipped": len(issues),
            "examples": [{"name": item["name"], "size": item["size"]} for item in ready[:_PREVIEW]],
            "issues": issues[:_PREVIEW]}


def _upload(url: str, data: bytes) -> str:
    filename = f"repaint-{hashlib.sha256(data).hexdigest()}.png"
    ref = comfyui_client.upload_image(url, filename, data)
    if not ref:
        raise ValueError("ComfyUI 没有返回素材引用")
    return ref


def materialize(url: str, item: dict, white: dict[tuple[int, int], str]) -> dict:
    """上传按内容寻址的拷贝，不覆盖原始素材；共享同尺寸纯白辅助图。"""
    size = item["size"]
    if size not in white:
        content = io.BytesIO()
        with Image.new("RGB", size, "white") as canvas:
            canvas.save(content, format="PNG")
        white[size] = _upload(url, content.getvalue())
    def upload_input(path: Path) -> str:
        # 重查解析后的路径与大小，避免预检后换成目录外的符号链接。
        path = _local_file(path.parent, path.name)
        with path.open("rb") as stream:
            data = stream.read(comfyui_client.MAX_UPLOAD_BYTES + 1)
        if len(data) > comfyui_client.MAX_UPLOAD_BYTES:
            raise ValueError(f"{path.name} 超过上传大小限制")
        return _upload(url, data)

    return {
        "name": item["name"], "prompt": item["prompt"],
        "base_image": upload_input(item["image"]),
        "mask_image": upload_input(item["mask"]), "auxiliary_image": white[size],
    }
