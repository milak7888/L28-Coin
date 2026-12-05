> Historical RC5 record. For the current source, use the [RC6 instructions](rc6-evaluation.md). RC5 rebuild commands below apply to the earlier sanitized RC5 snapshot.

# Evaluating L28 RC5

RC5 is an experimental, valueless private-trial candidate. The accepted implementation is `81d519ca96a2ae5499721c20b0d9e1fc4e526a0c`. This publication candidate contains the source and packaging inputs recorded in the [publication manifest](../../release/rc5-experimental/publication-manifest.json). The separately preserved public commit `85661643758cba18492e6f1913ea957e5e786e26` contains the earlier disposable beta. See the [release notes](../../release/rc5-experimental/RELEASE-NOTES.md) for distribution status.

## Choose and authenticate a kit

Use a native, non-root CPython 3.11 environment with venv and ensurepip. Both Linux targets require glibc 2.34 or later. Select the kit for the operating system and CPU running Python. The verified Windows-hosted installation ran **inside x86-64 Linux under WSL2**. Native Windows has no verified kit here.

| Platform | Exact ZIP filename | SHA-256 of unopened ZIP |
| --- | --- | --- |
| macOS ARM64 | `l28-candidate-2.0.0rc5-macos-arm64-cp311.zip` | `6db403efb7852c0c9e6aaf7b3f50e2bea39a910c20deeb55361637a9466b6b2e` |
| Linux ARM64 | `l28-candidate-2.0.0rc5-linux-arm64-cp311.zip` | `ac3ad5e353ff037fbfa5cdba8b3b81b5b4cd99497fdbb2788fb623e48c4f8370` |
| Linux x86-64 | `l28-candidate-2.0.0rc5-linux-x86_64-cp311.zip` | `2064c858b421e9ca68d41f24569298328fd87800afbcae20f8b06eb9ed8e976e` |

The three-platform publication manifest has SHA-256 `56e68b57e53c65ac17515db1dac92dd33dc17784dded65419627ff03b13ec594`. All three kits carry the same application wheel, `l28_independent_rc-2.0.0rc5-py3-none-any.whl`, SHA-256 `e3fdc8db58720e9a0aee5f76ef635e6d25443548e46447bffd4d2fc192ff21f2`. Locked native dependency wheels differ by platform. Rebuilds yielded byte-identical ZIPs. The manifest is unsigned. Authenticate the expected digest through an independent trusted source before executing any kit contents.

## Offline installation and replay

These instructions apply after you obtain an authenticated kit. Use a new private directory outside the checkout. Start with the unopened ZIP there, set `kit` to its exact filename from the table, and `expected` to the independently obtained ZIP digest. Run this block in Bash. It stops on mismatch or an existing extraction directory.

```bash
set -eu
umask 077
python3.11 -I - "$kit" "$expected" <<'PY'
import hashlib, pathlib, sys, zipfile
archive = pathlib.Path(sys.argv[1])
if hashlib.sha256(archive.read_bytes()).hexdigest() != sys.argv[2]:
    raise SystemExit("Kit SHA-256 mismatch")
destination = pathlib.Path("rc5-review")
destination.mkdir(mode=0o700)
with zipfile.ZipFile(archive) as kit:
    kit.extractall(destination)
PY
cd rc5-review
```

**Linux x86-64.** In that shell, run the kit's verifier. It creates a fresh environment, installs from the bundled wheels offline, verifies the published hybrid vectors, and checks the three replay commitments. A successful run prints `RC5_NATIVE_X86_64_HOST_PASS` and writes `installed-results.json` and `vector-results.log`.

```bash
bash tools/verify_rc5_linux_x86_64.sh
```

**macOS ARM64 and Linux ARM64.** In the extracted kit, use the platform's bundled dependency lock and run the installed verifier. Use a clean shell without trial credentials. The application wheel has already been authenticated as part of the ZIP.

```bash
python3.11 -m venv .venv
.venv/bin/python -I -m pip --isolated --disable-pip-version-check install --no-index --find-links ./deps --require-hashes -r dependencies.lock
.venv/bin/python -I -m pip --isolated --disable-pip-version-check install --no-index --no-deps ./l28_independent_rc-2.0.0rc5-py3-none-any.whl
.venv/bin/python -I -m pip --isolated --disable-pip-version-check check
L28_V2_PROFILE=atoms L28_SERVICE_PRICE_ATOMS=1 .venv/bin/python -I verify_installed.py > installed-results.json
```

Require a successful exit. Compare each full-replay state hash with the corresponding row. Replay uses temporary stores and retained public proofs, signed transactions and receipts. It requires no new payments, mining, signing keys or peer connections.

