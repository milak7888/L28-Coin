# SPDX-License-Identifier: Apache-2.0
"""Inspect a pinned unsigned opening state or exercise its isolated public test vector."""

import argparse
import asyncio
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
from coin import synthetic_claim_recognition as recognition
from coin import two_agent_service_transaction_demo as service
from coin.creator_wallet_control_proof import FIXED_CREATOR_ADDRESS, FIXED_CREATOR_PUBLIC_KEY
from coin.disposable_testnet_identity import PROTECTED_ECONOMIC_FACTS as FACTS
from coin.mining import build_coinbase_tx

ROOT = Path(__file__).resolve().parents[1]
# The wheel carries its own public data under the coin package.
DATA_ROOT = Path(__file__).resolve().parent / "_rc"
if not DATA_ROOT.is_dir():
    DATA_ROOT = ROOT
DOCUMENT = DATA_ROOT / "docs/v2_opening_state_candidate_v0.1.json"
MODULE = "coin.v2_opening_state"
POLICY = "l28/prospective-v2/opening-state/0.1"
NETWORK = "L28-V2-PROSPECTIVE-OPENING-CANDIDATE-01"
SNAPSHOT = "6580333e4dba688f242d82a9ea7253369b7723273b3392dc6d8ae9b78d9b2d11"
TREASURY = "permanently-locked-treasury"  # A lock class with no signing identity.
TEST_CREATOR = "4577605961a111d7a8a8feed89fcecae5c137d65e743738954e0266efa831fbf"
TEST_PROVIDER = "9ea82cbd42341603e1afe08f3a3efd99ee6278e2691c712b2dc587a3054af641"
require = prospective.require


def opening(*, fixture_for=None):
    """Construct exactly one policy record for each of the two disjoint domains."""
    fixture = fixture_for is not None
    return {
        "policy": POLICY, "protocol_target": "2.0.0", "status": "unsigned_provisional",
        "network": prospective.NETWORK if fixture else NETWORK,
        "fixture_for": fixture_for, "ratifier": {"identity": "L28 project operator", "credential": None},
        "ratification_signature": None, "historical_provenance": "PROVENANCE_NOT_ESTABLISHED",
        "cutoff": ({"test_coinbase_heights": [0, 1]} if fixture else
                   {"snapshot_sha256": SNAPSHOT, "last_issuance_height": 100877, "last_record_height": 100879}),
        "cap": FACTS["hard_cap"], "emission_ceiling": FACTS["emission_ceiling"],
        "issued_accounting": 56 if fixture else FACTS["historically_mined"], "opening_issuance": 0,
        "creator": {"public_key": TEST_CREATOR if fixture else FIXED_CREATOR_PUBLIC_KEY,
                    "address": transfers.public_identity(TEST_CREATOR) if fixture else FIXED_CREATOR_ADDRESS,
                    "amount": 28 if fixture else FACTS["circulating_snapshot"]},
        "treasury": {"restriction": TREASURY, "amount": 28 if fixture else FACTS["treasury_locked"]},
    }


def validate_opening(body, pin, *, fixture_for=None):
    require(bool(pin) and consensus.digest(body) == pin, "opening_pin_mismatch")
    if fixture_for is not None:
        require(fixture_for == consensus.digest(opening()), "wrong_parent_opening")
    require(consensus.encode(body) == consensus.encode(opening(fixture_for=fixture_for)), "opening_policy_mismatch")
    issued = body["issued_accounting"]
    require(body["creator"]["amount"] + body["treasury"]["amount"] == issued
            and 0 < issued <= body["emission_ceiling"] <= body["cap"]
            and body["opening_issuance"] == 0, "supply_mismatch")


def public_json(path):
    require(path.is_file() and not path.is_symlink(), "missing_public_evidence")
    with path.open("rb") as stream:
        raw = stream.read(consensus.MAX_FIXTURE_BYTES + 1)
    require(len(raw) <= consensus.MAX_FIXTURE_BYTES, "oversized_public_evidence")
    return json.loads(raw, object_pairs_hook=prospective.catalog._reject_duplicate_keys)


def inspect_candidate(pin):
    envelope = public_json(DOCUMENT)
    require(set(envelope) == {"state", "sha256"} and envelope["sha256"] == pin, "opening_pin_mismatch")
    body = envelope["state"]
    validate_opening(body, pin)
    return {"opening_sha256": pin, "status": body["status"], "network": body["network"],
            "issued_accounting": body["issued_accounting"], "creator": body["creator"],
            "treasury": body["treasury"], "opening_issuance": body["opening_issuance"]}


