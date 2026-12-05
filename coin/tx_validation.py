# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import hashlib
import json
import logging
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Optional, Tuple

log = logging.getLogger("l28.tx_validation")

# --- protocol invariants (canonical economic record)
L28_MAX_SUPPLY: int = 28_000_000
L28_EMISSION_CEILING: int = 11_130_000
L28_HALVING_INTERVAL: int = 210_000
L28_MAX_COINBASE_REWARD: int = 28
L28_REWARD_SCHEDULE: Tuple[int, ...] = (28, 14, 7, 3, 1)

# Historical allocation checkpoint (reference only; NOT auto-loaded into runtime state).
# Loading into balances/ledger requires a separately reviewed genesis/bootstrap milestone.
L28_HISTORICAL_MINED: int = 2_824_584
L28_HISTORICAL_LAST_ENTRY: int = 100_877
L28_NEXT_HEIGHT_AFTER_CHECKPOINT: int = 100_878

# Protocol-reserved pseudo-accounts (MUST NOT be usable for normal transfers)
RESERVED_SENDERS = {"COINBASE", "__MINT__"}

# Implementation-only fields excluded from the transaction-identity preimage.
# `id` must never hash itself. `_builder` is builder metadata, not protocol state.
_TX_ID_EXCLUDED_FIELDS = frozenset({"id", "_builder"})


# Review-only pin. Changing the descriptor requires another operator decision.
REVIEW_DESCRIPTOR_SHA256 = "91fbf5b67dc4056d093b06d0e287bbff3a772ee4117a710af4b878ee0b8dd6a1"
FINAL_DESCRIPTOR_PIN = "884485eaed633ee57401e588d6cdca418a15db773ab6601ed7099cfe2767078e"
OPENING_MIGRATION = "l28/v2-production/opening-migration/1"
REVIEW_NETWORK = "L28-V2-PRODUCTION-01"
QUARANTINE_NETWORK = "L28-V2-INTEGRATED-POLICY-REVIEW-01"
QUARANTINE_PIN = "7608199c54d998aa3fed5d11dcd43796874e9881aabbfd4aee164754df1a94dd"


PRIVATE_TRIAL_NETWORK = "L28-V2-HYBRID-PRIVATE-TRIAL-01"
PRIVATE_TRIAL_PIN = "f14a05677392e768a0893ff2054468b4ef45bc865434a5e3aac3d633ddaecf0f"
HYBRID_NETWORK = "L28-V2-HYBRID-OWNERSHIP-01"
HYBRID_PIN = "7bae4f7392b5070ef7d9be7919cedc99baea079781fbbfd51477747654304f7f"


@dataclass(frozen=True)
class TxPolicy:
    """
    Keep this minimal + stable. Smoke/invariants build a policy dynamically.
    """
    require_signatures: bool = False
    max_tx_amount: int = 10_000_000_000
    min_tx_amount: int = 1
    disposable_atom_profile: bool = False
    review_descriptor_sha256: Optional[str] = None
    review_parent: Optional[str] = None
    review_nonce_spent: Optional[Callable[[str, str], bool]] = field(default=None, repr=False, compare=False)

    @classmethod
    def for_final_specification(cls, descriptor, *, parent, nonce_spent=None):
        return cls._from_pinned_descriptor(descriptor, FINAL_DESCRIPTOR_PIN, parent, nonce_spent)

    @classmethod
    def for_production_review(cls, descriptor, *, parent, nonce_spent=None):
        return cls._from_pinned_descriptor(descriptor, REVIEW_DESCRIPTOR_SHA256, parent, nonce_spent)

    @classmethod
    def for_private_trial(cls, descriptor, *, parent, nonce_spent=None):
        return cls._from_pinned_descriptor(descriptor, PRIVATE_TRIAL_PIN, parent, nonce_spent)

    @classmethod
    def for_hybrid(cls, descriptor, *, parent, nonce_spent=None):
        return cls._from_pinned_descriptor(descriptor, HYBRID_PIN, parent, nonce_spent)

    @classmethod
    def for_quarantine(cls, descriptor, *, parent, nonce_spent=None):
        return cls._from_pinned_descriptor(descriptor, QUARANTINE_PIN, parent, nonce_spent)

    @classmethod
    def _from_pinned_descriptor(cls, descriptor, expected, parent, nonce_spent):
        from .v2_payment_units import MAX_ATOMS
        raw = json.dumps(descriptor, sort_keys=True, separators=(",", ":"),
                         ensure_ascii=False, allow_nan=False).encode("utf-8")
        pin = hashlib.sha256(raw).hexdigest()
        if pin != expected:
            raise ValueError("wrong_review_descriptor")
        if type(parent) is not str or not re.fullmatch("[0-9a-f]{64}", parent):
            raise ValueError("invalid_review_parent")
        return cls(require_signatures=True, max_tx_amount=MAX_ATOMS,
                   review_descriptor_sha256=pin, review_parent=parent, review_nonce_spent=nonce_spent)


