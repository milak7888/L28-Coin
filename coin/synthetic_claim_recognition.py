# SPDX-License-Identifier: Apache-2.0
"""Offline, one-allocation experiment. All identities and funds are disposable."""

import argparse
import asyncio
from functools import partial
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from coin import disposable_offline_transfer_demo as transfers
from coin import offline_consensus_vectors as consensus
from coin import prospective_settlement_demo as prospective
from coin import two_agent_service_transaction_demo as service
from coin.disposable_testnet_identity import PROTECTED_ECONOMIC_FACTS
from coin.ledger import BlocklessLedger
from coin.mining import build_coinbase_tx

PROFILE = "l28-synthetic-legacy-recognition/v0.1"
DOMAIN = b"L28/TEST-ONLY/SYNTHETIC-CLAIM/v0.1\x00"
NETWORK = prospective.NETWORK
CEILING = PROTECTED_ECONOMIC_FACTS["circulating_snapshot"]
TREASURY = PROTECTED_ECONOMIC_FACTS["treasury_locked"]
OWNER = "synthetic-owner-01"
LOCKED = "synthetic-treasury"
MODULE = "coin.synthetic_claim_recognition"
require = prospective.require


def allocation(owner_public_key, funding_id):
    return {"profile": PROFILE, "network": NETWORK, "funding_id": funding_id,
            "eligible": {"id": OWNER, "owner_public_key": owner_public_key, "amount": service.PRICE_L28},
            "excluded": {"id": LOCKED, "amount": TREASURY, "locked": True}}


def claim_text(claim):
    return f"Verify the funded synthetic claim. Its commitment is {consensus.digest(claim)}."


def prepare():
    """Freeze the allocation pin in the controller before either proof is consumed."""
    reserve, owner = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()
    payer, _ = service._public_identity_for_key(reserve)
    recipient, owner_pub = service._public_identity_for_key(owner)
    funding = build_coinbase_tx(payer, nonce=0, height=0, timestamp=service.CREATED_AT, network=NETWORK)
    manifest = allocation(owner_pub, funding["id"])
    pin = consensus.digest(manifest)
    payment = transfers.build_signed_transfer(reserve, receiver=recipient, amount=service.PRICE_L28,
                                              timestamp=service.CREATED_AT + 1, nonce=1, network=NETWORK)
    claim = {"profile": PROFILE, "allocation_pin": pin, "id": OWNER, "amount": service.PRICE_L28,
             "recipient": recipient, "payment_id": payment["id"]}
    proof = service._sign_domain(owner, DOMAIN, claim)
    request = service.build_service_request(reserve, provider_identity=recipient, input_text=claim_text(claim),
                                            service_id=service.SUMMARY_SERVICE_ID)
    quote = service.build_service_quote(owner, request=request)
    auth = service.build_payment_authorization(reserve, request=request, quote=quote, payment_tx=payment)
    return owner, pin, {"allocation": manifest, "claim": claim, "proof": proof, "funding": funding,
                        "payment": payment, "authorization": auth, "request": request, "quote": quote}


def check_claim(packet, pin):
    require(set(packet) == {"allocation", "claim", "proof", "funding", "payment", "authorization",
                            "request", "quote"}, "unknown_claim_input")
    manifest, claim, payment = packet["allocation"], packet["claim"], packet["payment"]
    require(consensus.digest(manifest) == pin, "allocation_pin_mismatch")
    eligible = manifest["eligible"]
    amount = eligible["amount"]
    require(type(amount) is int and 0 < amount <= CEILING, "recognition_ceiling")
    pub = eligible["owner_public_key"]
    recipient = transfers.public_identity(pub)
    funding, _ = prospective.starting_terms(packet["request"], packet["quote"])
    require(consensus.encode(manifest) == consensus.encode(allocation(pub, funding["id"])),
            "unsupported_allocation")
    require(consensus.encode(funding) == consensus.encode(packet["funding"]), "invalid_funding")
    require(claim["id"] != LOCKED, "treasury_locked")
    require(claim["id"] == OWNER, "unsupported_claim")
    expected = {"profile": PROFILE, "allocation_pin": pin, "id": OWNER, "amount": amount,
                "recipient": recipient, "payment_id": payment["id"]}
    require(consensus.encode(expected) == consensus.encode(claim), "claim_binding_mismatch")
    service._verify_domain(domain=DOMAIN, body=expected, public_key_hex=pub, signature_hex=packet["proof"])
    require(payment["receiver"] == recipient and payment["network"] == NETWORK and payment["nonce"] == 1
            and payment["timestamp"] == service.CREATED_AT + 1 and payment["amount"] == amount
            and set(payment) == set(transfers.SIGNABLE_FIELDS) | {"id", "signature"}
            and transfers.verify_transfer_signature(payment, network=NETWORK), "invalid_transfer")
    require(packet["request"]["input"]["text"] == claim_text(claim), "request_claim_mismatch")
    service.verify_payment_intent_binding(request=packet["request"], quote=packet["quote"],
                                         payment_tx=payment, payment_authorization=packet["authorization"])


def open_ledger(directory):
    return BlocklessLedger(str(directory), num_shards=1,
                           verify_signature=partial(transfers.verify_transfer_signature, network=NETWORK))


def expected_state(packet, *, paid):
    funding, payment = packet["funding"], packet["payment"]
    payer, recipient, amount = payment["sender"], payment["receiver"], payment["amount"]
    if paid:
        return prospective.state({payer: 0, recipient: amount}, [funding, payment])
    return prospective.state({payer: amount}, [funding])


