# SPDX-License-Identifier: Apache-2.0
"""Operator-owned disposable RC wallet and selected-chain purchase verification."""
from contextlib import nullcontext
import argparse
import asyncio
import hashlib
import json
import os
from pathlib import Path
import resource
import secrets
import stat
import sys
from types import SimpleNamespace

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from coin import creator_wallet_operator_launcher_cli as custody
from coin import two_agent_service_transaction_demo as svc
from coin import v2_peer_network as net
from coin.v2_controlled_creator_transfer import _read_regular

rc = net.rc
require = rc.require
MAGIC = b"L28/DISPOSABLE/NATIVE-COMMERCE-RC-01\0"
OFFER_DOMAIN = b"L28/NATIVE-COMMERCE/OFFER/1\0"
CATALOG_DOMAIN = b"L28/NATIVE-COMMERCE/CATALOG/1\0"


if rc.QUARANTINE:
    _review_domains = rc.quarantined_descriptor()["signing_domains"]
    OFFER_DOMAIN = _review_domains["offer"].encode()
    CATALOG_DOMAIN = _review_domains["catalog"].encode()


def confirmation_requirement(name, minimum, default, *, descriptor=None):
    # A production review floor is fixed by the local canonical descriptor.
    if rc.QUARANTINE or descriptor is not None or rc.NETWORK == "L28-V2-PRODUCTION-01":
        proposal = rc.quarantined_descriptor() if rc.QUARANTINE else rc.integrated_proposal()
        if descriptor is not None and rc.digest(descriptor) == rc.FINAL_DESCRIPTOR_PIN:
            from coin.v2_production_specification import descriptor as final_descriptor
            proposal = final_descriptor()
        require(descriptor is None or descriptor == proposal, "wrong_policy_descriptor")
        field = {"DIRECT": "delivery_confirmations", "CHANNEL_FUNDING": "funding_confirmations",
                 "CHANNEL_PAYOUT": "payout_confirmations"}[name]
        minimum = max(minimum, proposal[field])
        default = max(default, minimum)
    # Trusted process configuration, outside transaction, peer and MCP input.
    raw = os.environ.get("L28_" + name + "_CONFIRMATIONS", str(default))
    require(raw.isascii() and raw.isdecimal() and len(raw) <= 9 and int(raw) >= minimum,
            "invalid_confirmation_policy")
    return int(raw)


DEPTH = confirmation_requirement("DIRECT", 2, 2)
FUNDING_DEPTH = confirmation_requirement("CHANNEL_FUNDING", 1, 1)
PAYOUT_DEPTH = confirmation_requirement("CHANNEL_PAYOUT", 1, 2)
SERVICE_PRICE = svc.PRICE_L28
PRICING = {}
if rc.ATOMS:
    raw_price = os.environ.get("L28_SERVICE_PRICE_ATOMS", "1")
    require(raw_price.isascii() and raw_price.isdecimal() and len(raw_price) <= 14, "invalid_service_price")
    SERVICE_PRICE = rc.units.checked(int(raw_price), minimum=1)
    pricing = svc.ServicePricing(SERVICE_PRICE)
    if rc.QUARANTINE:
        pricing.profile = rc.PROFILE + "/service"
        pricing.receipt = pricing.profile + "/receipt"
        pricing.prefix = _review_domains["service_prefix"].encode()
    PRICING = {"pricing": pricing}
PRICE_LIMIT_FIELD = "max_price_atoms" if rc.ATOMS else "max_price_l28"

MAX_PUBLIC = 131072


