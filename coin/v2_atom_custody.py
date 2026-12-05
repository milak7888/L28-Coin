# SPDX-License-Identifier: Apache-2.0
"""Atom wallet custody. Operator-provisioned witness and device credentials stay outside archives."""
from contextlib import closing, contextmanager
from contextvars import ContextVar
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile

from coin import v2_commerce_wallet as w
from coin import v2_wallet_backup as backup

rc, require = w.rc, w.require
MAGIC = b"L28/HYBRID-WALLET-BACKUP/1\0" if rc.HYBRID else b"L28/ATOM-WALLET-BACKUP/1\0"
HEX = r"[0-9a-f]{64}"
FILE = re.compile(rf"(?:{HEX}\.(?:grant|consumed|signed|handoff|verified|fee-intent|fee-bid)|"
                  r"identity\.json|fee-policy\.json|channel-binding\.json|successor\.json|channel\.sqlite3)")
SESSION = ContextVar("l28_custody", default=None)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def location(name):
    path = Path(os.environ["L28_CUSTODY_" + name])
    require(path.is_absolute() and path.resolve() == path, "custody_absolute_path_required")
    return path


def external(path, wallet):
    require(not path.is_relative_to(wallet) and not wallet.is_relative_to(path), "independent_location_required")


def credential(name, wallet, root):
    path = location(name)
    external(path.parent, wallet)
    external(path.parent, root)
    w.private_directory(path.parent)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        w.keyfile(fd)
        value = stream.read(33)
    require(len(value) == 32, "invalid_custody_credential")
    return digest(value)


def epoch_owner(directory):
    return dict(device=credential("DEVICE", directory, location("WITNESS")),
                instance=w.read(directory, "custody-instance.json"))


def write_file(path, data):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(fd)


def sync_dir(directory):
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def latest(root):
    # The mutable cursor is only an index. Follow durable write-once records if a publisher
    # stopped before advancing it. A stale cursor cannot revive a retired owner.
    sync_dir(root)
    cursor = w.parse(w._read_regular(root / "owner.json", w.MAX_PUBLIC))
    sequence = cursor["sequence"]
    require(type(sequence) is int and sequence >= 0, "invalid_witness_cursor")
    entry = w.read(root, f"state-{sequence}.json")
    require(entry["sequence"] == sequence and rc.digest(entry) == cursor["digest"], "witness_cursor_mismatch")
    # A missing record between the cursor and a later transition is ambiguous.
    count = 0
    maximum = -1
    for path in root.glob("state-*.json"):
        suffix = path.stem[6:]
        require(re.fullmatch(r"0|[1-9][0-9]{0,18}", suffix), "invalid_witness_sequence")
        maximum = max(maximum, int(suffix))
        count += 1
    require(count == maximum + 1 and maximum >= sequence, "missing_witness_transition")
    while sequence < maximum:
        successor = w.read(root, f"state-{sequence + 1}.json")
        require(successor["sequence"] == sequence + 1 and successor["previous"] == rc.digest(entry),
                "witness_history_mismatch")
        entry = successor
        sequence += 1
    return entry


