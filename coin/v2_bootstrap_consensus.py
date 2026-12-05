# SPDX-License-Identifier: Apache-2.0
"""Offline prospective L28 v2 consensus candidate. See docs/v2_bootstrap_consensus_rc.md."""
import argparse
import asyncio
from contextlib import closing, contextmanager
import json
import os
from pathlib import Path
import re
from coin import v2_payment_units as units
from coin.tx_validation import FINAL_DESCRIPTOR_PIN, OPENING_MIGRATION, REVIEW_NETWORK, TxPolicy, QUARANTINE_NETWORK, QUARANTINE_PIN, HYBRID_NETWORK, HYBRID_PIN, PRIVATE_TRIAL_NETWORK, PRIVATE_TRIAL_PIN
import sqlite3
import tempfile
import time

from coin import offline_consensus_validator_a as pow_rules
from coin import v2_isolated_opening_ledger as opening_ledger
from coin.creator_wallet_control_proof import _derive_address
from coin.ledger import BlocklessLedger
from coin.mining import build_coinbase_tx
from coin.offline_consensus_vectors import Rejected, digest, encode
from coin.tx_validation import L28_HISTORICAL_LAST_ENTRY, compute_tx_id, l28_coinbase_reward

r = opening_ledger.ratification
require = r.require
TRIAL_NETWORK = "L28-V2-INDEPENDENT-TESTNET-RC-01"
# Trusted process startup input. The digest binds the independent testnet domain
# to the unchanged signed opening. Existing offline applications keep their chain.
ADOPTED_ANCHOR = os.environ.get("L28_RC_TRIAL_ANCHOR")
SELECTOR = os.environ.get("L28_V2_PROFILE", "trial" if ADOPTED_ANCHOR is not None else "offline")
require(SELECTOR != "production", "production_profile_has_no_governed_adoption")
require(SELECTOR in ("offline", "trial", "verification", "channel", "atoms", "policy-review", "hybrid-ownership", "hybrid-private-trial"), "unknown_consensus_profile")
PRIVATE_TRIAL = SELECTOR == "hybrid-private-trial"
require((PRIVATE_TRIAL or SELECTOR == "trial") == (ADOPTED_ANCHOR is not None), "conflicting_profile_selection")
require(not PRIVATE_TRIAL or ADOPTED_ANCHOR == PRIVATE_TRIAL_PIN, "private_trial_anchor_mismatch")
HYBRID = PRIVATE_TRIAL or SELECTOR == "hybrid-ownership"
QUARANTINE = SELECTOR == "policy-review" or HYBRID
ACTIVE_REVIEW_PIN = PRIVATE_TRIAL_PIN if PRIVATE_TRIAL else HYBRID_PIN if HYBRID else QUARANTINE_PIN
OWNER_KEY_HEX = 2688 if HYBRID else 64
OWNER_SIGNATURE_HEX = 4968 if HYBRID else 128
ATOMS = SELECTOR == "atoms" or QUARANTINE
SCALE = units.SCALE if ATOMS else 1
CHANNEL = ATOMS or SELECTOR == "channel"
VERIFICATION = CHANNEL or SELECTOR == "verification"
NETWORK = {"hybrid-private-trial": PRIVATE_TRIAL_NETWORK, "hybrid-ownership": HYBRID_NETWORK, "policy-review": QUARANTINE_NETWORK, "atoms": units.NETWORK, "channel": "L28-V2-DISPOSABLE-CHANNEL-01", "trial": TRIAL_NETWORK, "offline": "L28-V2-OFFLINE-BOOTSTRAP-RC-01",
           "verification": "L28-V2-ACCELERATED-VERIFICATION-01"}[SELECTOR]
PROFILE = "l28/v2-bootstrap-rc/1"
POLICY = "l28/rc-pow-common-prefix/1"
DOMAIN = b"L28/V2/BOOTSTRAP-RC-01/TRANSFER\0"
EPOCH = 1795737600
WINDOW, INTERVAL = 8, 30
MAX_TARGET, MIN_TARGET = 2**246 - 1, 2**238 - 1
if VERIFICATION:
    PROFILE = "l28/v2-production-candidate/verification-1"
    POLICY = "l28/v2-clock-work/1"
    DOMAIN = b"L28/V2/ACCELERATED-VERIFICATION-01/TRANSFER\0"
    WINDOW, INTERVAL = 8, 2
    MIN_TARGET, MAX_TARGET = 2**250 - 1, 2**254 - 1
if CHANNEL:
    PROFILE = "l28/v2-native-channel/1"
    DOMAIN = b"L28/V2/DISPOSABLE-CHANNEL-01/TRANSFER\0"
if ATOMS:
    PROFILE = units.PROFILE
    DOMAIN = b"L28/ATOMS/1/TRANSFER\0"
