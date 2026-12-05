# SPDX-License-Identifier: Apache-2.0
"""Native operations for the isolated two-party payment-channel profile."""
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from coin import v2_bootstrap_consensus as rc

PERIOD = 12
ZERO = "0" * 64
require = rc.require


def fields(value, *keys):
    require(type(value) is dict and set(value) == set(keys), "channel_schema")


def pair(value):
    return type(value) is list and len(value) == 2


def uint(value):
    return type(value) is int and 0 <= value < 2**63


def dispute_period(anchor):
    if anchor.get("id") == rc.FINAL_DESCRIPTOR_PIN:
        from coin.v2_production_specification import require_pinned_anchor
        require_pinned_anchor(anchor)
        return anchor["challenge_blocks"]
    if rc.QUARANTINE:
        proposal = rc.quarantined_descriptor()
        require(anchor == dict(proposal, id=rc.ACTIVE_REVIEW_PIN), "wrong_policy_descriptor")
        return proposal["challenge_blocks"]
    if anchor.get("network") == "L28-V2-PRODUCTION-01":
        proposal = rc.integrated_proposal()
        require(anchor == dict(proposal, id=rc.digest(proposal)), "wrong_policy_descriptor")
        return proposal["challenge_blocks"]
    return PERIOD


def validate_terms(t, anchor):
    fields(t, "network", "anchor", "opening", "keys", "deposits", "nonces", "period")
    final = anchor["id"] == rc.FINAL_DESCRIPTOR_PIN
    key_hex = 2688 if final else rc.OWNER_KEY_HEX
    require((final or rc.CHANNEL) and t["network"] == (rc.REVIEW_NETWORK if final else rc.NETWORK) and t["anchor"] == anchor["id"]
            and t["opening"] == rc.r.PIN and type(t["period"]) is int and t["period"] == dispute_period(anchor),
            "channel_context")
    for k in ("keys", "nonces"):
        require(pair(t[k]) and all(rc.r.hex_value(v, key_hex if k == "keys" else 64) for v in t[k])
                and t[k][0] != t[k][1], "invalid_channel_pair")
    require(pair(t["deposits"]) and all(uint(v) and 0 < v <= 28000000 * (rc.units.SCALE if final else rc.SCALE) for v in t["deposits"]),
            "invalid_channel_deposit")
    if final or rc.ATOMS:
        rc.units.checked(sum(t["deposits"]))
    addresses = [rc.owner_address(k, hybrid=final or rc.HYBRID) for k in t["keys"]]
    require(not rc.ATOMS or rc.TREASURY not in addresses, "treasury_permanently_locked")
    return addresses


def initial(t):
    return dict(channel=rc.digest(t), version=0, previous=ZERO, payment=ZERO,
                balances=list(t["deposits"]))


def validate_state(t, s):
    fields(s, "channel", "version", "previous", "payment", "balances")
    require(s["channel"] == rc.digest(t) and uint(s["version"])
            and all(rc.r.hex_value(s[k], 64) for k in ("previous", "payment"))
            and pair(s["balances"]) and all(uint(v) for v in s["balances"])
            and sum(s["balances"]) == sum(t["deposits"]), "invalid_channel_state")
    if s["version"] == 0:
        require(s == initial(t), "invalid_initial_state")


def next_state(t, last, payer, amount, reference):
    require(type(payer) is int and payer in (0, 1) and uint(amount) and amount > 0
            and rc.r.hex_value(reference, 64), "invalid_payment_authorization")
    balances = list(last["balances"])
    balances[payer] -= amount
    balances[1-payer] += amount
    state = dict(channel=rc.digest(t), version=last["version"] + 1,
                 previous=rc.digest(last), payment=reference, balances=balances)
    validate_state(t, state)
    return state


def payload(kind, terms, state, *, final=False):
    require(kind in ("fund", "update", "close"), "unknown_signature_domain")
    domain = b"L28/ATOMS/1/CHANNEL\0" if rc.ATOMS else b"L28/V2/CHANNEL-RC/1\0"
    if final:
        from coin.v2_production_specification import descriptor
        domain = descriptor()["signing_domains"]["channel"].encode()
    elif rc.QUARANTINE:
        domain = rc.quarantined_descriptor()["signing_domains"]["channel"].encode()
    return domain + kind.encode() + b"\0" + rc.encode(
        dict(terms=terms, state=state))


