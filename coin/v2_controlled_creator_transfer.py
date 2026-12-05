# SPDX-License-Identifier: Apache-2.0
"""Prepare, verify and persist the single authorized isolated creator transfer."""

import argparse
import asyncio
import hashlib
import json
import os
from pathlib import Path
import stat
import sys
import time

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from coin import v2_isolated_opening_ledger as ledger
from coin.creator_wallet_control_proof import FIXED_CREATOR_ADDRESS, FIXED_CREATOR_PUBLIC_KEY, _derive_address
from coin.transaction_builder import TransactionBuilder
from coin.tx_validation import TxPolicy, validate_transaction

r = ledger.ratification
DOMAIN = b"L28/V2/ISOLATED-CREATOR-TRANSFER/v0.1\x00"
APPROVED_SHA256 = "50a3ef8d41247af8145a4476bd8866335f0f110c765740dfd23cfffe0fe4ecbf"
SHARD = "shard_0.jsonl"
REPLAY_DOMAIN = b"L28/V2/ISOLATED-CREATOR-TRANSFER/ONE-AUTHORIZATION/v0.1\x00"
RECIPIENT = "L28fd78dcd51b16c4572c21b54f81f2767fe6ac57f0"
RECIPIENT_KEY = "ce2549be503941e6b04d607b1af3f6c6fd8f32cbb7551f227c7f68869e1f2dce"


def unsigned_transaction(timestamp):
    r.require(type(timestamp) is int and 0 < timestamp < 2**63, "invalid_timestamp")
    r.require(_derive_address(FIXED_CREATOR_PUBLIC_KEY) == FIXED_CREATOR_ADDRESS
              and _derive_address(RECIPIENT_KEY) == RECIPIENT and RECIPIENT != FIXED_CREATOR_ADDRESS,
              "native_identity_mismatch")
    body = (TransactionBuilder().from_address(FIXED_CREATOR_ADDRESS).to_address(RECIPIENT)
            .with_amount(28).with_timestamp(timestamp).build())
    body.update(type="transfer", protocol="2.0.0", network=ledger.opening.NETWORK,
                opening_sha256=r.PIN, sender_public_key=FIXED_CREATOR_PUBLIC_KEY,
                receiver_public_key=RECIPIENT_KEY)
    # This slice authorizes one payment. A changed timestamp or a new signature
    # must not create another replay slot for the same authorization.
    terms = {key: value for key, value in body.items() if key != "timestamp"}
    body["replay_id"] = hashlib.sha256(REPLAY_DOMAIN + r.encode(terms)).hexdigest()
    return body


def signing_bytes(body):
    r.require(type(body) is dict, "invalid_transfer")
    expected = unsigned_transaction(body.get("timestamp"))
    encoded = r.encode(body)
    r.require(encoded == r.encode(expected), "transfer_binding_mismatch")
    return DOMAIN + encoded


def verify_signed(tx, *, approved_payload_sha256, creator_balance, seen_ids, now_ts):
    """Read-only validation. Caller supplies trusted ledger state and operator's review pin.

    seen_ids must contain both accepted canonical transaction IDs and consumed
    replay IDs. This function neither records an acceptance nor updates balances.
    """
    r.require(type(tx) is dict and r.hex_value(tx.get("signature"), 128), "signature_required")
    r.require("id" not in tx or r.hex_value(tx["id"], 64), "invalid_transaction_id")
    body = {k: v for k, v in tx.items() if k not in ("signature", "id")}
    payload = signing_bytes(body)
    r.require(hashlib.sha256(payload).hexdigest() == approved_payload_sha256, "review_pin_mismatch")
    r.require(type(creator_balance) is int and creator_balance >= 0 and type(seen_ids) is frozenset
              and type(now_ts) is int and now_ts > 0, "missing_validation_state")
    r.require(body["replay_id"] not in seen_ids, "replay")

    def signature_valid(candidate):
        public_key = Ed25519PublicKey.from_public_bytes(bytes.fromhex(body["sender_public_key"]))
        public_key.verify(bytes.fromhex(candidate["signature"]), payload)
        return True

    def balance_at(address, network):
        if address == FIXED_CREATOR_ADDRESS and network == ledger.opening.NETWORK:
            return creator_balance
        return 0

    ok, tx_id, reason = validate_transaction(
        tx, policy=TxPolicy(require_signatures=True), network=body["network"], now_ts=now_ts,
        current_balance_lookup=balance_at,
        seen_tx_lookup=seen_ids.__contains__, verify_signature=signature_valid,
    )
    r.require(ok, reason)
    return tx_id