def test_key(label):
    # Public reproducibility vectors. Only these two fixed labels may sign in the fixture.
    require(label in ("creator", "provider"), "unknown_test_identity")
    marker = b"L28 public opening-state test vector v0.1/" + label.encode("ascii")
    return Ed25519PrivateKey.from_private_bytes(hashlib.sha256(marker).digest())


def fixture_terms(candidate_pin):
    body = opening(fixture_for=candidate_pin)
    pin = consensus.digest(body)
    validate_opening(body, pin, fixture_for=candidate_pin)
    fund = [build_coinbase_tx(receiver, nonce=i, height=i, timestamp=service.CREATED_AT,
                              network=prospective.NETWORK, tag=pin)
            for i, receiver in enumerate((body["creator"]["address"], TREASURY))]
    return body, pin, fund


def check_sender(body, sender):
    require(sender != TREASURY, "treasury_permanently_locked")
    require(body["network"] == prospective.NETWORK and body["fixture_for"] is not None,
            "candidate_is_inspection_only")
    require(sender == body["creator"]["address"], "sender_ineligible")


def check_payment(body, fixture_pin, packet):
    payment = packet["payment"]
    check_sender(body, payment["sender"])
    require(set(payment) == set(transfers.SIGNABLE_FIELDS) | {"id", "signature"}
            and payment["sender_public_key"] == TEST_CREATOR
            and payment["receiver"] == transfers.public_identity(TEST_PROVIDER)
            and payment["amount"] == body["creator"]["amount"]
            and payment["timestamp"] == service.CREATED_AT + 1 and payment["nonce"] == 1
            and transfers.verify_transfer_signature(payment, network=body["network"]), "invalid_fixture_transfer")
    request = packet["request"]
    require(request["service_id"] == service.SUMMARY_SERVICE_ID
            and request["input"]["text"] == payment_text(fixture_pin), "wrong_opening_context")
    service.verify_payment_intent_binding(request=request, quote=packet["quote"], payment_tx=payment,
                                         payment_authorization=packet["authorization"])


def payment_text(pin):
    return f"Verify the disposable opening allocation. The pinned fixture digest is {pin}."


def check_balances(ledger, body, funding, payment=None):
    owner = body["creator"]
    balances = {owner["address"]: owner["amount"], TREASURY: body["treasury"]["amount"]}
    events = list(funding)
    if payment is not None:
        balances[owner["address"]] -= payment["amount"]
        balances[payment["receiver"]] = payment["amount"]
        events.append(payment)
    expected = {"height": len(funding), "issued_supply": body["issued_accounting"],
                "balances": balances, "transactions": [tx["id"] for tx in events]}
    require(consensus.ledger_state(ledger) == expected and sum(balances.values()) == expected["issued_supply"],
            "fixture_ledger_mismatch")
    return expected


async def transfer_once(directory, candidate_pin):
    inspect_candidate(candidate_pin)
    body, pin, funding = fixture_terms(candidate_pin)
    payer, provider = test_key("creator"), test_key("provider")
    payee = transfers.public_identity(TEST_PROVIDER)
    request = service.build_service_request(payer, provider_identity=payee, input_text=payment_text(pin),
                                            service_id=service.SUMMARY_SERVICE_ID)
    quote = service.build_service_quote(provider, request=request)
    payment = transfers.build_signed_transfer(payer, receiver=payee, amount=quote["amount"], nonce=1,
                                              timestamp=service.CREATED_AT + 1, network=body["network"])
    authorization = service.build_payment_authorization(payer, request=request, quote=quote, payment_tx=payment)
    packet = {"request": request, "quote": quote, "payment": payment, "authorization": authorization}
    check_payment(body, pin, packet)
    directory.mkdir(mode=0o700, exist_ok=False)
    ledger = recognition.open_ledger(directory / "ledger")
    ledger.initialize_disposable_test_issuance_state(mint_height=0, issued_supply=0, acknowledge_test_only=True)
    for coinbase in funding:
        require(await ledger.add_transaction(coinbase), "fixture_funding_rejected")
    check_balances(ledger, body, funding)
    require(prospective.classify(ledger, payment)[:2] == (True, payment["id"])
            and await ledger.add_transaction(payment), "fixture_transfer_rejected")
    check_balances(ledger, body, funding, payment)
    shard = directory / "ledger/shard_0.jsonl"
    before = shard.read_bytes()
    require(prospective.classify(ledger, payment)[2] == "replay" and not await ledger.add_transaction(payment),
            "replay_accepted")
    check_balances(ledger, body, funding, payment)
    require(shard.read_bytes() == before, "replay_mutation")
    args = recognition.receipt_args(packet)
    output = service._perform_paid_service(payment_text(pin), payment_verified=True, service_id=service.SUMMARY_SERVICE_ID)
    packet["result"] = service.build_service_result(provider, output=output, **args)
    packet["receipt"] = service.build_service_receipt(provider, service_result=packet["result"], **args)
    with (directory / "public.json").open("x", encoding="utf-8") as stream:
        json.dump(packet, stream, allow_nan=False)


