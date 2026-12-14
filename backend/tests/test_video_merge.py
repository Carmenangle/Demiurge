"""全局模式视频拼接服务测试。

绝大多数用例把 ffmpeg 全 mock（不依赖本机二进制）；只有 T14-a 的三态真机
回归用例（`test_音轨三态_真机...`）需要 ffmpeg，无二进制时自动 skip。
"""

from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote

from app.services import video_merge


def _local_view(path: Path) -> str:
    return f"/api/comfyui/local-view?path={quote(str(path))}&type=output"


def test_local_path_from_media_url(tmp_path):
    clip = tmp_path / "a.mp4"
    clip.write_bytes(b"video")
    assert video_merge.local_path_from_media_url(_local_view(clip)) == clip
    assert video_merge.local_path_from_media_url(str(clip)) == clip
    assert video_merge.local_path_from_media_url("https://example.com/a.mp4") is None
    assert video_merge.local_path_from_media_url("") is None


def _stub_audio(monkeypatch, *, has_audio: list[bool] | bool = True):
    """给 `_probe_audio` 打桩（新函数，不桩会打到 mock 的 subprocess.run 上）。"""
    flags = has_audio if isinstance(has_audio, list) else [has_audio]

    def fake(_ff, _path):
        index = min(len(getattr(fake, "seen", [])), len(flags) - 1)
        seen = getattr(fake, "seen", [])
        seen.append(True)
        fake.seen = seen
        flag = flags[index]
        return {
            "has_audio": flag,
            "codec": "aac" if flag else "",
            "sample_rate": 44100 if flag else 0,
            "channels": "stereo" if flag else "",
        }

    monkeypatch.setattr(video_merge, "_probe_audio", fake)
    return fake


def test_merge_videos_same_params_uses_copy(monkeypatch, tmp_path):
    clips = []
    for index in range(2):
        clip = tmp_path / f"c{index}.mp4"
        clip.write_bytes(b"video")
        clips.append(clip)
    monkeypatch.setattr(video_merge, "find_ffmpeg", lambda: "ffmpeg")
    monkeypatch.setattr(
        video_merge, "_probe",
        lambda _ff, _path: {"codec": "h264", "width": 720, "height": 1280,
                            "fps": 24.0, "duration": 4.0},
    )
    # 本用例锁「无音轨 ⇒ 保持 -an」的旧行为（T14-a 之前所有段都被 -an 掉）
    _stub_audio(monkeypatch, has_audio=False)
    calls: list[list[str]] = []

    def fake_run(cmd, **_kwargs):
        calls.append(list(cmd))
        Path(cmd[-1]).write_bytes(b"merged")
        return SimpleNamespace(returncode=0, stderr="", stdout="")

    monkeypatch.setattr(video_merge.subprocess, "run", fake_run)
    result = video_merge.merge_videos(
        [_local_view(path) for path in clips],
        output_dir=str(tmp_path), repo_id="r1", sequence_id="seq",
    )
    assert result["ok"] is True
    assert result["url"]
    assert Path(result["path"]).is_file()
    assert "-c:v" in calls[0] and "copy" in calls[0]
    assert "-an" in calls[0]
    assert any("不带音轨" in warning for warning in result["warnings"])


def test_merge_videos_different_params_reencodes(monkeypatch, tmp_path):
    clips = []
    for index in range(2):
        clip = tmp_path / f"c{index}.mp4"
        clip.write_bytes(b"video")
        clips.append(clip)
    probes = iter([
        {"codec": "h264", "width": 720, "height": 1280, "fps": 24.0, "duration": 4.0},
        {"codec": "hevc", "width": 1280, "height": 720, "fps": 30.0, "duration": 3.0},
        {"codec": "h264", "width": 720, "height": 1280, "fps": 24.0, "duration": 7.0},
    ])
    monkeypatch.setattr(video_merge, "find_ffmpeg", lambda: "ffmpeg")
    monkeypatch.setattr(video_merge, "_probe", lambda _ff, _path: next(probes))
    _stub_audio(monkeypatch, has_audio=False)
    calls: list[list[str]] = []

    def fake_run(cmd, **_kwargs):
        calls.append(list(cmd))
        Path(cmd[-1]).write_bytes(b"merged")
        return SimpleNamespace(returncode=0, stderr="", stdout="")

    monkeypatch.setattr(video_merge.subprocess, "run", fake_run)
    result = video_merge.merge_videos(
        [_local_view(path) for path in clips],
        output_dir=str(tmp_path), repo_id="r1", sequence_id="seq2",
    )
    assert result["ok"] is True
    assert "libx264" in calls[0]
    assert any("scale=720:1280" in item for item in calls[0])
    assert any("重编码" in warning for warning in result["warnings"])


