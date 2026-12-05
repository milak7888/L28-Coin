# SPDX-License-Identifier: Apache-2.0
"""Encrypted, bounded backups for operator-selected disposable candidate wallets."""
from contextlib import contextmanager
import fcntl
import os
import re
import stat

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from coin import v2_commerce_wallet as w

MAGIC = b"L28/DISPOSABLE-WALLET-BACKUP/1\0"
LIMIT = 8 * 1024 * 1024
RECORD = re.compile(r"[0-9a-f]{64}\.(grant|handoff|signed|consumed)")


class UnsupportedAtomBackup(ValueError):
    """Public compatibility error with no wallet or caller data."""


def require_supported_profile():
    if w.rc.ATOMS:
        raise UnsupportedAtomBackup("atom_wallet_backup_recovery_unsupported")


def read_password(fd):
    w.require(fd >= 0, "passphrase_fd_required")
    mode = os.fstat(fd).st_mode
    w.require(stat.S_ISFIFO(mode), "use_private_passphrase_pipe")
    with os.fdopen(os.dup(fd), "rb") as stream:
        password = stream.read(1025)
    w.require(16 <= len(password) <= 1024, "invalid_backup_passphrase")
    return password


def cipher(password, salt):
    return AESGCM(Scrypt(salt=salt, length=32, n=2**17, r=8, p=1).derive(password))


@contextmanager
def lock(directory):
    w.private_directory(directory)
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def protect(directory, destination, password, *, seal_source=False):
    require_supported_profile()
    with lock(directory):
        key = w.load_key(directory)
        records = {}
        size = 0
        for file in directory.iterdir():
            if file.name in ("identity.json", "disposable-rc.key", "restored.json", "reconciled.json", "sealed.json"):
                continue
            w.require(RECORD.fullmatch(file.name) and len(records) < 1024, "unexpected_wallet_entry")
            item = w.read(directory, file.name)
            size += len(w.wire(item))
            w.require(size < LIMIT - w.MAX_PUBLIC, "wallet_backup_limit")
            records[file.name] = item
        sealed = directory / "sealed.json"
        if seal_source and not sealed.exists():
            if (directory / "restored.json").exists():
                w.require((directory / "reconciled.json").is_file(), "unreconciled_source")
            w.record(directory, sealed.name, {"address": w.identity(key)["address"]})
        raw = w.wire(dict(sealed=sealed.exists(), network=w.rc.NETWORK, anchor=w.rc.bootstrap()[0]["id"], identity=w.identity(key),
                          seed=key.private_bytes_raw().hex(), records=records))
    salt, nonce = os.urandom(16), os.urandom(12)
    data = MAGIC + salt + nonce + cipher(password, salt).encrypt(nonce, raw, MAGIC)
    w.require(len(data) <= LIMIT, "wallet_backup_limit")
    w.private_directory(destination.parent)
    fd = os.open(destination, os.O_WRONLY | os.O_NOFOLLOW | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    with lock(destination.parent):
        parent = os.open(destination.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(parent)
        finally:
            os.close(parent)
    return dict(address=w.identity(key)["address"], encrypted_sha256=w.hashlib.sha256(data).hexdigest())


def restore(directory, source, password):
    require_supported_profile()
    data = w._read_regular(source, LIMIT)
    w.require(data.startswith(MAGIC) and len(data) >= len(MAGIC) + 44, "invalid_backup")
    salt, nonce = data[len(MAGIC):len(MAGIC)+16], data[len(MAGIC)+16:len(MAGIC)+28]
    raw = cipher(password, salt).decrypt(nonce, data[len(MAGIC)+28:], MAGIC)
    body = w.json.loads(raw, object_pairs_hook=w.net.wire._reject_duplicate_keys)
    w.net.fields(body, "sealed", "network", "anchor", "identity", "seed", "records")
    key = Ed25519PrivateKey.from_private_bytes(bytes.fromhex(body["seed"]))
    public = w.identity(key)
    w.require(body["network"] == w.rc.NETWORK and body["anchor"] == w.rc.bootstrap()[0]["id"]
              and body["identity"] == public and type(body["records"]) is dict
              and len(body["records"]) <= 1024, "wrong_backup_context")
    w.require(type(body["sealed"]) is bool, "invalid_seal")
    for name in body["records"]:
        w.require(RECORD.fullmatch(name), "invalid_backup_name")
    w.require(directory.is_absolute() and directory.resolve() == directory, "resolved_new_directory_required")
    directory.mkdir(mode=0o700)
    with lock(directory):
        # Restored grants have no signing authority. A stale backup cannot prove the
        # absence of a later handoff. Preserve available evidence for read-only reconciliation.
        w.record(directory, "restored.json", dict(backup_sha256=w.hashlib.sha256(data).hexdigest(),
                 sealed=body["sealed"], revoked=sorted(name[:-6] for name in body["records"] if name.endswith(".grant"))))
        for name, record in body["records"].items():
            w.record(directory, name, record)
        w.record(directory, "identity.json", public)
        fd = os.open(directory / "disposable-rc.key", os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "wb") as out:
            out.write(w.MAGIC + key.private_bytes_raw())
            out.flush()
            os.fsync(out.fileno())
            w.keyfile(out.fileno())
        fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    return dict(address=public["address"], restored=True, signing_enabled=False)

def resume(directory, store):
    """An explicitly sealed source cannot have issued another grant after this snapshot."""
    require_supported_profile()
    with lock(directory):
        marker = w.read(directory, "restored.json")
        w.require(marker["sealed"] is True and not (directory / "sealed.json").exists(), "sealed_source_required")
        # All old grants stay revoked, including grants with no recorded signature.
        # Missing or orphaned payment evidence prevents the new wallet from spending.
        payments = []
        for fence in sorted(directory.glob("*.consumed")):
            token = w.net.identifier(fence.stem)
            w.require(token in marker["revoked"], "unknown_consumed_grant")
            payments.append(w.reconcile(directory, store, token)["payment_id"])
        w.rc.operate(w.SimpleNamespace(store=store, command="status"))
        w.record(directory, "reconciled.json", dict(backup_sha256=marker["backup_sha256"], payments=payments))
        return dict(reconciled_payments=payments, imported_grants_revoked=len(marker["revoked"]),
                    fresh_authorization_enabled=True)