PARAMS = (WINDOW, INTERVAL, MIN_TARGET, MAX_TARGET)
FEE_DOMAIN = b"L28/ATOMS/1/FEE\0"
EXPIRING_COMMERCE = "l28/direct-commerce/expiry/1"
MAX_STEP, MAX_BYTES, MAX_TRANSFERS = 600, 65536, 64
PUBLIC = r.opening.DATA_ROOT / "release/v2_rc_opening_ratification.json"
TREASURY = r.opening.TREASURY
DB = "offline-rc.sqlite3"


def verified_opening():
    policy = dict(scope="project", opening_sha256=r.PIN, ratifier_key=opening_ledger.RATIFIER)
    require(r.verify(r.read_public(PUBLIC), policy) == opening_ledger.ARTIFACT, "wrong_artifact")
    return r.opening.inspect_candidate(r.PIN)


def candidate_anchor(*, verification):
    # Complete public proposal. No production executable accepts this descriptor.
    return dict(profile=("l28/v2-production-candidate/verification-1" if verification
                         else "l28/v2-production-candidate/proposal-1"),
                network=("L28-V2-ACCELERATED-VERIFICATION-01" if verification else "L28-V2-PRODUCTION-01"),
                policy="l28/v2-clock-work/1", opening=r.PIN, artifact=opening_ledger.ARTIFACT,
                ratifier=opening_ledger.RATIFIER, height=L28_HISTORICAL_LAST_ENTRY, timestamp=EPOCH,
                work="single-sha256-canonical-header-uint256-be-lte-target",
                target=(2**254 - 1 if verification else 2**224 - 1),
                max_target=(2**254 - 1 if verification else 2**224 - 1),
                min_target=(2**250 - 1 if verification else 1),
                window=(8 if verification else 144), interval=(2 if verification else 600),
                retarget="every-window-parent-target-times-clamped-span-floor-over-expected",
                expected_span="(window-1)*interval", span_clamp="floor(expected/4)..4*expected",
                time_rule="uint64-seconds-strictly-after-parent", max_future_seconds=120,
                fork_choice="sum-floor(2^256/(target+1));equal-leaders-deepest-common-prefix",
                delivery_confirmations=(2 if verification else 6),
                confirmations_include_payment_block=True, unique_leader_required=True,
                transfer_domain=("L28/V2/ACCELERATED-VERIFICATION-01/TRANSFER" if verification
                                 else "L28/V2/PRODUCTION-01/TRANSFER") + chr(0),
                max_block_bytes=MAX_BYTES, max_transfers=MAX_TRANSFERS)


def integrated_proposal():
    """Read-only policy descriptor. Never register this network as an executable profile."""
    proposal = candidate_anchor(verification=False)
    prefix = "L28/V2/PRODUCTION-01/"
    return dict(proposal, profile="l28/v2-production-candidate/integrated-proposal-1",
                atoms_per_l28=units.SCALE, hard_cap_l28=28_000_000,
                emission_ceiling_l28=11_130_000, historical_allocation_l28=2_824_584,
                locked_treasury_l28=500_000, treasury_address=TREASURY,
                historical_circulation_l28=2_324_584, halving_interval=210_000,
                subsidy_l28=[28, 14, 7, 3, 1, 0], issuance="coinbase-only-whole-reward-then-scale",
                fee_policy="detached-exact-bid/1", fee_source="existing-spendable-balance",
                fee_destination="selected-block-fee-recipient", channel_update_fee_atoms=0,
                channel_policy="joint-versioned-state-1", challenge_blocks=288,
                challenge_boundary="strictly-before-deadline", finalize_boundary="at-or-after-deadline",
                funding_confirmations=6, payout_confirmations=6,
                signing_domains=dict(transfer=proposal["transfer_domain"],
                                     fee=prefix+"FEE\0", channel=prefix+"CHANNEL\0",
                                     catalog=prefix+"CATALOG\0", offer=prefix+"OFFER\0"),
                channel_signature_kinds=["fund", "update", "close"],
                commerce_transfer_type=EXPIRING_COMMERCE)


def quarantined_descriptor(*, hybrid=HYBRID, private_trial=PRIVATE_TRIAL):
    """Local, versioned derivative; never accepts descriptor terms from a peer."""
    descriptor = integrated_proposal()
    accelerated = candidate_anchor(verification=True)
    for key in ("target", "max_target", "min_target", "window", "interval"):
        descriptor[key] = accelerated[key]
    prefix = "L28/V2/INTEGRATED-POLICY-REVIEW-01/"
    domains = {key: prefix + key.upper() + chr(0) for key in descriptor["signing_domains"]}
    domains["service_prefix"] = prefix + "SERVICE/"
    descriptor.update(network=QUARANTINE_NETWORK, profile="l28/v2-integrated-policy-review/1",
                      signing_domains=domains, transfer_domain=domains["transfer"])
    if hybrid:
        prefix = "L28/V2/HYBRID-OWNERSHIP-01/"
        for kind in ("transfer", "fee", "channel"):
            domains[kind] = prefix + kind.upper() + chr(0)
        descriptor.update(network=HYBRID_NETWORK, profile="l28/v2-hybrid-ownership/1",
                          ownership_suite="1.3.6.1.5.5.7.6.39", ownership_context="L28/HYBRID-OWNERSHIP/1",
                          address_encoding="L28H1-sha256-context-/ADDRESS-nul-raw-key",
                          transfer_domain=domains["transfer"])
    if private_trial:
        require(hybrid, "hybrid_required")
        prefix = "L28/V2/HYBRID-PRIVATE-TRIAL-01/"
        domains.update({kind: prefix + kind.upper() + chr(0) for kind in
                        ("transfer", "channel", "fee", "offer", "catalog")})
        domains["service_prefix"] = prefix + "SERVICE/"
        descriptor.update(network=PRIVATE_TRIAL_NETWORK, profile="l28/v2-hybrid-private-trial/1",
                          transfer_domain=domains["transfer"])
    return descriptor


