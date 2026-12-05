# SPDX-License-Identifier: Apache-2.0
"""Disposable channel tender for the native commerce requester and provider."""
from contextlib import closing
import os
from pathlib import Path

from coin import v2_commerce_wallet as w
from coin import v2_payment_channel as ch
from coin.v2_channel_wallet import ChannelWallet

rc, svc, require = w.rc, w.svc, w.require


class Tender:
    """Paths and channel parties come only from the operator's launch configuration."""

    def __init__(self, config):
        require(rc.CHANNEL, "channel_profile_required")
        cfg = w.parse(config.read_bytes())
        w.net.fields(cfg, "terms", "provider", "ack_dirs", "receive_port")
        self.terms, self.pin = cfg["terms"], w.net.identifier(cfg["provider"])
        self.addresses = ch.validate_terms(self.terms, rc.bootstrap()[0])
        self.port = w.net.port(cfg["receive_port"])
        self.dirs = [Path(p) for p in cfg["ack_dirs"]]
        require(len(self.dirs) == 2 and not self.dirs[0].samefile(self.dirs[1])
                and self.dirs[0].stat().st_uid != self.dirs[1].stat().st_uid,
                "independent_ack_owners_required")
        for path in self.dirs:
            require(path.resolve() == path and path.is_dir() and path.stat().st_mode & 0o022 == 0,
                    "unsafe_ack_directory")

    def offer(self, offer, *, live=False):
        req, q = w.verify_offer(offer, self.pin)
        require(req["payer_public_key"] == self.terms["keys"][0] and offer["payout"] == self.addresses[1]
                and req["service_id"] == svc.SUMMARY_SERVICE_ID, "wrong_channel_parties_or_service")
        if live:
            svc.verify_purchase_quote(q, request=req, max_price_l28=w.SERVICE_PRICE, **w.PRICING)
            require(q["created_at"] <= svc.quote_time_seconds(), "future_quote")
        return q

    def transition(self, offer, previous, state):
        q = self.offer(offer)
        prior = previous["state"]
        ch.validate_state(self.terms, prior)
        ch.verify_pair("update" if prior["version"] else "fund", self.terms, prior, previous["signatures"])
        expected = ch.next_state(self.terms, prior, 0, q["amount"], w.payment_nonce(offer))
        require(rc.encode(state) == rc.encode(expected), "channel_payment_binding_mismatch")
        return expected

    def certificate(self, offer, cert):
        w.net.fields(cert, "previous", "state", "signatures")
        self.transition(offer, cert["previous"], cert["state"])
        ch.verify_pair("update", self.terms, cert["state"], cert["signatures"])
        return rc.digest(cert)

    @staticmethod
    def public_record(directory, name):
        path = directory / name
        require(path.is_file() and not path.is_symlink() and path.stat().st_uid == directory.stat().st_uid
                and path.stat().st_mode & 0o222 == 0, "missing_or_unsafe_ack")
        return w.read(directory, name)

    @staticmethod
    def publish(directory, name, record):
        require(directory.stat().st_uid == os.geteuid(), "wrong_ack_owner")
        try:
            w.record(directory, name, record)
        except FileExistsError:
            require(rc.encode(Tender.public_record(directory, name)) == rc.encode(record),
                    "conflicting_channel_record")
        # publish_once has already synced the file and directory. Persist public read access too.
        with (directory / name).open("rb") as handle:
            os.fchmod(handle.fileno(), 0o444)
            os.fsync(handle.fileno())

    def acceptance(self, offer, previous, state, payer_signature, *, create=False):
        """Only the payee publishes this version slot, before its countersignature."""
        q = self.offer(offer, live=create)
        name = f"{rc.digest(self.terms)}-{state['version']}.acceptance"
        binding = rc.digest(dict(offer=offer, previous=previous, state=state,
                                 payer_signature=payer_signature, channel=rc.digest(self.terms)))
        directory = self.dirs[1]
        if create:
            now = svc.quote_time_seconds()
            require(q["created_at"] <= now < q["expires_at"], "channel_payment_outside_offer")
            self.publish(directory, name, dict(binding=binding, accepted_at=now))
            # A slow durable write must finish inside the original window.
            self.offer(offer, live=True)
        record = self.public_record(directory, name)
        w.net.fields(record, "binding", "accepted_at")
        require(record["binding"] == binding and type(record["accepted_at"]) is int
                and q["created_at"] <= record["accepted_at"] < q["expires_at"],
                "invalid_channel_acceptance")
        return rc.digest(record)

    def confirmed(self, offer, payment):
        q = self.offer(offer)
        name = w.net.identifier(payment) + ".ack"
        records = [self.public_record(directory, name) for directory in self.dirs]
        cert = records[0]["certificate"]
        require(rc.encode(cert) == rc.encode(records[1]["certificate"])
                and self.certificate(offer, cert) == payment, "channel_ack_disagreement")
        if all(set(row) == {"certificate", "accepted_at"} for row in records):
            # Historical acknowledgments remain evidence only under their original, stricter rule.
            require(all(type(row["accepted_at"]) is int and q["created_at"] <= row["accepted_at"]
                        < q["expires_at"] for row in records), "channel_payment_outside_offer")
        else:
            digest = self.acceptance(offer, cert["previous"], cert["state"], cert["signatures"][0])
            for row in records:
                w.net.fields(row, "certificate", "acceptance_sha256")
                require(row["acceptance_sha256"] == digest, "channel_acceptance_disagreement")
        return dict(payment_id=payment, channel=rc.digest(self.terms), version=cert["state"]["version"],
                    status="jointly_acknowledged")

    def base(self, signer):
        saved, *_ = signer.record()
        require(rc.encode(saved) == rc.encode(self.terms), "wrong_channel")
        signer.active_funding(self.terms)
        last = signer.handle({"cmd":"read"})
        require(not last["pending"] and not last["terminal"], "uncertain_channel")
        return dict(state=last["state"], signatures=last["signatures"])

    def ack(self, signer, side, offer, cert):
        payment = self.certificate(offer, cert)
        require(self.dirs[side].stat().st_uid == os.geteuid(), "wrong_ack_owner")
        acceptance = self.acceptance(offer, cert["previous"], cert["state"], cert["signatures"][0])
        signer.handle(dict(cmd="ack", kind="update", state=cert["state"], signatures=cert["signatures"]))
        observed = self.base(signer)
        require(observed == dict(state=cert["state"], signatures=cert["signatures"]), "ack_readback_failed")
        self.publish(self.dirs[side], payment + ".ack", dict(certificate=cert, acceptance_sha256=acceptance))
        return payment

    def sign_update(self, signer, offer, version):
        q = self.offer(offer, live=True)
        return signer.handle(dict(cmd="update", version=version, payer=0, amount=q["amount"],
                                  reference=w.payment_nonce(offer)))

    def receive(self, signer, path, obj):
        require(path == "/channel/receive", "unknown_endpoint")
        w.net.fields(obj, "offer", "previous", "state", "payer_signature")
        offer, state = obj["offer"], obj["state"]
        previous = self.base(signer)
        require(rc.encode(obj["previous"]) == rc.encode(previous), "wrong_previous_channel_state")
        self.transition(offer, previous, state)
        ch.verify_one(self.terms["keys"][0], ch.payload("update", self.terms, state), obj["payer_signature"])
        self.acceptance(offer, previous, state, obj["payer_signature"], create=True)
        signed = self.sign_update(signer, offer, state["version"])
        cert = dict(previous=previous, state=state, signatures=[obj["payer_signature"], signed["signature"]])
        self.ack(signer, 1, offer, cert)
        return cert

    def pay(self, args, grant, obj):
        from coin.v2_native_commerce import exchange
        offer = obj["offer"]
        q = self.offer(offer, live=True)
        w.terms(grant, offer["request"])
        require(grant["provider"] == self.pin and grant["payout"] == self.addresses[1]
                and obj["input_sha256"] == grant["input_sha256"], "unauthorized_purchase")
        svc.verify_purchase_quote(q, request=offer["request"], expected_quote_id=obj["quote_id"],
                                  max_price_l28=min(grant["budget"],svc.validate_max_price_l28(obj[w.PRICE_LIMIT_FIELD])), **w.PRICING)
        for fence in args.wallet.glob("*.consumed"):
            token = w.net.identifier(fence.stem)
            prior = w.read(args.wallet, token + ".handoff")
            delivery = w.read(args.wallet, token + ".verified")
            self.confirmed(prior["offer"], prior["payment_id"])
            svc.verify_service_receipt(delivery["receipt"], request=prior["offer"]["request"],
                quote=prior["offer"]["quote"], service_result=delivery["service_result"], payment_tx_id=prior["payment_id"], **w.PRICING)
        signer = ChannelWallet(args.wallet, args.store)
        with closing(signer.db):
            require(signer.identity["public_key"] == self.terms["keys"][0], "wrong_spending_identity")
            previous = self.base(signer)
            # An exclusive grant fence survives lost responses. An incomplete fence stops later spending.
            w.record(args.wallet, grant["token"] + ".consumed", dict(quote_id=q["quote_id"]))
            signed = self.sign_update(signer, offer, previous["state"]["version"] + 1)
            cert = exchange(self.port, "/channel/receive", dict(offer=offer, previous=previous,
                            state=signed["state"], payer_signature=signed["signature"]))
            require(rc.encode(cert["previous"]) == rc.encode(previous) and cert["state"] == signed["state"]
                    and cert["signatures"][0] == signed["signature"], "channel_response_mismatch")
            payment = self.ack(signer, 0, offer, cert)
        observation = self.confirmed(offer, payment)
        w.record(args.wallet, grant["token"] + ".handoff", dict(offer=offer, payment_id=payment))
        return observation


class Receiver:
    """Payee-side CLI role accepts only a pinned offer and a payer-signed incoming credit."""

    def __init__(self, args):
        self.tender = args.tender
        self.signer = ChannelWallet(args.wallet, args.store)
        self.pin = self.signer.identity["public_key"]
        require(self.pin == self.tender.terms["keys"][1] and args.port == self.tender.port,
                "wrong_channel_receiver")

    def run(self, path, obj):
        if path == "/channel/open":
            w.net.fields(obj, "offer", "payment_id")
            observation = self.tender.confirmed(obj["offer"], obj["payment_id"])
            latest = self.tender.base(self.signer)
            require(latest["state"]["version"] >= observation["version"], "channel_journal_behind")
            seen = self.signer.db.execute("SELECT version FROM payments WHERE reference=?",
                                          (w.payment_nonce(obj["offer"]),)).fetchone()
            require(seen == (observation["version"],), "channel_payment_not_in_journal")
            return dict(observation, funding_depth=self.signer.active_funding(self.tender.terms))
        return self.tender.receive(self.signer, path, obj)