def test_merge_videos_is_idempotent_without_force(monkeypatch, tmp_path):
    clip = tmp_path / "c.mp4"
    clip.write_bytes(b"video")
    monkeypatch.setattr(video_merge, "find_ffmpeg", lambda: "ffmpeg")
    monkeypatch.setattr(video_merge.repo_meta, "repo_folder", lambda out, _rid: Path(out))

    def fail_if_run(*_args, **_kwargs):
        raise AssertionError("幂等命中时不应再调 ffmpeg")

    monkeypatch.setattr(video_merge.subprocess, "run", fail_if_run)
    out_dir = tmp_path / "videos"
    out_dir.mkdir()
    (out_dir / "shot_sequence_seq3.mp4").write_bytes(b"old")
    result = video_merge.merge_videos(
        [_local_view(clip)], output_dir=str(tmp_path), repo_id="r1", sequence_id="seq3",
    )
    assert result["ok"] is True
    assert "复用" in result["warnings"][0]


def test_merge_videos_rejects_remote_and_missing_ffmpeg(monkeypatch, tmp_path):
    monkeypatch.setattr(video_merge, "find_ffmpeg", lambda: "ffmpeg")
    result = video_merge.merge_videos(
        ["https://example.com/a.mp4"], output_dir=str(tmp_path), repo_id="r1",
        sequence_id="seq4",
    )
    assert result["ok"] is False
    assert "本地成片地址" in result["error"]

    monkeypatch.setattr(video_merge, "find_ffmpeg", lambda: None)
    result = video_merge.merge_videos(
        ["/not/exist.mp4"], output_dir=str(tmp_path), repo_id="r1", sequence_id="seq5",
    )
    assert result["ok"] is False
    assert "ffmpeg" in result["error"]


# ── T14-a：音轨三态（第 166 刀）─────────────────────────────────────────────

_PLAIN_PROBE = {"codec": "h264", "width": 720, "height": 1280,
                "fps": 24.0, "duration": 4.0}


def _clips(tmp_path, count: int = 2) -> list[Path]:
    paths = []
    for index in range(count):
        clip = tmp_path / f"c{index}.mp4"
        clip.write_bytes(b"video")
        paths.append(clip)
    return paths


def _run_merge(monkeypatch, tmp_path, clips, *, audio_flags, seq):
    monkeypatch.setattr(video_merge, "find_ffmpeg", lambda: "ffmpeg")
    monkeypatch.setattr(video_merge, "_probe", lambda _ff, _path: dict(_PLAIN_PROBE))
    _stub_audio(monkeypatch, has_audio=audio_flags)
    calls: list[list[str]] = []

    def fake_run(cmd, **_kwargs):
        calls.append(list(cmd))
        Path(cmd[-1]).write_bytes(b"out")
        return SimpleNamespace(returncode=0, stderr="", stdout="")

    monkeypatch.setattr(video_merge.subprocess, "run", fake_run)
    result = video_merge.merge_videos(
        [_local_view(path) for path in clips],
        output_dir=str(tmp_path), repo_id="r1", sequence_id=seq,
    )
    return result, calls


def test_音轨三态_全部有音轨时保留且参数一致走copy(monkeypatch, tmp_path):
    result, calls = _run_merge(
        monkeypatch, tmp_path, _clips(tmp_path), audio_flags=True, seq="t14all")

    merge_cmd = calls[0]
    assert result["ok"] is True
    assert "-an" not in merge_cmd, "全部有音轨时不许再无条件削掉音轨"
    assert merge_cmd[merge_cmd.index("-c:a") + 1] == "copy", "参数一致应直接搬，不重编码"
    assert result["has_audio"] is True
    assert not any("不带音轨" in warning for warning in result["warnings"])


def test_音轨三态_参数不一致时音频统一重编码(monkeypatch, tmp_path):
    monkeypatch.setattr(video_merge, "find_ffmpeg", lambda: "ffmpeg")
    monkeypatch.setattr(video_merge, "_probe", lambda _ff, _path: dict(_PLAIN_PROBE))
    flags = iter([{"has_audio": True, "codec": "aac", "sample_rate": 44100, "channels": "stereo"},
                  {"has_audio": True, "codec": "aac", "sample_rate": 48000, "channels": "mono"},
                  {"has_audio": True, "codec": "aac", "sample_rate": 44100, "channels": "stereo"}])
    monkeypatch.setattr(video_merge, "_probe_audio", lambda _ff, _path: next(flags))
    calls: list[list[str]] = []

    def fake_run(cmd, **_kwargs):
        calls.append(list(cmd))
        Path(cmd[-1]).write_bytes(b"out")
        return SimpleNamespace(returncode=0, stderr="", stdout="")

    monkeypatch.setattr(video_merge.subprocess, "run", fake_run)
    result = video_merge.merge_videos(
        [_local_view(path) for path in _clips(tmp_path)],
        output_dir=str(tmp_path), repo_id="r1", sequence_id="t14resample")

    assert result["ok"] is True
    # 全有但参数不一致 ⇒ 两趟：先无声视频，再逐段统一音轨，最后封装。
    assert "-an" in calls[0] and calls[0][-1].endswith("video_only.mp4")
    audio_parts = [cmd for cmd in calls if "-c:a" in cmd and "aac" in cmd]
    assert len(audio_parts) == 2
    assert all("32000" in cmd for cmd in audio_parts)
    assert "-shortest" in calls[-1]
    assert calls[-1][calls[-1].index("-c:a") + 1] == "copy"
    assert any("逐段统一" in warning for warning in result["warnings"])


