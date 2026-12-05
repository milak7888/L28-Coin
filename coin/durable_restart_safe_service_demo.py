# SPDX-License-Identifier: Apache-2.0
"""Disposable restart-safe paid-service runtime.

The provider keeps exactly-once disposable payment state in an explicit
directory. Private keys stay in the owning process and are not written.
This runtime is not production signing, custody, broadcast, or settlement.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import http.client
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Mapping
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from coin.disposable_offline_transfer_demo import (
    ALICE_INITIAL_BALANCE,
    BOB_INITIAL_BALANCE,
    DEMO_TIMESTAMP,
    _open_ledger,
    apply_transfer,
    build_signed_transfer,
    classify_transfer,
    public_identity,
)
from coin.disposable_testnet_identity import (
    BROADCAST_AUTHORIZED,
    GENESIS_PROFILE,
    MINING_AUTHORIZED,
    NETWORK_AUTHORIZED,
    NETWORK_SCOPE,
    PROFILE as IDENTITY_PROFILE,
    PROTECTED_ECONOMIC_FACTS,
    PROTOCOL_VERSION,
    RUNTIME_AUTHORIZED,
    SETTLEMENT_AUTHORIZED,
    SIGNING_AUTHORIZED,
    TESTNET_START_AUTHORIZED,
    validate_and_bind_disposable_testnet_config,
)
from coin.two_agent_service_transaction_demo import (
    PRICE_L28,
    SERVICE_ID,
    SERVICE_IDS,
    DemoError as ServiceDemoError,
    _perform_paid_service,
    _public_key_hex,
    build_payment_authorization,
    build_service_quote,
    quote_time_seconds,
    build_service_receipt,
    build_service_request,
    build_service_result,
    structured_text_analysis,
    verify_payment_intent_binding,
    verify_service_quote,
    verify_service_receipt,
    verify_service_request,
    verify_service_result,
)


RUNTIME_PROFILE = "l28-production-entry-durable-runtime/v0.1"
NETWORK_ID = "L28-DISPOSABLE-PRODUCTION-ENTRY001"
DATA_DIR_TAG = "l28-disposable-testnet:production-entry001"
LOOPBACK_HOST = "127.0.0.1"
MAX_BODY_BYTES = 65536
MAX_JSON_DEPTH = 8
MAX_JSON_NODES = 256
REQUEST_TIMEOUT_SECONDS = 10.0
HELLO_PATH = "/v1/l28/production-entry/provider_hello"
REQUEST_PATH = "/v1/l28/production-entry/service_request"
PAYMENT_PATH = "/v1/l28/production-entry/payment"
SHUTDOWN_PATH = "/v1/l28/production-entry/shutdown"
MARKER_NAME = "runtime-initialized"
DB_NAME = "disposable_runtime.sqlite"
LINEAGE_NAME = "state-lineage"
GENESIS_AUDIT_HASH = hashlib.sha256(b"L28-DISPOSABLE-PRODUCTION-ENTRY-AUDIT-V0.1").hexdigest()
PRIVATE_DIRECTORY_MODE = 0o700
PRIVATE_FILE_MODE = 0o600


class DurableRuntimeError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def assert_identity_flags_unchanged() -> None:
    if any(
        (
            RUNTIME_AUTHORIZED,
            NETWORK_AUTHORIZED,
            TESTNET_START_AUTHORIZED,
            SIGNING_AUTHORIZED,
            MINING_AUTHORIZED,
            BROADCAST_AUTHORIZED,
            SETTLEMENT_AUTHORIZED,
        )
    ):
        raise DurableRuntimeError("identity_flag_mutated")


def production_entry_binding() -> dict[str, Any]:
    assert_identity_flags_unchanged()
    binding = validate_and_bind_disposable_testnet_config(
        {
            "profile": IDENTITY_PROFILE,
            "protocol_version": PROTOCOL_VERSION,
            "network_scope": NETWORK_SCOPE,
            "network_id": NETWORK_ID,
            "data_dir_tag": DATA_DIR_TAG,
            "genesis": {
                "profile": GENESIS_PROFILE,
                "network_id": NETWORK_ID,
                "initial_height": 0,
                "initial_issued_supply": 0,
                "historical_checkpoint_imported": False,
                "historical_balances_loaded": False,
                "protected_economic_facts": dict(PROTECTED_ECONOMIC_FACTS),
            },
            "key_policy": {
                "allow_production_keys": False,
                "allow_creator_private_material": False,
                "allow_external_wallet_paths": False,
            },
            "acknowledge_disposable_test_only": True,
        }
    )
    if binding["network_id"] != NETWORK_ID or any(
        binding[name] is not False
        for name in (
            "runtime_authorized",
            "network_authorized",
            "testnet_start_authorized",
            "signing_authorized",
            "mining_authorized",
            "broadcast_authorized",
            "settlement_authorized",
        )
    ):
        raise DurableRuntimeError("identity_flag_mutated")
    return binding


def _entry_hash(previous_hash: str, state_version: int, payment_tx_id: str, event: str) -> str:
    body = {
        "event": event,
        "payment_tx_id": payment_tx_id,
        "previous_hash": previous_hash,
        "state_version": state_version,
    }
    encoded = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _mode_is_private(path: Path, *, directory: bool) -> bool:
    mode = path.stat().st_mode
    if mode & 0o077:
        return False
    return path.is_dir() if directory else path.is_file()


def _require_private(path: Path, *, directory: bool) -> None:
    if not path.exists() or not _mode_is_private(path, directory=directory):
        raise DurableRuntimeError("permissions_invalid")


def _walk_bounded(node: Any, depth: int, counter: list[int]) -> None:
    counter[0] += 1
    if depth > MAX_JSON_DEPTH or counter[0] > MAX_JSON_NODES:
        raise DurableRuntimeError("oversized_body")
    if isinstance(node, dict):
        if len(node) > MAX_JSON_NODES:
            raise DurableRuntimeError("oversized_body")
        for value in node.values():
            _walk_bounded(value, depth + 1, counter)
    elif isinstance(node, list):
        if len(node) > MAX_JSON_NODES:
            raise DurableRuntimeError("oversized_body")
        for item in node:
            _walk_bounded(item, depth + 1, counter)


def _connect(path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(path, timeout=5, isolation_level=None, check_same_thread=False)
    connection.execute("PRAGMA foreign_keys=ON")
    connection.execute("PRAGMA synchronous=FULL")
    return connection


class DurableStore:
    def __init__(self, state_dir: str | Path, *, context_digest: str | None = None,
                 beta_balances: Mapping[str, int] | None = None) -> None:
        if context_digest is not None and (len(context_digest) != 64 or any(c not in "0123456789abcdef" for c in context_digest)):
            raise DurableRuntimeError("context_invalid")
        self.context_digest = context_digest
        self.beta_balances = dict(beta_balances) if beta_balances is not None else None
        if self.beta_balances is not None and context_digest is None:
            raise DurableRuntimeError("context_invalid")
        self.state_dir = Path(state_dir)
        self.db_path = self.state_dir / DB_NAME
        self.marker_path = self.state_dir / MARKER_NAME
        self.lineage_path = self.state_dir / LINEAGE_NAME
        self.connection: sqlite3.Connection | None = None
        self.restart_generation = 0
        self.reopened = False

    def open(self, *, beta_initialize: bool = False) -> None:
        if self.state_dir.exists() and not self.state_dir.is_dir():
            raise DurableRuntimeError("missing_state")
        fresh = not self.db_path.exists() and not self.marker_path.exists() and not self.lineage_path.exists()
        if self.beta_balances is not None and fresh != beta_initialize:
            raise DurableRuntimeError("beta_state_missing_or_initialized")
        self.state_dir.mkdir(parents=True, exist_ok=True)
        if fresh:
            os.chmod(self.state_dir, PRIVATE_DIRECTORY_MODE)
        _require_private(self.state_dir, directory=True)
        marker = self.marker_path.exists()
        database = self.db_path.exists()
        lineage = self.lineage_path.exists()
        expected_marker = RUNTIME_PROFILE + "\n" + (self.context_digest + "\n" if self.context_digest else "")
        if not fresh and self.context_digest is not None:
            if not marker or self.marker_path.read_text(encoding="utf-8") != expected_marker:
                raise DurableRuntimeError("context_mismatch")
        if fresh:
            pass
        elif marker and not database:
            raise DurableRuntimeError("missing_state")
        elif not (marker and database and lineage):
            raise DurableRuntimeError("corrupt_state")
        elif self.db_path.stat().st_size < 16:
            raise DurableRuntimeError("corrupt_state")
        else:
            _require_private(self.db_path, directory=False)
            _require_private(self.lineage_path, directory=False)
        try:
            self.connection = _connect(self.db_path)
            if fresh:
                self._create()
                os.chmod(self.db_path, PRIVATE_FILE_MODE)
                _require_private(self.db_path, directory=False)
                self.marker_path.write_text(expected_marker, encoding="utf-8")
                os.chmod(self.marker_path, PRIVATE_FILE_MODE)
                self._write_lineage(0, GENESIS_AUDIT_HASH)
                self.restart_generation = 1
                self.reopened = False
            else:
                self._require_schema()
                audit_head = self._verify_audit_chain()
                self._require_lineage(audit_head)
                if self.beta_balances is not None:
                    self._require_beta_state()
                self.restart_generation = self._bump_generation()
                self.reopened = True
        except DurableRuntimeError:
            self.close()
            raise
        except sqlite3.Error as exc:
            self.close()
            raise DurableRuntimeError("corrupt_state") from exc

    def read_closed_beta_delivery(self, payment: Mapping[str, Any]) -> bytes:
        """Read an operator-selected closed store copy. Never invoke startup/repair."""
        if self.beta_balances is None or self.connection is not None:
            raise DurableRuntimeError("beta_recovery_store_invalid")
        sidecars = [Path(str(self.db_path) + ext) for ext in ("-wal", "-shm", "-journal")]
        running = self.state_dir.with_name(self.state_dir.name + ".running")
        if any(os.path.lexists(path) for path in [running, *sidecars]):
            raise DurableRuntimeError("beta_recovery_store_open")
        for path, limit in ((self.db_path, 8 << 20), (self.marker_path, 256), (self.lineage_path, 128)):
            if path.is_symlink() or not path.is_file() or not 0 < path.stat().st_size <= limit:
                raise DurableRuntimeError("beta_recovery_store_invalid")
        if self.marker_path.read_text() != f"{RUNTIME_PROFILE}\n{self.context_digest}\n":
            raise DurableRuntimeError("context_mismatch")
        try:
            uri = self.db_path.resolve().as_uri() + "?mode=ro&immutable=1"
            self.connection = sqlite3.connect(uri, uri=True)
            self.connection.execute("PRAGMA trusted_schema=OFF")
            self.connection.execute("PRAGMA query_only=ON")
            self._require_schema()
            self._require_beta_state()
            version, = self.connection.execute("SELECT state_version FROM meta WHERE id=1").fetchone()
            if self._read_lineage() != (version, self._verify_audit_chain()):
                raise DurableRuntimeError("stale_state")
            row = self.connection.execute(
                """SELECT a.body FROM beta_artifacts a JOIN accepted_payments p USING(payment_tx_id)
                   WHERE p.payment_tx_id=? AND p.sender=? AND p.receiver=? AND p.amount=?
                   AND p.service_executed=1 AND NOT EXISTS (
                       SELECT 1 FROM audit WHERE payment_tx_id=p.payment_tx_id
                       AND state_version<>p.state_version)""",
                (payment["id"], payment["sender"], payment["receiver"], payment["amount"]),
            ).fetchone()
            if row is None or not isinstance(row[0], bytes):
                raise DurableRuntimeError("beta_delivery_missing")
            return row[0]
        except (sqlite3.Error, KeyError, TypeError, ValueError) as exc:
            raise DurableRuntimeError("beta_recovery_store_invalid") from exc
        finally:
            self.close()

    def close(self) -> None:
        if self.connection is not None:
            self.connection.close()
            self.connection = None

    def _require(self) -> sqlite3.Connection:
        if self.connection is None:
            raise DurableRuntimeError("missing_state")
        return self.connection

    def _create(self) -> None:
        connection = self._require()
        statements = (
            """
            CREATE TABLE meta (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                state_version INTEGER NOT NULL CHECK (state_version >= 0),
                restart_generation INTEGER NOT NULL CHECK (restart_generation >= 1),
                opening_seeded INTEGER NOT NULL CHECK (opening_seeded IN (0, 1)),
                timestamp_high_water INTEGER NOT NULL CHECK (timestamp_high_water >= 0)
            )
            """,
            """
            CREATE TABLE balances (
                identity TEXT PRIMARY KEY,
                amount INTEGER NOT NULL CHECK (amount >= 0)
            )
            """,
            """
            CREATE TABLE accepted_payments (
                payment_tx_id TEXT PRIMARY KEY,
                sender TEXT NOT NULL,
                receiver TEXT NOT NULL,
                amount INTEGER NOT NULL,
                state_version INTEGER NOT NULL,
                receipt_id TEXT,
                service_executed INTEGER NOT NULL CHECK (service_executed IN (0, 1))
            )
            """,
            """
            CREATE TABLE audit (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                state_version INTEGER NOT NULL,
                payment_tx_id TEXT NOT NULL,
                event TEXT NOT NULL,
                previous_hash TEXT NOT NULL,
                entry_hash TEXT NOT NULL
            )
            """,
            """
            CREATE TRIGGER meta_no_rollback
            BEFORE UPDATE ON meta
            WHEN NEW.state_version < OLD.state_version
              OR NEW.restart_generation < OLD.restart_generation
              OR NEW.timestamp_high_water < OLD.timestamp_high_water
            BEGIN
                SELECT RAISE(ABORT, 'state_rollback');
            END
            """,
            """
            INSERT INTO meta(id, state_version, restart_generation, opening_seeded, timestamp_high_water)
            VALUES (1, 0, 1, 0, 0)
            """,
        )
        connection.execute("BEGIN IMMEDIATE")
        try:
            for statement in statements:
                connection.execute(statement)
            if self.beta_balances is not None:
                connection.execute(
                    """CREATE TABLE beta_artifacts (
                    payment_tx_id TEXT PRIMARY KEY REFERENCES accepted_payments(payment_tx_id),
                    body BLOB NOT NULL CHECK(length(body) BETWEEN 1 AND 65536))"""
                )
                connection.executemany("INSERT INTO balances VALUES(?, ?)", self.beta_balances.items())
                connection.execute("UPDATE meta SET opening_seeded=1 WHERE id=1")
            connection.execute("COMMIT")
        except sqlite3.Error:
            connection.execute("ROLLBACK")
            raise

    def _require_beta_state(self) -> None:
        snapshot = self.snapshot()
        accepted = snapshot["accepted"]
        balance = dict(self.beta_balances)
        connection = self._require()
        artifacts = dict(connection.execute("SELECT payment_tx_id, body FROM beta_artifacts"))
        events = connection.execute("SELECT payment_tx_id, event FROM audit ORDER BY id").fetchall()
        expected_events = []
        if (not snapshot["opening_seeded"] or snapshot["state_version"] != len(accepted)
                or set(artifacts) != set(accepted)):
            raise DurableRuntimeError("beta_reconciliation_required")
        for version, (tx_id, payment) in enumerate(sorted(accepted.items(), key=lambda item: item[1]["state_version"]), 1):
            expected_events.extend(((tx_id, "payment_committed"),
                                    (tx_id, "receipt_linked:" + hashlib.sha256(artifacts[tx_id]).hexdigest())))
            sender, receiver = payment["sender"], payment["receiver"]
            payload = _read_json(artifacts[tx_id])
            result, receipt = payload.get("service_result"), payload.get("receipt")
            if (payment["state_version"] != version or not payment["service_executed"] or payment["amount"] != PRICE_L28
                    or sender == receiver or sender not in balance or receiver not in balance
                    or not isinstance(receipt, dict) or not isinstance(result, dict)
                    or receipt.get("receipt_id") != payment["receipt_id"]
                    or receipt.get("payment_tx_id") != tx_id or result.get("payment_tx_id") != tx_id):
                raise DurableRuntimeError("beta_reconciliation_required")
            balance[sender] -= PRICE_L28
            balance[receiver] += PRICE_L28
        if events != expected_events or snapshot["balances"] != balance or any(value < 0 for value in balance.values()):
            raise DurableRuntimeError("beta_reconciliation_required")

    def _require_schema(self) -> None:
        connection = self._require()
        tables = {
            row[0]
            for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        if not {"meta", "balances", "accepted_payments", "audit"}.issubset(tables):
            raise DurableRuntimeError("corrupt_state")
        columns = {
            row[1]
            for row in connection.execute("PRAGMA table_info(meta)")
        }
        audit_columns = {row[1] for row in connection.execute("PRAGMA table_info(audit)")}
        if "timestamp_high_water" not in columns or not {"previous_hash", "entry_hash"}.issubset(audit_columns):
            raise DurableRuntimeError("corrupt_state")
        row = connection.execute(
            "SELECT state_version, restart_generation, opening_seeded, timestamp_high_water FROM meta WHERE id=1"
        ).fetchone()
        integrity = connection.execute("PRAGMA integrity_check").fetchone()
        if (
            row is None
            or row[0] < 0
            or row[1] < 1
            or row[2] not in (0, 1)
            or row[3] < 0
            or integrity is None
            or integrity[0] != "ok"
        ):
            raise DurableRuntimeError("corrupt_state")

    def _bump_generation(self) -> int:
        connection = self._require()
        connection.execute("BEGIN IMMEDIATE")
        try:
            current = connection.execute("SELECT restart_generation FROM meta WHERE id=1").fetchone()
            if current is None:
                raise DurableRuntimeError("missing_state")
            updated = int(current[0]) + 1
            cursor = connection.execute(
                "UPDATE meta SET restart_generation=? WHERE id=1 AND restart_generation=?",
                (updated, current[0]),
            )
            if cursor.rowcount != 1:
                raise DurableRuntimeError("corrupt_state")
            connection.execute("COMMIT")
        except sqlite3.Error as exc:
            connection.execute("ROLLBACK")
            raise DurableRuntimeError("corrupt_state") from exc
        return updated

    def snapshot(self) -> dict[str, Any]:
        connection = self._require()
        meta = connection.execute(
            "SELECT state_version, restart_generation, opening_seeded, timestamp_high_water FROM meta WHERE id=1"
        ).fetchone()
        if meta is None:
            raise DurableRuntimeError("missing_state")
        balances = {
            identity: int(amount)
            for identity, amount in connection.execute("SELECT identity, amount FROM balances")
        }
        accepted = {
            tx_id: {
                "sender": sender,
                "receiver": receiver,
                "amount": int(amount),
                "state_version": int(version),
                "service_executed": bool(executed),
                "receipt_id": receipt_id,
            }
            for tx_id, sender, receiver, amount, version, receipt_id, executed in connection.execute(
                """
                SELECT payment_tx_id, sender, receiver, amount, state_version, receipt_id, service_executed
                FROM accepted_payments
                """
            )
        }
        return {
            "state_version": int(meta[0]),
            "restart_generation": int(meta[1]),
            "opening_seeded": bool(meta[2]),
            "timestamp_high_water": int(meta[3]),
            "balances": balances,
            "accepted": accepted,
        }

    def commit_payment(
        self,
        *,
        sender: str,
        receiver: str,
        amount: int,
        payment_tx_id: str,
        balances_after: Mapping[str, int],
        expected_version: int,
        timestamp: int,
    ) -> int:
        connection = self._require()
        connection.execute("BEGIN IMMEDIATE")
        try:
            meta = connection.execute(
                "SELECT state_version, opening_seeded, timestamp_high_water FROM meta WHERE id=1"
            ).fetchone()
            if meta is None or int(meta[0]) != expected_version or int(meta[0]) < 0:
                raise DurableRuntimeError("missing_state")
            if type(timestamp) is not int or timestamp < int(meta[2]):
                raise DurableRuntimeError("clock_rollback")
            if connection.execute(
                "SELECT 1 FROM accepted_payments WHERE payment_tx_id=?",
                (payment_tx_id,),
            ).fetchone():
                raise DurableRuntimeError("replay")
            next_version = int(meta[0]) + 1
            cursor = connection.execute(
                """
                UPDATE meta
                SET state_version=?, opening_seeded=1, timestamp_high_water=?
                WHERE id=1 AND state_version=? AND timestamp_high_water<=?
                """,
                (next_version, timestamp, expected_version, timestamp),
            )
            if cursor.rowcount != 1:
                raise DurableRuntimeError("corrupt_state")
            for identity, balance in balances_after.items():
                if type(balance) is not int or balance < 0:
                    raise DurableRuntimeError("corrupt_state")
                connection.execute(
                    """
                    INSERT INTO balances(identity, amount) VALUES(?, ?)
                    ON CONFLICT(identity) DO UPDATE SET amount=excluded.amount
                    """,
                    (identity, balance),
                )
            connection.execute(
                """
                INSERT INTO accepted_payments(
                    payment_tx_id, sender, receiver, amount, state_version, receipt_id, service_executed
                ) VALUES(?, ?, ?, ?, ?, NULL, 0)
                """,
                (payment_tx_id, sender, receiver, amount, next_version),
            )
            self._append_audit(next_version, payment_tx_id, "payment_committed")
            connection.execute("COMMIT")
        except DurableRuntimeError:
            connection.execute("ROLLBACK")
            raise
        except sqlite3.Error as exc:
            connection.execute("ROLLBACK")
            raise DurableRuntimeError("corrupt_state") from exc
        self._sync_lineage()
        return next_version

    def mark_executed(self, payment_tx_id: str, receipt_id: str, *, artifact: bytes | None = None) -> None:
        connection = self._require()
        connection.execute("BEGIN IMMEDIATE")
        try:
            cursor = connection.execute(
                """
                UPDATE accepted_payments
                SET service_executed=1, receipt_id=?
                WHERE payment_tx_id=? AND service_executed=0 AND receipt_id IS NULL
                """,
                (receipt_id, payment_tx_id),
            )
            if cursor.rowcount != 1:
                raise DurableRuntimeError("replay")
            version = connection.execute("SELECT state_version FROM meta WHERE id=1").fetchone()
            if version is None:
                raise DurableRuntimeError("missing_state")
            event = "receipt_linked"
            if self.beta_balances is not None:
                if not isinstance(artifact, bytes):
                    raise DurableRuntimeError("beta_artifact_missing")
                connection.execute("INSERT INTO beta_artifacts VALUES(?, ?)", (payment_tx_id, artifact))
                event += ":" + hashlib.sha256(artifact).hexdigest()
            self._append_audit(int(version[0]), payment_tx_id, event)
            connection.execute("COMMIT")
        except DurableRuntimeError:
            connection.execute("ROLLBACK")
            raise
        except sqlite3.Error as exc:
            connection.execute("ROLLBACK")
            raise DurableRuntimeError("corrupt_state") from exc
        self._sync_lineage()

    def _append_audit(self, state_version: int, payment_tx_id: str, event: str) -> None:
        connection = self._require()
        previous = connection.execute("SELECT entry_hash FROM audit ORDER BY id DESC LIMIT 1").fetchone()
        previous_hash = previous[0] if previous else GENESIS_AUDIT_HASH
        entry_hash = _entry_hash(previous_hash, state_version, payment_tx_id, event)
        connection.execute(
            """
            INSERT INTO audit(state_version, payment_tx_id, event, previous_hash, entry_hash)
            VALUES(?, ?, ?, ?, ?)
            """,
            (state_version, payment_tx_id, event, previous_hash, entry_hash),
        )

    def _verify_audit_chain(self) -> str:
        connection = self._require()
        previous = GENESIS_AUDIT_HASH
        for state_version, payment_tx_id, event, previous_hash, entry_hash in connection.execute(
            "SELECT state_version, payment_tx_id, event, previous_hash, entry_hash FROM audit ORDER BY id"
        ):
            if previous_hash != previous or entry_hash != _entry_hash(previous, int(state_version), payment_tx_id, event):
                raise DurableRuntimeError("corrupt_state")
            previous = entry_hash
        version = connection.execute("SELECT state_version FROM meta WHERE id=1").fetchone()
        if version is None:
            raise DurableRuntimeError("missing_state")
        if int(version[0]) == 0 and previous != GENESIS_AUDIT_HASH:
            raise DurableRuntimeError("corrupt_state")
        if int(version[0]) > 0 and previous == GENESIS_AUDIT_HASH:
            raise DurableRuntimeError("corrupt_state")
        return previous

    def _read_lineage(self) -> tuple[int, str]:
        try:
            text = self.lineage_path.read_text(encoding="utf-8")
        except OSError as exc:
            raise DurableRuntimeError("corrupt_state") from exc
        parts = text.split("\n")
        if len(parts) != 3 or parts[2] != "" or not parts[1]:
            raise DurableRuntimeError("corrupt_state")
        try:
            version = int(parts[0])
        except ValueError as exc:
            raise DurableRuntimeError("corrupt_state") from exc
        if version < 0 or len(parts[1]) != 64:
            raise DurableRuntimeError("corrupt_state")
        return version, parts[1]

    def _require_lineage(self, audit_head: str) -> None:
        lineage_version, lineage_head = self._read_lineage()
        db_version = int(self._require().execute("SELECT state_version FROM meta WHERE id=1").fetchone()[0])
        if lineage_version == db_version:
            if lineage_head != audit_head:
                raise DurableRuntimeError("corrupt_state")
            return
        if lineage_version < db_version and audit_head:
            self._write_lineage(db_version, audit_head)
            return
        raise DurableRuntimeError("stale_state")

    def _write_lineage(self, version: int, audit_head: str) -> None:
        temporary = self.state_dir / f".{LINEAGE_NAME}.tmp"
        temporary.write_text(f"{version}\n{audit_head}\n", encoding="utf-8")
        os.chmod(temporary, PRIVATE_FILE_MODE)
        os.replace(temporary, self.lineage_path)
        os.chmod(self.lineage_path, PRIVATE_FILE_MODE)

    def _sync_lineage(self) -> None:
        version = self._require().execute("SELECT state_version FROM meta WHERE id=1").fetchone()
        if version is None:
            raise DurableRuntimeError("missing_state")
        self._write_lineage(int(version[0]), self._verify_audit_chain())


def _ledger_from_snapshot(snapshot: Mapping[str, Any], sender: str, receiver: str) -> tuple[Any, dict[str, int], bool]:
    directory = tempfile.TemporaryDirectory(prefix="l28-production-entry-ledger-")
    ledger = _open_ledger(directory.name)
    opening = not snapshot["opening_seeded"]
    balances = dict(snapshot["balances"])
    if opening:
        if balances or snapshot["accepted"] or snapshot["state_version"] != 0:
            directory.cleanup()
            raise DurableRuntimeError("missing_state")
        balances = {sender: ALICE_INITIAL_BALANCE, receiver: BOB_INITIAL_BALANCE}
    else:
        balances.setdefault(sender, 0)
        balances.setdefault(receiver, 0)
    for identity, amount in balances.items():
        ledger.balances[identity] = amount
    ledger._seen_tx_ids.update(snapshot["accepted"])
    ledger._production_entry_directory = directory
    return ledger, balances, opening


def _evidence(
    *,
    snapshot: Mapping[str, Any],
    payment_tx_id: str,
    canonical_validation: str,
    payment_applied: bool,
    replay_rejected: bool,
    sender: str,
    receiver: str,
    sender_before: int,
    sender_after: int,
    receiver_before: int,
    receiver_after: int,
    service_executed: bool,
    result_verified: bool,
    receipt_verified: bool,
    reopened: bool,
) -> dict[str, Any]:
    return {
        "runtime_profile": RUNTIME_PROFILE,
        "network_id": NETWORK_ID,
        "state_version": snapshot["state_version"],
        "payment_tx_id": payment_tx_id,
        "canonical_validation": canonical_validation,
        "payment_applied": payment_applied,
        "replay_rejected": replay_rejected,
        "requester_balance_before": sender_before,
        "requester_balance_after": sender_after,
        "provider_balance_before": receiver_before,
        "provider_balance_after": receiver_after,
        "service_executed": service_executed,
        "result_verified": result_verified,
        "receipt_verified": receipt_verified,
        "restart_generation": snapshot["restart_generation"],
        "durable_state_reopened": reopened,
        "canonical_history_touched": False,
        "production_keys_used": False,
        "production_signing": False,
        "canonical_broadcast_used": False,
        "production_settlement": False,
        "sender": sender,
        "receiver": receiver,
        "durable_balances": {identity: int(amount) for identity, amount in snapshot["balances"].items()},
    }


class DurableProvider:
    def __init__(self, state_dir: str | Path, external_signer: Any | None = None, *,
                 service_id: str = SERVICE_ID, context_digest: str | None = None,
                 beta_key: Ed25519PrivateKey | None = None,
                 beta_balances: Mapping[str, int] | None = None, beta_initialize: bool = False) -> None:
        if service_id not in SERVICE_IDS or (external_signer is not None and service_id != SERVICE_ID):
            raise DurableRuntimeError("service_invalid")
        self.service_id = service_id
        production_entry_binding()
        if (beta_key is None) != (beta_balances is None) or (beta_key is not None and external_signer is not None):
            raise DurableRuntimeError("context_invalid")
        self.store = DurableStore(state_dir, context_digest=context_digest, beta_balances=beta_balances)
        self.store.open(beta_initialize=beta_initialize)
        self._external = external_signer
        if external_signer is None:
            self._key = beta_key if beta_key is not None else Ed25519PrivateKey.generate()
            self.public_key = _public_key_hex(self._key)
            self.identity = public_identity(self.public_key)
        else:
            self._key = None
            self.public_key = external_signer.public_key
            self.identity = external_signer.identity
            if public_identity(self.public_key) != self.identity:
                raise DurableRuntimeError("identity_mismatch")
        self._lock = threading.Lock()
        self.fatal = False

    def close(self) -> None:
        self._key = None
        self.store.close()

    def hello(self) -> dict[str, str]:
        return {"provider_identity": self.identity, "provider_public_key": self.public_key}

    def quote_for(self, request: Mapping[str, Any]) -> dict[str, Any]:
        verified = verify_service_request(request, service_id=self.service_id)
        if verified["provider_identity"] != self.identity:
            raise DurableRuntimeError("wrong_provider_identity")
        if self._external is None:
            quote = build_service_quote(self._key, request=request, created_at=quote_time_seconds())
        else:
            quote = self._external.sign("service_quote", {"request": request})
        if quote["amount"] != PRICE_L28:
            raise DurableRuntimeError("wrong_amount")
        return quote

    def handle_payment(self, package: Mapping[str, Any], *, fault: str | None = None) -> dict[str, Any]:
        with self._lock:
            if self.fatal:
                raise DurableRuntimeError("missing_state")
            try:
                return self._handle_locked(package, fault=fault)
            except DurableRuntimeError as exc:
                if exc.code in {"corrupt_state", "interrupted_after_commit"}:
                    self.fatal = True
                raise

    def _handle_locked(self, package: Mapping[str, Any], *, fault: str | None) -> dict[str, Any]:
        required = ("payment_authorization", "payment_tx", "quote", "request")
        if not isinstance(package, dict) or tuple(sorted(package)) != required:
            raise DurableRuntimeError("unexpected_field")
        payment_tx = package["payment_tx"]
        if not isinstance(payment_tx, dict) or not isinstance(payment_tx.get("id"), str):
            raise DurableRuntimeError("malformed_json")
        if not isinstance(package["request"], dict) or not isinstance(package["quote"], dict):
            raise DurableRuntimeError("malformed_json")
        if not isinstance(package["payment_authorization"], dict):
            raise DurableRuntimeError("malformed_json")
        sender = str(payment_tx.get("sender", ""))
        receiver = str(payment_tx.get("receiver", ""))
        snapshot = self.store.snapshot()
        known = payment_tx["id"] in snapshot["accepted"]
        ledger, seeded, _opening = _ledger_from_snapshot(snapshot, sender, receiver)
        try:
            canonical_ok, payment_tx_id, canonical_reason = classify_transfer(ledger, payment_tx)
            if known:
                if canonical_ok or canonical_reason != "replay" or payment_tx_id != payment_tx["id"]:
                    raise DurableRuntimeError("replay_not_rejected")
                record = snapshot["accepted"][payment_tx_id]
                sender_balance = int(snapshot["balances"].get(record["sender"], 0))
                receiver_balance = int(snapshot["balances"].get(record["receiver"], 0))
                return {
                    "ok": False,
                    "error": "replay",
                    "evidence": _evidence(
                        snapshot=snapshot,
                        payment_tx_id=payment_tx_id,
                        canonical_validation="replay",
                        payment_applied=False,
                        replay_rejected=True,
                        sender=record["sender"],
                        receiver=record["receiver"],
                        sender_before=sender_balance,
                        sender_after=sender_balance,
                        receiver_before=receiver_balance,
                        receiver_after=receiver_balance,
                        service_executed=False,
                        result_verified=False,
                        receipt_verified=False,
                        reopened=self.store.reopened,
                    ),
                }
            if not canonical_ok or canonical_reason != "ok":
                raise DurableRuntimeError(canonical_reason or "canonical_validation_failed")
            # Opt-in services must retain the current provider/service authority.
            # Known payments above remain replay-only after keyless restart.
            if self.service_id != SERVICE_ID:
                verified = verify_service_request(package["request"], service_id=self.service_id)
                if verified["provider_identity"] != self.identity:
                    raise DurableRuntimeError("wrong_provider_identity")
            if payment_tx.get("amount") != PRICE_L28:
                raise DurableRuntimeError("wrong_amount")
            if type(payment_tx.get("timestamp")) is not int or payment_tx["timestamp"] < snapshot["timestamp_high_water"]:
                raise DurableRuntimeError("clock_rollback")
            verify_payment_intent_binding(
                request=package["request"],
                quote=package["quote"],
                payment_tx=payment_tx,
                payment_authorization=package["payment_authorization"],
            )
            if fault == "before_commit":
                raise DurableRuntimeError("interrupted_before_commit")
            if not asyncio.run(apply_transfer(ledger, payment_tx)):
                raise DurableRuntimeError("payment_apply_failed")
            if ledger.issued_supply != 0 or ledger.mint_height != 0:
                raise DurableRuntimeError("canonical_history_touched")
            sender_after = ledger.get_balance(sender)
            receiver_after = ledger.get_balance(receiver)
            balances_after = dict(seeded)
            balances_after[sender] = sender_after
            balances_after[receiver] = receiver_after
            version = self.store.commit_payment(
                sender=sender,
                receiver=receiver,
                amount=PRICE_L28,
                payment_tx_id=payment_tx_id,
                balances_after=balances_after,
                expected_version=snapshot["state_version"],
                timestamp=payment_tx["timestamp"],
            )
            if fault == "after_commit":
                raise DurableRuntimeError("interrupted_after_commit")
            if self.service_id == SERVICE_ID:
                output = _perform_paid_service(package["request"]["input"]["text"], payment_verified=True)
            else:
                output = _perform_paid_service(package["request"]["input"]["text"], payment_verified=True, service_id=self.service_id)
            if self._external is None:
                service_result = build_service_result(
                    self._key,
                    request=package["request"],
                    quote=package["quote"],
                    payment_tx_id=payment_tx_id,
                    output=output,
                )
                receipt = build_service_receipt(
                    self._key,
                    request=package["request"],
                    quote=package["quote"],
                    service_result=service_result,
                    payment_tx_id=payment_tx_id,
                )
            else:
                service_result = self._external.sign(
                    "service_result",
                    {
                        "request": package["request"],
                        "quote": package["quote"],
                        "payment_tx_id": payment_tx_id,
                        "output": output,
                    },
                )
                receipt = self._external.sign(
                    "service_receipt",
                    {
                        "request": package["request"],
                        "quote": package["quote"],
                        "service_result": service_result,
                        "payment_tx_id": payment_tx_id,
                    },
                )
            verify_service_result(
                service_result,
                request=package["request"],
                quote=package["quote"],
                payment_tx_id=payment_tx_id,
            )
            verify_service_receipt(
                receipt,
                request=package["request"],
                quote=package["quote"],
                service_result=service_result,
                payment_tx_id=payment_tx_id,
            )
            if self.store.beta_balances is None:
                self.store.mark_executed(payment_tx_id, str(receipt["receipt_id"]))
            else:
                artifact = json.dumps({"service_result": service_result, "receipt": receipt},
                                      ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
                self.store.mark_executed(payment_tx_id, str(receipt["receipt_id"]), artifact=artifact)
        finally:
            directory = getattr(ledger, "_production_entry_directory", None)
            if directory is not None:
                directory.cleanup()
        committed = self.store.snapshot()
        return {
            "ok": True,
            "service_result": service_result,
            "receipt": receipt,
            "evidence": _evidence(
                snapshot=committed,
                payment_tx_id=payment_tx_id,
                canonical_validation="PASS",
                payment_applied=True,
                replay_rejected=False,
                sender=sender,
                receiver=receiver,
                sender_before=seeded[sender],
                sender_after=sender_after,
                receiver_before=seeded[receiver],
                receiver_after=receiver_after,
                service_executed=True,
                result_verified=True,
                receipt_verified=True,
                reopened=self.store.reopened,
            ),
        }


def _json_bytes(payload: Mapping[str, Any]) -> bytes:
    return json.dumps(payload, sort_keys=False, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")


def _read_json(body: bytes) -> dict[str, Any]:
    if len(body) > MAX_BODY_BYTES:
        raise DurableRuntimeError("oversized_body")
    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise DurableRuntimeError("malformed_json") from exc
    if not isinstance(payload, dict):
        raise DurableRuntimeError("malformed_json")
    _walk_bounded(payload, 1, [0])
    return payload


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server: "_Server"

    def log_message(self, _format: str, *_args: Any) -> None:
        return

    def _error(self, code: str, status: int = 400) -> None:
        body = json.dumps({"ok": False, "error": code}, sort_keys=True, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)

    def _ok(self, payload: Mapping[str, Any], status: int = 200) -> None:
        body = _json_bytes(payload)
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)

    def _body(self) -> bytes:
        raw_length = self.headers.get("Content-Length")
        try:
            length = int(raw_length) if raw_length is not None else -1
        except ValueError:
            length = -1
        if length < 0 or length > MAX_BODY_BYTES:
            raise DurableRuntimeError("oversized_body")
        body = self.rfile.read(length)
        if len(body) != length:
            raise DurableRuntimeError("truncated_body")
        return body

    def do_GET(self) -> None:
        if self.path == HELLO_PATH:
            self._ok(self.server.provider.hello())
            return
        if self.path == SHUTDOWN_PATH:
            self._ok({"ok": True, "shutdown": True})
            threading.Thread(target=self.server.shutdown, daemon=True).start()
            return
        self._error("path_not_found", 404)

    def do_POST(self) -> None:
        try:
            body = self._body()
            payload = _read_json(body)
            if self.path == REQUEST_PATH:
                self._ok(self.server.provider.quote_for(payload))
                return
            if self.path == PAYMENT_PATH:
                result = self.server.provider.handle_payment(payload)
                self._ok(result, 200 if result.get("ok") else 409)
                return
            self._error("path_not_found", 404)
        except (DurableRuntimeError, ServiceDemoError) as exc:
            self._error(getattr(exc, "code", "request_rejected"))


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False

    def __init__(self, provider: DurableProvider, port: int) -> None:
        if type(port) is not int or not 0 <= port <= 65535:
            raise DurableRuntimeError("invalid_port")
        self.provider = provider
        super().__init__((LOOPBACK_HOST, port), _Handler)
        if self.server_address[0] != LOOPBACK_HOST:
            self.server_close()
            raise DurableRuntimeError("localhost_request_path")


def start_provider(state_dir: str | Path, port: int = 0) -> tuple[_Server, threading.Thread, DurableProvider]:
    provider = DurableProvider(state_dir)
    server = _Server(provider, port)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    return server, thread, provider


def stop_provider(server: _Server, thread: threading.Thread) -> None:
    server.shutdown()
    thread.join(timeout=2)
    server.server_close()
    server.provider.close()


def _exchange(port: int, method: str, path: str, body: bytes | None = None) -> dict[str, Any]:
    connection = http.client.HTTPConnection(LOOPBACK_HOST, port, timeout=REQUEST_TIMEOUT_SECONDS)
    try:
        connection.request(
            method,
            path,
            body=body,
            headers={"Content-Type": "application/json", "Content-Length": str(len(body or b""))},
        )
        if connection.sock is not None and connection.sock.getpeername()[0] != LOOPBACK_HOST:
            raise DurableRuntimeError("localhost_request_path")
        response = connection.getresponse()
        payload = response.read(MAX_BODY_BYTES + 1)
    finally:
        connection.close()
    if len(payload) > MAX_BODY_BYTES:
        raise DurableRuntimeError("oversized_body")
    parsed = _read_json(payload)
    parsed["_status"] = response.status
    return parsed


def _purchase(port: int, payer: Ed25519PrivateKey, input_text: str, nonce: int) -> dict[str, Any]:
    hello = _exchange(port, "GET", HELLO_PATH)
    hello.pop("_status", None)
    request = build_service_request(payer, provider_identity=hello["provider_identity"], input_text=input_text)
    quote = _exchange(port, "POST", REQUEST_PATH, _json_bytes(request))
    quote.pop("_status", None)
    verify_service_quote(quote, request=request)
    if quote.get("amount") != PRICE_L28:
        raise DurableRuntimeError("wrong_amount")
    payment_tx = build_signed_transfer(
        payer,
        receiver=hello["provider_identity"],
        amount=PRICE_L28,
        timestamp=DEMO_TIMESTAMP,
        nonce=nonce,
    )
    authorization = build_payment_authorization(payer, request=request, quote=quote, payment_tx=payment_tx)
    package = {
        "request": request,
        "quote": quote,
        "payment_tx": payment_tx,
        "payment_authorization": authorization,
    }
    result = _exchange(port, "POST", PAYMENT_PATH, _json_bytes(package))
    if result.get("ok") is True:
        if result.get("_status") != 200:
            raise DurableRuntimeError("payment_apply_failed")
        verify_service_result(result["service_result"], request=request, quote=quote, payment_tx_id=payment_tx["id"])
        verify_service_receipt(
            result["receipt"],
            request=request,
            quote=quote,
            service_result=result["service_result"],
            payment_tx_id=payment_tx["id"],
        )
        if result["service_result"]["output"] != structured_text_analysis(input_text):
            raise DurableRuntimeError("tampered_result")
    result["payment_package"] = package
    return result


def _spawn_provider(state_dir: Path) -> tuple[subprocess.Popen[str], int]:
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "coin.durable_restart_safe_service_demo",
            "--role",
            "provider",
            "--state-dir",
            str(state_dir),
            "--port",
            "0",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        cwd=str(Path(__file__).resolve().parents[1]),
    )
    assert process.stdout is not None
    line = process.stdout.readline()
    ready = json.loads(line)
    if ready.get("coordination") != "provider_ready" or ready.get("host") != LOOPBACK_HOST:
        process.kill()
        raise DurableRuntimeError("provider_start_failed")
    return process, int(ready["port"])


def _stop_process(process: subprocess.Popen[str], port: int) -> None:
    try:
        _exchange(port, "GET", SHUTDOWN_PATH)
    except (DurableRuntimeError, OSError, json.JSONDecodeError):
        process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


def execute_durable_restart_sequence(state_dir: str | Path, input_text: str) -> dict[str, Any]:
    directory = Path(state_dir)
    payer = Ed25519PrivateKey.generate()
    first_process, first_port = _spawn_provider(directory)
    try:
        first = _purchase(first_port, payer, input_text, 100)
    finally:
        _stop_process(first_process, first_port)
    if first.get("ok") is not True:
        raise DurableRuntimeError(str(first.get("error", "payment_apply_failed")))
    package = first.pop("payment_package")
    time.sleep(0.05)
    second_process, second_port = _spawn_provider(directory)
    try:
        replay = _exchange(second_port, "POST", PAYMENT_PATH, _json_bytes(package))
        if replay.get("_status") != 409 or replay.get("ok") is not False or replay.get("error") != "replay":
            raise DurableRuntimeError("replay_not_rejected")
        fresh = _purchase(second_port, payer, input_text, 101)
    finally:
        _stop_process(second_process, second_port)
    if fresh.get("ok") is not True:
        raise DurableRuntimeError(str(fresh.get("error", "payment_apply_failed")))
    fresh.pop("payment_package", None)
    if first["evidence"]["payment_tx_id"] == fresh["evidence"]["payment_tx_id"]:
        raise DurableRuntimeError("replay")
    if replay["evidence"]["requester_balance_after"] != 72 or replay["evidence"]["provider_balance_after"] != 28:
        raise DurableRuntimeError("balance_transition_mismatch")
    if replay["evidence"]["service_executed"] is not False:
        raise DurableRuntimeError("replay_not_rejected")
    original_receiver = first["evidence"]["receiver"]
    if fresh["evidence"]["durable_balances"].get(original_receiver) != 28:
        raise DurableRuntimeError("balance_transition_mismatch")
    if fresh["evidence"]["requester_balance_before"] != 72 or fresh["evidence"]["requester_balance_after"] != 44:
        raise DurableRuntimeError("balance_transition_mismatch")
    return {
        "runtime_profile": RUNTIME_PROFILE,
        "network_id": NETWORK_ID,
        "same_state_directory": True,
        "run1": first["evidence"],
        "run2_replay": replay["evidence"],
        "run3": fresh["evidence"],
        "canonical_history_touched": False,
        "production_keys_used": False,
        "production_signing": False,
        "canonical_broadcast_used": False,
        "production_settlement": False,
    }


def _provider_failure_code(state_dir: Path) -> str:
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "coin.durable_restart_safe_service_demo",
            "--role",
            "provider",
            "--state-dir",
            str(state_dir),
            "--port",
            "0",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        cwd=str(Path(__file__).resolve().parents[1]),
    )
    try:
        _stdout, stderr = process.communicate(timeout=10)
    except subprocess.TimeoutExpired:
        process.kill()
        process.communicate()
        raise DurableRuntimeError("fault_not_closed")
    if process.returncode == 0:
        raise DurableRuntimeError("fault_not_closed")
    lines = [line.strip() for line in stderr.splitlines() if line.strip()]
    return lines[-1] if lines else ""


def _execute_fault_probes(state_dir: Path, input_text: str) -> dict[str, bool]:
    state_dir.mkdir(parents=True, exist_ok=True)
    payer = Ed25519PrivateKey.generate()
    process, port = _spawn_provider(state_dir)
    try:
        first = _purchase(port, payer, input_text, 100)
    finally:
        _stop_process(process, port)
    if first.get("ok") is not True:
        raise DurableRuntimeError("payment_apply_failed")
    database = state_dir / DB_NAME
    os.chmod(database, 0o644)
    if _provider_failure_code(state_dir) != "permissions_invalid":
        raise DurableRuntimeError("fault_not_closed")
    os.chmod(database, PRIVATE_FILE_MODE)
    os.chmod(state_dir, 0o755)
    if _provider_failure_code(state_dir) != "permissions_invalid":
        raise DurableRuntimeError("fault_not_closed")
    os.chmod(state_dir, PRIVATE_DIRECTORY_MODE)
    preserved = database.read_bytes()
    process, port = _spawn_provider(state_dir)
    try:
        second = _purchase(port, payer, input_text, 101)
    finally:
        _stop_process(process, port)
    if second.get("ok") is not True:
        raise DurableRuntimeError("payment_apply_failed")
    database.write_bytes(preserved)
    os.chmod(database, PRIVATE_FILE_MODE)
    if _provider_failure_code(state_dir) != "stale_state":
        raise DurableRuntimeError("fault_not_closed")
    corrupt = state_dir.parent / "corrupt-state"
    corrupt.mkdir()
    os.chmod(corrupt, PRIVATE_DIRECTORY_MODE)
    (corrupt / MARKER_NAME).write_text(RUNTIME_PROFILE + "\n", encoding="utf-8")
    (corrupt / DB_NAME).write_bytes(b"this is not a sqlite database!!")
    (corrupt / LINEAGE_NAME).write_text("0\n" + GENESIS_AUDIT_HASH + "\n", encoding="utf-8")
    os.chmod(corrupt / MARKER_NAME, PRIVATE_FILE_MODE)
    os.chmod(corrupt / DB_NAME, PRIVATE_FILE_MODE)
    os.chmod(corrupt / LINEAGE_NAME, PRIVATE_FILE_MODE)
    if _provider_failure_code(corrupt) != "corrupt_state":
        raise DurableRuntimeError("fault_not_closed")
    return {
        "permissions_rejected": True,
        "stale_state_rejected": True,
        "corrupt_state_rejected": True,
        "service_executed_on_rejected_faults": False,
    }


def execute_hardened_runtime_verification(state_dir: str | Path, input_text: str) -> dict[str, Any]:
    root = Path(state_dir)
    root.mkdir(parents=True, exist_ok=True)
    os.chmod(root, PRIVATE_DIRECTORY_MODE)
    purchase = execute_durable_restart_sequence(root / "purchase", input_text)
    faults = _execute_fault_probes(root / "fault", input_text)
    purchase["fault_probes"] = faults
    purchase["RUNTIME_HARDENING"] = "UNRESOLVED"
    purchase["FAULT_RECOVERY"] = "UNRESOLVED"
    purchase["F171_SIGNER_ELIGIBILITY_RESULT"] = "BLOCKED"
    purchase["SIGNER_RUNTIME_ACTIVE"] = False
    return purchase


class _LoopbackSigner:
    """Localhost client for the isolated disposable signer. Holds no private key."""

    def __init__(self, port: int) -> None:
        if type(port) is not int or not 1 <= port <= 65535:
            raise DurableRuntimeError("invalid_port")
        hello = _exchange(port, "GET", "/v1/l28/isolated-signer/hello")
        hello.pop("_status", None)
        if hello.get("production_signing") is not False or hello.get("SIGNER_RUNTIME_ACTIVE") is not False:
            raise DurableRuntimeError("production_signer_refused")
        public_key = hello.get("public_key")
        identity = hello.get("identity")
        if not isinstance(public_key, str) or not isinstance(identity, str):
            raise DurableRuntimeError("signer_unavailable")
        if public_identity(public_key) != identity:
            raise DurableRuntimeError("identity_mismatch")
        self.public_key = public_key
        self.identity = identity
        self.port = port

    def sign(self, purpose: str, payload: Mapping[str, Any]) -> dict[str, Any]:
        signed = _exchange(self.port, "POST", "/v1/l28/isolated-signer/sign", _json_bytes({"purpose": purpose, **dict(payload)}))
        signed.pop("_status", None)
        if signed.get("ok") is False:
            raise DurableRuntimeError(str(signed.get("error", "signer_rejected")))
        return signed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m coin.durable_restart_safe_service_demo")
    parser.add_argument("--role", choices=("parent", "provider"), default="parent")
    parser.add_argument("--state-dir")
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--signer-port", type=int)
    parser.add_argument("--input", default="L28 enables machine payments between autonomous systems.")
    args = parser.parse_args(sys.argv[1:] if argv is None else argv)
    provider: DurableProvider | None = None
    server: _Server | None = None
    thread: threading.Thread | None = None
    try:
        assert_identity_flags_unchanged()
        if args.role == "provider":
            if not args.state_dir:
                raise DurableRuntimeError("missing_state")
            external = _LoopbackSigner(args.signer_port) if args.signer_port else None
            provider = DurableProvider(args.state_dir, external_signer=external)
            server = _Server(provider, args.port)
            host, port = server.server_address
            sys.stdout.write(
                json.dumps({"coordination": "provider_ready", "host": host, "port": port}, sort_keys=True) + "\n"
            )
            sys.stdout.flush()
            thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
            thread.start()
            thread.join()
            return 0
        state_dir = args.state_dir or tempfile.mkdtemp(prefix="l28-production-entry-")
        result = execute_hardened_runtime_verification(state_dir, args.input)
    except (DurableRuntimeError, ServiceDemoError) as exc:
        sys.stderr.write(getattr(exc, "code", "runtime_failed") + "\n")
        return 1
    finally:
        if server is not None and thread is not None and thread.is_alive():
            server.shutdown()
            thread.join(timeout=2)
        if server is not None:
            server.server_close()
        if provider is not None:
            provider.close()
    sys.stdout.write(json.dumps(result, sort_keys=True, separators=(",", ":"), ensure_ascii=False) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
