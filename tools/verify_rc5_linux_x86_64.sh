#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Run from an authenticated, freshly extracted kit, outside any checkout.
set -euo pipefail
umask 077
test "$(id -u)" -ne 0
test "$(uname -sm)" = 'Linux x86_64'
test -z "${L28_RC_TRIAL_ANCHOR+x}"
export L28_V2_PROFILE=atoms L28_SERVICE_PRICE_ATOMS=1
python3.11 -I -B - <<'PY'
import os, platform, sys
assert sys.implementation.name == "cpython" and sys.version_info[:2] == (3, 11)
lib, version = os.confstr("CS_GNU_LIBC_VERSION").split()
assert lib == "glibc" and tuple(map(int, version.split("."))) >= (2, 34)
assert platform.machine() == "x86_64" and sys.maxsize > 2**32
PY
wheel=l28_independent_rc-2.0.0rc5-py3-none-any.whl
printf '%s  %s\n' e3fdc8db58720e9a0aee5f76ef635e6d25443548e46447bffd4d2fc192ff21f2 "$wheel" | sha256sum -c -
test ! -e .venv && test ! -L .venv || { echo 'A fresh directory is required' >&2; exit 1; }
python3.11 -I -m venv .venv
py=.venv/bin/python
export PIP_CONFIG_FILE=/dev/null
"$py" -I -m pip --isolated --disable-pip-version-check install --no-index --no-cache-dir --only-binary=:all: --require-hashes --find-links=./deps -r dependencies.lock
"$py" -I -m pip --isolated --disable-pip-version-check install --no-index --no-deps "./$wheel"
"$py" -I -m pip --isolated --disable-pip-version-check check
"$py" -I -B tests/test_v2_hybrid_ownership.py -v 2>&1 | tee vector-results.log
"$py" -I -B verify_installed.py > installed-results.json
"$py" -I -B - <<'PY'
import json
from pathlib import Path
r = json.loads(Path("installed-results.json").read_bytes())
assert r["machine"] == "x86_64" and r["system"] == "Linux"
assert r["production_locked"] and r["public_peers_default_disabled"] and r["hybrid"]["rejected_public_peering"]
for audit, count, expected in [
    (r["audit"], 25, "3b1efad37230d2fad6c2f2f7d6d9119fee7d81525fb1d80215bdda1423c25fa4"),
    (r["review"]["audit"], 322, "0f12050760ed29d77424be47113c3b0faf757200255a27eeb723ade961b5b323"),
    (r["hybrid"]["audit"], 302, "5e0d05e58ecca9f505541d60d419a313683a25db0870840e739daec2885a0732"),
]:
    assert audit["full_replay_agrees"] and (audit["blocks"], audit["state_sha256"]) == (count, expected)
    print(count, expected)
print("RC5_NATIVE_X86_64_HOST_PASS")
PY
