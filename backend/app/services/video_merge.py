"""全局模式分镜成片：按 shot 顺序拼接多支视频（ffmpeg，2026-11-09）。

输入是前端槽位的 local-view URL（已由 `generation_store.finalize_workflow_batch`
落进 `<repo>/videos/`）。本服务只做「按顺序拼接」：

- 各段宽高/fps/codec 一致 ⇒ concat demuxer `-c copy`（快、无损）；
- 不一致 ⇒ 以第一段为基准重编码（libx264 / yuv420p / 固定 fps）；
- **音轨三态**（第 166 刀 · T14-a，取代原来的无条件 `-an`）：
  · `all`  —— 每段都有音轨 ⇒ **保留**（参数一致走 `-c:a copy`；不一致则**逐段统一**
    成 aac/32k/stereo 后再封装——concat demuxer 直接重编码音频会带出时长漂移，
    真机 2×1s 实测 2.2s，故与混合态共用两趟路径）；
  · `none` —— 全都没有 ⇒ 保持 `-an`（旧行为），warnings 明说；
  · `mixed`—— 有的有有的没有 ⇒ **给无音轨段补静音**（`anullsrc`）再拼，**不静默丢音**。
  三态判定只看每段是否有音轨，不看内容；TTS 整段混入仍另开一刀。
"""
from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

from app.services import image_store, repo_meta
from app.services.audio_merge import find_ffmpeg

MAX_CLIPS = 20
# 统一音频参数的基准（混合态补静音、参数不一致时重编码都用它）。
AUDIO_SAMPLE_RATE = 32000
AUDIO_CHANNELS = 2
_LOCK = threading.Lock()
_LOCKS: dict[str, threading.Lock] = {}

_VIDEO_LINE_RE = re.compile(
    r"Video:\s+([^,\n]+).*?([0-9]+x[0-9]+).*?([0-9.]+)\s+fps",
    re.I,
)
# `Audio: aac (LC), 44100 Hz, stereo, fltp, 128 kb/s`
_AUDIO_LINE_RE = re.compile(r"Audio:\s+([^,\n]+),\s*(\d+)\s*Hz,\s*([^,\n]+)", re.I)
_DURATION_RE = re.compile(r"Duration:\s+([0-9:.]+)")


def _lock_for(key: str) -> threading.Lock:
    with _LOCK:
        return _LOCKS.setdefault(key, threading.Lock())


def local_path_from_media_url(value: str) -> Path | None:
    """local-view URL / 裸本地路径 → Path；远程 URL / 非法形态返回 None。"""
    raw = (value or "").strip()
    if not raw:
        return None
    if raw.startswith("/api/comfyui/local-view"):
        parsed = urlparse(raw)
        paths = parse_qs(parsed.query).get("path")
        if not paths:
            return None
        path = Path(unquote(paths[0]))
    elif "://" in raw:
        return None
    else:
        path = Path(raw)
    return path if path.is_file() else None


def _probe(ffmpeg: str, path: Path) -> dict[str, Any]:
    """ffmpeg -i 解析宽高/fps/时长（不依赖 ffprobe）。"""
    proc = subprocess.run(
        [ffmpeg, "-hide_banner", "-i", str(path)],
        capture_output=True, text=True, timeout=60,
    )
    text = (proc.stderr or "") + (proc.stdout or "")
    video = _VIDEO_LINE_RE.search(text)
    duration = _DURATION_RE.search(text)
    width = height = 0
    fps = 0.0
    codec = ""
    if video:
        codec = video.group(1).strip().split(" ")[0]
        size = video.group(2).lower()
        width, height = (int(part) for part in size.split("x", 1))
        fps = float(video.group(3))
    seconds = 0.0
    if duration:
        parts = duration.group(1).split(":")
        try:
            seconds = sum(float(part) * (60 ** (len(parts) - idx - 1))
                          for idx, part in enumerate(parts))
        except ValueError:
            seconds = 0.0
    return {
        "codec": codec, "width": width, "height": height,
        "fps": fps, "duration": round(seconds, 3),
    }


def _probe_audio(ffmpeg: str, path: Path) -> dict[str, Any]:
    """解析本段音轨（T14-a）：是否带音轨 + 编码/采样率/声道。

    ⚠ **不改 `_probe` 的返回结构**（其它地方在读）——音轨信息单独开这条路。
    """
    proc = subprocess.run(
        [ffmpeg, "-hide_banner", "-i", str(path)],
        capture_output=True, text=True, timeout=60,
    )
    text = (proc.stderr or "") + (proc.stdout or "")
    match = _AUDIO_LINE_RE.search(text)
    if not match:
        return {"has_audio": False, "codec": "", "sample_rate": 0, "channels": ""}
    return {
        "has_audio": True,
        "codec": match.group(1).strip().split(" ")[0],
        "sample_rate": int(match.group(2)),
        "channels": match.group(3).strip(),
    }