def test_音轨三态_全部无音轨保持an(monkeypatch, tmp_path):
    result, calls = _run_merge(
        monkeypatch, tmp_path, _clips(tmp_path), audio_flags=False, seq="t14none")

    assert "-an" in calls[0]
    assert result["has_audio"] is False
    assert any("所有分镜都没有音轨" in warning for warning in result["warnings"])


def test_音轨三态_混合补等长静音再封装不丢音(monkeypatch, tmp_path):
    """混合态必须走两趟：先无声视频，再逐段取音频/补 etc 长静音，最后封装。"""
    # 前两段＝输入（一有一无），第三个＝成片复检（补了静音 ⇒ 应有音轨）
    result, calls = _run_merge(
        monkeypatch, tmp_path, _clips(tmp_path), audio_flags=[True, False, True],
        seq="t14mixed")

    assert result["ok"] is True
    assert result["has_audio"] is True
    # 第一趟：视频只出画面（-an），先落 video_only
    assert "-an" in calls[0] and calls[0][-1].endswith("video_only.mp4")
    # 第二趟里必须出现 anullsrc（给无音轨段补静音），且时长取该段的 duration
    anull = [cmd for cmd in calls if "anullsrc=r=32000:cl=stereo" in cmd]
    assert len(anull) == 1, "只有无音轨那一段该补静音"
    assert "4.0" in " ".join(anull[0]) or "4.000" in " ".join(anull[0])
    # 最后一趟：音视频封装，-shortest 防音轨超长
    mux = calls[-1]
    assert "-shortest" in mux
    assert mux[mux.index("-c:a") + 1] == "copy"
    assert any("补等长静音" in warning for warning in result["warnings"])


def test_probe_audio解析编码采样率声道(monkeypatch):
    stderr = ("  Duration: 00:00:04.00, start: 0.000000, bitrate: 300 kb/s\n"
              "  Stream #0:0: Video: h264, yuv420p, 720x1280, 24 fps\n"
              "  Stream #0:1: Audio: aac (LC), 44100 Hz, stereo, fltp, 128 kb/s\n")
    monkeypatch.setattr(
        video_merge.subprocess, "run",
        lambda *_a, **_k: SimpleNamespace(returncode=0, stderr=stderr, stdout=""),
    )
    info = video_merge._probe_audio("ffmpeg", Path("x.mp4"))

    assert info == {"has_audio": True, "codec": "aac",
                    "sample_rate": 44100, "channels": "stereo"}


def test_probe_audio无音轨时has_audio为假(monkeypatch):
    stderr = ("  Duration: 00:00:04.00, start: 0.000000, bitrate: 300 kb/s\n"
              "  Stream #0:0: Video: h264, yuv420p, 720x1280, 24 fps\n")
    monkeypatch.setattr(
        video_merge.subprocess, "run",
        lambda *_a, **_k: SimpleNamespace(returncode=0, stderr=stderr, stdout=""),
    )
    assert video_merge._probe_audio("ffmpeg", Path("x.mp4"))["has_audio"] is False


# ── T14-a：三态真机回归（有 ffmpeg 才跑）──────────────────────────────────

def _make_clip(
    exe: str, path: Path, *, seconds: float, audio: bool,
    sample_rate: int = 44100, channels: int = 1,
) -> None:
    """用 lavfi 生成小样本：testsrc 画面（1.0s），可选 sine 音轨。"""
    import subprocess

    cmd = [exe, "-y", "-f", "lavfi",
           "-i", f"testsrc=s=320x240:r=24:d={seconds}"]
    if audio:
        cmd += ["-f", "lavfi", "-i",
                f"sine=frequency=440:sample_rate={sample_rate}:duration={seconds}"]
    cmd += ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p"]
    if audio:
        cmd += ["-c:a", "aac", "-ar", str(sample_rate), "-ac", str(channels),
                "-shortest"]
    cmd += [str(path)]
    subprocess.run(cmd, capture_output=True, text=True, check=True)


