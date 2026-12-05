# SPDX-License-Identifier: Apache-2.0
"""One offline prospective settlement experiment. All participant keys are ephemeral."""

import argparse
import asyncio
from functools import partial
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from coin import disposable_offline_transfer_demo as transfers
from coin import offline_consensus_validator_a, offline_consensus_validator_b
from coin import offline_consensus_vectors as consensus
from coin import public_testnet_service_demo as catalog
from coin import two_agent_service_transaction_demo as service
from coin.ledger import BlocklessLedger
from coin.mining import build_coinbase_tx
from coin.tx_validation import validate_transaction

NETWORK = transfers.PROSPECTIVE_NETWORK
PROFILE = "l28-prospective-disposable-settlement/v0.1"
VALIDATORS = {"a": offline_consensus_validator_a, "b": offline_consensus_validator_b}
MODULE = "coin.prospective_settlement_demo"
DEFAULT_TEXT = ("Two validators checked the payment. The provider delivered a signed summary. "
                "The requester verified the receipt. Historical balances stayed isolated.")


def require(condition, reason):
    if not condition:
        raise consensus.Rejected(reason)


def state(balances, events):
    # One reward at issuance height zero; transfers never advance issuance.
    return {"height": 1, "issued_supply": service.PRICE_L28,
            "balances": balances, "transactions": [event["id"] for event in events]}


def starting_terms(request, quote):
    service.verify_service_request(request, service_id=service.SUMMARY_SERVICE_ID)
    terms = service.verify_service_quote(quote, request=request)
    payer, provider = terms["payer_identity"], terms["provider_identity"]
    require(payer != provider, "same_identity")
    coinbase = build_coinbase_tx(payer, nonce=0, height=0, timestamp=service.CREATED_AT,
                                 network=NETWORK)
    require(coinbase["amount"] == terms["amount"], "fixture_reward_mismatch")
    funded = state({payer: coinbase["amount"]}, [coinbase])
    # Consensus height counts post-checkpoint payment blocks. Issuance height
    # in the committed ledger state separately counts the single fixture coinbase.
    checkpoint = {"profile": PROFILE, "network": NETWORK, "policy": consensus.POLICY,
                  "height": 0, "timestamp": service.CREATED_AT, "target": consensus.INITIAL_TARGET,
                  "state": consensus.digest(funded), "payer": payer, "provider": provider}
    return coinbase, {**checkpoint, "id": consensus.digest(checkpoint)}


def make_payment_header(checkpoint, payment, final):
    header = {k: checkpoint[k] for k in ("profile", "network", "policy", "target")}
    header.update(checkpoint=checkpoint["id"], parent=checkpoint["id"], height=1,
                  timestamp=checkpoint["timestamp"] + 1, transactions=consensus.digest([payment]),
                  state=consensus.digest(final))
    for nonce in range(512):
        header["nonce"] = nonce
        if int(consensus.digest(header), 16) <= header["target"]:
            return header
    raise consensus.Rejected("disposable_header_budget_exhausted")


def prepare(text):
    payer, provider = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()
    provider_id, _ = service._public_identity_for_key(provider)
    # Reuse just the service descriptor from the catalog, never its HTTP transport
    # or network identity. Local discovery cannot start a provider or an edge.
    discovery = catalog.build_service_discovery(catalog.public_testnet_binding(),
                                                service_id=service.SUMMARY_SERVICE_ID)
    offer, = discovery["services"]
    request = service.build_service_request(payer, provider_identity=provider_id,
                                            input_text=text, service_id=offer["service_id"])
    quote = service.build_service_quote(provider, request=request)
    require(offer["price"] == quote["amount"] and offer["asset_id"] == quote["asset_id"],
            "discovery_quote_mismatch")
    coinbase, checkpoint = starting_terms(request, quote)
    payment = transfers.build_signed_transfer(payer, receiver=provider_id, amount=quote["amount"],
                                              timestamp=service.CREATED_AT + 1, nonce=1, network=NETWORK)
    auth = service.build_payment_authorization(payer, request=request, quote=quote, payment_tx=payment)
    final = state({request["payer_identity"]: 0, provider_id: quote["amount"]}, [coinbase, payment])
    # A genuine signature from an unfunded synthetic identity cannot spend a
    # claimed historical allocation. Only public artifacts leave this process.
    unfunded = transfers.build_signed_transfer(Ed25519PrivateKey.generate(), receiver=provider_id,
                                               amount=1, timestamp=service.CREATED_AT + 1,
                                               nonce=1, network=NETWORK)
    proposal = {"checkpoint": checkpoint, "funding": coinbase, "request": request,
                "quote": quote, "payment": payment, "authorization": auth,
                "header": make_payment_header(checkpoint, payment, final), "unfunded_probe": unfunded}
    return provider, offer, proposal