def prepare(timestamp, evidence, store_a, store_b):
    r.require(not store_a.samefile(store_b), "distinct_stores_required")
    first = ledger.load(store_a, "validator-a", evidence)
    second = ledger.load(store_b, "validator-b", evidence)
    r.require(r.encode(first) == r.encode(second) and first["creator"]["address"] == FIXED_CREATOR_ADDRESS
              and first["creator"]["public_key"] == FIXED_CREATOR_PUBLIC_KEY, "opening_disagreement")
    return unsigned_transaction(timestamp)


def _read_regular(path, limit):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        r.require(stat.S_ISREG(os.fstat(fd).st_mode), "regular_public_file_required")
        raw = stream.read(limit + 1)
    r.require(len(raw) <= limit, "oversized_public_file")
    return raw


def reviewed_transaction(review):
    body = r.read_public(review / "unsigned-transaction.json")
    payload = _read_regular(review / "signing-payload.bin", 614)
    signature = _read_regular(review / "creator-signature.hex", 129).removesuffix(b"\n").decode("ascii")
    r.require(len(payload) == 614 and hashlib.sha256(payload).hexdigest() == APPROVED_SHA256
              and signing_bytes(body) == payload and r.hex_value(signature, 128), "invalid_review_package")
    return dict(body, signature=signature)


class _SingleTransferLedger(ledger.BlocklessLedger):
    async def _save_transaction(self, transaction, shard_id):
        # Same canonical JSONL ledger record, one immutable slot. A competing
        # publisher cannot append a second event or replace the winning event.
        r.require(shard_id == 0, "unexpected_shard")
        r.publish_once(self.data_dir, SHARD, transaction)