def _real_merge(monkeypatch, tmp_path, *, flags: list[bool], seq: str):
    """真实 ffmpeg 跑 merge_videos；返回（result, ffmpeg 路径）。

    `_probe` / `_probe_audio` 都不打桩——混合态补静音的时长取自真实 probe，
    打桩会把「静音补多长」一起改掉，测不出真实漂移。
    """
    import pytest

    exe = video_merge.find_ffmpeg()
    if not exe:
        pytest.skip("无 ffmpeg，跳过三态真机验证")
    monkeypatch.setattr(video_merge, "find_ffmpeg", lambda: exe)
    monkeypatch.setattr(video_merge.repo_meta, "repo_folder",
                        lambda out, _rid: Path(out))
    clips: list[Path] = []
    for index, flag in enumerate(flags):
        clip = tmp_path / f"c{index}.mp4"
        _make_clip(exe, clip, seconds=1.0, audio=flag)
        clips.append(clip)
    result = video_merge.merge_videos(
        [str(path) for path in clips],
        output_dir=str(tmp_path), repo_id="r1", sequence_id=seq,
    )
    return result, exe


def _duration_of(exe: str, path: Path) -> float:
    """独立解析成片时长（不信任 merge 的返回值）。"""
    import subprocess

    proc = subprocess.run([exe, "-hide_banner", "-i", str(path)],
                          capture_output=True, text=True, timeout=60)
    text = (proc.stderr or "") + (proc.stdout or "")
    token = next((line for line in text.splitlines() if "Duration:" in line), "")
    assert token, "应能读取成片时长"
    parts = token.split("Duration:")[1].split(",")[0].strip().split(":")
    total = sum(float(part) * (60 ** (len(parts) - idx - 1))
                for idx, part in enumerate(parts))
    return total


def test_音轨三态_真机_全部有音轨_时长与音轨保留(monkeypatch, tmp_path):
    result, exe = _real_merge(monkeypatch, tmp_path,
                              flags=[True, True, True], seq="real_all")

    assert result["ok"] is True
    assert result["has_audio"] is True
    out = Path(result["path"])
    assert abs(_duration_of(exe, out) - 3.0) <= 0.1, "三段 1s 应拼成 ~3.0s"
    info = video_merge._probe_audio(exe, out)
    assert info["has_audio"] is True
    assert info["sample_rate"] == 44100, "参数一致应原样保留音频（不重编码）"


def test_音轨三态_真机_全部无音轨_不报错且无音轨(monkeypatch, tmp_path):
    result, exe = _real_merge(monkeypatch, tmp_path,
                              flags=[False, False, False], seq="real_none")

    assert result["ok"] is True
    out = Path(result["path"])
    assert abs(_duration_of(exe, out) - 3.0) <= 0.1
    assert video_merge._probe_audio(exe, out)["has_audio"] is False
    assert result["has_audio"] is False


def test_音轨三态_真机_混合补静音_时长一致且不丢音(monkeypatch, tmp_path):
    result, exe = _real_merge(monkeypatch, tmp_path,
                              flags=[True, False, True], seq="real_mixed")

    assert result["ok"] is True
    out = Path(result["path"])
    # 时长漂移必须实测：补静音若不等长，后续段会前移/后移
    assert abs(_duration_of(exe, out) - 3.0) <= 0.1
    info = video_merge._probe_audio(exe, out)
    assert info["has_audio"] is True
    assert info["sample_rate"] == video_merge.AUDIO_SAMPLE_RATE
    assert any("补等长静音" in warning for warning in result["warnings"])


def test_音轨三态_真机_参数不一致统一重编码(monkeypatch, tmp_path):
    """全有音轨但采样率/声道不一致：必须先统一成 aac/32k/stereo 再拼。"""
    import pytest

    exe = video_merge.find_ffmpeg()
    if not exe:
        pytest.skip("无 ffmpeg，跳过参数不一致真机验证")
    monkeypatch.setattr(video_merge, "find_ffmpeg", lambda: exe)
    monkeypatch.setattr(video_merge.repo_meta, "repo_folder",
                        lambda out, _rid: Path(out))
    first, second = tmp_path / "a.mp4", tmp_path / "b.mp4"
    _make_clip(exe, first, seconds=1.0, audio=True, sample_rate=44100, channels=1)
    _make_clip(exe, second, seconds=1.0, audio=True, sample_rate=48000, channels=2)

    result = video_merge.merge_videos(
        [str(first), str(second)],
        output_dir=str(tmp_path), repo_id="r1", sequence_id="real_resample",
    )

    assert result["ok"] is True, result.get("error")
    out = Path(result["path"])
    assert abs(_duration_of(exe, out) - 2.0) <= 0.1
    info = video_merge._probe_audio(exe, out)
    assert info["has_audio"] is True
    assert info["sample_rate"] == video_merge.AUDIO_SAMPLE_RATE