def wire(obj):
    return json.dumps(obj, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()


def parse(raw):
    require(len(raw) <= MAX_PUBLIC, "oversized_record")
    return json.loads(raw.decode(), object_pairs_hook=net.wire._reject_duplicate_keys)


def record(directory, name, obj):
    # Preserve the original signed service artifact's nested field ordering.
    rc.r.publish_once(directory, name, {"json": wire(obj).decode()})


def read(directory, name):
    envelope = parse(_read_regular(directory / name, MAX_PUBLIC))
    return parse(envelope["json"].encode())


def input_digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def private_directory(path):
    require(path.is_absolute() and path.resolve() == path and path.is_dir()
            and path.stat().st_uid == os.geteuid() and stat.S_IMODE(path.stat().st_mode) == 0o700,
            "private_directory_required")


def keyfile(fd):
    if sys.platform == "darwin":
        custody._require_private_file(fd)
    elif sys.platform.startswith("linux"):
        info = os.fstat(fd)
        require(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid() and info.st_nlink == 1
                and stat.S_IMODE(info.st_mode) == 0o600 and "system.posix_acl_access" not in os.listxattr(fd),
                "unsafe_key_file")
    else:
        raise rc.Rejected("unsupported_wallet_platform")


def identity(key, *, service_only=False):
    if rc.HYBRID and not service_only:
        public = key.public_bytes().hex()
        addr = rc.owner_address(public)
    else:
        public = svc._public_key_hex(key)
        addr = rc._derive_address(public)
    custody._check_mode_identity(public, addr, creator_only=False)
    return dict(public_key=public, address=addr, network=rc.NETWORK, test_only=True)


def key_magic(service_only):
    if rc.PRIVATE_TRIAL:
        return b"L28/HYBRID-PRIVATE-TRIAL-01/" + (b"SERVICE\0" if service_only else b"SPENDING\0")
    if service_only:
        return MAGIC + b"SERVICE\0"
    return b"L28/HYBRID-OWNERSHIP-01/SPENDING-KEY/1\0" if rc.HYBRID else MAGIC


def create(directory, *, service_only=False):
    require(directory.is_absolute() and directory.resolve() == directory, "resolved_new_directory_required")
    directory.mkdir(mode=0o700)
    private_directory(directory)
    if rc.HYBRID and not service_only:
        from coin.v2_hybrid_ownership import SpendingKey
        key = SpendingKey.generate()
    else:
        key = Ed25519PrivateKey.generate()
    name = "disposable-service.key" if service_only else "disposable-rc.key"
    fd = os.open(directory / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb", buffering=0) as out:
        out.write(key_magic(service_only))
        keyfile(out.fileno())
        out.write(key.private_bytes_raw())
        os.fsync(out.fileno())
    public = identity(key, service_only=service_only)
    record(directory, "identity.json", public)
    return public


def load_key(directory, *, service_only=False):
    private_directory(directory)
    if not service_only and (rc.ATOMS or os.path.lexists(directory / "custody-instance.json")):
        from coin import v2_atom_custody
        v2_atom_custody.require_key_access(directory)
    magic = key_magic(service_only)
    hybrid = rc.HYBRID and not service_only
    length = 64 if hybrid else 32
    fd = os.open(directory / ("disposable-service.key" if service_only else "disposable-rc.key"), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as source:
        keyfile(fd)
        require(source.read(len(magic)) == magic, "disposable_key_required")
        seed = source.read(length + 1)
    require(len(seed) == length, "invalid_key_length")
    if hybrid:
        from coin.v2_hybrid_ownership import SpendingKey
        key = SpendingKey(seed)
    else:
        key = Ed25519PrivateKey.from_private_bytes(seed)
    require(identity(key, service_only=service_only) == read(directory, "identity.json"), "wallet_identity_mismatch")
    return key


def snapshot(store):
    return rc.operate(SimpleNamespace(store=store, command="status"), snapshot=True)


def require_open_funding(blocks, view, terms):
    cid = rc.digest(terms)
    record = view["channels"].get(cid)
    require(view["decision"] == "selected" and record and record["status"] == "open",
            "selected_open_funding_required")
    for header, key in rc.ancestry(blocks, view["tip"], view["anchor"]):
        for tx in blocks[key]["transactions"]:
            if tx.get("op") == "fund" and tx["terms"] == terms:
                depth = view["height"] - header["height"] + 1
                require(depth >= FUNDING_DEPTH, "insufficient_funding_confirmations")
                return depth
    raise rc.Rejected("selected_open_funding_required")


def balance(store, public):
    _, view = snapshot(store)
    amount = view["balances"].get(public["address"], 0)
    result = dict(address=public["address"], state_sha256=view["state_sha256"], tip=view["tip"], height=view["height"])
    if rc.ATOMS:
        return dict(result, balance_atoms=amount, display_l28=rc.units.display(amount), network=rc.NETWORK)
    return dict(result, balance=amount)


def fee_policy(directory):
    policy = read(directory, "fee-policy.json")
    net.fields(policy, "network", "reserve_atoms", "max_fee_atoms")
    require(policy["network"] == rc.NETWORK, "wrong_fee_policy")
    reserve = rc.units.checked(policy["reserve_atoms"])
    maximum = rc.units.checked(policy["max_fee_atoms"])
    require(maximum <= reserve, "invalid_fee_policy")
    return reserve, maximum


def fee_witness(directory, store):
    public = read(directory, "identity.json")
    identifier = rc.witness_key(public["public_key"])
    private_directory(store)
    return store / ("fee-fences-" + identifier)


def reconcile_fee_policy(directory, store):
    witness = fee_witness(directory, store)
    private_directory(witness)
    require(read(witness, "fee-policy.json") == read(directory, "fee-policy.json"), "fee_policy_rollback")
    local = {p.name for p in directory.glob("*.fee-intent")}
    require(local == {p.name for p in witness.glob("*.fee-intent")}, "fee_reservation_rollback")
    for name in local:
        require(read(witness, name) == read(directory, name), "fee_reservation_rollback")
    return witness


def require_atom_capacity(directory, store, debit):
    reconcile_fee_policy(directory, store)
    reserve, _ = fee_policy(directory)
    public = read(directory, "identity.json")
    _, view = snapshot(store)
    require(view["decision"] == "selected" and view["balances"].get(public["address"], 0)
            >= rc.units.checked(debit) + reserve, "insufficient_spendable_principal_and_fee_reserve")


def attach_fee(directory, store, operation, fee):
    """Operator-only. The fee budget and reservations are outside channel escrow."""
    from coin import v2_branch_index as index
    require(rc.ATOMS and type(operation) is dict and "fee_bid" not in operation, "unsigned_fee_slot_required")
    operation_id = net.identifier(operation.get("id"))
    public = read(directory, "identity.json")
    witness = reconcile_fee_policy(directory, store)
    reserve, maximum = fee_policy(directory)
    fee = rc.units.checked(fee, minimum=1)
    require(fee <= maximum, "fee_cap_exceeded")
    # One nonrefillable fee authorization budget per disposable sponsor wallet.
    # Reserve the highest bid per operation across all branches, even after inclusion.
    prior = {}
    for fence in directory.glob("*.fee-intent"):
        item = read(directory, fence.name)
        prior[item["operation"]] = max(prior.get(item["operation"], 0), rc.units.checked(item["fee"]))
    nonce = rc.digest(dict(operation=operation_id, payer=public["public_key"], purpose="fee"))
    anchor, opening = rc.bootstrap()
    body = dict(network=rc.NETWORK, checkpoint=anchor["id"], operation=operation_id,
                key=public["public_key"], nonce=nonce, fee=fee)
    fence = rc.digest(body)
    if (directory / (fence + ".fee-intent")).exists():
        bid = read(directory, fence + ".fee-bid")
        require({k: v for k, v in bid.items() if k != "signature"} == body, "fee_record_mismatch")
        verify_fee_authorization(bid)
        return dict(operation, fee_bid=bid)
    require(fee > prior.get(operation_id, 0), "higher_bid_required")
    prior[operation_id] = fee
    require(sum(prior.values()) <= reserve, "fee_reserve_exhausted")
    _, view = snapshot(store)
    require(view["decision"] == "selected", "settlement_uncertain")
    with index.selected_book(store, anchor, opening, view["tip"]) as book:
        addr = public["address"]
        require(book.get_balance(addr) >= fee and (addr, nonce) not in book.spends, "fee_not_affordable")
        book.balances[addr] -= fee
        book.spends.add((addr, nonce))
        book.block_time = svc.quote_time_seconds()
        asyncio.run(rc.apply_operation(book, anchor, view["height"] + 1, book.block_time, operation))
    record(witness, fence + ".fee-intent", body)
    record(directory, fence + ".fee-intent", body)
    bid = dict(body, signature=svc._sign_domain(load_key(directory), rc.FEE_DOMAIN, dict(sorted(body.items()))))
    record(directory, fence + ".fee-bid", bid)
    return dict(operation, fee_bid=bid)


def verify_fee_authorization(bid):
    rc.verify_fee(bid)


def requester_identity(wallet):
    # Only trusted local startup configuration selects the classical credential.
    path = Path(os.environ.get("L28_TRIAL_REQUESTER_DIRECTORY", ""))
    require(path.is_absolute() and path == path.resolve() and path != wallet.resolve(),
            "independent_requester_directory_required")
    private_directory(path)
    ident = read(path, "identity.json")
    public = ident["public_key"]
    require(rc.r.hex_value(public, 64) and ident == dict(public_key=public,
            address=rc._derive_address(public), network=rc.NETWORK, test_only=True),
            "requester_profile_mismatch")
    return path, public


def verify_grant_owner(grant, offer):
    if rc.PRIVATE_TRIAL:
        require(offer.get("payer_owner") == rc.owner_address(grant["payer"]),
                "payer_enrollment_mismatch")


def create_grant(directory, provider, service, text_hash, budget, *, payout=None):
    require(not rc.HYBRID or rc.PRIVATE_TRIAL, "hybrid_service_authorization_out_of_scope")
    public = read(directory, "identity.json") if rc.ATOMS else identity(load_key(directory))
    require(rc.r.hex_value(provider, 64) and provider != public["public_key"]
            and rc.r.hex_value(text_hash, 64), "invalid_grant")
    if rc.ATOMS:
        rc.units.checked(budget)
    grant = dict(payer=public["public_key"], provider=provider, service=svc._require_service_id(service),
                 input_sha256=text_hash, budget=svc.validate_max_price_l28(budget), network=rc.NETWORK,
                 token=secrets.token_hex(32))
    if rc.VERIFICATION:
        require(rc.address(payout) and payout != rc._derive_address(provider), "independent_payout_required")
        grant["payout"] = payout
    if rc.ATOMS:
        reserve, maximum = fee_policy(directory)
        grant.update(asset_id="L28/atom-1e6", fee_reserve_atoms=reserve, max_fee_atoms=maximum)
    if rc.PRIVATE_TRIAL:
        _, requester = requester_identity(directory)
        require(requester != provider and requester != public["public_key"][-64:]
                and public["address"] == rc.owner_address(public["public_key"])
                and public["network"] == rc.NETWORK and payout != public["address"],
                "invalid_requester_enrollment")
        grant["requester"] = requester
    token = grant["token"]
    record(directory, token + ".grant", grant)
    return grant


def grant_at(directory, token):
    private_directory(directory)
    net.identifier(token)
    grant = read(directory, token + ".grant")
    require(grant["network"] == rc.NETWORK and grant["token"] == token
            and grant["payer"] == read(directory, "identity.json")["public_key"], "grant_mismatch")
    return grant


def binding(pin, qid, payout=None, *, expiry_bound=False, payer_owner=None):
    if rc.PRIVATE_TRIAL:
        require(expiry_bound and rc.address(payer_owner) and rc.address(payout) and payer_owner != payout,
                "invalid_hybrid_payment_binding")
        return dict(anchor=rc.ACTIVE_REVIEW_PIN, network=rc.NETWORK, profile=rc.EXPIRING_COMMERCE,
                    provider=pin, quote_id=qid, payout=payout, payer_owner=payer_owner)
    if expiry_bound:
        require(rc.ATOMS or rc.SELECTOR == "offline", "offline_expiry_candidate_required")
        return dict(anchor=rc.bootstrap()[0]["id"], network=rc.NETWORK, profile=rc.EXPIRING_COMMERCE,
                    provider=pin, quote_id=qid, **({"payout": payout} if rc.ATOMS else {}))
    if rc.VERIFICATION:
        require(rc.address(payout) and payout != rc._derive_address(pin), "independent_payout_required")
        return dict(anchor=rc.bootstrap()[0]["id"], network=rc.NETWORK, profile="l28/native-commerce/payout/1",
                    provider=pin, payout=payout, quote_id=qid)
    return dict(anchor=rc.r.PIN, network=rc.NETWORK, profile="l28/native-commerce/1",
                provider=pin, quote_id=qid)


def verify_offer(offer, pin):
    extra = ["payout"] if rc.VERIFICATION else []
    if rc.PRIVATE_TRIAL:
        extra.append("payer_owner")
    if "payment_policy" in offer:
        require(offer["payment_policy"] == rc.EXPIRING_COMMERCE, "unknown_payment_policy")
        extra.append("payment_policy")
    net.fields(offer, "request", "quote", "native_signature", *extra)
    req, quote = offer["request"], offer["quote"]
    svc.verify_service_quote(quote, request=req, **PRICING)
    require(quote["provider_public_key"] == pin, "provider_pin_mismatch")
    body = binding(pin, quote["quote_id"], offer.get("payout"), expiry_bound="payment_policy" in offer, payer_owner=offer.get("payer_owner"))
    svc._verify_domain(domain=OFFER_DOMAIN, body=body, public_key_hex=pin, signature_hex=offer["native_signature"])
    return req, quote


def terms(grant, req):
    require(req["payer_public_key"] == (grant["requester"] if rc.PRIVATE_TRIAL else grant["payer"]) and req["service_id"] == grant["service"]
            and req["provider_identity"] == svc.public_identity(grant["provider"])
            and input_digest(req["input"]["text"]) == grant["input_sha256"]
            and req["nonce"] == grant["token"], "unauthorized_purchase")


def payment_nonce(offer):
    quote = offer["quote"]
    return rc.digest(binding(quote["provider_public_key"], quote["quote_id"], offer.get("payout"),
                             expiry_bound="payment_policy" in offer, payer_owner=offer.get("payer_owner")))


def confirmed(store, offer, payment_id):
    req, quote = offer["request"], offer["quote"]
    net.identifier(payment_id)
    blocks, view = snapshot(store)
    require(view["decision"] == "selected", "settlement_uncertain")
    path = rc.ancestry(blocks, view["tip"], view["anchor"])
    for head, block_id in reversed(path):
        for tx in blocks[block_id]["transactions"]:
            if tx["id"] != payment_id:
                continue
            if rc.PRIVATE_TRIAL:
                payer_matches = tx["sender"] == rc.owner_address(tx["public_key"]) == offer["payer_owner"]
            else:
                payer_matches = (tx.get("public_key") == req["payer_public_key"]
                                 and tx["sender"] == rc._derive_address(req["payer_public_key"]))
            require(payer_matches
                    and tx["receiver"] == (offer["payout"] if rc.VERIFICATION else rc._derive_address(quote["provider_public_key"]))
                    and tx["amount"] == quote["amount"] and tx["nonce"] == payment_nonce(offer)
                    and tx["network"] == rc.NETWORK and tx["checkpoint"] == view["anchor"],
                    "payment_binding_mismatch")
            if rc.ATOMS:
                require(offer.get("payment_policy") == rc.EXPIRING_COMMERCE, "expiry_bound_offer_required")
            if "payment_policy" in offer or tx.get("type") == rc.EXPIRING_COMMERCE:
                require(offer.get("payment_policy") == tx.get("type") == rc.EXPIRING_COMMERCE
                        and tx.get("expires_at") == quote["expires_at"], "payment_expiry_mismatch")
            if rc.VERIFICATION or "payment_policy" in offer:
                require(quote["created_at"] <= head["timestamp"] < quote["expires_at"], "payment_outside_offer")
            depth = view["height"] - head["height"] + 1
            require(depth >= DEPTH, "insufficient_confirmations")
            return dict(payment_id=payment_id, block=block_id, height=head["height"], depth=depth,
                        observed_tip=view["tip"], state_sha256=view["state_sha256"])
    raise rc.Rejected("payment_not_selected")


def sign_request(directory, grant, text):
    require(not rc.HYBRID or rc.PRIVATE_TRIAL, "hybrid_service_authorization_out_of_scope")
    require(input_digest(text) == grant["input_sha256"], "unauthorized_input")
    if rc.PRIVATE_TRIAL:
        path, public = requester_identity(directory)
        require(public == grant["requester"], "requester_enrollment_mismatch")
        key = load_key(path, service_only=True)
        require(svc._public_key_hex(key) == public, "requester_key_mismatch")
    else:
        key = load_key(directory)
    return svc.build_service_request(key, provider_identity=svc.public_identity(grant["provider"]),
                                     input_text=text, service_id=grant["service"], nonce=grant["token"],
                                     created_at=svc.quote_time_seconds(), **PRICING)


def prepare_payment(args, grant, obj):
    require(not rc.HYBRID or rc.PRIVATE_TRIAL, "hybrid_service_authorization_out_of_scope")
    net.fields(obj, "offer", "quote_id", PRICE_LIMIT_FIELD, "input_sha256")
    offer = obj["offer"]
    req, quote = verify_offer(offer, grant["provider"])
    verify_grant_owner(grant, offer)
    terms(grant, req)
    if rc.VERIFICATION:
        require(offer["payout"] == grant["payout"], "payout_mismatch")
    if rc.ATOMS:
        require(offer.get("payment_policy") == rc.EXPIRING_COMMERCE, "expiry_bound_offer_required")
        rc.units.checked(obj[PRICE_LIMIT_FIELD])
    require(obj["input_sha256"] == grant["input_sha256"], "input_digest_mismatch")
    budget = min(grant["budget"], svc.validate_max_price_l28(obj[PRICE_LIMIT_FIELD]))
    svc.verify_purchase_quote(quote, request=req, expected_quote_id=svc.validate_expected_quote_id(obj["quote_id"]),
                              max_price_l28=budget, **PRICING)
    blocks, view = snapshot(args.store)
    sender = rc.owner_address(grant["payer"])
    require(view["decision"] == "selected" and view["balances"].get(sender, 0) >= quote["amount"],
            "insufficient_or_uncertain_funds")
    if rc.ATOMS:
        require_atom_capacity(args.wallet, args.store, quote["amount"])
    if rc.VERIFICATION:
        for fence in args.wallet.glob("*.consumed"):
            token = net.identifier(fence.stem)
            prior = read(args.wallet, token + ".handoff")
            signed = read(args.wallet, token + ".signed")
            require(rc.verify_transfer(signed) and rc.compute_tx_id(signed) == signed["id"] == prior["payment_id"],
                    "unresolved_previous_payment")
            confirmed(args.store, prior["offer"], prior["payment_id"])
    stamp = svc.quote_time_seconds() if rc.VERIFICATION else blocks[view["tip"]]["header"]["timestamp"] + 1
    tx = dict(network=rc.NETWORK, checkpoint=view["anchor"], sender=sender,
              receiver=(grant["payout"] if rc.VERIFICATION else rc._derive_address(grant["provider"])), public_key=grant["payer"],
              amount=quote["amount"], nonce=payment_nonce(offer), timestamp=stamp)
    if "payment_policy" in offer:
        tx.update(type=rc.EXPIRING_COMMERCE, expires_at=quote["expires_at"],
                  timestamp=max(stamp, quote["created_at"]))
        require(tx["timestamp"] < tx["expires_at"], "commerce_transfer_expired")
    key = load_key(args.wallet)
    token = grant["token"]
    # Exclusive durable fence precedes the native signature and any external handoff.
    record(args.wallet, token + ".consumed", {"quote_id": quote["quote_id"]})
    tx["signature"] = key.sign(rc.DOMAIN + rc.encode(tx)).hex()
    tx["id"] = rc.compute_tx_id(tx)
    handoff = dict(offer=offer, payment_id=tx["id"])
    if rc.VERIFICATION or "payment_policy" in offer:
        record(args.wallet, token + ".signed", tx)
    record(args.wallet, token + ".handoff", handoff)
    return tx


def pay(args, grant, obj):
    tx = prepare_payment(args, grant, obj)
    accepted = net.request(args.peer, tx["checkpoint"], "submit", kind="transaction", object=tx)
    require(accepted == tx["id"], "uncertain_payment")
    return dict(payment_id=accepted, status="submitted")


def reconcile(directory, store, token):
    grant = grant_at(directory, token)
    handoff = read(directory, token + ".handoff")
    tx = read(directory, token + ".signed")
    require(rc.verify_transfer(tx) and rc.compute_tx_id(tx) == tx["id"] == handoff["payment_id"],
            "uncertain_payment")
    req, _ = verify_offer(handoff["offer"], grant["provider"])
    verify_grant_owner(grant, handoff["offer"])
    terms(grant, req)
    require(handoff["offer"]["payout"] == grant["payout"], "payout_mismatch")
    return confirmed(store, handoff["offer"], tx["id"])


def main():
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    p = argparse.ArgumentParser(description=__doc__)
    subs = p.add_subparsers(dest="command", required=True)
    for name in ("create", "create-service", "reconcile", "resume-restored", "backup", "restore", "identity", "balance", "authorize", "request", "pay"):
        sub = subs.add_parser(name)
        sub.add_argument("--wallet", required=True, type=Path)
        if name == "backup":
            sub.add_argument("--seal-source", action="store_true", help="retire this disposable spending copy for recovery")
        if name in ("backup", "restore"):
            sub.add_argument("--archive", type=Path, required=True)
            sub.add_argument("--passphrase-fd", type=int, required=True)
        if name in ("balance", "pay", "reconcile", "resume-restored"):
            sub.add_argument("--store", type=Path, required=True)
        if name == "pay":
            sub.add_argument("--peer", type=int, required=True)
        if name in ("request", "pay", "reconcile"):
            sub.add_argument("--grant", required=True)
        if name == "authorize":
            sub.add_argument("--payout", required=rc.VERIFICATION)
            sub.add_argument("--provider", required=True)
            sub.add_argument("--service", choices=svc.SERVICE_IDS, required=True)
            sub.add_argument("--input-sha256", required=True)
            sub.add_argument("--max-price-atoms" if rc.ATOMS else "--max-price", dest="max_price", type=int, required=True)
    if rc.ATOMS:
        for name in ("custody-enroll", "fee-policy", "attach-fee"):
            sub = subs.add_parser(name)
            sub.add_argument("--wallet", type=Path, required=True)
            sub.add_argument("--store", type=Path, required=True)
            if name == "fee-policy":
                sub.add_argument("--reserve-atoms", type=int, required=True)
                sub.add_argument("--max-fee-atoms", type=int, required=True)
            elif name == "attach-fee":
                sub.add_argument("--fee-atoms", type=int, required=True)
    a = p.parse_args()
    if rc.VERIFICATION or rc.NETWORK == rc.TRIAL_NETWORK:
        rc.bootstrap()  # Reject incorrect adoption before accessing even a disposable wallet.
    from coin import v2_wallet_backup as backup
    from coin import v2_atom_custody as atom
    try:
        if a.command in ("backup", "restore", "resume-restored") and not (rc.ATOMS and os.environ.get("L28_CUSTODY_PIN")):
            backup.require_supported_profile()
        spending = a.command in ("pay", "request", "authorize", "attach-fee", "fee-policy")
        custody_guard = (atom.operation(a.wallet, store=getattr(a,"store",None), grant=getattr(a,"grant",None))
                         if rc.ATOMS and spending else nullcontext())
        with custody_guard, backup.lock(a.wallet) if rc.VERIFICATION and spending else nullcontext():
            if rc.VERIFICATION and spending:
                require(not (a.wallet / "sealed.json").exists(), "spending_copy_retired")
                if (a.wallet / "restored.json").exists():
                    require((a.wallet / "reconciled.json").is_file(), "restored_authorizations_require_reconciliation")
                    require(getattr(a, "grant", None) not in read(a.wallet, "restored.json")["revoked"],
                            "restored_grant_revoked")
            if a.command in ("backup", "restore"):
                require(rc.VERIFICATION, "candidate_required")
                password = backup.read_password(a.passphrase_fd)
                if rc.ATOMS:
                    require(not getattr(a, "seal_source", False), "atom_takeover_uses_live_witness")
                    result = (atom.protect if a.command == "backup" else atom.restore)(a.wallet, a.archive, password)
                elif a.command == "backup":
                    result = backup.protect(a.wallet, a.archive, password, seal_source=a.seal_source)
                else:
                    result = backup.restore(a.wallet, a.archive, password)
            elif a.command == "create-service":
                require(rc.VERIFICATION, "candidate_required")
                result = create(a.wallet, service_only=True)
            elif a.command == "reconcile":
                require(rc.VERIFICATION, "candidate_required")
                result = reconcile(a.wallet, a.store, a.grant)
            elif a.command == "resume-restored":
                require(rc.VERIFICATION, "candidate_required")
                result = (atom.resume if rc.ATOMS else backup.resume)(a.wallet, a.store)
            elif a.command == "custody-enroll":
                require(a.store == atom.location("STORE"), "wrong_custody_store")
                result = atom.enroll(a.wallet)
            elif a.command == "create":
                result = create(a.wallet)
            elif a.command == "fee-policy":
                reserve = rc.units.checked(a.reserve_atoms)
                cap = rc.units.checked(a.max_fee_atoms)
                require(cap <= reserve and read(a.wallet, "identity.json")["network"] == rc.NETWORK, "invalid_fee_policy")
                result = dict(network=rc.NETWORK, reserve_atoms=reserve, max_fee_atoms=cap)
                witness = fee_witness(a.wallet, a.store)
                witness.mkdir(mode=0o700)
                record(witness, "fee-policy.json", result)
                record(a.wallet, "fee-policy.json", result)
            elif a.command == "attach-fee":
                require(not (a.wallet / "restored.json").exists(), "fee_signing_disabled_on_restored_copy")
                result = attach_fee(a.wallet, a.store, parse(sys.stdin.buffer.read(MAX_PUBLIC + 1)), a.fee_atoms)
            elif a.command == "authorize":
                result = create_grant(a.wallet, a.provider, a.service, a.input_sha256, a.max_price, payout=a.payout)
            elif a.command in ("identity", "balance"):
                public = atom.binding(a.wallet)["identity"] if rc.ATOMS else identity(load_key(a.wallet))
                result = public if a.command == "identity" else balance(a.store, public)
            else:
                grant = grant_at(a.wallet, a.grant)
                obj = parse(sys.stdin.buffer.read(MAX_PUBLIC + 1))
                result = sign_request(a.wallet, grant, obj["text"]) if a.command == "request" else pay(a, grant, obj)
    except backup.UnsupportedAtomBackup:
        p.exit(1, "Rejected: atom_wallet_backup_recovery_unsupported\n")
    except FileExistsError:
        p.exit(1, "Rejected: already_consumed_or_exists\n")
    except (Exception,):
        # Never include submitted data, paths to key files, or key material in diagnostics.
        p.exit(1, "Rejected: wallet_operation_rejected\n")
    print(wire(result).decode())


if __name__ == "__main__":
    main()