def strict_protocol_int(value: Any, *, field: str) -> Tuple[Optional[int], Optional[str]]:
    """
    Accept only exact built-in integers.
    Reject bool (subclass of int), float, numeric strings, null, and other types.
    """
    if value is None:
        return None, f"{field}_missing"
    if isinstance(value, bool):
        return None, f"{field}_not_int"
    if type(value) is not int:
        return None, f"{field}_not_int"
    return value, None


def transaction_identity_projection(tx: Dict[str, Any]) -> Dict[str, Any]:
    """
    Canonical projection for transaction identity.
    Excludes only the derived id and explicit implementation-only builder metadata.
    All other fields present on the transaction, including signature, affect identity.
    """
    if not isinstance(tx, dict):
        raise TypeError("transaction must be a dict")
    return {k: v for k, v in tx.items() if k not in _TX_ID_EXCLUDED_FIELDS}


def compute_tx_id(tx: Dict[str, Any]) -> str:
    """
    Deterministic transaction id from the identity projection.

    Serialization practice (implementation behavior subordinate to PROTOCOL.md):
      UTF-8 JSON, recursively sorted keys, compact separators, ensure_ascii=False,
      allow_nan=False, SHA-256 lowercase hex digest.
    """
    projected = transaction_identity_projection(tx)
    blob = json.dumps(
        projected,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()


def resolve_tx_id(tx: Dict[str, Any]) -> Tuple[Optional[str], Optional[str]]:
    """
    Resolve canonical transaction id without mutating the transaction.

    Returns (tx_id, error_reason).
    - Missing/empty id: return computed id (caller MAY populate).
    - Non-empty mismatched id: fail closed.
    """
    if not isinstance(tx, dict):
        return None, "tx_not_dict"
    try:
        computed = compute_tx_id(tx)
    except (TypeError, ValueError, OverflowError) as e:
        return None, f"tx_id_compute_error:{type(e).__name__}"

    provided = tx.get("id")
    if provided is None or provided == "":
        return computed, None
    if str(provided) != computed:
        return None, "tx_id_mismatch"
    return computed, None


def stable_address_shard(address: str, shard_count: int = 28) -> int:
    """
    Public API: deterministic shard assignment for an address.
    This is NOT a consensus rule by itself; it's a stable mapping helper used by the ledger.

    shard_count default=28 to match L28 naming; callers may override.
    """
    sc = int(shard_count) if int(shard_count) > 0 else 1
    h = hashlib.sha256(str(address).encode("utf-8")).digest()
    n = int.from_bytes(h[:8], "big", signed=False)
    return int(n % sc)


def is_coinbase_tx(tx: Dict[str, Any]) -> bool:
    """
    Public API: strict coinbase identity.
    """
    try:
        return (
            type(tx.get("sender")) is str
            and tx.get("sender") == "COINBASE"
            and type(tx.get("type")) is str
            and tx.get("type") == "coinbase"
            and tx.get("coinbase") is True
        )
    except Exception:
        return False


def l28_coinbase_reward(height: int) -> int:
    """
    Canonical reward schedule from the documented L28 economic record.

    Halving interval: 210,000
    Sequence: 28 → 14 → 7 → 3 → 1 → 0

    height 0 .. 209,999       -> 28
    height 210,000 .. 419,999 -> 14
    height 420,000 .. 629,999 -> 7
    height 630,000 .. 839,999 -> 3
    height 840,000 .. 1,049,999 -> 1
    height 1,050,000+         -> 0

    Complete scheduled emission:
      (28 + 14 + 7 + 3 + 1) * 210,000 = 11,130,000
    """
    if isinstance(height, bool) or type(height) is not int:
        return 0
    h = height
    if h < 0:
        return 0
    epoch = h // int(L28_HALVING_INTERVAL)
    if epoch >= len(L28_REWARD_SCHEDULE):
        return 0
    return int(L28_REWARD_SCHEDULE[epoch])


def validate_transaction(
    tx: Dict[str, Any],
    *,
    policy: Optional[TxPolicy],
    current_balance_lookup: Callable[[str, str], int],
    seen_tx_lookup: Callable[[str], bool],
    verify_signature: Optional[Callable[..., Any]] = None,
    now_ts: Optional[int] = None,
    current_issued_lookup: Optional[Callable[[], int]] = None,
    current_height_lookup: Optional[Callable[[], int]] = None,
    network: Optional[str] = None,
) -> Tuple[bool, str, str]:
    """
    Returns: (ok, tx_id, reason)

    FAIL-CLOSED RULE:
      For coinbase validation, required consensus lookups MUST be present; otherwise reject.
    """
    if not isinstance(tx, dict):
        return False, "", "tx_not_dict"

    tx_id, id_err = resolve_tx_id(tx)
    if id_err is not None or not tx_id:
        return False, tx_id or "", id_err or "tx_id_unavailable"

    pol = policy or TxPolicy()
    review = getattr(pol, "review_descriptor_sha256", None)
    migration = tx.get("type") == OPENING_MIGRATION
    if migration and review != FINAL_DESCRIPTOR_PIN:
        return False, tx_id, "wrong_migration_policy"
    # replay guard (canonical id)
    try:
        seen = seen_tx_lookup(tx_id) if callable(seen_tx_lookup) else None
        if review is not None and type(seen) is not bool:
            return False, tx_id, "review_replay_state_missing"
        if seen:
            return False, tx_id, "replay"
    except Exception:
        return False, tx_id, "replay_lookup_error"

    scale = 1
    if review is not None:
        from . import v2_payment_units as units
        if (review not in (REVIEW_DESCRIPTOR_SHA256, QUARANTINE_PIN, HYBRID_PIN, PRIVATE_TRIAL_PIN, FINAL_DESCRIPTOR_PIN) or type(pol) is not TxPolicy
                or pol.disposable_atom_profile or pol.require_signatures is not True
                or pol.min_tx_amount != 1 or pol.max_tx_amount != units.MAX_ATOMS
                or type(pol.review_parent) is not str or not re.fullmatch("[0-9a-f]{64}", pol.review_parent)):
            return False, tx_id, "invalid_review_policy"
        expected_network = QUARANTINE_NETWORK if review == QUARANTINE_PIN else REVIEW_NETWORK
        if review == HYBRID_PIN:
            expected_network = HYBRID_NETWORK
        elif review == PRIVATE_TRIAL_PIN:
            expected_network = PRIVATE_TRIAL_NETWORK
        if network not in (None, expected_network) or tx.get("network") != expected_network:
            return False, tx_id, "wrong_review_network"
        network = expected_network
        scale = units.SCALE
        if type(now_ts) is not int or not 0 <= now_ts < 2**64:
            return False, tx_id, "missing_review_block_time"
        if is_coinbase_tx(tx):
            if tx.get("id") != tx_id or set(tx) != {"id", "sender", "receiver", "amount", "timestamp", "type", "coinbase",
                           "signature", "miner", "nonce", "height", "network", "tag"}:
                return False, tx_id, "invalid_review_coinbase_schema"
            if (tx["tag"] != pol.review_parent or tx["timestamp"] != now_ts or tx["nonce"] != 0
                    or tx["signature"] != "COINBASE" or type(tx["miner"]) is not str
                    or not re.fullmatch("L28H1[0-9a-f]{64}" if review in (HYBRID_PIN, PRIVATE_TRIAL_PIN, FINAL_DESCRIPTOR_PIN) else "L28[0-9a-f]{40}", tx["miner"])):
                return False, tx_id, "invalid_review_coinbase_context"
        else:
            if tx.get("checkpoint") != review:
                return False, tx_id, "wrong_review_checkpoint"
            from . import v2_bootstrap_consensus as rc
            try:
                if migration:
                    from . import v2_production_specification as final
                    key = final.migration_fields(tx, now_ts)
                else:
                    key = rc.check_transfer_fields(tx, review, network, now_ts, allow_expiry=True)
            except (ValueError, TypeError, KeyError, OverflowError, rc.r.DemoError):
                return False, tx_id, "invalid_review_transfer"
            try:
                if pol.review_nonce_spent is None or pol.review_nonce_spent(*key) is not False:
                    return False, tx_id, "review_nonce_spent_or_unknown"
            except Exception:
                return False, tx_id, "review_nonce_lookup_error"
            # Always use the review transfer domain regardless of the caller's callback.
            if review == FINAL_DESCRIPTOR_PIN:
                from . import v2_production_specification as final
                verify_signature = final.verify_migration if migration else final.verify_transfer
            elif review in (HYBRID_PIN, PRIVATE_TRIAL_PIN, QUARANTINE_PIN):
                if not rc.QUARANTINE or rc.ACTIVE_REVIEW_PIN != review:
                    return False, tx_id, "quarantine_profile_required"
                verify_signature = rc.verify_transfer
            else:
                verify_signature = rc.verify_review_signature
    elif getattr(pol, "review_parent", None) is not None or getattr(pol, "review_nonce_spent", None) is not None:
        return False, tx_id, "invalid_review_policy"
    elif network in (REVIEW_NETWORK, QUARANTINE_NETWORK, HYBRID_NETWORK, PRIVATE_TRIAL_NETWORK):
        return False, tx_id, "review_policy_required"
    elif getattr(pol, "disposable_atom_profile", False):
        from coin import v2_payment_units as units
        if tx.get("network") != units.NETWORK:
            return False, tx_id, "wrong_atom_profile"
        scale = units.SCALE
    elif tx.get("network") == "L28-V2-DISPOSABLE-ATOMS-01":
        return False, tx_id, "atom_profile_required"
    elif tx.get("network") in (REVIEW_NETWORK, QUARANTINE_NETWORK, HYBRID_NETWORK, PRIVATE_TRIAL_NETWORK):
        return False, tx_id, "review_policy_required"

    if network is None:
        network = "MAIN"

    sender = tx.get("sender")
    receiver = tx.get("receiver")

    # reserved sender misuse MUST reject unless strict coinbase
    if str(sender) in RESERVED_SENDERS and not is_coinbase_tx(tx):
        return False, tx_id, "reserved_sender_misuse"

    # --- COINBASE PATH (issuance)
    if is_coinbase_tx(tx):
        if current_height_lookup is None or current_issued_lookup is None:
            return False, tx_id, "missing_consensus_lookups"

        try:
            raw_h = current_height_lookup()
        except Exception:
            return False, tx_id, "canonical_height_unavailable"
        canonical_h, h_err = strict_protocol_int(raw_h, field="canonical_height")
        if h_err is not None or canonical_h is None:
            return False, tx_id, "canonical_height_unavailable"

        try:
            raw_issued = current_issued_lookup()
        except Exception:
            return False, tx_id, "issued_supply_unavailable"
        issued, issued_err = strict_protocol_int(raw_issued, field="issued_supply")
        if issued_err is not None or issued is None or issued < 0:
            return False, tx_id, "issued_supply_unavailable"

        miner = tx.get("miner")
        nonce, nonce_err = strict_protocol_int(tx.get("nonce"), field="nonce")
        height_field, height_err = strict_protocol_int(tx.get("height"), field="height")
        ts, ts_err = strict_protocol_int(tx.get("timestamp"), field="timestamp")

        if not isinstance(receiver, str) or not receiver:
            return False, tx_id, "coinbase_missing_receiver"
        if not isinstance(miner, str) or not miner:
            return False, tx_id, "coinbase_missing_miner"
        if receiver != miner:
            return False, tx_id, "coinbase_receiver_mismatch"
        if nonce_err is not None or nonce is None:
            return False, tx_id, nonce_err or "coinbase_missing_nonce"
        if ts_err is not None or ts is None:
            return False, tx_id, ts_err or "coinbase_missing_timestamp"
        if now_ts is not None:
            now_i, now_err = strict_protocol_int(now_ts, field="now_ts")
            if now_err is None and now_i is not None and ts > int(now_i) + 60:
                return False, tx_id, "coinbase_timestamp_in_future"
        if height_err is not None or height_field is None:
            return False, tx_id, height_err or "coinbase_missing_height"

        # MUST match canonical consensus height (protocol invariant)
        if int(height_field) != int(canonical_h):
            return False, tx_id, "coinbase_height_mismatch"

        if review is not None:
            if (canonical_h < L28_NEXT_HEIGHT_AFTER_CHECKPOINT or
                    (canonical_h == L28_NEXT_HEIGHT_AFTER_CHECKPOINT) != (pol.review_parent == review)):
                return False, tx_id, "review_height_parent_mismatch"
            if (issued < L28_HISTORICAL_MINED * scale or
                    (canonical_h == L28_NEXT_HEIGHT_AFTER_CHECKPOINT and issued != L28_HISTORICAL_MINED * scale)):
                return False, tx_id, "review_opening_supply_missing"

        amount, amount_err = strict_protocol_int(tx.get("amount"), field="amount")
        if amount_err is not None or amount is None:
            return False, tx_id, amount_err or "coinbase_amount_not_int"

        reward = int(l28_coinbase_reward(int(canonical_h))) * scale

        # No issuance when scheduled reward is zero
        if reward <= 0:
            return False, tx_id, "coinbase_reward_zero"

        if int(amount) != int(reward):
            return False, tx_id, "coinbase_bad_reward"

        if int(amount) > int(L28_MAX_COINBASE_REWARD) * scale:
            return False, tx_id, "coinbase_reward_exceeds_max"

        # Emission ceiling and hard cap
        if int(issued) + int(reward) > int(L28_EMISSION_CEILING) * scale:
            return False, tx_id, "coinbase_emission_ceiling"
        if int(issued) + int(reward) > int(L28_MAX_SUPPLY) * scale:
            return False, tx_id, "coinbase_supply_cap"

        return True, tx_id, "ok"

    # --- TRANSFER PATH (non-coinbase)
    if not isinstance(sender, str) or not sender:
        return False, tx_id, "missing_sender"
    if not isinstance(receiver, str) or not receiver:
        return False, tx_id, "missing_receiver"

    amount, amount_err = strict_protocol_int(tx.get("amount"), field="amount")
    if amount_err is not None or amount is None:
        return False, tx_id, amount_err or "amount_not_int"
    if amount < int(pol.min_tx_amount):
        return False, tx_id, "amount_too_small"
    if amount > int(pol.max_tx_amount):
        return False, tx_id, "amount_too_large"

    ts, ts_err = strict_protocol_int(tx.get("timestamp"), field="timestamp")
    if ts_err is not None or ts is None:
        return False, tx_id, ts_err or "missing_timestamp"
    if now_ts is not None:
        now_i, now_err = strict_protocol_int(now_ts, field="now_ts")
        if now_err is None and now_i is not None and ts > int(now_i) + 60:
            return False, tx_id, "timestamp_in_future"

    # Policy-controlled signatures for non-coinbase transfers.
    # Non-empty signature strings are NOT cryptographic proof.
    if bool(pol.require_signatures):
        if verify_signature is None:
            return False, tx_id, "signature_required_missing_verifier"
        try:
            ok = bool(verify_signature(tx))
        except Exception:
            return False, tx_id, "signature_verify_error"
        if not ok:
            return False, tx_id, "bad_signature"

    # balance check
    try:
        raw_balance = current_balance_lookup(str(sender), network)
        if review is not None and (type(raw_balance) is not int or not 0 <= raw_balance <= units.MAX_ATOMS):
            return False, tx_id, "invalid_review_balance"
        bal = int(raw_balance)
    except Exception:
        return False, tx_id, "balance_lookup_error"
    if migration and bal != amount:
        return False, tx_id, "migration_requires_full_balance"
    if bal < int(amount):
        return False, tx_id, "insufficient_balance"

    return True, tx_id, "ok"
