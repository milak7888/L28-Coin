# Install and evaluate L28 2.0.0rc6 offline

Choose the ZIP for CPython 3.11 on macOS ARM64, Linux ARM64 or Linux x86-64. Linux requires glibc 2.34 or later. Independently authenticate the release revision and [SHA256SUMS](../../release/evaluation-rc6/SHA256SUMS) through a trusted channel before running any supplied code. The checksums are unsigned. The following shell commands use macOS ARM64; on Linux substitute the matching ZIP name.

```sh
set -eu
kit=l28-candidate-2.0.0rc6-macos-arm64-cp311.zip
# Run in the download directory containing the kit and authenticated SHA256SUMS.
awk -v file="$kit" '$2==file {print; found++} END {if(found!=1) exit 1}' SHA256SUMS > "$kit.check"
shasum -a 256 -c "$kit.check"
evaluation=$(mktemp -d)
python3.11 -m zipfile -e "$kit" "$evaluation/kit"
cd "$evaluation/kit"
python3.11 -m venv "$evaluation/venv"
py="$evaluation/venv/bin/python"
"$py" -m pip --isolated --disable-pip-version-check install --no-index --no-cache-dir --require-hashes --find-links=deps -r dependencies.lock
"$py" -m pip --isolated --disable-pip-version-check install --no-index --no-cache-dir --no-deps ./l28_independent_rc-2.0.0rc6-py3-none-any.whl
"$py" -IB verify_evaluation.py
```

The installed check validates the ratified opening, both retained fixture authorizations on each of two migration envelopes, cross-domain rejection and the startup lock. It generates no signatures, work proofs or payments. Existing RC5 history replay results remain available in the historical evaluation guide.

## Independent validator decisions

Each operator authenticates the project ratifier public key separately. The opening SHA-256 is over the canonical inner state. The artifact SHA-256 is over the canonical signed envelope. The descriptor SHA-256 is over its exact bytes.

| Commitment | Value |
| --- | --- |
| Project ratifier public key | `5022361621451d20874298b1101c689fd8b3d74ccc940cfbc56f18d22f646cd6` |
| Opening | `1e0b10dfc577bb311b8bf9d5e4b84b802424c6fbfb76a81b3c70922365dc3a4e` |
| Ratification artifact | `c5ea7c23f3a0e66926c85607b63c5be6fb28dc81998d77672a68d06975afa6de` |
| Final descriptor | `884485eaed633ee57401e588d6cdca418a15db773ab6601ed7099cfe2767078e` |

On their own host each operator selects a distinct validator ID and uses trusted owner-only storage with fsync and hard-link support. Run these commands from the extracted kit with the same `py` variable. The second operator sets `validator=validator-b`. Stop if the store already exists; preserve any previous decision.

```sh
set -eu
validator=validator-a
store="$HOME/l28-opening-$validator"
pin=c5ea7c23f3a0e66926c85607b63c5be6fb28dc81998d77672a68d06975afa6de
umask 077
mkdir -m 700 "$store"
printf '{"validator":"%s","scope":"project","opening_sha256":"1e0b10dfc577bb311b8bf9d5e4b84b802424c6fbfb76a81b3c70922365dc3a4e","ratifier_key":"5022361621451d20874298b1101c689fd8b3d74ccc940cfbc56f18d22f646cd6"}\n' "$validator" > "$store/policy.json"
"$py" -IB -m coin.v2_bootstrap_consensus profile final-production
"$py" -IB -m coin.v2_ratification verify --store "$store" --artifact v2_rc_opening_ratification.json
```

Review the returned pins against the authenticated values above. Only an operator who independently accepts this opening runs the next command once. After an interruption, read back the existing record before any other action.

```sh
"$py" -IB -m coin.v2_ratification adopt --store "$store" --artifact v2_rc_opening_ratification.json --artifact-sha256 "$pin"
"$py" -IB -m coin.v2_ratification readback --store "$store" --artifact-sha256 "$pin"
```

Compare authenticated readbacks from both operators. Validator IDs differ; decision, project scope, ratifier, opening and artifact pins must agree. Each retains their own adoption digest. These records concern the opening. Full descriptor adoption, production consensus and release activation are separate decisions.

## Rebuild

From an authenticated source checkout supply a directory per target containing its three dependency wheels from the lock. To reuse an authenticated kit, use its extracted `deps` directory. With `MAC_WHEELS`, `ARM_WHEELS` and `X86_WHEELS` pointing to those directories, run:

```sh
out=$(mktemp -d)
python3.11 -B tools/build_independent_rc.py "$out" --mac-wheelhouse "$MAC_WHEELS" --linux-arm64-wheelhouse "$ARM_WHEELS" --linux-x86-64-wheelhouse "$X86_WHEELS"
sums="$PWD/release/evaluation-rc6/SHA256SUMS"
(cd "$out" && shasum -a 256 -c "$sums")
```
