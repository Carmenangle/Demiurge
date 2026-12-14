"""Rebuild the official Chroma wheel with meteorjson until Chroma ships the fix."""
from __future__ import annotations

from base64 import urlsafe_b64encode
from copy import copy
from email.parser import BytesParser
import csv
import hashlib
import io
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo


UPSTREAM_VERSION = "1.5.9"
PATCHED_VERSION = f"{UPSTREAM_VERSION}+demiurge1"
SOURCE_HASHES = {
    "macosx_10_12_x86_64": "60701011b5e6409647fa40d12c7c5a66b2b0bfcf33a52db2ad53a30a2abc4957",
    "macosx_11_0_arm64": "814b9c95617377f6501e5757d63dfddb554a283a7739c87b9fa573850174e6f3",
    "manylinux_2_17_aarch64.manylinux2014_aarch64": "9192d111bd662241625867962333d99369a00769a50f8b2f58cb388731274d7e",
    "manylinux_2_17_x86_64.manylinux2014_x86_64": "cc09b3df76e5a5cb386aed2715a2eea152e3949f9e1ba93c7119505377749929",
    "win_amd64": "4fd0b560e56761b7f3cb4d5c6205fd5f20814484b4a3e4e9af9038c2b428fc6c",
}
SOURCE_DIST = f"chromadb-{UPSTREAM_VERSION}"
PATCHED_DIST = f"chromadb-{PATCHED_VERSION}"
JSON_MODULE = re.compile(rb"\borjson\b")


def patch_metadata(data: bytes) -> bytes:
    metadata = BytesParser().parsebytes(data)
    requirements = metadata.get_all("Requires-Dist", [])
    if (
        metadata["Name"] != "chromadb"
        or metadata["Version"] != UPSTREAM_VERSION
        or requirements.count("orjson>=3.9.12") != 1
    ):
        raise ValueError("Unexpected Chroma wheel metadata")
    return (
        data.replace(f"Version: {UPSTREAM_VERSION}\n".encode(), f"Version: {PATCHED_VERSION}\n".encode(), 1)
        .replace(b"Requires-Dist: orjson>=3.9.12\n", b"Requires-Dist: meteorjson>=3.13.0\n", 1)
    )


def rebuild(source: Path, destination: Path) -> Path:
    wheel = source.read_bytes()
    wheel_tag = source.name.removeprefix(f"{SOURCE_DIST}-cp39-abi3-").removesuffix(".whl")
    if hashlib.sha256(wheel).hexdigest() != SOURCE_HASHES.get(wheel_tag):
        raise ValueError(f"Chroma wheel SHA-256 mismatch: {source.name}")

    source_info = f"{SOURCE_DIST}.dist-info"
    target_info = f"{PATCHED_DIST}.dist-info"
    record_name = f"{target_info}/RECORD"
    target = destination / source.name.replace(SOURCE_DIST, PATCHED_DIST, 1)
    destination.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=destination) as temporary:
        staged = Path(temporary) / target.name
        record = io.StringIO(newline="")
        writer = csv.writer(record, lineterminator="\n")
        with ZipFile(io.BytesIO(wheel)) as original, ZipFile(staged, "w", ZIP_DEFLATED) as patched:
            for item in original.infolist():
                name = item.filename
                if item.is_dir() or name in {
                    f"{source_info}/RECORD", f"{source_info}/RECORD.jws", f"{source_info}/RECORD.p7s",
                }:
                    continue
                data = original.read(item)
                if name == f"{source_info}/METADATA":
                    data = patch_metadata(data)
                elif name.startswith("chromadb/") and name.endswith(".py"):
                    data, replacements = JSON_MODULE.subn(b"meteorjson", data)
                    if replacements:
                        data = b"# Demiurge: replaced orjson with meteorjson.\n" + data
                if name.startswith(source_info + "/"):
                    name = target_info + name[len(source_info):]
                entry = copy(item)
                entry.filename = name
                patched.writestr(entry, data, compress_type=ZIP_DEFLATED)
                digest = urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode("ascii")
                writer.writerow((name, f"sha256={digest}", len(data)))
            writer.writerow((record_name, "", ""))
            patched.writestr(ZipInfo(record_name), record.getvalue().encode("utf-8"))
        staged.replace(target)
    return target


def main() -> None:
    backend = Path(__file__).resolve().parents[1] / "backend"
    with TemporaryDirectory() as directory:
        staging = Path(directory)
        subprocess.run([
            sys.executable, "-m", "pip", "--disable-pip-version-check",
            "download", "--only-binary=:all:", "--no-deps",
            "--dest", str(staging), *(sys.argv[1:] or ["--index-url", "https://pypi.org/simple/"]),
            f"chromadb=={UPSTREAM_VERSION}",
        ], check=True)
        (source,) = staging.glob("chromadb-*.whl")
        print(rebuild(source, backend / ".dependency-wheels"))


if __name__ == "__main__":
    main()
