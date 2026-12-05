# SPDX-License-Identifier: Apache-2.0
"""Observe one native channel on the best-work branches of a closed disposable validator."""
import argparse
import hashlib
import json
from pathlib import Path
import sqlite3

from coin import v2_commerce_wallet as wallet
from coin import v2_payment_channel as channel
from coin.v2_wallet_backup import lock
from coin.v2_controlled_creator_transfer import _read_regular

rc = channel.rc


def observation(record, retained, height):
    if record is None:
        return {"status": "funding_absent"}
    state = record["state"]
    info = dict(on_chain_version=state["version"], locked=record["locked"])
    if state["version"] == retained["version"] and state != retained:
        return dict(info, status="conflicting_same_version")
    if record["status"] == "closed":
        return dict(info, status="closed_matching_certificate" if state == retained else "closed_other_state")
    if record["status"] == "open":
        return dict(info, status="open")
    rc.require(record["status"] == "dispute", "unknown_channel_status")
    # The parent is already selected. A challenge in its child must be strictly before deadline.
    slots = max(0, record["deadline"] - height - 1)
    info.update(deadline_height=record["deadline"], remaining_inclusion_heights=slots)
    if state == retained:
        return dict(info, status="certificate_included")
    if state["version"] > retained["version"]:
        return dict(info, status="newer_state_included")
    return dict(info, status="challenge_needed" if slots else "challenge_window_exhausted")


def reconcile_witness(directory, binding_sha256, terms, state):
    """Called under the same directory lock used by the signer. Read public intents only."""
    binding_bytes = _read_regular(directory / "binding.json", wallet.MAX_PUBLIC)
    rc.require(hashlib.sha256(binding_bytes).hexdigest() == binding_sha256, "wrong_witness_binding")
    binding = wallet.parse(wallet.parse(binding_bytes)["json"].encode())
    rc.require(binding["anchor"] == terms["anchor"] and binding["key"] in terms["keys"]
               and rc.r.hex_value(binding["instance"], 64), "wrong_witness_binding")

    # An unacknowledged higher reservation is ambiguous. A gap is not evidence
    # that a lower signed certificate is latest. Check names before reading a range.
    version = state["version"]
    names = {p.name for p in directory.glob("channel-*.intent")}
    terminal = "channel-terminal.intent"
    has_terminal = terminal in names
    names.discard(terminal)
    rc.require(len(names) == version + 1, "witness_frontier_mismatch")
    previous = channel.initial(terms)
    for number in range(version + 1):
        kind = "update" if number else "fund"
        name = f"channel-{kind}-{number}.intent"
        rc.require(name in names, "witness_frontier_mismatch")
        intent = wallet.read(directory, name)
        channel.fields(intent, "kind", "state")
        current = intent["state"]
        channel.validate_state(terms, current)
        rc.require(intent["kind"] == kind and current["version"] == number
                   and (not number or current["previous"] == rc.digest(previous)), "witness_history_mismatch")
        previous = current
    rc.require(rc.encode(previous) == rc.encode(state), "witness_state_mismatch")
    if has_terminal:
        rc.require(rc.encode(wallet.read(directory, terminal)) == rc.encode(dict(kind="close", state=state)),
                   "witness_terminal_mismatch")


def inspect_channel(store, expected_channel, certificate, *, witness=None, binding_sha256=None):
    rc.require(rc.CHANNEL, "disposable_channel_profile_required")
    anchor, opening = rc.bootstrap()
    channel.fields(certificate, "terms", "state", "signatures")
    terms, state, signatures = (certificate[k] for k in ("terms", "state", "signatures"))
    channel.validate_terms(terms, anchor)
    rc.require(rc.digest(terms) == expected_channel, "channel_pin_mismatch")
    channel.validate_state(terms, state)
    channel.verify_pair("update" if state["version"] else "fund", terms, state, signatures)

    rc.require((witness is None) == (binding_sha256 is None), "witness_and_binding_pin_required")
    if witness is None:
        return branch_report(store, expected_channel, terms, state, signatures, anchor, opening, False)
    with lock(witness):
        reconcile_witness(witness, binding_sha256, terms, state)
        return branch_report(store, expected_channel, terms, state, signatures, anchor, opening, True)