if QUARANTINE:
    _review = quarantined_descriptor()
    require(digest(_review) == ACTIVE_REVIEW_PIN, "wrong_quarantined_descriptor")
    PROFILE, POLICY, NETWORK = (_review[key] for key in ("profile", "policy", "network"))
    PARAMS = tuple(_review[key] for key in ("window", "interval", "min_target", "max_target"))
    WINDOW, INTERVAL, MIN_TARGET, MAX_TARGET = PARAMS
    DOMAIN = _review["transfer_domain"].encode()
    FEE_DOMAIN = _review["signing_domains"]["fee"].encode()
    SCALE = _review["atoms_per_l28"]


def bootstrap():
    opening = verified_opening()
    if QUARANTINE:
        return dict(quarantined_descriptor(), id=ACTIVE_REVIEW_PIN), opening
    if VERIFICATION:
        proposal = candidate_anchor(verification=True)
        if CHANNEL:
            proposal.update(network=NETWORK, profile=PROFILE, transfer_domain=DOMAIN.decode(),
                            channel_policy="joint-versioned-state-1", challenge_blocks=12)
        if ATOMS:
            proposal.update(atoms_per_l28=SCALE, fee_policy="detached-exact-bid/1")
        return {**proposal, "id": digest(proposal)}, opening
    anchor = dict(profile=PROFILE, network=NETWORK, policy=POLICY, opening=r.PIN,
                  artifact=opening_ledger.ARTIFACT, ratifier=opening_ledger.RATIFIER,
                  height=L28_HISTORICAL_LAST_ENTRY, timestamp=EPOCH, target=MAX_TARGET,
                  window=WINDOW, interval=INTERVAL, min_target=MIN_TARGET, max_step=MAX_STEP,
                  max_block_bytes=MAX_BYTES, max_transfers=MAX_TRANSFERS)
    root = digest(anchor)
    if ADOPTED_ANCHOR is not None:
        require(ADOPTED_ANCHOR == root, "independent_testnet_anchor_mismatch")
    return {**anchor, "id": root}, opening


def address(value, *, hybrid=HYBRID):
    pattern = r"L28H1[0-9a-f]{64}" if hybrid else r"L28[0-9a-f]{40}"
    return type(value) is str and re.fullmatch(pattern, value) is not None


def owner_address(public, *, hybrid=HYBRID):
    require(r.hex_value(public, 2688 if hybrid else 64), "invalid_owner_public_key")
    if hybrid:
        from coin.v2_hybrid_ownership import address as composite_address
        return composite_address(bytes.fromhex(public))
    return _derive_address(public)


def witness_key(public):
    if HYBRID:
        return owner_address(public)
    require(r.hex_value(public, 64), "invalid_owner_public_key")
    return public


def verify_owner_bytes(public, signature, message, *, hybrid=HYBRID):
    from cryptography.exceptions import InvalidSignature
    from coin.v2_hybrid_ownership import verify
    require(hybrid and r.hex_value(public, 2688)
            and r.hex_value(signature, 4968), "invalid_hybrid_encoding")
    try:
        verify(bytes.fromhex(public), bytes.fromhex(signature), message)
    except (InvalidSignature, ValueError) as exc:
        raise Rejected("invalid_hybrid_signature") from exc



def signed_body(tx):
    return {key: tx[key] for key in sorted(tx) if key not in ("signature", "id")}


def _verify_transfer_domain(tx, domain):
    r._verify_domain(domain=domain, body=signed_body(tx), public_key_hex=tx["public_key"],
                     signature_hex=tx["signature"])
    return True


def verify_transfer(tx):
    if HYBRID:
        require(tx["network"] == NETWORK and tx["checkpoint"] == ACTIVE_REVIEW_PIN
                and tx["sender"] == owner_address(tx["public_key"]), "wrong_hybrid_owner")
        verify_owner_bytes(tx["public_key"], tx["signature"], DOMAIN + encode(signed_body(tx)))
        return True
    return _verify_transfer_domain(tx, DOMAIN)


def verify_review_signature(tx):
    return _verify_transfer_domain(tx, integrated_proposal()["transfer_domain"].encode())


