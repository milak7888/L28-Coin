# SPDX-License-Identifier: Apache-2.0
"""Operator-controlled disposable channel wallet. Requests arrive on local stdio only."""
import argparse
import hashlib
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import sys

from coin import v2_payment_channel as ch
from coin import v2_commerce_wallet as wallet
from coin import v2_atom_custody
from coin import v2_wallet_backup

rc = ch.rc
require = rc.require


class ChannelWallet:
    def __init__(self, directory, store, *, create=False):
        require(rc.CHANNEL, "channel_profile_required")
        self.directory, self.store = directory, store
        if create:
            wallet.create(directory)
        wallet.private_directory(directory)
        self.identity = wallet.read(directory, "identity.json")
        public = self.identity["public_key"]
        require(rc.r.hex_value(public, rc.OWNER_KEY_HEX) and self.identity == dict(public_key=public,
                address=rc.owner_address(public), network=rc.NETWORK, test_only=True), "wallet_identity_mismatch")
        self.anchor, _ = rc.bootstrap()
        # Signer-local, non-consensus metadata outside the wallet backup. Never recreate
        # this record when reopening a key. The profile requires independent retention.
        wallet.private_directory(store)
        require(store != directory and not store.is_relative_to(directory)
                and not directory.is_relative_to(store), "separate_wallet_and_validator_required")
        self.witness = store / ("channel-fences-" + rc.witness_key(public))
        if create:
            self.witness.mkdir(mode=0o700)
            binding = dict(anchor=self.anchor["id"], key=self.identity["public_key"],
                           instance=os.urandom(32).hex())
            wallet.record(self.witness, "binding.json", binding)
            wallet.record(directory, "channel-binding.json", binding)
        wallet.private_directory(self.witness)
        expected = wallet.read(directory, "channel-binding.json")
        require(expected == wallet.read(self.witness, "binding.json")
                and expected["anchor"] == self.anchor["id"] and expected["key"] == self.identity["public_key"],
                "unreconciled_channel_wallet")
        self.binding = expected
        self.identity_witness = self.witness
        self.journal_dir = directory
        self.predecessors = []
        self.expected_channel = None
        if rc.ATOMS:
            with v2_wallet_backup.lock(self.identity_witness):
                while self.has_successor():
                    self.follow_successor()
        self.open_journal(create)
        self.view = None

    def has_successor(self):
        return any(os.path.lexists(root / "successor.json")
                   for root in (self.witness, self.journal_dir))

    def follow_successor(self):
        marker = wallet.read(self.journal_dir, "successor.json")
        self.require_witness("successor.json", marker)
        cid = wallet.net.identifier(marker["next"])
        self.predecessors.append((self.witness, marker["certificate"]))
        self.witness = self.identity_witness / ("channel-" + cid)
        self.journal_dir = self.directory / ("channel-" + cid)
        require(cid not in [rc.digest(cert["terms"]) for _, cert in self.predecessors],
                "cyclic_channel_lineage")
        wallet.private_directory(self.witness)
        wallet.private_directory(self.journal_dir)
        self.expected_channel = cid

    def confirmed_predecessor(self, witness, certificate):
        from coin import v2_channel_observer as observer
        t, s, sigs = (certificate[k] for k in ("terms", "state", "signatures"))
        ch.validate_terms(t, self.anchor)
        ch.validate_state(t, s)
        ch.verify_pair("fund" if not s["version"] else "update", t, s, sigs)
        require(wallet.read(witness, "binding.json") == self.binding, "wrong_predecessor_binding")
        pin = hashlib.sha256((self.directory / "channel-binding.json").read_bytes()).hexdigest()
        observer.reconcile_witness(witness, pin, t, s)
        _, opening = rc.bootstrap()
        report = observer.branch_report(self.store, rc.digest(t), t, s, sigs, self.anchor, opening, True)
        require(report["payout_eligible"], "confirmed_predecessor_payout_required")

    def reopen(self, terms):
        ch.validate_terms(terms, self.anchor)
        old, state, sigs, reserved, _ = self.record()
        require(reserved is None and terms["keys"] == old["keys"], "incompatible_successor")
        cid = rc.digest(terms)
        require(cid != rc.digest(old) and set(old["nonces"]).isdisjoint(terms["nonces"]),
                "fresh_channel_required")
        cert = dict(terms=old, state=state, signatures=sigs)
        self.confirmed_predecessor(self.witness, cert)
        marker = dict(next=cid, certificate=cert)
        # Publish the retire fence first. An interrupted rotation cannot revive the signer.
        wallet.record(self.witness, "successor.json", marker)
        wallet.record(self.journal_dir, "successor.json", marker)
        new_witness = self.identity_witness / ("channel-" + cid)
        new_witness.mkdir(mode=0o700)
        wallet.record(new_witness, "binding.json", self.binding)
        (self.directory / ("channel-" + cid)).mkdir(mode=0o700)
        self.db.close()
        self.follow_successor()
        self.open_journal(True)
        self.view = None
        return dict(channel=cid, predecessor=state["channel"])

    def open_journal(self, create):
        path = self.journal_dir / "channel.sqlite3"
        if create:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            os.close(fd)
        require(not path.is_symlink() and path.is_file(), "channel_journal_required")
        self.db = sqlite3.connect(path.as_uri() + "?mode=rw", uri=True)
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.execute("PRAGMA fullfsync=ON")
        if create:
            self.db.execute("""CREATE TABLE journal(
                singleton INTEGER PRIMARY KEY CHECK(singleton=1), terms BLOB NOT NULL,
                latest BLOB NOT NULL, signatures BLOB NOT NULL, reserved BLOB, terminal INTEGER NOT NULL)""")
            self.db.execute("CREATE TABLE terminal_proof(singleton INTEGER PRIMARY KEY CHECK(singleton=1), proof BLOB NOT NULL)")
            self.db.execute("CREATE TABLE payments(reference TEXT PRIMARY KEY, version INTEGER UNIQUE NOT NULL)")
            self.db.commit()

    def record(self):
        row = self.db.execute("SELECT terms,latest,signatures,reserved,terminal FROM journal").fetchone()
        require(row is not None, "channel_unconfigured")
        t, s, signatures, reserved, terminal = row
        return json.loads(t), json.loads(s), json.loads(signatures), json.loads(reserved) if reserved else None, terminal

    def active_funding(self, t):
        # Trusted local index is a change detector only. Authority comes from validator replay.
        with closing(sqlite3.connect((self.store / rc.DB).as_uri() + "?mode=ro", uri=True)) as db:
            head, = db.execute("SELECT digest FROM head WHERE singleton=1").fetchone()
        cid = rc.digest(t)
        if self.view is None or (head, cid) != self.view[:2]:
            blocks, view = wallet.snapshot(self.store)
            depth = wallet.require_open_funding(blocks, view, t)
            self.view = rc.digest(view), cid, depth
        return self.view[2]

    @staticmethod
    def fence_name(kind, state):
        version = state["version"]
        require(kind in ("fund", "update", "close") and ch.uint(version), "wallet_journal_rollback")
        return "channel-terminal.intent" if kind == "close" else f"channel-{kind}-{version}.intent"

    def require_witness(self, name, expected):
        path = self.witness / name
        require(path.is_file() and not path.is_symlink(), "wallet_journal_rollback")
        require(rc.encode(wallet.read(self.witness, name)) == rc.encode(expected), "wallet_journal_rollback")

    def check_signing_history(self):
        self.require_witness("binding.json", self.binding)
        if rc.ATOMS:
            require(not self.has_successor(), "retired_channel_journal")
            for witness, certificate in self.predecessors:
                self.confirmed_predecessor(witness, certificate)
        if not self.db.execute("SELECT 1 FROM journal").fetchone():
            require(not any(self.witness.glob("channel-*.intent")), "wallet_journal_rollback")
            return
        _, latest, _, reserved, terminal = self.record()
        kind = "update" if latest["version"] else "fund"
        self.require_witness(self.fence_name(kind, latest), dict(kind=kind, state=latest))
        if reserved is not None:
            self.require_witness(self.fence_name(reserved["kind"], reserved["state"]), reserved)
        # An external intent ahead of the journal is evidence of interrupted or stale
        # state. Only the identical outstanding reservation permits resumption.
        name = f"channel-update-{latest['version'] + 1}.intent"
        if os.path.lexists(self.witness / name):
            require(reserved is not None, "wallet_journal_rollback")
            self.require_witness(name, reserved)
        if terminal:
            self.require_witness("channel-terminal.intent", dict(kind="close", state=latest))
        else:
            require(not os.path.lexists(self.witness / "channel-terminal.intent"), "wallet_journal_rollback")

    def authorize(self, request):
        cmd = request["cmd"]
        if cmd == "fund":
            ch.fields(request, "cmd", "terms")
            t = request["terms"]
            ch.validate_terms(t, self.anchor)
            require(self.identity["public_key"] in t["keys"], "foreign_wallet")
            if rc.ATOMS:
                require(self.expected_channel in (None, rc.digest(t)), "wrong_successor_funding")
                side = t["keys"].index(self.identity["public_key"])
                wallet.require_atom_capacity(self.directory, self.store, t["deposits"][side])
            s = ch.initial(t)
            if not self.db.execute("SELECT 1 FROM journal").fetchone():
                self.db.execute("INSERT INTO journal VALUES (1,?,?,?,NULL,0)",
                                (rc.encode(t), rc.encode(s), rc.encode([])))
            saved, latest, _, _, _ = self.record()
            require(t == saved and latest == s, "conflicting_funding")
            return t, s, "fund"
        t, last, sigs, _, terminal = self.record()
        require(sigs, "funding_signatures_missing")
        ch.validate_terms(t, self.anchor)
        ch.validate_state(t, last)
        ch.verify_pair("update" if last["version"] else "fund", t, last, sigs)
        self.active_funding(t)
        if cmd == "close":
            ch.fields(request, "cmd", "state")
            require(rc.encode(request["state"]) == rc.encode(last), "close_state_mismatch")
            return t, last, "close"
        ch.fields(request, "cmd", "version", "payer", "amount", "reference")
        require(cmd == "update" and not terminal, "terminal_or_unknown_operation")
        if rc.ATOMS:
            wallet.require_atom_capacity(self.directory, self.store, 0)
        state = ch.next_state(t, last, request["payer"], request["amount"], request["reference"])
        require(type(request["version"]) is int and state["version"] == request["version"],
                "wrong_update_version")
        require(not self.db.execute("SELECT 1 FROM payments WHERE reference=?",
                                    (state["payment"],)).fetchone(), "payment_reference_consumed")
        return t, state, "update"

    def handle(self, request):
        if request == {"cmd": "identity"}:
            return self.identity
        if request == {"cmd": "read"}:
            with v2_wallet_backup.lock(self.identity_witness):
                self.check_signing_history()
                return self.read_verified()
        return self.mutate(request)

    def read_verified(self):
        t, s, sigs, reserved, terminal = self.record()
        ch.validate_terms(t, self.anchor)
        ch.validate_state(t, s)
        if sigs:
            ch.verify_pair("update" if s["version"] else "fund", t, s, sigs)
        proof = self.db.execute("SELECT proof FROM terminal_proof").fetchone()
        close_sigs = json.loads(proof[0]) if proof else []
        if close_sigs:
            ch.verify_pair("close", t, s, close_sigs)
        return dict(state=s, signatures=sigs, pending=reserved is not None, terminal=bool(terminal),
                    close_signatures=close_sigs)

    def mutate(self, request):
        with v2_atom_custody.operation(self.directory, store=self.store), v2_wallet_backup.lock(self.identity_witness), v2_wallet_backup.lock(self.directory):
            if rc.ATOMS and request.get("cmd") == "reopen":
                ch.fields(request, "cmd", "terms")
                require(not any((self.directory / f).exists() for f in ("restored.json", "sealed.json")),
                        "channel_signing_disabled")
                self.check_signing_history()
                return self.reopen(request["terms"])
            self.db.execute("BEGIN IMMEDIATE")
            try:
                self.check_signing_history()
                if request["cmd"] == "ack":
                    ch.fields(request, "cmd", "kind", "state", "signatures")
                    t, last, old_sigs, reserved, terminal = self.record()
                    kind, s, sigs = request["kind"], request["state"], request["signatures"]
                    ch.validate_state(t, s)
                    ch.verify_pair(kind, t, s, sigs)
                    if reserved is None:
                        receipt = self.db.execute("SELECT proof FROM terminal_proof").fetchone()
                        accepted = (kind == "close" and receipt and json.loads(receipt[0]) == sigs) or (
                            kind == ("update" if s["version"] else "fund") and old_sigs == sigs)
                        require(s == last and accepted,
                                "no_matching_reservation")
                    else:
                        require(reserved == dict(kind=kind, state=s), "reservation_mismatch")
                        if kind == "update":
                            self.db.execute("INSERT INTO payments VALUES (?,?)", (s["payment"], s["version"]))
                        if kind == "close":
                            # Keep the latest update for unilateral recovery even after cooperative signing.
                            self.db.execute("INSERT OR REPLACE INTO terminal_proof VALUES (1,?)", (rc.encode(sigs),))
                            self.db.execute("UPDATE journal SET reserved=NULL,terminal=1")
                        else:
                            self.db.execute("UPDATE journal SET latest=?,signatures=?,reserved=NULL",
                                            (rc.encode(s), rc.encode(sigs)))
                    self.db.commit()
                    if kind == "update":
                        self.active_funding(t)
                    return dict(verified=True, version=s["version"])
                require(not any((self.directory / f).exists() for f in ("restored.json", "sealed.json")),
                        "channel_signing_disabled")
                t, s, kind = self.authorize(request)
                _, _, _, reserved, terminal = self.record()
                intent = dict(kind=kind, state=s)
                require(reserved is None or reserved == intent, "uncertain_handoff")
                require(not terminal or kind == "close", "terminal_channel")
                fence = self.fence_name(kind, s)
                if reserved is not None or os.path.lexists(self.witness / fence):
                    self.require_witness(fence, intent)
                else:
                    # Publish first. A crash before the journal commit leaves an orphan
                    # witness, which blocks signing. A committed reservation is never repaired.
                    wallet.record(self.witness, fence, intent)
                self.db.execute("UPDATE journal SET reserved=?,terminal=?", (rc.encode(intent), int(kind == "close")))
                self.db.commit()
                message = ch.payload(kind, t, s)
                cache = fence + ".signature"
                if rc.HYBRID and os.path.lexists(self.witness / cache):
                    signature = wallet.read(self.witness, cache)
                    ch.verify_one(self.identity["public_key"], message, signature)
                else:
                    if rc.HYBRID:
                        require(reserved is None, "missing_reserved_composite_signature")
                    signature = wallet.load_key(self.directory).sign(message).hex()
                    if rc.HYBRID:
                        ch.verify_one(self.identity["public_key"], message, signature)
                        wallet.record(self.witness, cache, signature)
                return dict(state=s, signature=signature)
            except BaseException:
                self.db.rollback()
                raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--wallet", type=Path, required=True)
    parser.add_argument("--store", type=Path, required=True)
    parser.add_argument("--create", action="store_true")
    args = parser.parse_args()
    session = ChannelWallet(args.wallet, args.store, create=args.create)
    try:
        while raw := sys.stdin.buffer.readline(wallet.MAX_PUBLIC + 1):
            try:
                request = wallet.parse(raw)
                response = {"ok": session.handle(request)}
            except (ValueError, KeyError, TypeError, sqlite3.Error, rc.r.DemoError) as exc:
                response = {"error": str(exc)}
            print(json.dumps(response), flush=True)
    finally:
        session.db.close()


if __name__ == "__main__":
    main()