| History | Blocks | Expected final state SHA-256 |
| --- | ---: | --- |
| Atom economics | 25 | `3b1efad37230d2fad6c2f2f7d6d9119fee7d81525fb1d80215bdda1423c25fa4` |
| Integrated policy review | 322 | `0f12050760ed29d77424be47113c3b0faf757200255a27eeb723ade961b5b323` |
| Hybrid monetary ownership | 302 | `5e0d05e58ecca9f505541d60d419a313683a25db0870840e739daec2885a0732` |

## Check source provenance

The [publication manifest](../../release/rc5-experimental/publication-manifest.json) maps each reviewed source path to a SHA-256 digest. From the root of this source candidate, check the file contents independently:

```sh
python3 - <<'PY'
import hashlib
import json
from pathlib import Path

manifest = json.loads(Path("release/rc5-experimental/publication-manifest.json").read_bytes())
for name, expected in manifest["source_files"].items():
    if hashlib.sha256(Path(name).read_bytes()).hexdigest() != expected:
        raise SystemExit(f"Source mismatch: {name}")
print("All manifest source hashes match")
PY
```

The publication is a standalone Git snapshot. The [original RC5 manifest](../../release/hybrid-private-trial-rc5/candidate-manifest.json) identifies the accepted build. To rebuild the replacements from the public checkout with CPython 3.11 and locked dependency wheels, set `MAC_WHEELS`, `ARM_WHEELS` and `X86_WHEELS` to the corresponding offline wheel directories. Choose a fresh output directory and run:

```sh
set -eu
out="$(mktemp -d)"
python3.11 tools/build_independent_rc.py "$out" --mac-wheelhouse "$MAC_WHEELS" --linux-arm64-wheelhouse "$ARM_WHEELS"
python3.11 tools/build_rc5_linux_x86_64.py "$X86_WHEELS" "$out" --base-kit "$out/l28-candidate-2.0.0rc5-linux-arm64-cp311.zip"
sums="$PWD/release/rc5-experimental/SHA256SUMS"
(cd "$out" && shasum -a 256 -c "$sums")
```


## What the evidence establishes

| Capability | Evidence and boundary |
| --- | --- |
| Installation | The replacement wheel reproduced all three histories on macOS ARM64. Native Linux installation evidence is retained for the earlier RC5 bytes. Each x86-64 operator result reported 47 verified installed files. Public peering is disabled by default and production startup is locked. |
| Mining and settlement | Quarantined histories exercise proof of work, canonical validation, fees and reversal under reorganization. Six-confirmation funding, delivery and payout floors and a 288-block dispute window were exercised in the policy-review profile. Those values have no production adoption. |
| Commerce and channels | Separate disposable executions demonstrated an atom-priced service purchase, paid channel updates, cooperative and disputed exits, and interrupted delivery recovery. Replaying a retained receipt checks the original delivery. A fresh positive RC5 hybrid private-trial purchase on independent hosts remains outstanding. |
| Custody and hybrid authorization | The quarantined hybrid workload exercised joint funding, 20 updates and challenged payout. Recovery tests fenced retired devices through the compliant signer. Physical device loss with an independently retained live witness remains unverified. |
| Economic limits | Channel updates have zero protocol fee. Funding, replenishment and disputes still consume base-layer capacity and may incur fees. The tested workload missed the proposed 1% fee target. Sustainable fee demand and miner income after subsidy reductions remain unverified. |

See the [replacement installed replay](../../release/rc5-experimental/installed-replay.json). Original RC5 evidence is included for [ARM64 installation](../../reports/hybrid_private_trial_integration.json), [x86-64 installation](../../reports/rc5_linux_x86_64_compatibility.json), [channel commerce](../../reports/v2_channel_commerce.json), [atom economics](../../reports/payment_economics_execution.json) and [integrated policy](../../reports/integrated_policy_and_public_peer_candidate.json). The [earlier testnet guide](../public_testnet_release_v0.1.md) and [M2M protocol index](../m2m/README.md) describe their own versions.

## Release gates

A private, valueless trial still needs independent operators to demonstrate custody recovery, timely dispute inclusion by independent miners, synchronization and a fresh-node join after founder disconnection, and an A-to-B-to-C purchase chain using earned L28. Positive exact-production-domain verification, independent public peer operation, governed consensus adoption, release-integrity signing and publication also remain outstanding. Local demonstrations and installed replay cover narrower scopes. [Volunteer for the trial](../../CONTRIBUTING.md#independent-operator-trial) or [report a security concern](../../SECURITY.md).