class BranchLedger(BlocklessLedger):
    """A disposable projection of one authenticated ancestry using the ordinary ledger writer."""
    def bind_review_parent(self, parent, anchor=None):
        if anchor is not None and anchor["id"] == FINAL_DESCRIPTOR_PIN:
            self.policy = TxPolicy.for_final_specification({k: v for k, v in anchor.items() if k != "id"},
                parent=parent, nonce_spent=lambda address, nonce: (address, nonce) in self.spends)
            return
        bind = TxPolicy.for_hybrid if HYBRID else TxPolicy.for_quarantine
        if PRIVATE_TRIAL:
            bind = TxPolicy.for_private_trial
        self.policy = bind(quarantined_descriptor(), parent=parent,
            nonce_spent=lambda address, nonce: (address, nonce) in self.spends)

    def _validation_timestamp(self):
        return self.block_time

    def commitment(self, height):
        state = dict(height=height, issued=self.issued_supply, balances=dict(self.balances),
                     transactions=list(self.transactions))
        if CHANNEL or self.policy.review_descriptor_sha256 == FINAL_DESCRIPTOR_PIN:
            state["channels"] = self.channels
        if ATOMS or self.policy.review_descriptor_sha256 == FINAL_DESCRIPTOR_PIN:
            state["spent_nonces"] = sorted(self.spends)
        return digest(state)


def check_transfer(tx, ledger, anchor, timestamp):
    final = anchor["id"] == FINAL_DESCRIPTOR_PIN
    if final and tx.get("type") == OPENING_MIGRATION:
        from coin.v2_production_specification import migration_fields
        key = migration_fields(tx, timestamp)
    else:
        key = check_transfer_fields(tx, anchor["id"], REVIEW_NETWORK if final else NETWORK, timestamp,
                                    allow_expiry=final or ATOMS or SELECTOR == "offline")
    require(key not in ledger.spends, "replay")
    return key


def check_transfer_fields(tx, checkpoint, network, timestamp, *, allow_expiry):
    fields = {"network", "checkpoint", "sender", "receiver", "public_key", "amount", "nonce",
              "timestamp", "signature", "id"}
    require(type(tx) is dict, "invalid_transfer_schema")
    expiring = allow_expiry and tx.get("type") == EXPIRING_COMMERCE
    if expiring:
        fields.update(("type", "expires_at"))
    require(set(tx) == fields, "invalid_transfer_schema")
    require(tx["sender"] != TREASURY, "treasury_permanently_locked")
    require(tx["network"] == network and tx["checkpoint"] == checkpoint, "wrong_transfer_context")
    if checkpoint == FINAL_DESCRIPTOR_PIN:
        require(network == REVIEW_NETWORK, "wrong_hybrid_context")
        valid_identity = (r.hex_value(tx["public_key"], 2688) and address(tx["receiver"], hybrid=True)
                          and tx["sender"] == owner_address(tx["public_key"], hybrid=True))
        signature_hex = 4968
    elif checkpoint in (HYBRID_PIN, PRIVATE_TRIAL_PIN):
        require(HYBRID and checkpoint == ACTIVE_REVIEW_PIN and network == NETWORK, "wrong_hybrid_context")
        valid_identity = (r.hex_value(tx["public_key"], OWNER_KEY_HEX) and address(tx["receiver"])
                          and tx["sender"] == owner_address(tx["public_key"]))
        signature_hex = OWNER_SIGNATURE_HEX
    else:
        valid_identity = (r.hex_value(tx["public_key"], 64) and isinstance(tx["receiver"], str)
                          and re.fullmatch(r"L28[0-9a-f]{40}", tx["receiver"])
                          and tx["sender"] == _derive_address(tx["public_key"]))
        signature_hex = 128
    require(valid_identity, "invalid_transfer_identity")
    require(r.hex_value(tx["nonce"], 64) and r.hex_value(tx["signature"], signature_hex)
            and tx["id"] == compute_tx_id(tx), "invalid_transfer_identity")
    require(type(tx["timestamp"]) is int and EPOCH <= tx["timestamp"] <= timestamp,
            "invalid_transfer_time")
    if expiring:
        expiry = tx["expires_at"]
        require(type(expiry) is int and tx["timestamp"] < expiry < 2**64, "invalid_transfer_expiry")
        require(timestamp < expiry, "commerce_transfer_expired")
    return tx["sender"], tx["nonce"]


def header_terms(history, anchor, timestamp):
    parent, parent_id = history[-1] if history else (anchor, anchor["id"])
    return dict(profile=PROFILE, network=NETWORK, policy=POLICY, checkpoint=anchor["id"],
                parent=parent_id, height=parent["height"] + 1, timestamp=timestamp,
                target=pow_rules.next_target(history, anchor, *PARAMS))


def check_time(timestamp, history, anchor):
    parent = history[-1][0] if history else anchor
    clock_policy = VERIFICATION or anchor.get("id") == FINAL_DESCRIPTOR_PIN
    upper = 2**64 - 1 if clock_policy else parent["timestamp"] + MAX_STEP
    require(type(timestamp) is int and parent["timestamp"] < timestamp <= upper,
            "invalid_timestamp")