def publish_state(root, value):
    if os.path.lexists(root / "owner.json"):
        prior = latest(root)
        sequence, previous = prior["sequence"] + 1, rc.digest(prior)
    else:
        sequence, previous = 0, value["pin"]
    entry = dict(sequence=sequence, previous=previous, state=value)
    require(len(w.wire(entry)) < w.MAX_PUBLIC // 2, "custody_record_limit")
    w.record(root, f"state-{sequence}.json", entry)
    cursor = dict(sequence=sequence, digest=rc.digest(entry))
    # No second writer can claim the same sequence, including across interrupted takeover.
    with tempfile.NamedTemporaryFile(dir=root, delete=False) as pending:
        name = Path(pending.name)
        try:
            pending.write(w.wire(cursor))
            pending.flush()
            os.fsync(pending.fileno())
        except BaseException:
            name.unlink(missing_ok=True)
            raise
    try:
        os.replace(name, root / "owner.json")
        sync_dir(root)
    finally:
        name.unlink(missing_ok=True)


def records(directory, *, archived=False):
    """Only committed rollback-journal databases under the wallet writer lock are eligible."""
    result, size = {}, 0
    for path in directory.rglob("*"):
        name = path.relative_to(directory).as_posix()
        require(not path.is_symlink() and len(result) < 2048, "invalid_wallet_entry")
        if path.is_dir():
            require(re.fullmatch("channel-" + HEX, name), "unknown_wallet_directory")
            continue
        if name in ("disposable-rc.key", "custody-instance.json", "custody-restored.json"):
            continue
        require(valid_name(name), "unknown_wallet_record")
        if path.name == "channel.sqlite3":
            # Refuse WAL/hot journal snapshots. Never recover or checkpoint the source during capture.
            with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
                require(db.execute("PRAGMA integrity_check").fetchall() == [("ok",)], "invalid_channel_database")
        data = w._read_regular(path, backup.LIMIT - size)
        size += len(data)
        result[name] = base64.b64encode(data).decode() if archived else digest(data)
    return result


def valid_name(name):
    parts = name.split("/")
    return bool((len(parts) == 1 and FILE.fullmatch(name)) or
                (len(parts) == 2 and re.fullmatch("channel-" + HEX, parts[0])
                 and parts[1] in ("channel.sqlite3", "successor.json")))


def fingerprint(directory):
    return rc.digest(records(directory))


def fence_digest(directory, store):
    key = rc.witness_key(w.read(directory, "identity.json")["public_key"])
    entries = {}
    for prefix in ("fee-fences-", "channel-fences-"):
        base = store / (prefix + key)
        if os.path.lexists(base):
            w.private_directory(base)
            entries[prefix] = True
            for path in base.rglob("*"):
                require(not path.is_symlink() and len(entries) < 4096, "unsafe_fence")
                if path.is_file():
                    entries[prefix + str(path.relative_to(base))] = digest(w._read_regular(path, w.MAX_PUBLIC))
                else:
                    w.private_directory(path)
    return rc.digest(entries)


def context(directory):
    require(rc.ATOMS, "atom_profile_required")
    w.private_directory(directory)
    root, store = location("WITNESS"), location("STORE")
    for path in (root, store):
        w.private_directory(path)
        external(path, directory)
    external(root, store)
    return root, store


def binding(directory):
    identity = w.read(directory, "identity.json")
    key = identity["public_key"]
    require(identity == dict(public_key=key, address=rc.owner_address(key),
                             network=rc.NETWORK, test_only=True), "wrong_wallet_identity")
    return dict(identity=identity, anchor=rc.bootstrap()[0]["id"], scale=rc.SCALE)


def enrollment(directory, root):
    genesis = w.read(root, "enrollment.json")
    require(rc.digest(genesis) == os.environ["L28_CUSTODY_PIN"]
            and genesis["context"] == binding(directory), "wrong_live_witness")
    return genesis


def state(root):
    row = latest(root)["state"]
    w.net.fields(row, "pin", "owner", "epoch", "frontier", "fences", "dirty", "archive", "revoked", "retired")
    require(row["pin"] == os.environ["L28_CUSTODY_PIN"] and type(row["epoch"]) is int
            and row["epoch"] >= 0 and row["dirty"] is False and isinstance(row["revoked"], list),
            "custody_state_uncertain")
    return row


def enroll(directory):
    root, store = context(directory)
    with backup.lock(root), backup.lock(directory):
        require(not os.environ.get("L28_CUSTODY_PIN"), "existing_enrollment_pin")
        require(not any(root.iterdir()) and not any((directory / f).exists() for f in
                ("sealed.json", "restored.json", "custody-restored.json")), "fresh_witness_required")
        reconcile(directory, store)
        w.record(directory, "custody-instance.json", os.urandom(32).hex())
        genesis = dict(context=binding(directory), recovery=credential("RECOVERY", directory, root),
                       instance=os.urandom(32).hex())
        owner = epoch_owner(directory)
        require(owner["device"] != genesis["recovery"], "distinct_recovery_credential_required")
        w.record(root, "enrollment.json", genesis)
        pin = rc.digest(genesis)
        publish_state(root, dict(pin=pin, owner=owner, epoch=0, frontier=fingerprint(directory),
                                 fences=fence_digest(directory, store), dirty=False, archive=None, revoked=[], retired=[]))
        return dict(witness_pin=pin)


def active(directory):
    session = SESSION.get()
    return session is not None and session[:2] == (os.getpid(), directory)


def require_key_access(directory):
    require(active(directory), "exclusive_atom_custody_required")
    SESSION.get()[2]["key_access"] = True


@contextmanager
def operation(directory, *, store=None, grant=None, readonly=False):
    if not rc.ATOMS:
        yield
        return
    root, pinned_store = context(directory)
    require(store is None or store == pinned_store, "wrong_custody_store")
    if active(directory):
        require(grant is None or grant not in SESSION.get()[2]["revoked"], "restored_grant_revoked")
        yield
        return
    with backup.lock(root):
        enrollment(directory, root)
        row = state(root)
        require(row["owner"] == epoch_owner(directory) and row["frontier"] == fingerprint(directory),
                "stale_or_foreign_wallet")
        require(grant is None or grant not in row["revoked"], "restored_grant_revoked")
        require(row["fences"] == fence_digest(directory, pinned_store), "witness_frontier_changed")
        check_fences(directory, pinned_store)
        flags = dict(key_access=False, revoked=row["revoked"])
        token = SESSION.set((os.getpid(), directory, flags))
        try:
            if not readonly:
                publish_state(root, dict(row, dirty=True))
            try:
                yield
            except BaseException:
                # Any uncertain key use or local mutation leaves spending disabled.
                if (not readonly and not flags["key_access"] and fingerprint(directory) == row["frontier"]
                        and fence_digest(directory, pinned_store) == row["fences"]):
                    check_fences(directory, pinned_store)
                    publish_state(root, row)
                raise
            if not readonly:
                publish_state(root, dict(row, frontier=fingerprint(directory), fences=fence_digest(directory, pinned_store), epoch=row["epoch"] + 1))
        finally:
            SESSION.reset(token)


def check_fences(directory, store):
    public = w.read(directory, "identity.json")["public_key"]
    if any(os.path.lexists(p) for p in (directory / "fee-policy.json", w.fee_witness(directory, store))):
        w.reconcile_fee_policy(directory, store)
    else:
        require(not any(directory.glob("*.fee-*")), "missing_fee_policy")
    chan = store / ("channel-fences-" + rc.witness_key(public))
    if any(os.path.lexists(p) for p in (chan, directory / "channel-binding.json", directory / "channel.sqlite3")):
        from coin.v2_channel_wallet import ChannelWallet
        signer = ChannelWallet(directory, store)
        with closing(signer.db), backup.lock(signer.identity_witness):
            signer.check_signing_history()
            if signer.db.execute("SELECT 1 FROM journal").fetchone():
                signer.read_verified()


def reconcile(directory, store):
    from coin import v2_channel_observer as observer
    from coin.v2_channel_wallet import ChannelWallet
    from coin.v2_channel_commerce import Tender
    from coin.v2_native_commerce import verify_delivery
    require(w.snapshot(store)[1]["decision"] == "selected", "selected_history_required")
    check_fences(directory, store)
    if (directory / "channel-binding.json").exists():
        signer = ChannelWallet(directory, store)
        with closing(signer.db):
            if signer.db.execute("SELECT 1 FROM journal").fetchone():
                terms, latest, sigs, reserved, terminal = signer.record()
                require(reserved is None and sigs, "pending_channel_authority")
                require(latest["version"] == len(list(signer.witness.glob("channel-update-*.intent"))),
                        "channel_update_frontier_mismatch")
                expected_payments = {
                    (w.read(signer.witness, f"channel-update-{v}.intent")["state"]["payment"], v)
                    for v in range(1, latest["version"] + 1)
                }
                require(expected_payments == set(signer.db.execute("SELECT reference,version FROM payments")),
                        "channel_payment_frontier_mismatch")
                require(bool(terminal) == bool(signer.read_verified()["close_signatures"]), "incomplete_terminal_proof")
                certificate = dict(terms=terms, state=latest, signatures=sigs)
                report = observer.inspect_channel(store, rc.digest(terms), certificate,
                         witness=signer.witness, binding_sha256=digest((directory / "channel-binding.json").read_bytes()))
                require(report["payout_eligible"] or (not terminal and len(report["leaders"]) == 1
                        and report["leaders"][0]["status"] == "open"
                        and report["leaders"][0]["funding_depth"] >= w.FUNDING_DEPTH), "unresolved_channel_history")
    intents = {p.stem for p in directory.glob("*.fee-intent")}
    require(intents == {p.stem for p in directory.glob("*.fee-bid")}, "incomplete_fee_authorization")
    for ident in intents:
        intent = w.read(directory, ident + ".fee-intent")
        bid = w.read(directory, ident + ".fee-bid")
        require(rc.digest(intent) == ident and intent == {k:v for k,v in bid.items() if k != "signature"}
                and intent["key"] == w.read(directory, "identity.json")["public_key"]
                and intent["network"] == rc.NETWORK and intent["checkpoint"] == rc.bootstrap()[0]["id"],
                "wrong_fee_authorization")
        w.verify_fee_authorization(bid)
    consumed = {p.stem for p in directory.glob("*.consumed")}
    require(consumed == {p.stem for p in directory.glob("*.handoff")}
            and all(p.stem in consumed for suffix in ("signed", "verified") for p in directory.glob("*."+suffix)),
            "ambiguous_payment_handoff")
    for token in consumed:
        grant = w.grant_at(directory, token)
        handoff = w.read(directory, token + ".handoff")
        req, quote = w.verify_offer(handoff["offer"], grant["provider"])
        w.terms(grant, req)
        require(w.read(directory, token + ".consumed") == {"quote_id": quote["quote_id"]}
                and grant["payout"] == handoff["offer"]["payout"], "handoff_binding_mismatch")
        tender = None
        if (directory / (token + ".signed")).exists():
            w.reconcile(directory, store, token)
        else:
            tender = Tender(location("TENDER"))
            tender.confirmed(handoff["offer"], handoff["payment_id"])
            require((directory / (token + ".verified")).is_file(), "incomplete_channel_delivery")
        if (directory / (token + ".verified")).is_file():
            verify_delivery(handoff, grant["provider"], w.read(directory, token + ".verified"), store, tender)


def protect(directory, destination, password):
    root, store = context(directory)
    w.private_directory(destination.parent)
    external(destination.parent, directory)
    external(destination.parent, root)
    with operation(directory, readonly=True), backup.lock(directory):
        reconcile(directory, store)
        row = state(root)
        raw = w.wire(dict(context=binding(directory), pin=row["pin"], epoch=row["epoch"],
                          frontier=row["frontier"], records=records(directory, archived=True),
                          seed=w.load_key(directory).private_bytes_raw().hex()))
    salt, nonce = os.urandom(16), os.urandom(12)
    data = MAGIC + salt + nonce + backup.cipher(password, salt).encrypt(nonce, raw, MAGIC)
    require(len(data) <= backup.LIMIT, "wallet_backup_limit")
    write_file(destination, data)
    sync_dir(destination.parent)
    archive_id = digest(data)
    with backup.lock(root):
        current = state(root)
        require(current == row, "wallet_changed_during_backup")
        w.record(root, archive_id + ".snapshot", dict(archive=archive_id, epoch=row["epoch"],
                 pin=row["pin"], frontier=row["frontier"]))
    return dict(encrypted_sha256=archive_id)


def restore_records(directory, items):
    for name, encoded in items.items():
        require(valid_name(name), "invalid_archive_name")
        path = directory / name
        if path.parent != directory:
            path.parent.mkdir(mode=0o700, exist_ok=True)
        write_file(path, base64.b64decode(encoded, validate=True))


def restore(directory, source, password):
    require(rc.ATOMS and directory.is_absolute() and directory.resolve() == directory, "new_atom_wallet_required")
    external(location("WITNESS"), directory)
    external(location("STORE"), directory)
    data = w._read_regular(source, backup.LIMIT)
    require(data.startswith(MAGIC), "invalid_atom_archive")
    offset = len(MAGIC)
    raw = backup.cipher(password, data[offset:offset+16]).decrypt(data[offset+16:offset+28], data[offset+28:], MAGIC)
    body = json.loads(raw, object_pairs_hook=w.net.wire._reject_duplicate_keys)
    w.net.fields(body, "context", "pin", "epoch", "frontier", "records", "seed")
    require(body["pin"] == os.environ["L28_CUSTODY_PIN"] and type(body["records"]) is dict
            and all(valid_name(n) for n in body["records"]), "invalid_atom_archive")
    seed = bytes.fromhex(body["seed"])
    require(len(seed) == (64 if rc.HYBRID else 32), "invalid_archive_seed")
    # An incomplete restore never obtains live authority. The original archive stays reusable.
    directory.mkdir(mode=0o700)
    restore_records(directory, body["records"])
    require(binding(directory) == body["context"] and fingerprint(directory) == body["frontier"],
            "archive_state_mismatch")
    w.record(directory, "custody-instance.json", os.urandom(32).hex())
    write_file(directory / "disposable-rc.key", w.key_magic(False) + seed)
    for child in directory.iterdir():
        if child.is_dir():
            sync_dir(child)
    sync_dir(directory)
    sync_dir(directory.parent)
    # Publication makes a fully durable claimant eligible for takeover.
    w.record(directory, "custody-restored.json", dict(archive=digest(data), epoch=body["epoch"],
                                                     pin=body["pin"], frontier=body["frontier"]))
    return dict(signing_enabled=False, identity=body["context"]["identity"])


def resume(directory, store):
    root, pinned = context(directory)
    require(store == pinned, "wrong_custody_store")
    with backup.lock(root), backup.lock(directory):
        genesis = enrollment(directory, root)
        require(credential("RECOVERY", directory, root) == genesis["recovery"], "takeover_authority_required")
        marker = w.read(directory, "custody-restored.json")
        require(marker == w.read(root, w.net.identifier(marker["archive"]) + ".snapshot"), "unknown_snapshot")
        row = state(root)
        owner = epoch_owner(directory)
        require(owner["device"] != genesis["recovery"], "distinct_recovery_credential_required")
        require(marker["pin"] == row["pin"] and fingerprint(directory) == row["frontier"], "stale_snapshot")
        require(row["fences"] == fence_digest(directory, store), "witness_frontier_changed")
        if owner == row["owner"] and marker["archive"] == row["archive"]:
            return dict(active=True, epoch=row["epoch"])
        require(row["epoch"] == marker["epoch"] and marker["frontier"] == row["frontier"]
                and owner["device"] != row["owner"]["device"] and owner["device"] not in row["retired"], "stale_or_duplicate_takeover")
        reconcile(directory, store)
        revoked = sorted(p.stem for p in directory.glob("*.grant"))
        # The restored files and claimant exist durably before this single linearization point.
        # A crash on either side leaves exactly one owner. An identical claimant can read it back.
        publish_state(root, dict(row, owner=owner, epoch=row["epoch"] + 1, archive=marker["archive"],
                                 revoked=revoked, retired=[*row["retired"], row["owner"]["device"]]))
        return dict(active=True, epoch=row["epoch"] + 1)
