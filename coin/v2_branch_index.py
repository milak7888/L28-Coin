# SPDX-License-Identifier: Apache-2.0
"""Validated per-block indexes for the accelerated v2 candidate's SQLite journal."""
import asyncio
from contextlib import closing, contextmanager
import json
import sqlite3

from coin import v2_bootstrap_consensus as rc
from coin import v2_payment_channel as channel


def initialize(conn):
    conn.execute("CREATE TABLE pending_transfers(id TEXT PRIMARY KEY, body BLOB NOT NULL)")
    conn.execute("""CREATE TABLE branch_index(
        id TEXT PRIMARY KEY REFERENCES blocks(id), parent TEXT NOT NULL, height INTEGER NOT NULL,
        chainwork TEXT NOT NULL, delta BLOB NOT NULL)""")
    conn.execute("CREATE INDEX children ON branch_index(parent)")
    conn.execute("CREATE INDEX by_work ON branch_index(chainwork DESC)")
    conn.execute("CREATE TABLE selected_view(singleton INTEGER PRIMARY KEY CHECK(singleton=1), body BLOB NOT NULL)")


def lineage(conn, tip, anchor):
    rows = conn.execute("""WITH RECURSIVE path(id,parent,height,delta) AS (
        SELECT id,parent,height,delta FROM branch_index WHERE id=?
        UNION ALL SELECT i.id,i.parent,i.height,i.delta FROM branch_index i
        JOIN path p ON p.parent=i.id AND i.height=p.height-1)
        SELECT p.id,b.body,p.delta FROM path p JOIN blocks b ON b.id=p.id ORDER BY p.height""", (tip,))
    history, events = [], []
    parent = anchor["id"]
    for key, raw, delta in rows:
        block = json.loads(raw)
        header = block["header"]
        rc.require(header["parent"] == parent and rc.digest(header) == key
                   and rc.digest(block["transactions"]) == header["transactions"], "damaged_index_history")
        history.append((header, key))
        events.append((json.loads(delta), block["transactions"]))
        parent = key
    rc.require(parent == tip, "incomplete_index_history")
    return history, events


@contextmanager
def projection(anchor, opening, history, events):
    # Apply already validated, branch-local deltas to a fresh projection of the signed opening.
    # Switching branches discards the old projection including its nonce and reward history.
    with rc.branch(anchor, opening, {}, []) as book:
        for delta, transactions in events:
            for address, amount in delta["balances"].items():
                book.balances[address] += amount
            book.issued_supply += delta["issued"]
            book.mint_height += int(delta["issued"] != 0)
            for tx in transactions:
                book.transactions[tx["id"]] = tx
                book._seen_tx_ids.add(tx["id"])
                if rc.CHANNEL:
                    book.spends.update(channel.spend_keys(tx))
                elif tx.get("coinbase") is not True:
                    book.spends.add((tx["sender"], tx["nonce"]))
            if rc.CHANNEL:
                book.channels.update(delta["channels"])
        book.total_transactions = len(book.transactions)
        if history:
            header = history[-1][0]
            rc.require(book.commitment(header["height"]) == header["state"], "damaged_state_index")
        if rc.QUARANTINE and history:
            book.bind_review_parent(history[-1][1])
        yield book


def check_header_prefix(conn, h, key, anchor):
    """Reject invalid work using only the parent and, at retarget, the window ancestor."""
    rc.require(all(h[k] == anchor[k] for k in ("network", "profile", "policy"))
               and h["checkpoint"] == anchor["id"], "wrong_context")
    rc.require(0 <= h["nonce"] < 2**64 and 0 <= h["timestamp"] < 2**64, "malformed_header")
    rc.require(rc.r.hex_value(h["state"], 64) and rc.r.hex_value(h["transactions"], 64),
               "malformed_header_commitment")
    if rc.ATOMS:
        rc.require(rc.address(h["fee_recipient"]) and h["fee_recipient"] != rc.TREASURY,
                   "invalid_fee_recipient")
    if h["parent"] == anchor["id"]:
        parent = anchor
    else:
        row = conn.execute("SELECT body FROM blocks WHERE id=?", (h["parent"],)).fetchone()
        rc.require(row is not None, "unknown_parent")
        parent = json.loads(row[0])["header"]
    rc.require(h["height"] == parent["height"] + 1, "wrong_height")
    rc.require(h["timestamp"] > parent["timestamp"], "invalid_timestamp")
    rc.admit_time(h["timestamp"], anchor)
    count = parent["height"] - anchor["height"]
    target = parent["target"]
    if count and count % rc.WINDOW == 0:
        # Reject obviously insufficient work before even the bounded retarget lookup.
        rc.require(int(key, 16) <= min(4 * target, rc.MAX_TARGET), "insufficient_work")
        rows = conn.execute("""WITH RECURSIVE path(id,steps) AS (
            SELECT ?,0 UNION ALL SELECT i.parent,p.steps+1 FROM path p
            JOIN branch_index i ON i.id=p.id WHERE p.steps < ?)
            SELECT b.body FROM path p JOIN blocks b ON b.id=p.id ORDER BY steps DESC""",
            (h["parent"], rc.WINDOW-1))
        window = [(json.loads(raw)["header"], None) for raw, in rows]
        rc.require(len(window) == rc.WINDOW, "incomplete_index_history")
        target = rc.pow_rules.next_target(window, anchor, rc.WINDOW, rc.INTERVAL,
                                          rc.MIN_TARGET, rc.MAX_TARGET)
    rc.require(h["target"] == target, "wrong_target")
    rc.require(int(key, 16) <= target, "insufficient_work")