def verify_one(key, message, signature, *, final=False):
    if final or rc.HYBRID:
        rc.verify_owner_bytes(key, signature, message, hybrid=True)
        return
    require(rc.r.hex_value(signature, 128), "invalid_channel_signature")
    try:
        Ed25519PublicKey.from_public_bytes(bytes.fromhex(key)).verify(bytes.fromhex(signature), message)
    except InvalidSignature as exc:
        raise rc.Rejected("invalid_channel_signature") from exc


def verify_pair(kind, t, s, signatures, *, final=False):
    require(pair(signatures), "two_signatures_required")
    message = payload(kind, t, s, final=final)
    for key, sig in zip(t["keys"], signatures):
        verify_one(key, message, sig, final=final)


def operation(op, terms, state, signatures):
    body = dict(op=op, terms=terms, state=state, signatures=signatures)
    return dict(**body, id=rc.digest(body))


def spend_keys(tx, *, final=False):
    keys = operation_spend_keys(tx, final=final)
    if (final or rc.ATOMS) and "fee_bid" in tx:
        bid = tx["fee_bid"]
        keys.append((rc.owner_address(bid["key"], hybrid=final or rc.HYBRID), bid["nonce"]))
    return keys


def operation_spend_keys(tx, *, final=False):
    if "op" in tx:
        if tx["op"] != "fund":
            return []
        t = tx["terms"]
        return [(rc.owner_address(k, hybrid=final or rc.HYBRID), nonce) for k, nonce in zip(t["keys"], t["nonces"])]
    return [] if tx.get("coinbase") is True else [(tx["sender"], tx["nonce"])]


def apply(book, anchor, height, tx):
    fields(tx, "id", "op", "terms", "state", "signatures")
    op, t, s, sigs = (tx[k] for k in ("op", "terms", "state", "signatures"))
    final = anchor["id"] == rc.FINAL_DESCRIPTOR_PIN
    addresses = validate_terms(t, anchor)
    validate_state(t, s)
    cid = s["channel"]
    require(tx["id"] == operation(op, t, s, sigs)["id"] and tx["id"] not in book.transactions,
            "invalid_or_replayed_channel_operation")
    old = book.channels.get(cid)
    if op == "fund":
        verify_pair("fund", t, s, sigs, final=final)
        require(old is None and s == initial(t) and not book.spends.intersection(spend_keys(tx, final=final)),
                "invalid_or_replayed_funding")
        require(all(book.balances.get(a, 0) >= n for a, n in zip(addresses, t["deposits"])),
                "insufficient_channel_funds")
        for a, n in zip(addresses, t["deposits"]):
            book.balances[a] -= n
        book.spends.update(spend_keys(tx, final=final))
        record = dict(status="open", deadline=0, state=s, locked=sum(t["deposits"]))
    else:
        require(old is not None and old["status"] != "closed", "channel_not_live")
        record = dict(old)
        if op in ("register", "challenge"):
            verify_pair("fund" if s["version"] == 0 else "update", t, s, sigs, final=final)
            if op == "register":
                require(old["status"] == "open", "already_registered")
                record.update(status="dispute", deadline=height + t["period"])
            else:
                require(old["status"] == "dispute" and height < old["deadline"]
                        and s["version"] > old["state"]["version"], "invalid_challenge")
            record["state"] = s
        else:
            if op == "close":
                verify_pair("close", t, s, sigs, final=final)
                require(s["version"] >= old["state"]["version"], "stale_close")
            else:
                require(op == "finalize" and sigs == [] and old["status"] == "dispute"
                        and height >= old["deadline"] and s == old["state"], "invalid_finalization")
            for a, n in zip(addresses, s["balances"]):
                book.balances[a] += n
            record.update(status="closed", state=s, locked=0)
    book.channels[cid] = record
    book.transactions[tx["id"]] = tx
    book._seen_tx_ids.add(tx["id"])
    book.total_transactions += 1