async def redeem(ledger, packet, pin):
    check_claim(packet, pin)
    funding, payment = packet["funding"], packet["payment"]
    require(ledger.get_transaction(payment["id"]) is None, "claim_already_consumed")
    require(ledger.get_transaction(funding["id"]) == funding
            and consensus.ledger_state(ledger) == expected_state(packet, paid=False), "missing_pinned_funding")
    ok, tx_id, _ = prospective.classify(ledger, payment)
    require(ok and tx_id == payment["id"] and await ledger.add_transaction(payment), "transfer_rejected")
    require(consensus.ledger_state(ledger) == expected_state(packet, paid=True), "post_transfer_state")


def receipt_args(packet):
    return {"request": packet["request"], "quote": packet["quote"], "payment_tx_id": packet["payment"]["id"]}


async def issue(directory):
    owner, pin, packet = prepare()
    ledger = open_ledger(directory / "ledger")
    ledger.initialize_disposable_test_issuance_state(mint_height=0, issued_supply=0, acknowledge_test_only=True)
    require(await ledger.add_transaction(packet["funding"]), "coinbase_rejected")
    await redeem(ledger, packet, pin)
    args = receipt_args(packet)
    output = service._perform_paid_service(packet["request"]["input"]["text"], payment_verified=True,
                                           service_id=service.SUMMARY_SERVICE_ID)
    result = service.build_service_result(owner, output=output, **args)
    receipt = service.build_service_receipt(owner, service_result=result, **args)
    with (directory / "public.json").open("x", encoding="utf-8") as stream:
        json.dump({"packet": packet, "result": result, "receipt": receipt}, stream, allow_nan=False)
    return pin


async def verify(directory, pin):
    public_path = directory / "public.json"
    ledger_dir = directory / "ledger"
    shard = ledger_dir / "shard_0.jsonl"
    for path in (public_path, shard):
        require(not directory.is_symlink() and not ledger_dir.is_symlink() and not path.is_symlink()
                and path.is_file() and path.stat().st_size <= consensus.MAX_FIXTURE_BYTES, "invalid_evidence")
    public = json.loads(public_path.read_bytes(), object_pairs_hook=prospective.catalog._reject_duplicate_keys)
    packet = public["packet"]
    check_claim(packet, pin)
    ledger = open_ledger(ledger_dir)
    before = shard.read_bytes()
    events = [consensus.encode(packet[k]) for k in ("funding", "payment")]
    await ledger.load_from_disk(validate_replay=True, acknowledge_disposable_test_only=True,
                                expected_network=NETWORK, validate_record=lambda tx: consensus.encode(tx) in events)
    final = consensus.ledger_state(ledger)
    require(final == expected_state(packet, paid=True), "readback_mismatch")
    service.verify_service_receipt(public["receipt"], service_result=public["result"], **receipt_args(packet))
    try:
        await redeem(ledger, packet, pin)
    except consensus.Rejected as exc:
        require(str(exc) == "claim_already_consumed", "unexpected_replay_result")
    else:
        raise consensus.Rejected("claim_replay_accepted")
    require(prospective.classify(ledger, packet["payment"])[2] == "replay", "transfer_replay_accepted")
    require(shard.read_bytes() == before and consensus.ledger_state(ledger) == final, "replay_mutation")
    return {"status": "SYNTHETIC_LEGACY_RECOGNITION_PASS", "pid": os.getpid(), "network": NETWORK,
            "allocation_pin": pin, "recognition_ceiling": CEILING, "excluded_treasury": TREASURY,
            "recognized": packet["claim"]["amount"], "payment_id": packet["payment"]["id"],
            "receipt_id": public["receipt"]["receipt_id"], "signed_receipt_verified": True,
            "replay_rejected": True, "ledger_state": final, "historical_issuance": 0,
            "ledger_sha256": hashlib.sha256(before).hexdigest()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--acknowledge-test-only", action="store_true", required=True)
    parser.add_argument("--directory", required=True, type=Path)
    parser.add_argument("--verify-pin", help="read back existing public evidence using the supplied allocation pin")
    args = parser.parse_args()
    directory = args.directory.absolute()
    try:
        consensus.check_offline_authority()
        if args.verify_pin is not None:
            report = asyncio.run(verify(directory, args.verify_pin))
        else:
            directory.mkdir(mode=0o700, exist_ok=False)
            pin = asyncio.run(issue(directory))
            child = subprocess.run([sys.executable, "-B", "-m", MODULE, "--acknowledge-test-only",
                                    "--directory", str(directory), "--verify-pin", pin],
                                   cwd=Path(__file__).resolve().parents[1], capture_output=True,
                                   check=True, timeout=20)
            report = json.loads(child.stdout)
            require(report["allocation_pin"] == pin and report["status"] == "SYNTHETIC_LEGACY_RECOGNITION_PASS"
                    and report["pid"] != os.getpid(), "verification_incomplete")
            report["driver_pid"] = os.getpid()
            report["verifier_exit"] = child.returncode
        print(json.dumps(report, allow_nan=False))
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, subprocess.SubprocessError,
            service.DemoError, transfers.DemoError) as exc:
        parser.exit(1, f"Synthetic recognition rejected: {type(exc).__name__}\n")


if __name__ == "__main__":
    main()
