# SPDX-License-Identifier: Apache-2.0
"""Offline vector validator A. Validate each branch as an ordered sequence."""

import hashlib
import json

import re

from coin import offline_consensus_vectors as vectors
from coin.tx_validation import FINAL_DESCRIPTOR_PIN, HYBRID_PIN, PRIVATE_TRIAL_PIN

TEXT_FIELDS = ("profile", "network", "policy", "checkpoint", "parent",
               "transactions", "state")
NUMBER_FIELDS = ("height", "timestamp", "target", "nonce")


def next_target(history, checkpoint, window, interval, min_target, max_target):
    parent = history[-1][0] if history else checkpoint
    target = parent["target"]
    if len(history) >= window and len(history) % window == 0:
        expected = (window - 1) * interval
        observed = parent["timestamp"] - history[-window][0]["timestamp"]
        span = max(expected // 4, min(4 * expected, observed))
        return max(min_target, min(max_target, target * span // expected))
    return target


def verify_header(header, history, checkpoint, *, window=vectors.WINDOW,
                  interval=vectors.INTERVAL, min_target=vectors.MIN_TARGET,
                  max_target=vectors.MAX_TARGET):
    if checkpoint.get("id") == FINAL_DESCRIPTOR_PIN:
        from coin.v2_production_specification import require_pinned_anchor
        require_pinned_anchor(checkpoint)
        window, interval = checkpoint["window"], checkpoint["interval"]
        min_target, max_target = checkpoint["min_target"], checkpoint["max_target"]
    if (
        type(header) is not dict
        or set(header) != set(TEXT_FIELDS + NUMBER_FIELDS) | ({"fee_recipient"} if checkpoint.get("atoms_per_l28") else set())
        or any(type(header[name]) is not str for name in TEXT_FIELDS)
        or any(type(header[name]) is not int for name in NUMBER_FIELDS)
        or not 0 <= header["nonce"] < 2**64
    ):
        raise vectors.Rejected("malformed_header")
    if "atoms_per_l28" in checkpoint:
        recipient = header.get("fee_recipient")
        pattern = r"L28H1[0-9a-f]{64}" if checkpoint.get("id") in (FINAL_DESCRIPTOR_PIN, HYBRID_PIN, PRIVATE_TRIAL_PIN) else r"L28[0-9a-f]{40}"
        if type(recipient) is not str or re.fullmatch(pattern, recipient) is None:
            raise vectors.Rejected("invalid_fee_recipient")
    for name in ("profile", "network", "policy"):
        if header[name] != checkpoint[name]:
            raise vectors.Rejected("wrong_context")
    if header["checkpoint"] != checkpoint["id"]:
        raise vectors.Rejected("wrong_context")

    height = checkpoint["height"] + len(history) + 1
    if header["height"] != height:
        raise vectors.Rejected("wrong_height")
    parent, parent_hash = history[-1] if history else (checkpoint, checkpoint["id"])
    if header["parent"] != parent_hash:
        raise vectors.Rejected("wrong_parent")
    if not parent["timestamp"] < header["timestamp"] < 2**64:
        raise vectors.Rejected("invalid_timestamp")

    required = next_target(history, checkpoint, window, interval, min_target, max_target)
    if header["target"] != required:
        raise vectors.Rejected("wrong_target")

    payload = json.dumps(header, sort_keys=True, separators=(",", ":"),
                         ensure_ascii=False, allow_nan=False).encode("utf-8")
    digest = hashlib.sha256(payload).digest()
    if int.from_bytes(digest, byteorder="big") > required:
        raise vectors.Rejected("insufficient_work")
    return digest.hex()


def select(branches):
    scores = {
        name: sum((1 << 256) // (header["target"] + 1) for header, _ in history)
        for name, history in branches.items()
    }
    tips = {history[-1][1]: scores[name] for name, history in branches.items() if history}
    decision, winner = select_scores(tips)
    return decision, winner, scores


def select_scores(scores):
    maximum = max(scores.values(), default=0)
    leaders = [tip for tip, work in scores.items() if work == maximum]
    if not leaders:
        return "no_valid_tip", None
    if len(leaders) > 1:
        return "pending_equal_work", None
    return "selected", leaders[0]


if __name__ == "__main__":
    raise SystemExit(vectors.worker_main(verify_header, select))
