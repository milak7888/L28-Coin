# SPDX-License-Identifier: Apache-2.0
"""Verify the installed evaluation package and retained public migration, offline."""
import hashlib
import json
import os
import platform
from importlib import metadata
from pathlib import Path
import subprocess
import sys

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from coin import v2_bootstrap_consensus as rc, v2_hybrid_ownership as hybrid
from coin import v2_production_specification as production


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def main():
    require(sys.prefix != sys.base_prefix and sys.version_info[:2] == (3, 11), "use a clean CPython 3.11 venv")
    require(Path(production.__file__).resolve().is_relative_to(Path(sys.prefix).resolve()), "installed code required")
    require(metadata.version("l28-independent-rc") == "2.0.0rc6", "wrong package version")
    descriptor, opening = production.verified_anchor()
    require(descriptor["id"] == "884485eaed633ee57401e588d6cdca418a15db773ab6601ed7099cfe2767078e"
            and opening["opening_sha256"] == "1e0b10dfc577bb311b8bf9d5e4b84b802424c6fbfb76a81b3c70922365dc3a4e",
            "incorrect descriptor or opening")
    kit = Path(__file__).resolve().parent
    public = (kit / "production_migration_execution.json").read_bytes()
    require(hashlib.sha256(public).hexdigest() == "0319b976400416d2bd35056be073435cac1da26975b91bc88fc3d2c4bddcf70a",
            "wrong retained fixture")
    evidence = json.loads(public)
    fixture = evidence["fixture_descriptor"]
    require(rc.digest(fixture) == evidence["fixture_pin"] != descriptor["id"], "wrong fixture context")
    for tx in evidence["envelopes"]:
        body = rc.encode({k: tx[k] for k in descriptor["legacy_migration"]["body_fields"]})
        require(tx["id"] == rc.compute_tx_id(tx) and tx["network"] == fixture["network"]
                and tx["checkpoint"] == evidence["fixture_pin"]
                and tx["public_key"] == fixture["opening_state"]["legacy_owner"]["public_key"], "wrong envelope")
        Ed25519PublicKey.from_public_bytes(bytes.fromhex(tx["public_key"])).verify(
            bytes.fromhex(tx["legacy_signature"]), fixture["signing_domains"]["migration_legacy"].encode() + body)
        hybrid.verify(bytes.fromhex(tx["receiver_public_key"]), bytes.fromhex(tx["hybrid_signature"]),
                      fixture["signing_domains"]["migration_hybrid"].encode() + body)
        try:
            production.verify_migration(tx)
        except ValueError as exc:
            require("wrong_migration_context" in str(exc), "unexpected rejection")
        else:
            raise ValueError("fixture accepted in production domain")
    report = subprocess.run([sys.executable, "-IB", "-m", "coin.v2_bootstrap_consensus", "profile", "effective"],
                            env=dict(os.environ, L28_V2_PROFILE="production"), capture_output=True)
    require(report.returncode and b"production_profile_has_no_governed_adoption" in report.stderr, "startup lock")
    print(json.dumps(dict(status="INSTALLED_EVALUATION_PASS", system=platform.system(),
                          architecture=platform.machine(), python=platform.python_version(),
                          descriptor=descriptor["id"], opening=opening["opening_sha256"],
                          fixture_envelopes=len(evidence["envelopes"]), production_startup="LOCKED"), sort_keys=True))


if __name__ == "__main__":
    main()