async def readback(directory, candidate_pin):
    body, pin, funding = fixture_terms(candidate_pin)
    ledger_dir = directory / "ledger"
    shard = ledger_dir / "shard_0.jsonl"
    require(not directory.is_symlink() and not ledger_dir.is_symlink() and shard.is_file()
            and not shard.is_symlink() and shard.stat().st_size <= consensus.MAX_FIXTURE_BYTES, "invalid_shard")
    packet = public_json(directory / "public.json")
    require(set(packet) == {"request", "quote", "payment", "authorization", "result", "receipt"}, "invalid_packet")
    check_payment(body, pin, packet)
    accepted = [consensus.encode(tx) for tx in [*funding, packet["payment"]]]
    ledger = recognition.open_ledger(ledger_dir)
    before = shard.read_bytes()
    await ledger.load_from_disk(validate_replay=True, acknowledge_disposable_test_only=True,
                                expected_network=body["network"], validate_record=lambda tx: consensus.encode(tx) in accepted)
    final = check_balances(ledger, body, funding, packet["payment"])
    require(prospective.classify(ledger, packet["payment"])[2] == "replay" and shard.read_bytes() == before,
            "replay_readback_failed")
    service.verify_service_receipt(packet["receipt"], service_result=packet["result"], **recognition.receipt_args(packet))
    return {"fixture_sha256": pin, "state": final, "ledger_sha256": hashlib.sha256(before).hexdigest(),
            "receipt_id": packet["receipt"]["receipt_id"], "payment_id": packet["payment"]["id"],
            "receipt_verified": True, "replay_rejected": True}


def verdict(pin, directory=None):
    decision = {"candidate": inspect_candidate(pin)}
    if directory is not None:
        decision["fixture"] = asyncio.run(readback(directory, pin))
    return decision


def worker(pin, directory=None):
    command = [sys.executable, "-B", "-m", MODULE, "verify", "--pin", pin]
    if directory is not None:
        command.extend(["--directory", str(directory)])
    child = subprocess.run(command, cwd=ROOT, capture_output=True, timeout=20)
    require(child.returncode == 0, "validator_rejected")
    return json.loads(child.stdout)


def execute(directory, pin_a, pin_b):
    first, second = worker(pin_a), worker(pin_b)
    require(first["decision"] == second["decision"] and pin_a == pin_b, "opening_disagreement")
    asyncio.run(transfer_once(directory, pin_a))
    a, b = worker(pin_a, directory), worker(pin_b, directory)
    require(a["decision"] == b["decision"] and a["decision"]["candidate"] == first["decision"]["candidate"]
            and a["pid"] != b["pid"], "readback_disagreement")
    return {"status": "V2_PROVISIONAL_OPENING_STATE_PASS", "decision": a["decision"],
            "decision_sha256": consensus.digest(a["decision"]), "readback_validator_pids": [a["pid"], b["pid"]]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    verify = commands.add_parser("verify", help="public-only validation of the shipped candidate")
    verify.add_argument("--pin", required=True)
    verify.add_argument("--directory", type=Path, help="also read back a completed disposable attempt")
    run = commands.add_parser("run-fixture", help="one offline transfer into a new disposable directory")
    run.add_argument("--pin-a", required=True)
    run.add_argument("--pin-b", required=True)
    run.add_argument("--directory", type=Path, required=True)
    args = parser.parse_args()
    try:
        consensus.check_offline_authority()
        directory = args.directory.absolute() if args.directory else None
        if args.action == "verify":
            report = {"pid": os.getpid(), "decision": verdict(args.pin, directory)}
        else:
            report = execute(directory, args.pin_a, args.pin_b)
        print(json.dumps(report, allow_nan=False))
    except (OSError, ValueError, TypeError, KeyError, service.DemoError, transfers.DemoError,
            prospective.catalog.PublicTestnetError, subprocess.SubprocessError) as exc:
        parser.exit(1, f"Opening state rejected ({type(exc).__name__})\n")


if __name__ == "__main__":
    main()
