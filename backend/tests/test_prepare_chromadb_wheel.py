from __future__ import annotations

import hashlib
import importlib.util
from pathlib import Path
from zipfile import ZipFile

import pytest


ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location(
    "prepare_chromadb_wheel", ROOT / "scripts" / "prepare_chromadb_wheel.py"
)
assert SPEC is not None and SPEC.loader is not None
prepare = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(prepare)


def test_patched_wheel_replaces_json_dependency_and_preserves_native_binding(tmp_path, monkeypatch):
    platform = "win_amd64"
    source_info = f"{prepare.SOURCE_DIST}.dist-info"
    source = tmp_path / f"{prepare.SOURCE_DIST}-cp39-abi3-{platform}.whl"
    binding = "chromadb_rust_bindings/binding.pyd"
    with ZipFile(source, "w") as wheel:
        wheel.writestr("chromadb/api/fastapi.py", "import orjson as json\n")
        wheel.writestr(binding, b"platform binary")
        wheel.writestr(f"{source_info}/licenses/LICENSE", b"license")
        wheel.writestr(f"{source_info}/METADATA", (
            f"Name: chromadb\nVersion: {prepare.UPSTREAM_VERSION}\n"
            "Requires-Dist: orjson>=3.9.12\nRequires-Dist: numpy\n\n"
        ))
    monkeypatch.setitem(prepare.SOURCE_HASHES, platform, hashlib.sha256(source.read_bytes()).hexdigest())

    patched = prepare.rebuild(source, tmp_path / "out")
    with ZipFile(patched) as wheel:
        info = f"{prepare.PATCHED_DIST}.dist-info"
        metadata = wheel.read(f"{info}/METADATA")
        assert b"Requires-Dist: meteorjson>=3.13.0\n" in metadata
        assert b"Requires-Dist: orjson" not in metadata
        assert b"Requires-Dist: numpy\n" in metadata
        assert wheel.read("chromadb/api/fastapi.py").endswith(b"import meteorjson as json\n")
        assert wheel.read(binding) == b"platform binary"
        assert wheel.read(f"{info}/licenses/LICENSE") == b"license"
        assert f"{binding},sha256=".encode() in wheel.read(f"{info}/RECORD")
    rebuilt = prepare.rebuild(source, tmp_path / "second")
    assert rebuilt.read_bytes() == patched.read_bytes()

    source.write_bytes(b"wheel with a different hash")
    with pytest.raises(ValueError, match="SHA-256"):
        prepare.rebuild(source, tmp_path / "out")


def test_requirements_pin_the_patched_chroma_version():
    requirements = (ROOT / "backend" / "requirements.txt").read_text(encoding="utf-8")
    assert f"chromadb=={prepare.PATCHED_VERSION} " in requirements
