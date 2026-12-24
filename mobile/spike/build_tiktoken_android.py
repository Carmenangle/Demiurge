"""Repair the Android arm64 CPython 3.13 wheel using the upstream Cargo Python feature."""
from __future__ import annotations

import argparse
import base64
import csv
import hashlib
import io
import os
import subprocess
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

SPIKE = Path(__file__).resolve().parent
VERSION = "0.13.0"
TAG = "cp313-cp313-android_24_arm64_v8a"
MODULE = "tiktoken/_tiktoken.cpython-313-aarch64-linux-android.so"
TARGET = "aarch64-linux-android"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ndk-bin", type=Path, required=True)
    args = parser.parse_args()
    ndk_bin = args.ndk_bin.resolve()
    target_dir = SPIKE / "tools" / "tiktoken-build"
    target_dir.mkdir(parents=True, exist_ok=True)
    config = target_dir / "pyo3.txt"
    lib_dir = SPIKE / "pyrt-arm64" / "jniLibs" / "arm64-v8a"
    config.write_text(
        "implementation=CPython\nversion=3.13\nshared=true\nabi3=false\n"
        f"lib_name=python3.13\nlib_dir={lib_dir}\npointer_width=64\n", encoding="utf-8",
    )
    linker = ndk_bin / f"{TARGET}24-clang.cmd"
    env = {**os.environ, "PYO3_CONFIG_FILE": str(config), "CARGO_TARGET_DIR": str(target_dir),
           "CARGO_TARGET_AARCH64_LINUX_ANDROID_LINKER": str(linker)}
    manifest = SPIKE / "src" / f"tiktoken-{VERSION}" / "Cargo.toml"
    subprocess.run(["cargo", "build", "--manifest-path", str(manifest), "--release",
                    "--target", TARGET, "--features", "python", "--locked", "--offline"], env=env, check=True)
    native = target_dir / TARGET / "release" / "libtiktoken.so"
    exports = subprocess.check_output([ndk_bin / "llvm-readelf.exe", "--dyn-syms", "--wide", native], text=True)
    if not any(row.endswith(" PyInit__tiktoken") and "GLOBAL" in row and " UND " not in row
               for row in exports.splitlines()):
        raise RuntimeError("Android tiktoken lacks its CPython initializer")

    wheelhouse = SPIKE / "wheelhouse"
    template = wheelhouse / f"tiktoken-{VERSION}-{TAG}.whl"
    version = f"{VERSION}+android1"
    output = wheelhouse / f"tiktoken-{version}-{TAG}.whl"
    record = f"tiktoken-{version}.dist-info/RECORD"
    table = io.StringIO(newline="")
    writer = csv.writer(table)
    with ZipFile(template) as old, ZipFile(output, "w", ZIP_DEFLATED) as new:
        for original in sorted(old.namelist()):
            if original.endswith(("/", "/RECORD")):
                continue
            name = original.replace(f"tiktoken-{VERSION}.", f"tiktoken-{version}.", 1)
            payload = native.read_bytes() if original == MODULE else old.read(original)
            if name.endswith("/METADATA"):
                payload = payload.replace(f"Version: {VERSION}\n".encode(), f"Version: {version}\n".encode(), 1)
            new.writestr(name, payload)
            digest = base64.urlsafe_b64encode(hashlib.sha256(payload).digest()).decode().rstrip("=")
            writer.writerow([name, f"sha256={digest}", len(payload)])
        writer.writerow([record, "", ""])
        new.writestr(record, table.getvalue().encode())
    print(output)


if __name__ == "__main__":
    main()