def append(conn, anchor, opening, block):
    rc.require(type(block) is dict and type(block.get("header")) is dict, "invalid_block")
    h = block["header"]
    parent = h.get("parent")
    rc.require(rc.r.hex_value(parent, 64), "invalid_parent")
    key = rc.digest(h)
    known = {} if parent == anchor["id"] else {parent: None}
    rc.insert_block(known, key, block, anchor["id"])
    rc.require(not conn.execute("SELECT 1 FROM blocks WHERE id=?", (key,)).fetchone(), "duplicate_block")
    check_header_prefix(conn, h, key, anchor)
    rc.require(rc.digest(block["transactions"]) == h["transactions"], "wrong_body_commitment")
    history, events = lineage(conn, parent, anchor)
    rc.check_time(h["timestamp"], history, anchor)
    rc.admit_time(h["timestamp"], anchor)
    rc.require(rc.pow_rules.verify_header(h, history, anchor, window=rc.WINDOW, interval=rc.INTERVAL,
               min_target=rc.MIN_TARGET, max_target=rc.MAX_TARGET) == key, "wrong_work")
    with projection(anchor, opening, history, events) as book:
        before = dict(book.balances)
        prior_channels = dict(book.channels) if rc.CHANNEL else {}
        issued = book.issued_supply
        asyncio.run(rc.apply_body(book, anchor, h, block["transactions"]))
        rc.require(book.commitment(h["height"]) == h["state"], "wrong_state_commitment")
        changes = {addr: n - before.get(addr, 0) for addr, n in book.balances.items()
                   if addr not in before or before[addr] != n}
        delta = dict(issued=book.issued_supply - issued, balances=changes)
        if rc.CHANNEL:
            delta["channels"] = {k:v for k,v in book.channels.items() if prior_channels.get(k) != v}
    work = sum((1 << 256) // (header["target"] + 1) for header, _ in history)
    work += (1 << 256) // (h["target"] + 1)
    conn.execute("INSERT INTO blocks VALUES (?,?)", (key, rc.encode(block)))
    conn.execute("INSERT INTO branch_index VALUES (?,?,?,?,?)",
                 (key, parent, h["height"], format(work, "080x"), rc.encode(delta)))


def view(conn, anchor, opening):
    root = anchor["id"]
    scores = {key: int(work, 16) for key, work in conn.execute("""SELECT id,chainwork FROM branch_index i
             WHERE NOT EXISTS (SELECT 1 FROM branch_index c WHERE c.parent=i.id) ORDER BY id""")}
    decision, selected = rc.pow_rules.select_scores(scores)
    tip = selected or root
    if decision == "pending_equal_work":
        most = max(scores.values())
        leaders = [key for key, score in scores.items() if score == most]
        while len(set(leaders)) > 1:
            positions = [(key, *conn.execute("SELECT parent,height FROM branch_index WHERE id=?",
                          (key,)).fetchone()) if key != root else (root, root, anchor["height"])
                         for key in leaders]
            highest = max(height for _, _, height in positions)
            leaders = [parent if height == highest else key for key, parent, height in positions]
        tip = leaders[0]
    history, events = lineage(conn, tip, anchor)
    count = conn.execute("SELECT count(*) FROM blocks").fetchone()[0]
    with projection(anchor, opening, history, events) as book:
        height = anchor["height"] + len(history)
        return dict(network=rc.NETWORK, opening=rc.r.PIN, anchor=root, decision=decision,
                    tip=tip, height=height, branch_work=scores, block_count=count,
                    state_sha256=book.commitment(height), balances=dict(book.balances),
                    issued=book.issued_supply, transaction_count=book.total_transactions,
                    **({"channels": book.channels} if rc.CHANNEL else {}))


def verify_journal(conn, anchor, opening, previous):
    """Check every admitted row and fork against the signed opening before serving a reopened store."""
    children = {}
    blocks = {}
    indexes = {}
    root = anchor["id"]
    rows = conn.execute("""SELECT b.id,b.body,i.parent,i.height,i.chainwork,i.delta FROM blocks b
                        LEFT JOIN branch_index i ON i.id=b.id ORDER BY b.rowid""")
    for key, raw, parent, height, work, delta in rows:
        rc.require(type(raw) is bytes and len(raw) <= rc.MAX_BYTES, "damaged_stored_block")
        block = json.loads(raw)
        rc.require(rc.encode(block) == raw, "noncanonical_store")
        rc.insert_block(blocks, key, block, root)
        h = block["header"]
        rc.require(parent == h["parent"] and height == h["height"], "damaged_index_parent")
        indexes[key] = work, delta
        children.setdefault(parent, []).append(key)
    rc.require(len(blocks) == previous["block_count"] == conn.execute(
        "SELECT count(*) FROM branch_index").fetchone()[0], "damaged_index_count")

    # Walk the tree once. Undo only the validated writes of the child when returning
    # to its parent. Index metadata is compared with these writes and never authorizes them.
    with rc.branch(anchor, opening, {}, []) as book:
        path = []
        stack = [(key, 0, None) for key in children.get(root, ())]
        while stack:
            key, work, undo = stack.pop()
            h = blocks[key]["header"]
            txs = blocks[key]["transactions"]
            if undo is not None:
                balances, issued, mint, count, volume, length, channels = undo
                if rc.CHANNEL:
                    book.channels = channels
                for addr, old in balances.items():
                    if old is None:
                        book.balances.pop(addr, None)
                    else:
                        book.balances[addr] = old
                for tx in txs:
                    del book.transactions[tx["id"]]
                    book._seen_tx_ids.remove(tx["id"])
                    if rc.CHANNEL:
                        book.spends.difference_update(channel.spend_keys(tx))
                    elif tx.get("coinbase") is not True:
                        book.spends.remove((tx["sender"],tx["nonce"]))
                book.issued_supply, book.mint_height = issued, mint
                book.total_transactions, book.total_volume = count, volume
                del book.shards[0][length:]
                path.pop()
                continue
            rc.check_time(h["timestamp"], path, anchor)
            rc.require(rc.pow_rules.verify_header(h, path, anchor, window=rc.WINDOW, interval=rc.INTERVAL,
                       min_target=rc.MIN_TARGET, max_target=rc.MAX_TARGET) == key
                       and rc.digest(txs) == h["transactions"], "damaged_persisted_work_or_body")
            rc.require(isinstance(txs, list) and all(type(t) is dict for t in txs), "damaged_transaction")
            affected = {h["fee_recipient"]} if rc.ATOMS else set()
            for t in txs:
                if rc.ATOMS and "fee_bid" in t:
                    bid = t["fee_bid"]
                    rc.require(type(bid) is dict and rc.r.hex_value(bid.get("key"), rc.OWNER_KEY_HEX), "invalid_fee_bid")
                    affected.add(rc.owner_address(bid["key"]))
                if rc.CHANNEL and "op" in t:
                    affected.update(channel.validate_terms(t.get("terms"), anchor))
                else:
                    rc.require(all(isinstance(t.get(k), str) for k in ("sender", "receiver")), "damaged_transaction")
                    affected.update((t["sender"], t["receiver"]))
            prior = {addr: book.balances.get(addr) for addr in affected}
            channels = dict(book.channels) if rc.CHANNEL else {}
            undo = (prior, book.issued_supply, book.mint_height, book.total_transactions,
                    book.total_volume, len(book.shards[0]), channels)
            asyncio.run(rc.apply_body(book, anchor, h, txs))
            work += (1 << 256) // (h["target"] + 1)
            changes = {addr:book.balances[addr]-(old or 0) for addr,old in prior.items()
                       if addr in book.balances and old != book.balances[addr]}
            delta = dict(issued=book.issued_supply-undo[1], balances=changes)
            if rc.CHANNEL:
                delta["channels"] = {k:v for k,v in book.channels.items() if channels.get(k) != v}
            delta = rc.encode(delta)
            rc.require(indexes[key] == (format(work,"080x"),delta)
                       and book.commitment(h["height"]) == h["state"], "damaged_persisted_state_or_work_index")
            path.append((h,key))
            stack.append((key,work,undo))
            stack.extend((child,work,None) for child in children.get(key, ()))
    rc.require(previous == view(conn, anchor, opening), "damaged_selected_view")
    return blocks


def operate(conn, args, anchor, opening, public_block, snapshot, mining_transfers, peer_base):
    rows = conn.execute("SELECT s.body,h.digest FROM selected_view s JOIN head h USING(singleton)").fetchall()
    rc.require(len(rows) == 1, "missing_selected_view")
    previous = json.loads(rows[0][0])
    rc.require(previous["anchor"] == anchor["id"] and rc.digest(previous) == rows[0][1],
               "store_commitment_mismatch")
    if rc.PRIVATE_TRIAL and args.command == "submit":
        count, = conn.execute("SELECT COUNT(*) FROM blocks").fetchone()
        rc.require(count < rc.TRIAL_BLOCK_LIMIT, "trial_journal_full_stop")
    if peer_base is None:
        verified_blocks = verify_journal(conn, anchor, opening, previous)
    else:
        rc.require(args.command == "submit" and previous == peer_base, "live_journal_changed")
        verified_blocks = None
    if args.command == "export":
        row = conn.execute("SELECT body FROM blocks WHERE id=?", (args.id,)).fetchone()
        rc.require(bool(row), "unknown_block")
        return json.loads(row[0])
    if args.command == "submit":
        append(conn, anchor, opening, rc.r.opening.public_json(args.block) if public_block is None else public_block)
        previous = view(conn, anchor, opening)
        conn.execute("UPDATE head SET digest=? WHERE singleton=1", (rc.digest(previous),))
        conn.execute("UPDATE selected_view SET body=? WHERE singleton=1", (rc.encode(previous),))
    if args.command == "mine":
        stamp = args.timestamp if args.timestamp is not None else int(rc.time.time())
        rc.admit_time(stamp, anchor)
        parent = args.parent or previous["tip"]
        history, events = lineage(conn, parent, anchor)
        txs = mining_transfers
        if txs is None:
            txs = rc.r.opening.public_json(args.transfers) if args.transfers else []
        conn.commit()
        with projection(anchor, opening, history, events) as book:
            return rc.mine_template(anchor, history, parent, args.miner, stamp, txs, args.attempts, book,
                       reserve=lambda template, count: rc.reserve_nonces(args.store.absolute(), template, count))
    if args.command == "audit":
        blocks = verified_blocks
        replay = rc.summarize(anchor, opening, blocks)
        rc.require(previous == view(conn, anchor, opening) == replay, "full_replay_disagrees")
        return dict(blocks=len(blocks), tip=previous["tip"], state_sha256=previous["state_sha256"],
                    full_replay_agrees=True)
    if snapshot:
        if args.command != "submit":
            return verified_blocks, previous
        return {key:json.loads(raw) for key,raw in conn.execute("SELECT id,body FROM blocks ORDER BY rowid")}, previous
    return previous


def pending_db(store, *, write=False):
    url = (store / rc.DB).absolute().as_uri()
    conn = sqlite3.connect(url + ("?mode=rw" if write else "?mode=ro"), uri=True)
    conn.execute("PRAGMA trusted_schema=OFF")
    return conn


def saved_pending(store):
    with closing(pending_db(store)) as conn:
        rows = conn.execute("SELECT id,body FROM pending_transfers ORDER BY rowid LIMIT ?", (rc.MAX_TRANSFERS+1,)).fetchall()
        rc.require(len(rows) <= rc.MAX_TRANSFERS, "corrupt_pending_pool")
        records = {}
        for key, raw in rows:
            rc.require(len(raw) <= rc.MAX_BYTES, "oversize_saved_transfer")
            tx = json.loads(raw)
            rc.require(tx["id"] == key and rc.encode(tx) == raw, "corrupt_saved_transfer")
            records[key] = tx
        return records


def update_pending(store, previous, updated):
    with closing(pending_db(store, write=True)) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.executemany("DELETE FROM pending_transfers WHERE id=?", [(key,) for key in previous.keys()-updated.keys()])
        conn.executemany("INSERT OR REPLACE INTO pending_transfers VALUES (?,?)",
                         [(key, rc.encode(tx)) for key, tx in updated.items() if previous.get(key) != tx])


@contextmanager
def selected_book(store, anchor, opening, tip):
    with closing(pending_db(store)) as conn:
        history, events = lineage(conn, tip, anchor)
    with projection(anchor, opening, history, events) as book:
        yield book