async def run_validator(action, store, validator, evidence, review=None):
    r.require(action in ("preflight", "apply", "readback")
              and (review is None) == (action == "readback"), "invalid_operation")
    mode = store.lstat()
    r.require(stat.S_ISDIR(mode.st_mode) and mode.st_uid == os.getuid() and mode.st_mode & 0o077 == 0
              and store.name == validator and store.resolve() == store.absolute(), "private_validator_store_required")
    r.require(not store.resolve().is_relative_to(evidence.resolve()), "evidence_is_read_only")
    contents = {entry.name for entry in store.iterdir()}
    r.require(contents in ({"opening"}, {"opening", SHARD}), "unexpected_or_incomplete_store")
    opening = ledger.load(store / "opening", validator, evidence)
    creator, treasury = opening["creator"], opening["treasury"]
    now = int(time.time())

    def checked_id(tx, balance, seen):
        return verify_signed(tx, approved_payload_sha256=APPROVED_SHA256, creator_balance=balance,
                             seen_ids=seen, now_ts=now)

    def ledger_signature(tx):
        # add_transaction performs its own canonical validation after our
        # opening-network validation. Both gates must pass.
        return bool(checked_id(tx, creator["amount"], frozenset()))

    book = _SingleTransferLedger(data_dir=store, num_shards=1, verify_signature=ledger_signature)
    seen = frozenset()
    tx_id = replay_id = None
    if SHARD in contents:
        raw = _read_regular(store / SHARD, 4096)
        stored = json.loads(raw, object_pairs_hook=ledger.opening.prospective.catalog._reject_duplicate_keys)
        r.require(raw == r.encode(stored) + b"\n", "noncanonical_shard")
        tx_id = checked_id(stored, creator["amount"], seen)
        r.require(stored.get("id") == tx_id, "stored_id_mismatch")
        # The preceding full validation uses the authenticated opening. The
        # ordinary ledger loader reconstructs the single event's balance deltas.
        await book.load_from_disk()
        r.require(book.total_transactions == 1 and book.get_transaction(tx_id) == stored,
                  "ledger_readback_mismatch")
        replay_id = stored["replay_id"]
        seen = frozenset((tx_id, replay_id))
    # Opening amounts are a read projection only, never coinbase transactions.
    book.balances[creator["address"]] += creator["amount"]
    book.balances[treasury["restriction"]] += treasury["amount"]
    if action == "readback":
        r.require(bool(seen), "missing_accepted_transfer")
    else:
        tx = reviewed_transaction(review)
        tx_id = checked_id(tx, book.get_balance(FIXED_CREATOR_ADDRESS), seen)
        replay_id = tx["replay_id"]
        if action == "apply":
            if not await book.add_transaction(tx):
                raise r.Rejected("application_outcome_uncertain_do_not_retry")
            r.require(book.get_transaction(tx_id) == dict(tx, id=tx_id), "accepted_record_mismatch")
    balances = {addr: book.get_balance(addr) for addr in (creator["address"], RECIPIENT, treasury["restriction"])}
    count = book.total_transactions
    r.require(count == int(action != "preflight") and balances[RECIPIENT] == 28 * count
              and balances[FIXED_CREATOR_ADDRESS] == creator["amount"] - 28 * count
              and balances[treasury["restriction"]] == treasury["amount"]
              and sum(balances.values()) == opening["issued_accounting"] and book.issued_supply == 0
              and book.mint_height == 0 and not book.is_canonical_issuance_ready(), "accounting_mismatch")
    state = {"opening_state_sha256": r.digest(opening), "balances": balances,
             "issued_accounting": opening["issued_accounting"], "additional_issuance": 0,
             "accepted_count": count, "accepted_ids": [tx_id] if count else [],
             "consumed_replay_ids": [replay_id] if count else []}
    return {"action": action, "validator": validator, "pid": os.getpid(), "state": state,
            "state_sha256": r.digest(state), "verified_tx_id": tx_id}


def validator_cli(action):
    parser = argparse.ArgumentParser(description="Offline single-transfer validator")
    parser.add_argument("--store", type=Path, required=True)
    parser.add_argument("--validator", choices=ledger.ADOPTIONS, required=True)
    parser.add_argument("--evidence", type=Path, required=True)
    if action != "readback":
        parser.add_argument("--review", type=Path, required=True)
    args = parser.parse_args(sys.argv[2:])
    try:
        result = asyncio.run(run_validator(action, args.store, args.validator, args.evidence,
                                           getattr(args, "review", None)))
    except r.Rejected as exc:
        parser.exit(1, f"Rejected: {exc}\n")
    except (ValueError, OSError, TypeError, RecursionError, r.DemoError, ledger.opening.prospective.catalog.PublicTestnetError):
        parser.exit(1, "Rejected: invalid public evidence or unavailable validator store\n")
    print(json.dumps(result, sort_keys=True))


def main():
    if sys.argv[1:2] in (["preflight"], ["apply"], ["readback"]):
        return validator_cli(sys.argv[1])
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence", type=Path, required=True)
    parser.add_argument("--stores", type=Path, nargs=2, metavar=("A", "B"), required=True)
    parser.add_argument("--timestamp", type=int, required=True)
    parser.add_argument("--format", choices=("json", "binary"), required=True)
    args = parser.parse_args()
    try:
        body = prepare(args.timestamp, args.evidence, *args.stores)
        payload = signing_bytes(body)
        sys.stdout.buffer.write(payload if args.format == "binary" else r.encode(body) + b"\n")
    except (ValueError, OSError, TypeError, RecursionError, r.DemoError, ledger.opening.prospective.catalog.PublicTestnetError):
        parser.exit(1, "Rejected: invalid request or unavailable authenticated opening\n")


if __name__ == "__main__":
    main()