def _audio_state(audio: list[dict[str, Any]]) -> str:
    """三态：`all` / `none` / `mixed`（只看有没有音轨，不看内容）。"""
    flags = [bool(item["has_audio"]) for item in audio]
    if not any(flags):
        return "none"
    if all(flags):
        return "all"
    return "mixed"


def _same_audio(audio: list[dict[str, Any]]) -> bool:
    first = audio[0]
    return all(
        item["codec"] == first["codec"]
        and item["sample_rate"] == first["sample_rate"]
        and item["channels"] == first["channels"]
        for item in audio
    )


def _build_audio_track(
    ffmpeg: str, paths: list[Path], probes: list[dict[str, Any]],
    audio: list[dict[str, Any]], tmp: Path,
) -> Path | None:
    """混合态：逐段取音频或补等长静音，拼成一条统一参数（aac/32k/stereo）的音轨。

    返回音轨文件；任一步失败返回 None（调用方降级为无音轨并**显式告警**，不静默丢音）。
    """
    parts: list[Path] = []
    for index, (path, probe, info) in enumerate(zip(paths, probes, audio)):
        part = tmp / f"audio_{index}.m4a"
        seconds = max(0.001, float(probe["duration"]))
        if info["has_audio"]:
            cmd = [ffmpeg, "-hide_banner", "-y", "-i", str(path), "-vn",
                   "-c:a", "aac", "-ar", str(AUDIO_SAMPLE_RATE),
                   "-ac", str(AUDIO_CHANNELS), "-t", f"{seconds:.3f}", str(part)]
        else:
            # 无音轨段补**等长**静音：不补会让后续段整体前移，音画错位。
            cmd = [ffmpeg, "-hide_banner", "-y", "-f", "lavfi",
                   "-i", f"anullsrc=r={AUDIO_SAMPLE_RATE}:cl=stereo",
                   "-t", f"{seconds:.3f}", "-c:a", "aac",
                   "-ar", str(AUDIO_SAMPLE_RATE), "-ac", str(AUDIO_CHANNELS), str(part)]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
        if proc.returncode != 0 or not part.is_file():
            return None
        parts.append(part)
    if not parts:
        return None
    list_file = tmp / "audio_concat.txt"
    list_file.write_text(
        "\n".join("file '%s'" % str(part).replace("'", "'\\''") for part in parts) + "\n",
        encoding="utf-8",
    )
    merged = tmp / "audio_track.m4a"
    proc = subprocess.run(
        [ffmpeg, "-hide_banner", "-y", "-f", "concat", "-safe", "0",
         "-i", str(list_file), "-c", "copy", str(merged)],
        capture_output=True, text=True, timeout=300,
    )
    return merged if proc.returncode == 0 and merged.is_file() else None


def _safe_name(value: str) -> str:
    return re.sub(r"[^0-9A-Za-z_.-]+", "_", value or "").strip("._") or "sequence"