async def apply_transfer(ledger, anchor, stamp, tx):
    key = check_transfer(tx, ledger, anchor, stamp)
    require(await ledger.add_transaction(tx), "transfer_rejected")
    ledger.spends.add(key)


def verify_fee(bid, *, final=False):
    body = {k: bid[k] for k in sorted(bid) if k != "signature"}
    if final:
        from coin.v2_production_specification import descriptor
        require(body["network"] == REVIEW_NETWORK and body["checkpoint"] == FINAL_DESCRIPTOR_PIN, "wrong_fee_context")
        domain = descriptor()["signing_domains"]["fee"].encode()
        verify_owner_bytes(bid["key"], bid["signature"], domain + encode(body), hybrid=True)
    elif HYBRID:
        require(body["network"] == NETWORK and body["checkpoint"] == ACTIVE_REVIEW_PIN, "wrong_fee_context")
        verify_owner_bytes(bid["key"], bid["signature"], FEE_DOMAIN + encode(body))
    else:
        r._verify_domain(domain=FEE_DOMAIN, body=body, public_key_hex=bid["key"], signature_hex=bid["signature"])


async def apply_operation(ledger, anchor, height, stamp, item):
    """Validate a signed fee separately from the immutable operation ID."""
    require(type(item) is dict, "invalid_operation")
    final = anchor["id"] == FINAL_DESCRIPTOR_PIN
    bid = item.get("fee_bid")
    tx = item
    fee = 0
    if "fee_bid" in item:
        require((final or ATOMS) and type(bid) is dict and set(bid) ==
                {"network", "checkpoint", "operation", "key", "nonce", "fee", "signature"},
                "invalid_fee_bid")
        tx = {k: v for k, v in item.items() if k != "fee_bid"}
        fee = bid["fee"]
        require(type(fee) is int and 0 < fee <= units.MAX_ATOMS and bid["operation"] == tx.get("id")
                and bid["network"] == (REVIEW_NETWORK if final else NETWORK) and bid["checkpoint"] == anchor["id"]
                and r.hex_value(bid["key"], 2688 if final else OWNER_KEY_HEX) and r.hex_value(bid["nonce"], 64), "invalid_fee_bid")
        payer = owner_address(bid["key"], hybrid=final or HYBRID)
        slot = payer, bid["nonce"]
        require(payer != TREASURY and slot not in ledger.spends and ledger.get_balance(payer) >= fee,
                "unfunded_or_replayed_bid")
        verify_fee(bid, final=final)
        ledger.balances[payer] -= fee
        ledger.spends.add(slot)
    try:
        if (final or CHANNEL) and "op" in tx:
            from coin import v2_payment_channel
            v2_payment_channel.apply(ledger, anchor, height, tx)
        else:
            await apply_transfer(ledger, anchor, stamp, tx)
    except Exception:
        if fee:
            ledger.balances[payer] += fee
            ledger.spends.remove(slot)
        raise
    return fee


async def apply_body(ledger, anchor, header, transactions):
    final = anchor["id"] == FINAL_DESCRIPTOR_PIN
    height, stamp = header["height"], header["timestamp"]
    reward = l28_coinbase_reward(height)
    require(type(transactions) is list and int(bool(reward)) <= len(transactions)
            <= MAX_TRANSFERS + int(bool(reward)), "invalid_transaction_count")
    ledger.block_time = stamp
    if final or QUARANTINE:
        ledger.bind_review_parent(header["parent"], anchor)
    if final or ATOMS:
        beneficiary = header.get("fee_recipient")
        require(address(beneficiary, hybrid=final or HYBRID) and beneficiary != TREASURY, "invalid_fee_recipient")
    transfers = transactions
    if reward:
        tx = transactions[0]
        require(type(tx) is dict and address(tx.get("miner"), hybrid=final or HYBRID), "invalid_reward_address")
        expected = profile_coinbase(tx["miner"], nonce=0, height=height, timestamp=stamp,
                                     network=REVIEW_NETWORK if final else NETWORK, tag=header["parent"], atoms=final or ATOMS)
        require(encode(tx) == encode(expected), "invalid_reward")
        require(await ledger.add_transaction(tx), "coinbase_rejected")
        transfers = transactions[1:]
    fees = 0
    for tx in transfers:
        fees += await apply_operation(ledger, anchor, height, stamp, tx)
    if fees:
        ledger.balances[beneficiary] += fees
    escrow = sum(row["locked"] for row in ledger.channels.values()) if final or CHANNEL else 0
    require(sum(ledger.balances.values()) + escrow == ledger.issued_supply
            and ledger.get_balance(TREASURY) == 500000 * (units.SCALE if final else SCALE), "accounting_mismatch")


def ancestry(blocks, tip, root):
    path = []
    while tip != root:
        block = blocks[tip]
        path.append((block["header"], tip))
        tip = block["header"]["parent"]
    return list(reversed(path))


