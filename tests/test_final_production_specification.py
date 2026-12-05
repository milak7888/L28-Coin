# SPDX-License-Identifier: Apache-2.0
"""Verification of public data only. No private keys or proof searches."""
import asyncio
import base64
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile

import pytest

from coin import v2_bootstrap_consensus as rc
from coin import v2_commerce_wallet as wallet
from coin import v2_payment_channel as channel
from coin import v2_production_specification as spec
from coin.tx_validation import compute_tx_id, validate_transaction

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def envelope():
    doc = spec.descriptor()
    owner = doc["opening_state"]["legacy_owner"]
    vector = json.loads((ROOT / "tests/fixtures/rfc10073_mldsa44_ed25519_public.json").read_bytes())
    public = base64.b64decode(vector["pk"])
    tx = dict(type=spec.MIGRATION, network=doc["network"], checkpoint=rc.FINAL_DESCRIPTOR_PIN,
              sender=owner["address"], public_key=owner["public_key"], receiver=spec.hybrid.address(public),
              receiver_public_key=public.hex(), amount=owner["balance_atoms"], nonce="3"*64,
              timestamp=doc["timestamp"], legacy_signature="00"*64,
              hybrid_signature=base64.b64decode(vector["s"]).hex())
    return dict(tx, id=compute_tx_id(tx))


def test_verified_opening():
    doc = spec.descriptor()
    view = spec.replay([])
    opening = doc["opening_state"]
    assert view["anchor"] == rc.digest(doc) == rc.FINAL_DESCRIPTOR_PIN
    assert view["balances"] == {opening["legacy_owner"]["address"]: 2324584000000, rc.TREASURY: 500000000000}
    assert view["issued"] == sum(view["balances"].values()) == 2824584000000
    assert view["transaction_count"] == view["block_count"] == opening["opening_issuance_atoms"] == 0
    assert opening["historical_provenance"] == "PROVENANCE_NOT_ESTABLISHED"
    assert view["state_sha256"] == "1fd36329ab12d7f52646427cae7583e231be190984081e50d251076facce0a48"


@pytest.mark.parametrize("alter", [
    {"amount": 1}, {"public_key": "9"*64}, {"sender": rc.TREASURY}, {"receiver": rc.TREASURY},
    {"legacy_signature": ""}, {"hybrid_signature": "0"*128}, {"checkpoint": rc.PRIVATE_TRIAL_PIN},
    {"network": rc.PRIVATE_TRIAL_NETWORK}, {"amount": True}, {"timestamp": rc.EPOCH+2},
    {"fee": 0}, {"receiver_public_key": "0"*64}, {},  # well-formed with invalid authorizations
])
def test_rejection_preserves_whole_state(envelope, alter):
    anchor, opening = spec.verified_anchor()
    tx = dict(envelope, **alter)
    tx["id"] = compute_tx_id(tx)
    with rc.branch(anchor, opening, {}, []) as book:
        book.block_time = rc.EPOCH+1
        before = book.commitment(anchor["height"])
        with pytest.raises(ValueError):
            asyncio.run(rc.apply_transfer(book, anchor, book.block_time, tx))
        assert book.commitment(anchor["height"]) == before


def test_exact_fields_and_replay(envelope):
    doc = spec.descriptor()
    pair = spec.migration_fields(envelope, rc.EPOCH)
    assert pair == (doc["opening_state"]["legacy_owner"]["address"], envelope["nonce"])
    params = dict(current_balance_lookup=lambda *_: envelope["amount"], now_ts=rc.EPOCH,
                  seen_tx_lookup=lambda _: False, verify_signature=lambda _: pytest.fail("caller verifier used"))
    policy = rc.TxPolicy.for_final_specification(doc, parent=rc.FINAL_DESCRIPTOR_PIN, nonce_spent=lambda *_: True)
    assert validate_transaction(envelope, policy=policy, **params)[2] == "review_nonce_spent_or_unknown"
    params["seen_tx_lookup"] = lambda _: True
    assert validate_transaction(envelope, policy=policy, **params)[2] == "replay"
    assert not validate_transaction(envelope, policy=rc.TxPolicy(), **params)[0]
    params["seen_tx_lookup"] = lambda _: False
    policy = rc.TxPolicy.for_final_specification(doc, parent=rc.FINAL_DESCRIPTOR_PIN, nonce_spent=lambda *_: False)
    assert validate_transaction(envelope, policy=policy, **params)[2] == "bad_signature"
    reused = dict(envelope, receiver_public_key=envelope["receiver_public_key"][:-64] + envelope["public_key"])
    reused["receiver"] = spec.hybrid.address(bytes.fromhex(reused["receiver_public_key"]))
    reused["id"] = compute_tx_id(reused)
    assert validate_transaction(reused, policy=policy, **params)[2] == "invalid_review_transfer"


