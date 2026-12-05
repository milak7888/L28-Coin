# SPDX-License-Identifier: Apache-2.0
"""Prospective RC peer and independent miner. IPv4 loopback only."""
import argparse
import asyncio
from contextlib import ExitStack, closing
import fcntl
from itertools import islice
import ipaddress
import json
import os
from pathlib import Path
import secrets
import signal
import socket
import sqlite3
import struct
import sys
import threading
import time
from types import SimpleNamespace

from coin import persistent_disposable_testnet_node as wire
from coin import v2_bootstrap_consensus as rc

PROFILE = "l28/v2-loopback-peer/1"
PORTS = range(49280, 49344)
PAGE = 16
MAX_PEERS = 16
LIMIT = rc.MAX_BYTES * 2
TEMPLATE_RESERVE = 2048
TIMEOUT = 3.0
require = rc.require
PUBLIC_ERRORS = (ValueError, UnicodeError, RecursionError, rc.r.DemoError, wire.PersistentNodeError)


def port(value):
    require(type(value) is int and value in PORTS, "invalid_loopback_port")
    return value


def fields(obj, *names):
    require(type(obj) is dict and set(obj) == set(names), "invalid_message")


def identifier(value):
    require(rc.r.hex_value(value, 64), "invalid_identifier")
    return value


def remaining(deadline):
    timeout = TIMEOUT if deadline is None else min(TIMEOUT, deadline - time.monotonic())
    if timeout <= 0:
        raise TimeoutError("peer_pull_deadline")
    return timeout


def write_message(sock, anchor, body, *, deadline=None):
    raw = rc.encode(dict(profile=PROFILE, network=rc.NETWORK, anchor=anchor, body=body))
    require(len(raw) <= LIMIT, "frame_too_large")
    sock.settimeout(remaining(deadline))
    sock.sendall(struct.pack(">I", len(raw)) + raw)


def read_message(sock, anchor, *, deadline=None):
    if deadline is None:
        deadline = time.monotonic() + TIMEOUT
    size, = struct.unpack(">I", wire._coordinator_read(sock, 4, deadline))
    require(0 < size <= LIMIT, "invalid_frame_length")
    raw = wire._coordinator_read(sock, size, deadline)
    obj = json.loads(raw.decode("utf-8"), object_pairs_hook=wire._reject_duplicate_keys)
    fields(obj, "profile", "network", "anchor", "body")
    require(obj["profile"] == PROFILE and obj["network"] == rc.NETWORK and obj["anchor"] == anchor,
            "peer_context_mismatch")
    require(rc.encode(obj) == raw, "noncanonical_frame")
    return obj["body"]