def branch_report(store, expected_channel, terms, state, signatures, anchor, opening, reconciled):
    # One journal snapshot validates every admitted block, including competing branches.
    blocks, view = wallet.snapshot(store)
    scores = view["branch_work"]
    maximum = max(scores.values(), default=0)
    leaders = []
    for tip in sorted(k for k, weight in scores.items() if weight == maximum):
        path = rc.ancestry(blocks, tip, anchor["id"])
        height = path[-1][0]["height"]
        if tip == view["tip"]:
            record = view["channels"].get(expected_channel)
        else:
            with rc.branch(anchor, opening, blocks, path) as book:
                record = book.channels.get(expected_channel)
        branch = observation(record, state, height)
        inclusions = [(h["height"], tx["op"]) for h, key in path for tx in blocks[key]["transactions"]
                      if "op" in tx and tx["state"]["channel"] == expected_channel]
        branch.update(tip=tip, height=height, funding_depth=0, last_operation_depth=0)
        if inclusions:
            rc.require(inclusions[0][1] == "fund" and record is not None, "channel_history_disagreement")
            branch.update(funding_depth=height-inclusions[0][0]+1, last_operation=inclusions[-1][1],
                          last_operation_depth=height-inclusions[-1][0]+1)
        leaders.append(branch)
    needs_challenge = any(row["status"] == "challenge_needed" for row in leaders)
    consistent = all(row["status"] not in ("newer_state_included", "conflicting_same_version")
                     and row.get("on_chain_version", 0) <= state["version"] for row in leaders)
    selected = leaders[0] if len(leaders) == 1 and view["decision"] == "selected" else {}
    payout = bool(reconciled and selected.get("status") == "closed_matching_certificate"
                  and selected["locked"] == 0 and selected["last_operation"] in ("close", "finalize")
                  and selected["funding_depth"] >= wallet.FUNDING_DEPTH
                  and selected["last_operation_depth"] >= wallet.PAYOUT_DEPTH)
    return dict(network=rc.NETWORK, channel=expected_channel, certificate_version=state["version"],
                fork_choice=view["decision"], selected_tip=view["tip"], state_sha256=view["state_sha256"],
                leaders=leaders, witness_reconciled=reconciled, required_funding_depth=wallet.FUNDING_DEPTH,
                required_payout_depth=wallet.PAYOUT_DEPTH,
                payout_eligible=payout, challenge_candidate=channel.operation("challenge", terms, state, signatures)
                if reconciled and consistent and needs_challenge else None)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--store", type=Path, required=True)
    parser.add_argument("--channel", required=True, help="independently known channel ID")
    parser.add_argument("--certificate", type=Path, required=True, help="public terms, state and signatures")
    parser.add_argument("--witness", type=Path, help="independently retained signer fence directory")
    parser.add_argument("--binding-sha256", help="operator pin of the public wallet binding file")
    parser.add_argument("--require-payout", action="store_true", help="reject unless selected payout is eligible")
    args = parser.parse_args()
    try:
        cert = wallet.parse(_read_regular(args.certificate, wallet.MAX_PUBLIC))
        report = inspect_channel(args.store, args.channel, cert, witness=args.witness,
                                 binding_sha256=args.binding_sha256)
        if args.require_payout:
            rc.require(report["payout_eligible"], "payout_not_confirmed")
    except (ValueError, KeyError, TypeError, OSError, sqlite3.Error, rc.r.DemoError) as exc:
        parser.exit(1, f"Rejected: {exc}\n")
    print(json.dumps(report, sort_keys=True))


if __name__ == "__main__":
    main()