def test_legacy_has_no_ordinary_spending_path(envelope):
    tx = {k:v for k,v in envelope.items() if k not in ("receiver_public_key","hybrid_signature","type","legacy_signature")}
    tx["signature"] = envelope["legacy_signature"]
    tx["id"] = compute_tx_id(tx)
    with pytest.raises(ValueError):
        rc.check_transfer_fields(tx, rc.FINAL_DESCRIPTOR_PIN, rc.REVIEW_NETWORK, rc.EPOCH, allow_expiry=True)


def test_production_policy_and_startup(envelope):
    anchor, opening = spec.verified_anchor()
    assert channel.dispute_period(anchor) == 288
    for gate in ("DIRECT", "CHANNEL_FUNDING", "CHANNEL_PAYOUT"):
        assert wallet.confirmation_requirement(gate, 1, 1, descriptor=spec.descriptor()) == 6
    with pytest.raises(ValueError):
        channel.dispute_period(dict(anchor, challenge_blocks=12))
    with pytest.raises(ValueError):
        rc.TxPolicy.for_final_specification(dict(spec.descriptor(), min_target=True), parent=anchor["id"])
    result = subprocess.run([sys.executable, "-B", "-m", "coin.v2_bootstrap_consensus", "profile", "effective"],
                            env=dict(os.environ, L28_V2_PROFILE="production"), cwd=ROOT, capture_output=True)
    assert result.returncode and b"production_profile_has_no_governed_adoption" in result.stderr
    with pytest.raises(ValueError, match="production_mining_locked"):
        rc.mine_template(anchor, [], anchor["id"], envelope["receiver"], rc.EPOCH+1, [], 1, None)


def test_disposable_block_rejected():
    with tarfile.open(ROOT / "reports/hybrid_ownership_public_execution.tar.gz") as archive:
        block = json.load(archive.extractfile("block-1.json"))
    with pytest.raises(ValueError, match="wrong_production_context"):
        spec.replay([block])


def test_canonical_block_encoding(tmp_path):
    path = tmp_path / "block"
    path.write_bytes(b'{"header":{},"header":{}}')
    with pytest.raises(ValueError, match="noncanonical_block"):
        spec.read_block(path)


def test_header_validators_reject_easier_target(envelope):
    from coin import offline_consensus_validator_b as secondary
    anchor, _ = spec.verified_anchor()
    header = {key: anchor[key] for key in ("network", "policy", "profile")}
    header.update(height=100878, target=(1 << 254)-1, parent=anchor["id"], checkpoint=anchor["id"],
                  transactions="0"*64, state="0"*64, nonce=0, timestamp=rc.EPOCH+1,
                  fee_recipient=envelope["receiver"])
    for rules in (rc.pow_rules, secondary):
        with pytest.raises(ValueError, match="wrong_target"):
            rules.verify_header(header, [], anchor)
        with pytest.raises(ValueError, match="wrong_policy_descriptor"):
            rules.verify_header(header, [], dict(anchor, target=header["target"]))


@pytest.mark.parametrize("recipient", ["hybrid", "legacy", "treasury"])
def test_canonical_first_subsidy(envelope, recipient):
    anchor, opening = spec.verified_anchor()
    owner = {"hybrid": envelope["receiver"], "legacy": envelope["sender"], "treasury": rc.TREASURY}[recipient]
    height = anchor["height"]+1
    with rc.branch(anchor, opening, {}, []) as book:
        payment = rc.profile_coinbase(owner, height=height, timestamp=rc.EPOCH+1, nonce=0,
                                      network=anchor["network"], tag=anchor["id"], atoms=True)
        params = dict(policy=book.policy, now_ts=rc.EPOCH+1, current_balance_lookup=book._current_balance_lookup,
                      seen_tx_lookup=book._seen_tx_lookup, current_issued_lookup=lambda: book.issued_supply,
                      current_height_lookup=lambda: book.mint_height)
        assert validate_transaction(payment, **params)[0] is (recipient == "hybrid")
        payment["amount"] += 1
        payment["id"] = compute_tx_id(payment)
        assert not validate_transaction(payment, **params)[0]


