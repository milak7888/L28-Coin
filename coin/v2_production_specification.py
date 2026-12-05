# SPDX-License-Identifier: Apache-2.0
"""Pinned, verification-only production specification. No signer or node startup."""
import hashlib
import json
import os
import stat

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from coin import offline_consensus_vectors as vectors
from coin import v2_hybrid_ownership as hybrid
from coin import v2_ratification as ratification
from coin.tx_validation import FINAL_DESCRIPTOR_PIN, OPENING_MIGRATION, REVIEW_NETWORK, compute_tx_id

MIGRATION = OPENING_MIGRATION


def descriptor():
    path = ratification.opening.DATA_ROOT / "release/v2_final_production_descriptor.json"
    raw = path.read_bytes()
    ratification.require(hashlib.sha256(raw).hexdigest() == FINAL_DESCRIPTOR_PIN, "wrong_final_descriptor")
    spec = json.loads(raw)
    ratification.require(vectors.encode(spec) == raw, "noncanonical_final_descriptor")
    return spec


def require_pinned_anchor(anchor):
    ratification.require(anchor.get("id") == FINAL_DESCRIPTOR_PIN and
                         vectors.digest({k: v for k, v in anchor.items() if k != "id"}) == FINAL_DESCRIPTOR_PIN,
                         "wrong_policy_descriptor")


def verified_anchor():
    from coin import v2_bootstrap_consensus as rc
    spec = descriptor()
    opened = rc.verified_opening()
    owner = spec["opening_state"]["legacy_owner"]
    scale = spec["atoms_per_l28"]
    rc.require(opened["opening_sha256"] == spec["opening"] and
               rc.opening_ledger.ARTIFACT == spec["artifact"] and
               rc.opening_ledger.RATIFIER == spec["ratifier"] and
               opened["creator"] == dict(address=owner["address"], public_key=owner["public_key"],
                                          amount=spec["historical_circulation_l28"]) and
               rc._derive_address(owner["public_key"]) == owner["address"] and
               opened["creator"]["amount"] * scale == owner["balance_atoms"] and
               opened["treasury"] == dict(restriction=spec["treasury_address"], amount=spec["locked_treasury_l28"]) and
               opened["issued_accounting"] * scale == spec["opening_state"]["issued_atoms"] and
               opened["opening_issuance"] == spec["opening_state"]["opening_issuance_atoms"] == 0,
               "wrong_production_opening")
    return dict(spec, id=FINAL_DESCRIPTOR_PIN), opened


def migration_fields(tx, now):
    spec = descriptor()
    rule = spec["legacy_migration"]
    owner = spec["opening_state"]["legacy_owner"]
    names = rule["body_fields"]
    require = ratification.require
    require(set(tx) == set(names) | {"legacy_signature", "hybrid_signature", "id"} and
            tx["type"] == MIGRATION and tx["network"] == REVIEW_NETWORK and
            tx["checkpoint"] == FINAL_DESCRIPTOR_PIN, "wrong_migration_context")
    public = tx["receiver_public_key"]
    require(tx["sender"] == owner["address"] and tx["public_key"] == owner["public_key"] and
            ratification.hex_value(public, 2 * hybrid.PUBLIC_SIZE) and public[-64:] != owner["public_key"] and
            tx["receiver"] == hybrid.address(bytes.fromhex(public)), "wrong_migration_owner")
    require(type(tx["amount"]) is int and tx["amount"] == owner["balance_atoms"] and
            type(now) is int and type(tx["timestamp"]) is int and
            spec["timestamp"] <= tx["timestamp"] <= now < 2**64 and ratification.hex_value(tx["nonce"], 64) and
            ratification.hex_value(tx["legacy_signature"], 128) and
            ratification.hex_value(tx["hybrid_signature"], 2 * hybrid.SIGNATURE_SIZE) and
            tx["id"] == compute_tx_id(tx), "invalid_migration")
    return tx["sender"], tx["nonce"]


def verify_migration(tx):
    # Bind ownership even when this verifier is called independently of ledger admission.
    migration_fields(tx, tx["timestamp"])
    spec = descriptor()
    body = vectors.encode({key: tx[key] for key in spec["legacy_migration"]["body_fields"]})
    domains = spec["signing_domains"]
    try:
        Ed25519PublicKey.from_public_bytes(bytes.fromhex(spec["opening_state"]["legacy_owner"]["public_key"])).verify(
            bytes.fromhex(tx["legacy_signature"]), domains["migration_legacy"].encode() + body)
        hybrid.verify(bytes.fromhex(tx["receiver_public_key"]), bytes.fromhex(tx["hybrid_signature"]),
                      domains["migration_hybrid"].encode() + body)
    except (InvalidSignature, ValueError):
        return False
    return True


def verify_transfer(tx):
    from coin import v2_bootstrap_consensus as rc
    rc.check_transfer_fields(tx, FINAL_DESCRIPTOR_PIN, REVIEW_NETWORK, tx["timestamp"], allow_expiry=True)
    domain = descriptor()["signing_domains"]["transfer"].encode()
    rc.verify_owner_bytes(tx["public_key"], tx["signature"], domain + vectors.encode(rc.signed_body(tx)), hybrid=True)
    return True


def read_block(path):
    from coin.v2_bootstrap_consensus import MAX_BYTES
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as stream:
        ratification.require(stat.S_ISREG(os.fstat(fd).st_mode), "regular_block_file_required")
        raw = stream.read(MAX_BYTES + 1)
    ratification.require(len(raw) <= MAX_BYTES, "oversize_block")
    block = json.loads(raw)
    ratification.require(raw == vectors.encode(block), "noncanonical_block")
    return block


def replay(blocks):
    """Validate parent-first public blocks and project the work-selected history in temporary storage."""
    from coin import v2_bootstrap_consensus as rc
    anchor, opening = verified_anchor()
    by_id = {}
    for block in blocks:
        rc.require(type(block) is dict and type(block.get("header")) is dict, "malformed_block")
        header = block["header"]
        rc.require(header.get("network") == anchor["network"] and header.get("checkpoint") == anchor["id"]
                   and header.get("profile") == anchor["profile"], "wrong_production_context")
        rc.admit_time(header.get("timestamp"), anchor)
        rc.insert_block(by_id, rc.digest(header), block, anchor["id"])
    return rc.summarize(anchor, opening, by_id)