@contextmanager
def branch(anchor, opening, blocks, history):
    final = anchor.get("id") == FINAL_DESCRIPTOR_PIN
    if final:
        from coin.v2_production_specification import verified_anchor
        trusted, declaration = verified_anchor()
        require(encode(anchor) == encode(trusted) and encode(opening) == encode(declaration), "wrong_final_opening")
    elif QUARANTINE:
        require(anchor == dict(quarantined_descriptor(), id=ACTIVE_REVIEW_PIN), "wrong_review_anchor")
    scale = units.SCALE if final else SCALE
    with tempfile.TemporaryDirectory(prefix="l28-rc-branch-") as tmp:
        policy = TxPolicy(require_signatures=True, disposable_atom_profile=True,
                          max_tx_amount=units.MAX_ATOMS) if ATOMS or final else None
        book = BranchLedger(tmp, num_shards=1, verify_signature=verify_transfer, policy=policy)
        book.initialize_disposable_test_issuance_state(mint_height=anchor["height"] + 1,
            issued_supply=opening["issued_accounting"] * scale, acknowledge_test_only=True)
        book.balances.update({opening["creator"]["address"]: opening["creator"]["amount"] * scale,
                              TREASURY: opening["treasury"]["amount"] * scale})
        book.spends = set()
        if final or QUARANTINE:
            book.bind_review_parent(anchor["id"], anchor)
        if final or CHANNEL:
            book.channels = {}
        prefix = []
        for header, block_id in history:
            block = blocks[block_id]
            check_time(header["timestamp"], prefix, anchor)
            require(pow_rules.verify_header(header, prefix, anchor, window=WINDOW, interval=INTERVAL,
                    min_target=MIN_TARGET, max_target=MAX_TARGET) == block_id, "wrong_block_id")
            require(digest(block["transactions"]) == header["transactions"], "wrong_body_commitment")
            asyncio.run(apply_body(book, anchor, header, block["transactions"]))
            require(book.commitment(header["height"]) == header["state"], "wrong_state_commitment")
            prefix.append((header, block_id))
        yield book


def summarize(anchor, opening, blocks):
    root = anchor["id"]
    parents = {b["header"]["parent"] for b in blocks.values()}
    tips = sorted(set(blocks) - parents)
    paths = {tip: ancestry(blocks, tip, root) for tip in tips}
    decision, winner, scores = pow_rules.select(paths)
    if decision == "pending_equal_work":
        maximum = max(scores.values())
        leaders = [paths[tip] for tip in tips if scores[tip] == maximum]
        for level in zip(*leaders):
            if any(pair[1] != level[0][1] for pair in level):
                break
            winner = level[0][1]
    tip = winner or root
    selected = ancestry(blocks, tip, root)
    for leaf, path in paths.items():
        if leaf != tip:
            with branch(anchor, opening, blocks, path):
                pass
    with branch(anchor, opening, blocks, selected) as ledger:
        height = anchor["height"] + len(selected)
        return dict(network=anchor["network"], opening=r.PIN, anchor=root, decision=decision,
                    tip=tip, height=height, branch_work=scores, block_count=len(blocks),
                    state_sha256=ledger.commitment(height), balances=dict(ledger.balances),
                    issued=ledger.issued_supply, transaction_count=ledger.total_transactions,
                    **({"channels": ledger.channels} if CHANNEL or root == FINAL_DESCRIPTOR_PIN else {}))


def insert_block(blocks, block_id, block, root):
    require(type(block) is dict and set(block) == {"header", "transactions"}
            and len(encode(block)) <= MAX_BYTES, "invalid_block")
    header = block["header"]
    require(type(header) is dict and set(header) == set(pow_rules.TEXT_FIELDS + pow_rules.NUMBER_FIELDS) | ({"fee_recipient"} if ATOMS or root == FINAL_DESCRIPTOR_PIN else set())
            and all(type(header[k]) is str for k in pow_rules.TEXT_FIELDS)
            and all(type(header[k]) is int for k in pow_rules.NUMBER_FIELDS), "malformed_header")
    require(block_id == digest(header) and block_id != root and block_id not in blocks, "duplicate_or_invalid_id")
    require(header["parent"] == root or header["parent"] in blocks, "unknown_parent")
    blocks[block_id] = block


def mine(anchor, opening, blocks, parent, miner, stamp, transfers, attempts, *, reserve=None):
    require(anchor.get("network") != REVIEW_NETWORK and anchor.get("id") != FINAL_DESCRIPTOR_PIN, "production_mining_locked")
    require(address(miner) and (parent == anchor["id"] or parent in blocks), "invalid_miner_or_parent")
    require(type(transfers) is list and 0 < attempts <= 2**24, "invalid_mining_request")
    path = ancestry(blocks, parent, anchor["id"])
    with branch(anchor, opening, blocks, path) as ledger:
        return mine_template(anchor, path, parent, miner, stamp, transfers, attempts, ledger, reserve=reserve)