def classify(ledger, tx):
    return validate_transaction(
        tx, policy=ledger.policy, current_balance_lookup=ledger._current_balance_lookup,
        seen_tx_lookup=ledger._seen_tx_lookup, verify_signature=ledger.verify_signature,
        current_height_lookup=lambda: ledger.mint_height, current_issued_lookup=lambda: ledger.issued_supply,
        now_ts=service.CREATED_AT + 1, network=NETWORK,
    )


def verify_checkpoint(claim, expected, pin):
    require(consensus.encode(claim) == consensus.encode(expected) and expected["id"] == pin,
            "checkpoint_mismatch")


def reject_legacy_allocation(checkpoint, pin):
    archived_claim = {**checkpoint, "balances": {"legacy-claim": 2324584}}
    try:
        verify_checkpoint(archived_claim, checkpoint, pin)
    except consensus.Rejected:
        return
    raise consensus.Rejected("historical_allocation_accepted")


async def validate_proposal(proposal, validator, pin, directory):
    consensus.check_offline_authority()
    request, quote, payment = proposal["request"], proposal["quote"], proposal["payment"]
    funding, checkpoint = starting_terms(request, quote)
    verify_checkpoint(proposal["checkpoint"], checkpoint, pin)
    reject_legacy_allocation(checkpoint, pin)
    require(set(proposal) == {"checkpoint", "funding", "request", "quote", "payment",
                              "authorization", "header", "unfunded_probe"}, "unexpected_state_input")
    require(consensus.encode(proposal["funding"]) == consensus.encode(funding), "coinbase_mismatch")
    require(set(payment) == set(transfers.SIGNABLE_FIELDS) | {"id", "signature"}
            and payment["network"] == NETWORK and payment["timestamp"] == service.CREATED_AT + 1,
            "payment_context_mismatch")
    service.verify_payment_intent_binding(request=request, quote=quote, payment_tx=payment,
                                         payment_authorization=proposal["authorization"])
    header = proposal["header"]
    tip = validator.verify_header(header, [], checkpoint)
    final = state({checkpoint["payer"]: 0, checkpoint["provider"]: quote["amount"]}, [funding, payment])
    require(header["transactions"] == consensus.digest([payment]) and header["state"] == consensus.digest(final),
            "commitment_mismatch")
    decision, winner, _ = validator.select({"payment": [(header, tip)]})
    require(decision == "selected" and winner == tip, "unselected_payment")
    # Exclusive creation forbids importing state, including an existing shard.
    directory.mkdir(mode=0o700)
    ledger = BlocklessLedger(str(directory), num_shards=1,
                             verify_signature=partial(transfers.verify_transfer_signature, network=NETWORK))
    ledger.initialize_disposable_test_issuance_state(mint_height=0, issued_supply=0, acknowledge_test_only=True)
    require(await ledger.add_transaction(funding), "funding_rejected")
    require(consensus.digest(consensus.ledger_state(ledger)) == checkpoint["state"], "starting_state_mismatch")
    shard = directory / "shard_0.jsonl"
    before = shard.read_bytes()
    unfunded = proposal["unfunded_probe"]
    require(unfunded["network"] == NETWORK and ledger.get_balance(unfunded["sender"]) == 0
            and classify(ledger, unfunded)[2] == "insufficient_balance"
            and not await ledger.add_transaction(unfunded), "unfunded_probe_failed")
    require(shard.read_bytes() == before and consensus.digest(consensus.ledger_state(ledger)) == checkpoint["state"],
            "rejected_spend_mutated_state")
    ok, tx_id, _ = classify(ledger, payment)
    require(ok and tx_id == payment["id"] and await ledger.add_transaction(payment), "payment_rejected")
    committed = shard.read_bytes()
    observed = consensus.ledger_state(ledger)
    require(observed == final and ledger.get_transaction(tx_id) == payment, "final_state_mismatch")
    require(classify(ledger, payment)[2] == "replay" and not await ledger.add_transaction(payment),
            "replay_accepted")
    require(shard.read_bytes() == committed and consensus.ledger_state(ledger) == observed,
            "replay_mutated_state")
    return {"starting_commitment": checkpoint["id"], "funded_state": checkpoint["state"],
            "payment_id": tx_id, "tip": tip, "final_commitment": consensus.digest(observed),
            "ledger_state": observed, "replay_rejected": True, "unfunded_spend_rejected": True,
            "legacy_allocation_rejected": True}


