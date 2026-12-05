# SPDX-License-Identifier: Apache-2.0
"""Assemble an x86-64 kit from the frozen RC5 kit and two lock-approved wheels."""
import argparse
import hashlib
import io
from pathlib import Path
import struct
from zipfile import ZipFile

from build_independent_rc import ROOT, archive

WHEEL = "l28_independent_rc-2.0.0rc5-py3-none-any.whl"

BASE_KIT = ROOT / "release/hybrid-private-trial-rc5/l28-candidate-2.0.0rc5-linux-arm64-cp311.zip"
BASE_SHA256 = "ac3ad5e353ff037fbfa5cdba8b3b81b5b4cd99497fdbb2788fb623e48c4f8370"
APP_SHA256 = "e3fdc8db58720e9a0aee5f76ef635e6d25443548e46447bffd4d2fc192ff21f2"
KIT = "l28-candidate-2.0.0rc5-linux-x86_64-cp311.zip"
NATIVE = (
    "cffi-2.1.0-cp311-cp311-manylinux2014_x86_64.manylinux_2_17_x86_64.whl",
    "cryptography-49.0.0-cp311-abi3-manylinux_2_34_x86_64.whl",
)


def checked_native(path, lock):
    data = path.read_bytes()
    project, version, *_ = path.name.split("-")
    if "--hash=sha256:" + hashlib.sha256(data).hexdigest() not in lock[project + "==" + version]:
        raise ValueError(f"RC5 dependency digest mismatch: {path.name}")
    with ZipFile(io.BytesIO(data)) as wheel:
        count = 0
        for entry in wheel.infolist():
            with wheel.open(entry) as file:
                header = file.read(20)
            if header.startswith(b"\x7fELF"):
                if len(header) < 20 or header[4:6] != b"\x02\x01" or struct.unpack_from("<H", header, 18)[0] != 62:
                    raise ValueError(f"non-x86-64 ELF in {path.name}")
                count += 1
        if not count:
            raise ValueError(f"missing native binary in {path.name}")
    return data


def build(wheelhouse, output, base_kit=BASE_KIT):
    base = base_kit.read_bytes()
    if hashlib.sha256(base).hexdigest() != BASE_SHA256:
        raise ValueError("frozen RC5 source kit digest mismatch")
    with ZipFile(io.BytesIO(base)) as z:
        files = {name: z.read(name) for name in z.namelist()
                 if not name.startswith("deps/") or name == "deps/pycparser-3.0-py3-none-any.whl"}
    if hashlib.sha256(files[WHEEL]).hexdigest() != APP_SHA256:
        raise ValueError("frozen application wheel mismatch")
    lock = {}
    for line in files["dependencies.lock"].decode("ascii").splitlines():
        requirement, *hashes = line.split()
        lock[requirement] = hashes
    for filename in NATIVE:
        files["deps/" + filename] = checked_native(wheelhouse / filename, lock)
    for path in ("tests/test_v2_hybrid_ownership.py", "tests/fixtures/rfc10073_mldsa44_ed25519_public.json",
                 "tools/verify_rc5_linux_x86_64.sh"):
        files[path] = (ROOT / path).read_bytes()
    files["OPERATOR.md"] = (b"# Linux x86-64 extension to frozen RC5\n\n"
                            b"Use CPython 3.11, glibc 2.34 or later, and a fresh non-root venv. "
                            b"After independently authenticating the kit digest, extract into a fresh directory "
                            b"and run bash tools/verify_rc5_linux_x86_64.sh from that directory. "
                            b"The original RC5 instructions follow. Physical execution is separately gated.\n\n"
                            + files["OPERATOR.md"])
    output.mkdir(exist_ok=True, parents=True)
    path = output / KIT
    if path.exists():
        raise FileExistsError(path)
    archive(path, files)
    print(hashlib.sha256(path.read_bytes()).hexdigest(), path.name)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("wheelhouse", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--base-kit", type=Path, default=BASE_KIT)
    args = parser.parse_args()
    build(args.wheelhouse, args.output, args.base_kit)