def profile_coinbase(miner, *, atoms=ATOMS, **kwargs):
    tx = build_coinbase_tx(miner, **kwargs)
    if atoms:
        tx["amount"] *= units.SCALE
        tx["id"] = compute_tx_id(tx)
    return tx


def mine_template(anchor, path, parent, miner, stamp, transfers, attempts, ledger, *, reserve=None):
    require(anchor.get("network") != REVIEW_NETWORK and anchor.get("id") != FINAL_DESCRIPTOR_PIN, "production_mining_locked")
    require(address(miner) and type(transfers) is list and type(attempts) is int
            and 0 < attempts <= 2**24, "invalid_mining_request")
    if QUARANTINE:
        require(attempts <= 1024 and reserve is not None, "quarantine_mining_budget")
    check_time(stamp, path, anchor)
    header = header_terms(path, anchor, stamp)
    height = header["height"]
    if ATOMS:
        header["fee_recipient"] = miner
    txs = list(transfers)
    if l28_coinbase_reward(height):
        txs.insert(0, profile_coinbase(miner, nonce=0, height=height, timestamp=stamp,
                                        network=NETWORK, tag=parent))
    header["transactions"] = digest(txs)
    asyncio.run(apply_body(ledger, anchor, header, txs))
    header["state"] = ledger.commitment(height)
    block = dict(header=header, transactions=txs)
    first = 0 if reserve is None else reserve(digest(header), attempts)
    require(0 <= first < 2**64 and first + attempts <= 2**64, "nonce_space_exhausted")
    for nonce in range(first, first + attempts):
        header["nonce"] = nonce
        if int(digest(header), 16) <= header["target"]:
            require(len(encode(block)) <= MAX_BYTES, "oversize_block")
            return block
    raise Rejected("nonce_budget_exhausted")


# Local operational limit for the bounded external trial. A full journal stops
# all reads, mining and commerce until operators reconcile. Never select a partial DAG.
TRIAL_BLOCK_LIMIT = 321 if PRIVATE_TRIAL else 32
TRIAL_MARKER = "enrolled-hybrid-private-trial-v1" if PRIVATE_TRIAL else "enrolled-trial-v1"


def admit_time(stamp, anchor):
    if VERIFICATION or anchor.get("id") == FINAL_DESCRIPTOR_PIN:
        require(type(stamp) is int and stamp <= int(time.time()) + anchor["max_future_seconds"],
                "future_header")


def reserve_nonces(store, template, count):
    # Reserve before working. An interrupted process may skip work but cannot repeat its range.
    with closing(sqlite3.connect((store / DB).as_uri() + "?mode=rw", uri=True)) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT next FROM mining_ranges WHERE template=?", (template,)).fetchone()
        if QUARANTINE:
            used = conn.execute("SELECT COUNT(*) FROM mining_ranges").fetchone()[0]
            require(row is None and used < (321 if PRIVATE_TRIAL else 322) and type(count) is int and 0 < count <= 1024,
                    "quarantine_mining_budget")
        first = int(row[0]) if row else 0
        require(first + count <= 2**64, "nonce_space_exhausted")
        conn.execute("PRAGMA max_page_count=131072")  # 512 MiB at the initialized page size.
        conn.execute("INSERT OR REPLACE INTO mining_ranges VALUES (?,?)", (template, str(first + count)))
    return first


def enrolled_store(store):
    return (store / TRIAL_MARKER).is_file()


