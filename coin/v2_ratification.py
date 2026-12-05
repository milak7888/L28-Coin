# SPDX-License-Identifier: Apache-2.0
"""Offline verification of a detached L28 opening-state ratification and local adoption."""

import argparse
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile

from coin import v2_opening_state as opening
from coin.offline_consensus_vectors import Rejected, digest, encode
from coin.two_agent_service_transaction_demo import DemoError, _verify_domain

MODULE = "coin.v2_ratification"
PIN = "1e0b10dfc577bb311b8bf9d5e4b84b802424c6fbfb76a81b3c70922365dc3a4e"
TEST_PUBLIC = "043bb28f003748bffc311911d29feb79a72ac12be3de5645de9143d30a530407"
DOMAIN = b"L28/V2/OPENING-RATIFICATION/v0.1\x00"
PROFILE = "l28/opening-ratification/0.1"
RECORD = "adoption.json"
require = opening.require


def read_public(path, *, trusted_config=False):
    # Bound the actual read, including when the supplied path is a pipe or device.
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        metadata = os.fstat(fd)
        require(stat.S_ISREG(metadata.st_mode), "public_file_required")
        if trusted_config:
            require(metadata.st_uid == os.getuid() and metadata.st_mode & 0o022 == 0,
                    "unsafe_validator_policy")
        raw = stream.read(16385)
    require(len(raw) <= 16384, "public_file_too_large")
    return json.loads(raw.decode("utf-8"), object_pairs_hook=opening.prospective.catalog._reject_duplicate_keys)


def hex_value(value, length):
    return isinstance(value, str) and re.fullmatch(f"[0-9a-f]{{{length}}}", value) is not None


def local_policy(store):
    mode = store.lstat()
    require(stat.S_ISDIR(mode.st_mode) and mode.st_uid == os.getuid() and mode.st_mode & 0o077 == 0,
            "private_validator_directory_required")
    policy = read_public(store / "policy.json", trusted_config=True)
    require(isinstance(policy, dict) and set(policy) == {"validator", "scope", "opening_sha256", "ratifier_key"},
            "invalid_validator_policy")
    require(isinstance(policy["validator"], str) and re.fullmatch("[a-z][a-z0-9-]{0,62}", policy["validator"]),
            "invalid_validator_identity")
    key, scope = policy["ratifier_key"], policy["scope"]
    require(policy["opening_sha256"] == PIN and hex_value(key, 64), "missing_or_wrong_authority_pin")
    require(scope in ("test-only", "project") and ((scope == "test-only") == (key == TEST_PUBLIC)),
            "ratifier_scope_mismatch")
    require(scope != "project" or key not in (opening.TEST_CREATOR, opening.TEST_PROVIDER),
            "public_test_key_forbidden")
    return policy


def verify(artifact, policy):
    require(isinstance(artifact, dict) and set(artifact) == {"body", "signature"}, "unsigned_or_unknown_artifact")
    body, signature = artifact["body"], artifact["signature"]
    require(isinstance(body, dict) and hex_value(body.get("declaration_id"), 64)
            and hex_value(signature, 128), "invalid_artifact_encoding")
    expected = {
        "profile": PROFILE, "decision": "ratify", "declaration_id": body["declaration_id"],
        "protocol": "2.0.0", "network": opening.NETWORK, "policy": opening.POLICY,
        "opening_sha256": policy["opening_sha256"], "scope": policy["scope"],
        "ratifier_key": policy["ratifier_key"],
    }
    require(body == expected, "ratification_binding_mismatch")
    # inspect_candidate checks the pinned public document, policy and opening economics.
    opening.inspect_candidate(policy["opening_sha256"])
    _verify_domain(domain=DOMAIN, body=dict(sorted(expected.items())),
                   public_key_hex=policy["ratifier_key"], signature_hex=signature)
    return digest(artifact)


def decision(policy, artifact):
    artifact_id = verify(artifact, policy)
    return {"profile": "l28/local-opening-adoption/0.1", "decision": "adopt",
            "validator": policy["validator"], "scope": policy["scope"], "opening_sha256": PIN,
            "artifact_sha256": artifact_id, "artifact": artifact}