def test_channel_domains_are_bound_to_funding(envelope):
    anchor, _ = spec.verified_anchor()
    terms = dict(network=anchor["network"], anchor=anchor["id"], opening=anchor["opening"],
                 keys=[envelope["receiver_public_key"], "11"*1344], deposits=[1, 1], nonces=["1"*64, "2"*64],
                 period=288)
    assert channel.validate_terms(terms, anchor)[0] == envelope["receiver"]
    state = channel.initial(terms)
    for kind in ("fund", "update", "close"):
        assert channel.payload(kind, terms, state, final=True) == (
            anchor["role_domains"][kind].encode() + rc.encode(dict(terms=terms, state=state)))
        with pytest.raises(ValueError):
            channel.verify_pair(kind, terms, state, [envelope["legacy_signature"]]*2, final=True)
    with pytest.raises(ValueError):
        channel.validate_terms(dict(terms, period=12), anchor)


def test_retained_migration_execution():
    """Recheck the public evidence without constructing a key or consuming an execution."""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    evidence = json.loads((ROOT / "reports/production_migration_execution.json").read_bytes())
    assert evidence["state"] == "DISPOSABLE_MIGRATION_PASS" and evidence["executions"] == 1
    assert evidence["primitive_calls"] == ["legacy_ed25519", "receiver_mldsa44", "receiver_ed25519"] * 2
    fixture = evidence["fixture_descriptor"]
    assert rc.digest(fixture) == evidence["fixture_pin"] != rc.FINAL_DESCRIPTOR_PIN
    assert fixture["network"] == "L28-DISPOSABLE-MIGRATION-01"
    assert fixture["opening"] == rc.digest(fixture["opening_state"])
    owner = fixture["opening_state"]["legacy_owner"]
    first, second = evidence["envelopes"]
    assert first["nonce"] != second["nonce"] and first["id"] != second["id"]
    assert owner["public_key"] == spec.ratification.opening.TEST_CREATOR
    for tx in (first, second):
        assert tx["type"] == spec.MIGRATION and tx["checkpoint"] == evidence["fixture_pin"]
        assert tx["network"] == fixture["network"] and tx["id"] == compute_tx_id(tx)
        assert tx["public_key"] == owner["public_key"] and tx["sender"] == rc._derive_address(tx["public_key"])
        assert tx["amount"] == owner["balance_atoms"]
        public = bytes.fromhex(tx["receiver_public_key"])
        assert tx["receiver"] == spec.hybrid.address(public) == first["receiver"]
        body = rc.encode({key: tx[key] for key in spec.descriptor()["legacy_migration"]["body_fields"]})
        Ed25519PublicKey.from_public_bytes(bytes.fromhex(owner["public_key"])).verify(
            bytes.fromhex(tx["legacy_signature"]), b"L28/V2/DISPOSABLE-MIGRATION-01/MIGRATION/LEGACY\0" + body)
        spec.hybrid.verify(public, bytes.fromhex(tx["hybrid_signature"]),
                           b"L28/V2/DISPOSABLE-MIGRATION-01/MIGRATION/HYBRID\0" + body)
        with pytest.raises(ValueError, match="wrong_migration_context"):
            spec.verify_migration(tx)
    before, after = evidence["opening"], evidence["after"]
    assert after["transactions"] == [first["id"]] and after["spent"] == [[first["sender"], first["nonce"]]]
    assert after["balances"] == {rc.TREASURY: 500000000000, owner["address"]: 0,
                                 first["receiver"]: owner["balance_atoms"]}
    assert before["issued"] == after["issued"] == sum(after["balances"].values()) == 2824584000000
    assert before["files"] == {} and after["files"] == {"shard_0.jsonl": hashlib.sha256(
        rc.encode(first) + b"\n").hexdigest()}
    for name, outcome in evidence["rejections"].items():
        reference = after if name in ("exact_replay", "separately_authorized_second_sweep") else before
        assert outcome["commitment"] == reference["commitment"] and outcome["files"] == reference["files"]
    assert evidence["rejections"]["exact_replay"]["reason"] == "replay"
    assert evidence["rejections"]["separately_authorized_second_sweep"]["reason"] == "migration_requires_full_balance"
