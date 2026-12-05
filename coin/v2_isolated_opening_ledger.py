# SPDX-License-Identifier: Apache-2.0
"""Initialize or query a private offline ledger of the ratified prospective opening."""

import argparse
import json
import os
from pathlib import Path
import stat

from coin import v2_ratification as ratification
from coin.ledger import BlocklessLedger
from coin.tx_validation import validate_transaction

opening = ratification.opening
require = ratification.require
RATIFIER = "5022361621451d20874298b1101c689fd8b3d74ccc940cfbc56f18d22f646cd6"
ARTIFACT = "c5ea7c23f3a0e66926c85607b63c5be6fb28dc81998d77672a68d06975afa6de"
# Public commitments to the two previously accepted project decisions.
ADOPTIONS = {
    "validator-a": "dd1038a10f054be2d3ea77ea57d2adcfe5b2eacea81cbe85b9cbb4361d0067f1",
    "validator-b": "3f32e500c85ef74e77a6970204da07cab2e4e425ea240839d68f5b67784ff589",
}
RECORD = "isolated-opening.json"


def authenticated_state(evidence):
    artifact = ratification.read_public(evidence / "artifact.json")
    for validator, expected_digest in ADOPTIONS.items():
        location = evidence / validator
        policy = ratification.local_policy(location)
        require(policy["scope"] == "project" and policy["validator"] == validator
                and policy["ratifier_key"] == RATIFIER, "project_authority_mismatch")
        require(ratification.verify(artifact, policy) == ARTIFACT, "artifact_pin_mismatch")
        adoption = ratification.readback(location, policy, ARTIFACT)
        require(ratification.digest(adoption) == expected_digest, "adoption_pin_mismatch")
    state = opening.inspect_candidate(ratification.PIN)
    return {
        "profile": "l28/isolated-opening-ledger/0.1",
        "network": state["network"], "opening_sha256": state["opening_sha256"],
        "artifact_sha256": ARTIFACT, "adoptions": dict(ADOPTIONS),
        "creator": state["creator"], "treasury": state["treasury"],
        "issued_accounting": state["issued_accounting"], "opening_issuance": state["opening_issuance"],
        "historical_balances_active": False, "production_settlement": False,
    }


def load(store, validator, evidence, *, initialize=False):
    require(validator in ADOPTIONS, "unknown_validator")
    mode = store.lstat()
    require(stat.S_ISDIR(mode.st_mode) and mode.st_uid == os.getuid() and mode.st_mode & 0o077 == 0,
            "private_ledger_directory_required")
    require(not store.resolve().is_relative_to(evidence.resolve()), "evidence_is_read_only")
    state = authenticated_state(evidence)
    expected = {"validator": validator, "state": state}
    path = store / RECORD
    if initialize:
        require(not os.path.lexists(path), "already_initialized")
        require(not any(store.iterdir()), "empty_ledger_directory_required")
        ratification.publish_once(store, RECORD, expected)
    require({entry.name for entry in store.iterdir()} == {RECORD}, "invalid_ledger_directory")
    stored = ratification.read_public(path, trusted_config=True)
    require(ratification.encode(stored) == ratification.encode(expected), "persisted_opening_mismatch")
    return stored["state"]


def query(store, validator, evidence, *, initialize=False, transaction=None):
    require(not (initialize and transaction is not None), "exclusive_ledger_operation_required")
    state = load(store, validator, evidence, initialize=initialize)
    # Use the ledger's balance view only. Opening accounting is never fed into
    # transaction replay, canonical issuance initialization or a writable shard.
    ledger = BlocklessLedger(data_dir=store)
    creator = state["creator"]["address"]
    treasury = state["treasury"]["restriction"]
    ledger.balances.update({creator: state["creator"]["amount"], treasury: state["treasury"]["amount"]})
    if transaction is not None:
        tx = ratification.read_public(transaction)
        require(isinstance(tx, dict), "invalid_transaction")
        require(tx.get("sender") != treasury, "treasury_permanently_locked")
        # No canonical height, issuance authority or spendable opening balance.
        ok, _, reason = validate_transaction(
            tx, policy=ledger.policy, network=state["network"],
            current_balance_lookup=lambda address, network: 0, seen_tx_lookup=lambda tx_id: False,
        )
        raise ratification.Rejected("isolated_opening_read_only" if ok else reason)
    return {"validator": validator, "state_sha256": ratification.digest(state),
            "opening_sha256": state["opening_sha256"], "artifact_sha256": ARTIFACT,
            "balances": {creator: ledger.get_balance(creator), treasury: ledger.get_balance(treasury)},
            "issued_accounting": state["issued_accounting"], "opening_issuance": state["opening_issuance"],
            "historical_balances_active": False, "production_settlement": False, "pid": os.getpid()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("init", "balances", "check-transaction"):
        cmd = commands.add_parser(name)
        cmd.add_argument("--evidence", type=Path, required=True, help="original public artifact and adoption stores")
        cmd.add_argument("--store", type=Path, required=True, help="dedicated owner-only ledger directory")
        cmd.add_argument("--validator", choices=ADOPTIONS, required=True)
        if name == "check-transaction":
            cmd.add_argument("--transaction", type=Path, required=True, help="public transaction to check offline")
    args = parser.parse_args()
    try:
        result = query(args.store, args.validator, args.evidence, initialize=args.command == "init",
                       transaction=getattr(args, "transaction", None))
    except (ratification.Rejected, ratification.DemoError) as exc:
        parser.exit(1, f"Rejected: {exc}\n")
    except (OSError, ValueError, TypeError, RecursionError, opening.prospective.catalog.PublicTestnetError):
        parser.exit(1, "Rejected: invalid or unavailable public input or ledger store\n")
    print(json.dumps(result, sort_keys=True, allow_nan=False))


if __name__ == "__main__":
    main()