def readback(store, policy, accepted_id):
    stored = read_public(store / RECORD)
    require(isinstance(stored, dict) and "artifact" in stored, "invalid_stored_decision")
    expected = decision(policy, stored["artifact"])
    require(encode(stored) == encode(expected) and expected["artifact_sha256"] == accepted_id,
            "stored_decision_mismatch")
    return stored


def adopt(store, policy, artifact, accepted_id):
    record = decision(policy, artifact)
    require(record["artifact_sha256"] == accepted_id, "explicit_artifact_pin_mismatch")
    destination = store / RECORD
    if os.path.lexists(destination):
        existing = read_public(destination)
        raise Rejected("duplicate_adoption" if existing == record else "conflicting_adoption")
    publish_once(store, RECORD, record)
    return record


def publish_once(store, filename, record):
    """Publish a complete record without replacing an existing directory entry."""
    destination = store / filename
    with tempfile.NamedTemporaryFile(dir=store, prefix=".pending-") as pending:
        pending.write(encode(record) + b"\n")
        pending.flush()
        os.fchmod(pending.fileno(), 0o400)
        os.fsync(pending.fileno())
        os.link(pending.name, destination)
    fd = os.open(store, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def report(record):
    return {"validator": record["validator"], "scope": record["scope"], "decision": record["decision"],
            "ratifier_key": record["artifact"]["body"]["ratifier_key"], "opening_sha256": PIN,
            "artifact_sha256": record["artifact_sha256"], "adoption_sha256": digest(record),
            "pid": os.getpid()}


def agreement(stores, artifact_id):
    require(not stores[0].samefile(stores[1]), "distinct_stores_required")
    votes = []
    for store in stores:
        result = subprocess.run([sys.executable, "-B", "-m", MODULE, "readback", "--store",
                                 str(store.absolute()), "--artifact-sha256", artifact_id],
                                cwd=opening.ROOT, capture_output=True, timeout=15)
        require(result.returncode == 0, "validator_readback_rejected")
        votes.append(json.loads(result.stdout))
    a, b = votes
    require(a["validator"] != b["validator"] and a["pid"] != b["pid"], "distinct_validators_required")
    require(all(a[key] == b[key] for key in ("scope", "ratifier_key", "opening_sha256", "artifact_sha256", "decision"))
            and a["artifact_sha256"] == artifact_id, "validator_disagreement")
    return {"status": "two_local_adoptions_verified", "scope": a["scope"], "artifact_sha256": artifact_id,
            "validators": votes}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for command in ("verify", "adopt", "readback", "agreement"):
        arg = sub.add_parser(command)
        if command == "agreement":
            arg.add_argument("--stores", type=Path, nargs=2, required=True)
        else:
            arg.add_argument("--store", type=Path, required=True)
        if command in ("verify", "adopt"):
            arg.add_argument("--artifact", type=Path, required=True)
        if command != "verify":
            arg.add_argument("--artifact-sha256", required=True)
    args = parser.parse_args()
    try:
        if args.command == "agreement":
            result = agreement(args.stores, args.artifact_sha256)
        else:
            policy = local_policy(args.store)
            if args.command == "readback":
                result = report(readback(args.store, policy, args.artifact_sha256))
            else:
                artifact = read_public(args.artifact)
                if args.command == "verify":
                    result = {"status": "signature_verified_against_local_pin", "scope": policy["scope"],
                              "validator": policy["validator"], "artifact_sha256": verify(artifact, policy)}
                else:
                    result = report(adopt(args.store, policy, artifact, args.artifact_sha256))
        print(json.dumps(result, sort_keys=True, allow_nan=False))
    except (Rejected, DemoError) as exc:
        parser.exit(1, f"Rejected: {exc}\n")
    except (OSError, ValueError, TypeError, RecursionError, subprocess.SubprocessError,
            opening.prospective.catalog.PublicTestnetError):
        parser.exit(1, "Rejected: invalid or unavailable public input or validator store\n")


if __name__ == "__main__":
    main()