def private_endpoint(value):
    host, sep, number = value.rpartition(":")
    require(sep == ":" and number.isascii() and number.isdecimal(), "private_ipv4_port_required")
    address = ipaddress.IPv4Address(host)
    ranges = ("127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
    require(any(address in ipaddress.IPv4Network(r) for r in ranges)
            and 1024 <= int(number) <= 65535 and int(number) not in PORTS, "private_peer_endpoint_required")
    return str(address), int(number)


def public_endpoint(value):
    require(type(value) is str and len(value) <= 21, "invalid_public_endpoint")
    host, sep, number = value.rpartition(":")
    require(sep and number.isascii() and number.isdecimal() and len(number) <= 5,
            "invalid_public_endpoint")
    ip = ipaddress.IPv4Address(host)
    # Some Python 3.11 patch levels classify special-purpose prefixes as global.
    special = ("0.0.0.0/8", "192.0.0.0/24", "192.88.99.0/24", "198.18.0.0/15")
    require(ip.is_global and not ip.is_multicast and not ip.is_reserved
            and not any(ip in ipaddress.IPv4Network(net) for net in special)
            and 1024 <= int(number) <= 65535 and int(number) not in PORTS
            and str(int(number)) == number, "public_unicast_peer_required")
    return str(ip), int(number)


def request(endpoint, anchor, action, *, deadline=None, **params):
    if isinstance(endpoint, tuple):
        require(rc.VERIFICATION, "private_candidate_only")
        stream = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            stream.settimeout(remaining(deadline))
            stream.connect(endpoint)  # endpoint is a validated numeric IPv4 tuple
        except BaseException:
            stream.close()
            raise
    else:
        stream = wire._connect(port(endpoint))
    with stream as sock:
        write_message(sock, anchor, dict(action=action, **params), deadline=deadline)
        response = read_message(sock, anchor, deadline=deadline)
    if type(response) is dict and set(response) == {"error"}:
        raise rc.Rejected("peer_rejected: " + str(response["error"])[:100])
    fields(response, "result")
    return response["result"]


def bid_amount(tx):
    bid = tx.get("fee_bid")
    if "fee_bid" not in tx:
        return 0
    require(type(bid) is dict, "invalid_fee_bid")
    return rc.units.checked(bid.get("fee"), minimum=1)


def select_atom_operations(book, anchor, height, stamp, candidates):
    """Reference-miner policy. Consensus still accepts any valid block order."""
    from fractions import Fraction
    require(len(candidates) <= rc.MAX_TRANSFERS + 1, "pool_overflow")
    ranked = []
    for tx in candidates:
        size = len(rc.encode(tx)) + 1
        ranked.append((-Fraction(bid_amount(tx), size), tx["id"], size, tx))
    # Header, coinbase and framing fit within 2048 bytes for this fixed profile.
    available = rc.MAX_BYTES - TEMPLATE_RESERVE
    selected = {}
    pending = sorted(ranked, key=lambda row: row[:2])
    while pending and len(selected) < rc.MAX_TRANSFERS:
        for index, (_, key, size, tx) in enumerate(pending):
            if size > available:
                continue
            try:
                asyncio.run(rc.apply_operation(book, anchor, height, stamp, tx))
            except (ValueError, KeyError, TypeError, rc.r.DemoError):
                continue
            selected[key] = tx
            available -= size
            pending.pop(index)
            # An accepted operation can make a higher-paying dependent eligible.
            break
        else:
            break
    return selected


class Peer:
    def __init__(self, store, endpoint, seeds, *, enrolled=False):
        self.store = store
        self.port = port(endpoint)
        self.public_bind = None
        self.addresses = ()
        self.referrals = []
        self.next_referral = 0.0
        self.peers = set()
        self.enrolled = frozenset(map(port, seeds)) if enrolled else None
        self.remember(seeds)
        self.epoch = secrets.token_hex(16)
        self.anchor, self.opening = rc.bootstrap()
        self.root = self.anchor["id"]
        self.blocks, self.view = rc.operate(SimpleNamespace(store=store, command="status"), snapshot=True)
        self.block_order = list(self.blocks)
        self.pending = {}
        if rc.VERIFICATION:
            from coin import v2_branch_index as index
            saved = index.saved_pending(store)
            self.pending = self.valid_pending(saved.values(), prune=True)
            index.update_pending(store, saved, self.pending)
        self.lock = threading.RLock()
        self.cursors = {}

    def remember(self, endpoints):
        require(isinstance(endpoints, (list, tuple)) and len(endpoints) <= MAX_PEERS, "invalid_peer_list")
        checked = list(map(port, endpoints))
        for remote in checked:
            if self.enrolled is not None and remote not in self.enrolled:
                continue
            if remote != self.port and len(self.peers) < MAX_PEERS:
                self.peers.add(remote)

    def remember_public(self, values):
        require(type(values) is list and len(values) <= MAX_PEERS, "invalid_public_inventory")
        candidates = [public_endpoint(value) for value in values]
        with self.lock:
            known = [*self.addresses, *self.referrals]
            if len(known) >= MAX_PEERS or time.monotonic() < self.next_referral:
                return
            for candidate in candidates:
                host = candidate[0]
                if host == self.public_bind[0] or any(host == p[0] for p in known):
                    continue
                prefix = host.rpartition(".")[0]
                if sum(p[0].rpartition(".")[0] == prefix for p in known) >= 2:
                    continue
                self.referrals.append(candidate)
                self.next_referral = time.monotonic() + TIMEOUT
                return

    def remote_read(self, msg):
        require(type(msg) is dict and msg.get("action") in ("get", "inventory"), "peer_read_only")
        result = self.handle(msg)
        if msg["action"] == "inventory":
            result["peers"] = ([f"{host}:{port}" for host, port in self.addresses]
                               if self.public_bind else [])
        return result

    def valid_pending(self, candidates, *, prune=False):
        history = rc.ancestry(self.blocks, self.view["tip"], self.root)
        parent = history[-1][0] if history else self.anchor
        stamp = int(time.time()) if rc.VERIFICATION else parent["timestamp"] + rc.MAX_STEP
        candidates = tuple(candidates)
        if rc.SELECTOR == "offline" and any(tx.get("type") == rc.EXPIRING_COMMERCE for tx in candidates):
            # Validate the whole batch at the miner's prospective timestamp. A payment
            # that expires earlier must not fund a dependent spend in this template.
            times = [tx["timestamp"] for tx in candidates if type(tx.get("timestamp")) is int
                     and tx["timestamp"] <= parent["timestamp"] + rc.MAX_STEP]
            stamp = offline_template_timestamp(parent, times)
        keep = {}
        if rc.VERIFICATION:
            from coin import v2_branch_index as index
            projection = index.selected_book(self.store, self.anchor, self.opening, self.view["tip"])
        else:
            projection = rc.branch(self.anchor, self.opening, self.blocks, history)
        with projection as book:
            book.block_time = stamp
            if rc.ATOMS:
                return select_atom_operations(book, self.anchor, parent["height"] + 1, stamp, candidates)
            for tx in candidates:
                try:
                    asyncio.run(rc.apply_transfer(book, self.anchor, stamp, tx))
                except rc.Rejected:
                    if prune:
                        continue
                    raise
                keep[tx["id"]] = tx
        return keep

    def submit(self, kind, obj):
        if self.enrolled is not None:
            require(len(self.blocks) < rc.TRIAL_BLOCK_LIMIT, "trial_journal_full_stop")
        if kind == "block":
            require(type(obj) is dict and type(obj.get("header")) is dict, "invalid_block")
            block_id = rc.digest(obj["header"])
            require(block_id not in self.blocks, "duplicate_block")
            if self.enrolled is not None:
                # Check cheap structural, ancestry and work constraints before journal reconstruction.
                rc.insert_block(dict(self.blocks), block_id, obj, self.root)
                header = obj["header"]
                history = rc.ancestry(self.blocks, header["parent"], self.root)
                rc.check_time(header["timestamp"], history, self.anchor)
                rc.pow_rules.verify_header(header, history, self.anchor, window=rc.WINDOW,
                    interval=rc.INTERVAL, min_target=rc.MIN_TARGET, max_target=rc.MAX_TARGET)
                require(header["transactions"] == rc.digest(obj["transactions"]), "wrong_body_commitment")
            args = SimpleNamespace(store=self.store, command="submit")
            if rc.VERIFICATION:
                self.view = rc.operate(args, public_block=obj, peer_base=self.view)
                self.blocks[block_id] = obj
            else:
                self.blocks, self.view = rc.operate(args, public_block=obj, snapshot=True)
            self.block_order.append(block_id)
            if self.pending:
                updated = self.valid_pending(self.pending.values(), prune=True)
                if rc.VERIFICATION:
                    from coin import v2_branch_index as index
                    index.update_pending(self.store, self.pending, updated)
                self.pending = updated
            return block_id
        require(type(obj) is dict and rc.r.hex_value(obj.get("id"), 64), "invalid_transaction")
        if rc.HYBRID:
            # Use the same header/coinbase reserve as the reference template selector.
            require(len(rc.encode(obj)) + 1 <= rc.MAX_BYTES - TEMPLATE_RESERVE, "operation_too_large")
        if rc.ATOMS:
            prior = self.pending.get(obj["id"])
            require(prior is None or bid_amount(obj) > bid_amount(prior), "higher_bid_required")
            candidates = dict(self.pending)
            candidates[obj["id"]] = obj
            updated = self.valid_pending(candidates.values())
            require(updated.get(obj["id"]) == obj, "invalid_or_outbid_operation")
        else:
            require(obj["id"] not in self.pending, "duplicate_transaction")
            require(len(self.pending) < rc.MAX_TRANSFERS, "pool_full")
            updated = self.valid_pending([*self.pending.values(), obj])
        if rc.VERIFICATION:
            from coin import v2_branch_index as index
            index.update_pending(self.store, self.pending, updated)
        self.pending = updated
        return obj["id"]

    def advertised_items(self, kind):
        if kind == "block":
            return self.blocks
        if rc.ATOMS:
            return {rc.digest(tx): tx for tx in self.pending.values()}
        return self.pending

    def handle(self, msg):
        require(type(msg) is dict and type(msg.get("action")) is str, "invalid_request")
        action = msg["action"]
        with self.lock:
            if action == "inventory":
                fields(msg, "action", "from_port", "offset", "epoch")
                offset = msg["offset"]
                require(type(offset) is int and 0 <= offset < 2**63, "invalid_offset")
                require(msg["epoch"] is None or rc.r.hex_value(msg["epoch"], 32), "invalid_epoch")
                if rc.VERIFICATION:
                    port(msg["from_port"])  # A remote request never enrolls a destination.
                else:
                    self.remember([msg["from_port"]])
                if msg["epoch"] != self.epoch:
                    offset = 0
                require(offset <= len(self.blocks), "invalid_offset")
                return dict(epoch=self.epoch, offset=offset, peers=sorted(self.peers),
                            blocks=self.block_order[offset:offset+PAGE] if rc.VERIFICATION else list(islice(self.blocks, offset, offset + PAGE)), txs=list(self.advertised_items("transaction")))
            if action == "status":
                fields(msg, "action")
                return dict(state=self.view, peers=sorted(self.peers), pending=list(self.pending))
            require(action in ("get", "submit") and msg.get("kind") in ("block", "transaction"),
                    "unknown_operation")
            if action == "submit":
                fields(msg, "action", "kind", "object")
                return self.submit(msg["kind"], msg["object"])
            fields(msg, "action", "kind", "id")
            items = self.advertised_items(msg["kind"])
            key = identifier(msg["id"])
            if rc.ATOMS and msg["kind"] == "transaction" and key in self.pending:
                return self.pending[key]
            require(key in items, "unknown_object")
            return items[key]

    def pull(self, remote, stop):
        deadline = time.monotonic() + TIMEOUT
        fetched = 0
        epoch, offset = self.cursors.get(remote, (None, 0))
        inv = request(remote, self.root, "inventory", deadline=deadline, from_port=self.port, offset=offset, epoch=epoch)
        fields(inv, "epoch", "offset", "peers", "blocks", "txs")
        require(rc.r.hex_value(inv["epoch"], 32) and type(inv["offset"]) is int
                and inv["offset"] == (offset if epoch == inv["epoch"] else 0), "bad_inventory_cursor")
        for name, limit in (("blocks", PAGE), ("txs", rc.MAX_TRANSFERS)):
            require(type(inv[name]) is list and len(inv[name]) <= limit, "bad_inventory")
            for key in inv[name]:
                identifier(key)
        if self.public_bind:
            self.remember_public(inv["peers"])
        elif not rc.VERIFICATION:
            with self.lock:
                self.remember(inv["peers"])
        remaining(deadline)
        offset = inv["offset"]
        for kind, ids in (("block", inv["blocks"]), ("transaction", inv["txs"])):
            for key in ids:
                if stop.is_set():
                    return
                with self.lock:
                    known = self.advertised_items(kind)
                    missing = key not in known
                if missing:
                    if (rc.VERIFICATION or self.enrolled is not None) and (fetched >= 4 or time.monotonic() >= deadline):
                        return
                    fetched += 1
                    obj = request(remote, self.root, "get", deadline=deadline, kind=kind, id=key)
                    remaining(deadline)
                    require(type(obj) is dict, "invalid_object")
                    actual = rc.digest(obj.get("header")) if kind == "block" else (rc.digest(obj) if rc.ATOMS else obj.get("id"))
                    require(key == actual, "announced_id_mismatch")
                    with self.lock:
                        known = self.advertised_items(kind)
                        if key not in known:
                            try:
                                self.submit(kind, obj)
                            except (KeyError, TypeError, IndexError, OverflowError) as exc:
                                if self.public_bind:
                                    raise rc.Rejected("malformed_peer_object") from exc
                                raise
                            except rc.Rejected:
                                if kind == "block" or self.enrolled is not None:
                                    raise
                                # Different pending spends can coexist on different peers.
                                continue
                if kind == "block":
                    offset += 1
                    self.cursors[remote] = (inv["epoch"], offset)

    def synchronize(self, stop):
        retry_after = {}
        while not stop.is_set():
            with self.lock:
                peers = [*sorted(self.peers), *self.addresses, *self.referrals]
            for remote in peers:
                if stop.is_set():
                    return
                if time.monotonic() < retry_after.get(remote, 0):
                    continue
                try:
                    self.pull(remote, stop)
                except (OSError, *PUBLIC_ERRORS):
                    if rc.VERIFICATION or self.enrolled is not None:
                        retry_after[remote] = time.monotonic() + 10
                    # Incomplete exchanges never vest an advertised block with authority.
                    continue
            stop.wait(0.4)


def serve_peer_reads(listener, node, stop):
    """Bound remote reads independently of the local command listener and sync worker."""
    from concurrent.futures import ThreadPoolExecutor
    active = {}
    lock = threading.Lock()

    def respond(sock, source):
        try:
            with sock:
                msg = read_message(sock, node.root)
                result = node.remote_read(msg)
                write_message(sock, node.root, dict(result=result))
        except (OSError, *PUBLIC_ERRORS):
            pass
        finally:
            with lock:
                active[source] -= 1
                if not active[source]:
                    del active[source]

    with ThreadPoolExecutor(max_workers=4) as workers:
        while not stop.is_set():
            try:
                sock, remote = listener.accept()
            except socket.timeout:
                continue
            source = remote[0]
            with lock:
                if sum(active.values()) >= 4 or active.get(source, 0) >= 2:
                    sock.close()
                    continue
                active[source] = active.get(source, 0) + 1
            workers.submit(respond, sock, source)


def serve(args):
    require(rc.PRIVATE_TRIAL or not rc.QUARANTINE, "quarantine_offline_only")
    store = args.store.absolute()
    require(store == store.resolve(), "symlink_store")
    enrolled = getattr(args, "enrolled_only", False)
    require(enrolled == (rc.PRIVATE_TRIAL or rc.NETWORK == rc.TRIAL_NETWORK), "network_enrollment_mismatch")
    public = getattr(args, "public_peers", False)
    configured_addresses = getattr(args, "peer_address", ())
    listen = getattr(args, "peer_listen", None)
    if rc.PRIVATE_TRIAL:
        require(not (public or configured_addresses or listen), "restricted_loopback_peers_required")
    parse_endpoint = public_endpoint if public else private_endpoint
    addresses = [parse_endpoint(value) for value in configured_addresses]
    bind = parse_endpoint(listen) if listen else None
    if public:
        require(rc.ATOMS and bind and addresses and not enrolled and not args.seed,
                "explicit_public_atom_peers_required")
        require(all(p[0] != bind[0] for p in addresses), "self_peer")
    require(not (addresses or bind) or rc.VERIFICATION, "private_candidate_only")
    require(len(addresses) <= MAX_PEERS and len(set(addresses)) == len(addresses)
            and bind not in addresses and not (rc.VERIFICATION and not rc.PRIVATE_TRIAL and args.seed), "invalid_private_peers")
    if enrolled:
        require(0 < len(args.seed) <= MAX_PEERS and args.port not in args.seed
                and len(set(map(port, args.seed))) == len(args.seed), "enrolled_neighbors_required")
    if not store.exists():
        rc.operate(SimpleNamespace(store=store, command="init"))
    require(rc.enrolled_store(store) == enrolled, "store_profile_mismatch")
    stop = threading.Event()
    with ExitStack() as resources:
        listener = resources.enter_context(closing(socket.socket(socket.AF_INET, socket.SOCK_STREAM)))
        private_listener = None
        if bind is not None:
            private_listener = resources.enter_context(closing(socket.socket(socket.AF_INET, socket.SOCK_STREAM)))
            private_listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            private_listener.bind(bind)
            private_listener.listen(8)
            private_listener.settimeout(0.25)
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind((wire.HOST, port(args.port)))
        listener.listen(8)
        listener.settimeout(0.25)
        fd = os.open(store, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            node = Peer(store, args.port, args.seed, enrolled=enrolled)
            node.addresses = addresses
            node.public_bind = bind if public else None
            for sig in (signal.SIGTERM, signal.SIGINT):
                signal.signal(sig, lambda *_: stop.set())
            worker = threading.Thread(target=node.synchronize, args=(stop,))
            startup = dict(listening=node.port, anchor=node.root, state=node.view)
            worker.start()
            peer_worker = None
            if private_listener:
                peer_worker = threading.Thread(target=serve_peer_reads, args=(private_listener, node, stop))
                peer_worker.start()
            try:
                print(rc.encode(startup).decode(), flush=True)
                while not stop.is_set():
                    require(worker.is_alive() or stop.is_set(), "sync_worker_stopped")
                    try:
                        sock, remote = listener.accept()
                    except socket.timeout:
                        continue
                    with sock:
                        try:
                            require(remote[0] == wire.HOST, "loopback_required")
                            try:
                                reply = dict(result=node.handle(read_message(sock, node.root)))
                            except PUBLIC_ERRORS as exc:
                                reply = dict(error=str(exc)[:100])
                            write_message(sock, node.root, reply)
                        except (OSError, *PUBLIC_ERRORS):
                            continue
            finally:
                stop.set()
                worker.join()
                if peer_worker:
                    peer_worker.join()
        finally:
            os.close(fd)


def offline_template_timestamp(parent, timestamps):
    return max([parent["timestamp"] + rc.INTERVAL, *timestamps])


def miner(args, root):
    # A separate process reads a local synchronized journal, selects work, then offers
    # its public block once to an independently validating peer.
    blocks, view = rc.operate(SimpleNamespace(store=args.store, command="status"), snapshot=True)
    anchor, opening = rc.bootstrap()
    parent = args.parent or view["tip"]
    if rc.VERIFICATION and args.parent is None and view["decision"] == "pending_equal_work":
        scores = view["branch_work"]
        parent = min(key for key in scores if scores[key] == max(scores.values()))
    require(parent == root or parent in blocks, "unknown_parent")
    pending = request(args.port, root, "status")["pending"] if not args.parent else []
    require(type(pending) is list and len(pending) <= rc.MAX_TRANSFERS, "bad_inventory")
    txs = []
    for key in pending:
        obj = request(args.port, root, "get", kind="transaction", id=identifier(key))
        require(type(obj) is dict and obj.get("id") == key, "announced_id_mismatch")
        txs.append(obj)
    previous = anchor if parent == root else blocks[parent]["header"]
    if rc.VERIFICATION:
        stamp = int(time.time())
        require(stamp > previous["timestamp"], "wait_for_wall_clock")
        if rc.ATOMS:
            from coin import v2_branch_index as index
            with index.selected_book(args.store, anchor, opening, parent) as book:
                book.block_time = stamp
                txs = list(select_atom_operations(book, anchor, previous["height"] + 1, stamp, txs).values())
        block = rc.operate(SimpleNamespace(store=args.store, command="mine", timestamp=stamp,
                           parent=parent, miner=args.address, transfers=None, attempts=args.attempts),
                           mining_transfers=txs)
    else:
        stamp = offline_template_timestamp(previous, (tx["timestamp"] for tx in txs))
        block = rc.mine(anchor, opening, blocks, parent, args.address, stamp, txs, args.attempts)
    block_id = rc.digest(block["header"])
    accepted = request(args.port, root, "submit", kind="block", object=block)
    require(accepted == block_id, "uncertain_block_submission")
    return dict(block_id=block_id, parent=parent, transactions=block["header"]["transactions"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("serve", "status", "submit", "mine"):
        sub = commands.add_parser(name)
        sub.add_argument("--port", required=True, type=int)
        if name in ("serve", "mine"):
            sub.add_argument("--store", required=True, type=Path)
        if name == "serve":
            sub.add_argument("--peer-address", action="append", default=[])
            sub.add_argument("--peer-listen")
            sub.add_argument("--public-peers", action="store_true",
                             help="opt in to numeric public IPv4 read-only peers on the disposable atom profile")
            sub.add_argument("--enrolled-only", action="store_true", help="bounded independent testnet with operator-pinned neighbors")
            sub.add_argument("--seed", action="append", type=int, default=[])
        if name == "submit":
            sub.add_argument("--kind", choices=["block", "transaction"], required=True)
            sub.add_argument("--file", type=Path, required=True)
        if name == "mine":
            sub.add_argument("--address", required=True)
            sub.add_argument("--parent")
            sub.add_argument("--attempts", type=int, default=1 << 20)
    args = parser.parse_args()
    try:
        require(rc.PRIVATE_TRIAL or not rc.QUARANTINE, "quarantine_offline_only")
        port(args.port)
        if args.command == "serve":
            return serve(args)
        root = rc.bootstrap()[0]["id"]
        if args.command == "mine":
            result = miner(args, root)
        elif args.command == "submit":
            result = request(args.port, root, "submit", kind=args.kind, object=rc.r.opening.public_json(args.file))
        else:
            result = request(args.port, root, "status")
        print(rc.encode(result).decode())
    except (OSError, sqlite3.Error, *PUBLIC_ERRORS) as exc:
        parser.exit(1, f"Rejected: {exc}\n")


if __name__ == "__main__":
    main()
