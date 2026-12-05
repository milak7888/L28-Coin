# SPDX-License-Identifier: Apache-2.0
"""Construct and authenticate the public, disposable candidate delivery manifest."""
import argparse
import hashlib
import json
from pathlib import Path
import re

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from tools import build_independent_rc as builder
from coin import v2_bootstrap_consensus as rc

DOMAIN = b"L28/V2/CANDIDATE-RELEASE/1\0"
SOURCE_BASE = "81d519ca96a2ae5499721c20b0d9e1fc4e526a0c"
ACCEPTED_MANIFEST_SHA256 = "5d0ca034a3caa51f33679ea8ed87bc57f8af6c8f4130e79fae1145261143d3f3"
NAMES = (builder.WHEEL, *(f"l28-candidate-{builder.VERSION}-{target}-cp311.zip"
                         for target in ("macos-arm64", "linux-arm64", "linux-x86_64")))


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def provenance():
    rc.require(rc.SELECTOR == "atoms", "atom_release_profile_required")
    anchor, _ = rc.bootstrap()
    root = builder.ROOT
    accepted = root / "release/hybrid-private-trial-rc5/candidate-manifest.json"
    rc.require(sha(accepted) == ACCEPTED_MANIFEST_SHA256, "wrong_accepted_manifest")
    original = json.loads(accepted.read_bytes())["source_files"]
    files = [f"coin/{name}.py" for name in builder.MODULES] + list(builder.ASSETS)
    files += ["tools/build_independent_rc.py", "tools/candidate_release_manifest.py",
              "release/independent-v2-rc1/dependencies.lock", "docs/l28_final_release_candidate.md",
              "reports/integrated_policy_public_replay.json", "tools/verify_installed_final_rc.py", "reports/payment_economics_execution.json",
              "docs/v2_wallet_native_commerce_rc.md", "docs/v2_bootstrap_consensus_rc.md",
              "docs/v2_peer_network_rc.md", "LICENSE", "NOTICE"]
    files += ["reports/hybrid_ownership_public_execution.tar.gz", "release/independent-v2-rc1/OPERATOR.md"]
    files += ["tools/build_rc5_linux_x86_64.py", "tools/verify_rc5_linux_x86_64.sh",
              "tests/test_v2_hybrid_ownership.py", "tests/fixtures/rfc10073_mldsa44_ed25519_public.json"]
    source_files = {name: sha(root / name) for name in files}
    sanitized = {"coin/persistent_disposable_testnet_node.py", "coin/public_testnet_service_demo.py"}
    for name in [f"coin/{module}.py" for module in builder.MODULES] + list(builder.ASSETS):
        if name not in sanitized:
            rc.require(original[name] == source_files[name], "unrelated_runtime_drift")
    review = rc.quarantined_descriptor()
    proposal = rc.integrated_proposal()
    return dict(profile="l28/hybrid-private-trial-release/1",
                hybrid_anchor=rc.HYBRID_PIN, private_trial_anchor=rc.PRIVATE_TRIAL_PIN,
                private_trial_descriptor=rc.quarantined_descriptor(hybrid=True, private_trial=True), test_only=True, source_parent=SOURCE_BASE,
                atom_anchor=anchor["id"], atom_descriptor={k: v for k, v in anchor.items() if k != "id"},
                atoms_per_l28=rc.SCALE,
                source_files=source_files, source_sha256=rc.digest(source_files),
                review_descriptor=review, review_anchor=rc.digest(review),
                opening_sha256=rc.r.PIN, verification_anchor=rc.digest(rc.candidate_anchor(verification=True)),
                production_descriptor=proposal, production_proposal=rc.digest(proposal),
                lock_sha256=sha(root/"release/independent-v2-rc1/dependencies.lock"))


def manifest(directory):
    from zipfile import ZipFile
    with ZipFile(directory / builder.WHEEL) as package:
        for module in builder.MODULES:
            path = f"coin/{module}.py"
            rc.require(package.read(path) == (builder.ROOT / path).read_bytes(), "wheel_source_mismatch")
        for path in builder.ASSETS:
            rc.require(package.read("coin/_rc/" + path) == (builder.ROOT / path).read_bytes(), "asset_mismatch")
    return dict(**provenance(), artifacts={name: sha(directory/name) for name in NAMES})


def verify(directory, record, pin):
    rc.require(re.fullmatch("[0-9a-f]{64}", pin) is not None, "invalid_release_pin")
    body = record["body"]
    Ed25519PublicKey.from_public_bytes(bytes.fromhex(pin)).verify(
        bytes.fromhex(record["signature"]), DOMAIN + rc.encode(body))
    expected = provenance()
    rc.require(set(body) == set(expected) | {"artifacts"}
               and all(body[key] == value for key, value in expected.items())
               and set(body["artifacts"]) == set(NAMES), "wrong_release_provenance")
    rc.require(all(body["artifacts"][name] == sha(directory/name) for name in NAMES), "artifact_hash_mismatch")
    return dict(test_release_verified=True, manifest_sha256=rc.digest(body))


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("directory", type=Path)
    cli.add_argument("--signed", type=Path)
    cli.add_argument("--public-key")
    args = cli.parse_args()
    if bool(args.signed) != bool(args.public_key):
        cli.error("signed manifest and independent public key must be supplied together")
    print(rc.encode(verify(args.directory, json.loads(args.signed.read_bytes()), args.public_key)
                    if args.signed else manifest(args.directory)).decode())