def merge_videos(
    urls: list[str], *, output_dir: str, repo_id: str, sequence_id: str,
    force: bool = False,
) -> dict[str, Any]:
    """按给定顺序拼接；返回 `{ok,url,path,duration,width,height,warnings}`。"""
    clips = [str(url or "").strip() for url in urls if str(url or "").strip()]
    if not clips:
        return {"ok": False, "error": "没有可拼接的视频"}
    if len(clips) > MAX_CLIPS:
        return {"ok": False, "error": f"分镜段数 {len(clips)} 超过上限 {MAX_CLIPS}"}
    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        return {"ok": False, "error": "未找到 ffmpeg，无法拼接成片"}
    paths: list[Path] = []
    for url in clips:
        path = local_path_from_media_url(url)
        if path is None:
            return {"ok": False, "error": f"不是本地成片地址：{url[:120]}"}
        paths.append(path)
    if not output_dir:
        return {"ok": False, "error": "缺少 output_dir"}
    out_dir = image_store.media_dir(repo_meta.repo_folder(output_dir, repo_id), "video")
    out_dir.mkdir(parents=True, exist_ok=True)
    output = out_dir / f"shot_sequence_{_safe_name(sequence_id)}.mp4"
    if output.is_file() and not force:
        return {
            "ok": True, "url": _local_view(output), "path": str(output),
            "duration": 0, "width": 0, "height": 0,
            "warnings": ["已存在同一 sequence_id 的成片，直接复用（force=True 可覆盖）"],
        }
    if not paths:
        return {"ok": False, "error": "没有本地视频片段"}
    with _lock_for(str(output)):
        if output.is_file() and not force:
            return {"ok": True, "url": _local_view(output), "path": str(output),
                    "duration": 0, "width": 0, "height": 0, "warnings": []}
        probes = [_probe(ffmpeg, path) for path in paths]
        audio = [_probe_audio(ffmpeg, path) for path in paths]
        audio_state = _audio_state(audio)
        first = probes[0]
        same = all(
            item["codec"] == first["codec"]
            and item["width"] == first["width"]
            and item["height"] == first["height"]
            and abs(item["fps"] - first["fps"]) < 0.01
            for item in probes
        )
        warnings: list[str] = []
        if not same:
            warnings.append("分镜段宽高/fps/codec 不一致：已以第一段为基准重编码")
        if first["width"] <= 0 or first["height"] <= 0:
            return {"ok": False, "error": "无法解析第一段视频的宽高"}
        with tempfile.TemporaryDirectory() as tmp:
            list_file = Path(tmp) / "concat.txt"
            list_file.write_text("\n".join(
                "file '%s'" % str(path).replace("'", "'\\''") for path in paths
            ) + "\n", encoding="utf-8")
            base = [ffmpeg, "-hide_banner", "-y", "-f", "concat", "-safe", "0",
                    "-i", str(list_file)]
            if same:
                video_args = ["-c:v", "copy"]
            else:
                video_args = [
                    "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
                    "-pix_fmt", "yuv420p",
                    "-vf", f"scale={first['width']}:{first['height']}",
                ]
                if first["fps"] > 0:
                    video_args += ["-r", str(int(round(first["fps"])))]

            if audio_state == "mixed" or (
                audio_state == "all" and not _same_audio(audio)
            ):
                # 混合态：concat demuxer 不接受「有的段没音轨」；
                # 全有但参数不一致：concat demuxer 直接重编码音频会带出时长漂移
                # （真机 2×1s 实测 2.2s）。两态统一走「先无声视频 + 逐段统一音轨 +
                # 封装」，避开 demuxer 的音频时间基问题。
                video_only = Path(tmp) / "video_only.mp4"
                proc = subprocess.run(
                    base + video_args + ["-an", str(video_only)],
                    capture_output=True, text=True, timeout=900,
                )
                if proc.returncode != 0 or not video_only.is_file():
                    return {
                        "ok": False,
                        "error": f"ffmpeg 拼接失败：{(proc.stderr or '')[-500:]}",
                        "warnings": warnings,
                    }
                track = _build_audio_track(ffmpeg, paths, probes, audio, Path(tmp))
                if track is None:
                    # ⛔ 不静默丢音：统一失败也必须显式告警，并说明成片无音轨。
                    if audio_state == "mixed":
                        warnings.append(
                            "混合音轨：补静音/拼音轨失败，成片不带音轨（见 ffmpeg 日志）")
                    else:
                        warnings.append(
                            "音轨参数不一致：逐段统一失败，成片不带音轨（见 ffmpeg 日志）")
                    shutil.copyfile(video_only, output)
                else:
                    proc = subprocess.run(
                        [ffmpeg, "-hide_banner", "-y", "-i", str(video_only),
                         "-i", str(track), "-c:v", "copy", "-c:a", "copy",
                         "-shortest", str(output)],
                        capture_output=True, text=True, timeout=900,
                    )
                    if proc.returncode != 0 or not output.is_file():
                        return {
                            "ok": False,
                            "error": f"ffmpeg 音轨封装失败：{(proc.stderr or '')[-500:]}",
                            "warnings": warnings,
                        }
                    if audio_state == "mixed":
                        warnings.append(
                            "混合音轨：无音轨段已补等长静音（anullsrc 32k stereo），未丢音")
                    else:
                        warnings.append(
                            "分镜音轨参数不一致：已逐段统一重编码为 aac/32k/stereo")
            else:
                cmd = base + video_args
                if audio_state == "none":
                    cmd += ["-an"]
                    warnings.append("成片不带音轨：所有分镜都没有音轨（-an）")
                else:
                    # 全部有音轨且参数一致 ⇒ 直接搬，不重编码
                    cmd += ["-c:a", "copy"]
                cmd += [str(output)]
                proc = subprocess.run(cmd, capture_output=True, text=True, timeout=900)
                if proc.returncode != 0 or not output.is_file():
                    return {
                        "ok": False,
                        "error": f"ffmpeg 拼接失败：{(proc.stderr or '')[-500:]}",
                        "warnings": warnings,
                    }
        merged = _probe(ffmpeg, output)
        merged_audio = _probe_audio(ffmpeg, output)
        return {
            "ok": True, "url": _local_view(output), "path": str(output),
            "duration": merged["duration"], "width": merged["width"],
            "height": merged["height"], "has_audio": bool(merged_audio["has_audio"]),
            "warnings": warnings,
        }


def _local_view(path: Path) -> str:
    from app.services import view_urls

    return view_urls.local_view(str(path))