def operate(args, *, public_block=None, snapshot=False, mining_transfers=None, peer_base=None):
    anchor, opening = bootstrap()
    store = args.store.absolute()
    require(store.resolve() == store, "symlink_store")
    require(args.command != "audit" or VERIFICATION, "candidate_required")
    if args.command == "init":
        store.mkdir(mode=0o700)  # Exclusive: an existing store can never be reinitialized.
        if PRIVATE_TRIAL or NETWORK == TRIAL_NETWORK:
            (store / TRIAL_MARKER).touch(mode=0o600, exist_ok=False)
    require(store.is_dir() and store.stat().st_uid == os.getuid()
            and store.stat().st_mode & 0o077 == 0, "private_store_required")
    require(enrolled_store(store) == (PRIVATE_TRIAL or NETWORK == TRIAL_NETWORK), "store_profile_mismatch")
    db = store / DB
    require(not db.is_symlink(), "symlink_database")
    mode = {"init": "rwc", "submit": "rw"}.get(args.command, "ro")
    with closing(sqlite3.connect(db.as_uri() + "?mode=" + mode, uri=True)) as conn, conn:
        conn.execute("PRAGMA trusted_schema=OFF")
        if VERIFICATION and mode != "ro":
            conn.execute("PRAGMA max_page_count=131072")
        conn.execute("BEGIN IMMEDIATE" if mode != "ro" else "BEGIN")
        if args.command == "init":
            if VERIFICATION:
                from coin import v2_branch_index
                v2_branch_index.initialize(conn)
                conn.execute("CREATE TABLE mining_ranges(template TEXT PRIMARY KEY, next TEXT NOT NULL)")
            conn.execute("CREATE TABLE blocks (id TEXT UNIQUE NOT NULL, body BLOB NOT NULL)")
            conn.execute("CREATE TABLE head (singleton INTEGER PRIMARY KEY CHECK(singleton=1), digest TEXT NOT NULL)")
            view = summarize(anchor, opening, {})
            if VERIFICATION:
                conn.execute("INSERT INTO selected_view VALUES (1,?)", (encode(view),))
            conn.execute("INSERT INTO head VALUES (1,?)", (digest(view),))
            return view
        if VERIFICATION:
            from coin import v2_branch_index
            return v2_branch_index.operate(conn, args, anchor, opening, public_block, snapshot, mining_transfers, peer_base)
        if enrolled_store(store):
            count, = conn.execute("SELECT COUNT(*) FROM blocks").fetchone()
            require(count < TRIAL_BLOCK_LIMIT, "trial_journal_full_stop")
        blocks = {}
        for block_id, raw in conn.execute("SELECT id,body FROM blocks ORDER BY rowid"):
            require(isinstance(raw, bytes) and len(raw) <= MAX_BYTES, "invalid_stored_block")
            block = json.loads(raw)
            require(raw == encode(block), "noncanonical_store")
            insert_block(blocks, block_id, block, anchor["id"])
        view = summarize(anchor, opening, blocks)
        require(conn.execute("SELECT digest FROM head").fetchall() == [(digest(view),)], "store_commitment_mismatch")
        if args.command == "status":
            return (blocks, view) if snapshot else view
        if args.command == "export":
            require(args.id in blocks, "unknown_block")
            return blocks[args.id]
        if args.command == "mine":
            require(args.timestamp is not None, "timestamp_required")
            return mine(anchor, opening, blocks, args.parent or view["tip"], args.miner, args.timestamp,
                        r.opening.public_json(args.transfers) if args.transfers else [], args.attempts)
        block = r.opening.public_json(args.block) if public_block is None else public_block
        require(type(block) is dict and type(block.get("header")) is dict, "invalid_block")
        admit_time(block["header"].get("timestamp"), anchor)
        block_id = digest(block["header"])
        insert_block(blocks, block_id, block, anchor["id"])
        view = summarize(anchor, opening, blocks)
        conn.execute("INSERT INTO blocks VALUES (?,?)", (block_id, encode(block)))
        conn.execute("UPDATE head SET digest=? WHERE singleton=1", (digest(view),))
        return (blocks, view) if snapshot else view


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    inspect = commands.add_parser("profile", help="inspect the candidate terms and authenticated opening")
    inspect.add_argument("name", choices=("effective", "verification", "production-proposal", "final-production"))
    verification = commands.add_parser("verify-production-history", help="offline verification only")
    verification.add_argument("blocks", type=Path, nargs="*", help="canonical block files in parent-first order")
    for name in ("init", "status", "mine", "submit", "export", "audit"):
        cmd = commands.add_parser(name)
        cmd.add_argument("--store", type=Path, required=True)
        if name == "mine":
            cmd.add_argument("--miner", required=True)
            cmd.add_argument("--parent")
            cmd.add_argument("--timestamp", type=int)
            cmd.add_argument("--transfers", type=Path)
            cmd.add_argument("--attempts", type=int, default=1 << 20)
        elif name == "submit":
            cmd.add_argument("--block", type=Path, required=True)
        elif name == "export":
            cmd.add_argument("--id", required=True)
    try:
        args = parser.parse_args()
        if args.command == "verify-production-history":
            from coin.v2_production_specification import read_block, replay
            result = replay(read_block(path) for path in args.blocks)
        elif args.command == "profile":
            if args.name == "effective":
                anchor, opening = bootstrap()
                proposal = {k: v for k, v in anchor.items() if k != "id"}
            elif args.name == "final-production":
                from coin.v2_production_specification import verified_anchor
                anchor, opening = verified_anchor()
                proposal = {key: value for key, value in anchor.items() if key != "id"}
            else:
                opening = verified_opening()
                proposal = (candidate_anchor(verification=True) if args.name == "verification"
                            else integrated_proposal())
            root = digest(proposal)
            if args.name == "production-proposal":
                # Inspect only. Verify that canonical accounting recognizes these exact bytes.
                TxPolicy.for_production_review(proposal, parent=root)
            result = dict(anchor=root, descriptor=proposal, issued=opening["issued_accounting"],
                          production_adopted=False)
            if args.name == "effective":
                result["issued"] *= SCALE
                result["issued_unit"] = "atoms" if ATOMS else "L28"
        else:
            result = operate(args)
    except (ValueError, OSError, sqlite3.Error, RecursionError, r.DemoError, r.opening.prospective.catalog.PublicTestnetError) as exc:
        parser.exit(1, f"Rejected: {exc}\n")
    print(encode(result).decode())


if __name__ == "__main__":
    main()