def run_validator(name, proposal, pin):
    result = subprocess.run(
        [sys.executable, "-B", "-m", MODULE, "--acknowledge-test-only", "--validator", name,
         "--checkpoint-pin", pin], input=json.dumps(proposal).encode(), capture_output=True,
        timeout=20, check=True, cwd=Path(__file__).resolve().parents[1],
    )
    report = json.loads(result.stdout)
    require(report["validator"] == VALIDATORS[name].__name__ and report["cleanup"], "validator_incomplete")
    return report


def execute(text):
    consensus.check_offline_authority()
    provider, offer, proposal = prepare(text)
    request, quote = proposal["request"], proposal["quote"]
    pin = proposal["checkpoint"]["id"]
    workers = [run_validator(name, proposal, pin) for name in VALIDATORS]
    a, b = workers
    payment_id = proposal["payment"]["id"]
    require(a["decision"] == b["decision"] and a["decision"]["payment_id"] == payment_id
            and a["decision"]["starting_commitment"] == pin, "validator_disagreement")
    output = service._perform_paid_service(text, payment_verified=True, service_id=offer["service_id"])
    args = {"request": request, "quote": quote, "payment_tx_id": payment_id}
    result = service.build_service_result(provider, output=output, **args)
    receipt = service.build_service_receipt(provider, service_result=result, **args)
    service.verify_service_receipt(receipt, service_result=result, **args)
    return {"result": "PROSPECTIVE_DISPOSABLE_SETTLEMENT_PASS", "network": NETWORK,
            "context_id": pin, "service_offer": offer, "validators": workers,
            "signed_result": result, "signed_receipt": receipt, "receipt_verified": True,
            "public_proposal": proposal, "cleanup": {"validator_processes_reaped": len(workers),
                                                     "temporary_ledgers_removed": True}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--acknowledge-test-only", action="store_true", required=True)
    parser.add_argument("--text", default=DEFAULT_TEXT)
    parser.add_argument("--validator", choices=VALIDATORS)
    parser.add_argument("--checkpoint-pin")
    args = parser.parse_args()
    try:
        if args.validator:
            raw = sys.stdin.buffer.read(consensus.MAX_FIXTURE_BYTES + 1)
            require(len(raw) <= consensus.MAX_FIXTURE_BYTES, "proposal_too_large")
            with tempfile.TemporaryDirectory() as root:
                proposal = json.loads(raw, object_pairs_hook=catalog._reject_duplicate_keys)
                decision = asyncio.run(validate_proposal(proposal, VALIDATORS[args.validator],
                                                        args.checkpoint_pin, Path(root) / "ledger"))
            report = {"validator": VALIDATORS[args.validator].__name__, "pid": os.getpid(),
                      "decision": decision, "cleanup": not Path(root).exists()}
        else:
            require(args.checkpoint_pin is None, "unexpected_pin")
            report = execute(args.text)
        print(json.dumps(report, ensure_ascii=True, allow_nan=False))
    except (ValueError, RuntimeError, OSError, KeyError, TypeError, service.DemoError, catalog.PublicTestnetError,
            subprocess.SubprocessError) as error:
        parser.exit(1, f"Disposable experiment rejected: {type(error).__name__}\n")


if __name__ == "__main__":
    main()
