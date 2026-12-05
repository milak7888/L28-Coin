# SPDX-License-Identifier: Apache-2.0
"""Run with the pinned hybrid-private-trial descriptor, using public evidence only."""
import json
from pathlib import Path
import tarfile
from types import SimpleNamespace

import pytest

from coin import v2_commerce_wallet as wallet
from coin import v2_peer_export as export

rc, net = wallet.rc, wallet.net
ROOT = Path(__file__).resolve().parents[1]
private_trial = pytest.mark.skipif(not rc.PRIVATE_TRIAL, reason="requires pinned private trial")


@private_trial
def test_pins_and_accounting():
    anchor, opening = rc.bootstrap()
    assert anchor["id"] == rc.PRIVATE_TRIAL_PIN == rc.digest(rc.quarantined_descriptor())
    legacy = rc.quarantined_descriptor(hybrid=True, private_trial=False)
    assert rc.digest(legacy) == rc.HYBRID_PIN
    assert all(domain != legacy["signing_domains"][key] for key, domain in anchor["signing_domains"].items())
    assert anchor["atoms_per_l28"] == 10**6 and anchor["challenge_blocks"] == 288
    assert opening["issued_accounting"] == 2824584 and wallet.DEPTH == wallet.FUNDING_DEPTH == wallet.PAYOUT_DEPTH == 6


@private_trial
def test_foreign_history_before_mutation(tmp_path):
    store = (tmp_path / "store").resolve()
    before = rc.operate(SimpleNamespace(command="init", store=store))
    with tarfile.open(ROOT / "reports/hybrid_ownership_public_execution.tar.gz") as archive:
        block = json.load(archive.extractfile("block-1.json"))
    with pytest.raises(rc.Rejected):
        rc.operate(SimpleNamespace(command="submit", store=store), public_block=block)
    assert rc.operate(SimpleNamespace(command="status", store=store)) == before


@private_trial
def test_owner_quote_binding():
    key = "01" * 1344
    owner = rc.owner_address(key)
    payout = rc.owner_address("02" * 1344)
    args = ("a" * 64, "f" * 64, payout)
    bound = wallet.binding(*args, expiry_bound=True, payer_owner=owner)
    assert bound["payer_owner"] == owner and bound["anchor"] == rc.PRIVATE_TRIAL_PIN
    wallet.verify_grant_owner({"payer": key}, bound)
    with pytest.raises(rc.Rejected):
        wallet.verify_grant_owner({"payer": "03" * 1344}, bound)
    with pytest.raises(rc.Rejected):
        wallet.binding(*args, expiry_bound=False, payer_owner=owner)
    with pytest.raises(rc.Rejected):
        wallet.binding(*args, expiry_bound=True, payer_owner=rc._derive_address(key[-64:]))


@private_trial
def test_requester_substitution_before_key_load(tmp_path, monkeypatch):
    requester = (tmp_path / "requester").resolve()
    requester.mkdir(mode=0o700)
    public = "ab" * 32
    wallet.record(requester, "identity.json", dict(public_key=public, address=rc._derive_address(public),
                                                  network=rc.NETWORK, test_only=True))
    monkeypatch.setenv("L28_TRIAL_REQUESTER_DIRECTORY", str(requester))
    monkeypatch.setattr(wallet, "load_key", lambda *a, **k: pytest.fail("unauthorized key access"))
    with pytest.raises(rc.Rejected, match="requester_enrollment_mismatch"):
        wallet.sign_request(tmp_path / "spending", {"requester": "cd"*32,
                            "input_sha256": wallet.input_digest("work")}, "work")


@pytest.mark.parametrize("setting", [{"public_peers": True}, {"peer_address": ["100.64.0.1:5000"]},
                                    {"peer_listen": "127.0.0.1:5000"}, {"enrolled_only": False}])
@private_trial
def test_invalid_transport_before_store(setting, tmp_path):
    args = dict(store=tmp_path.resolve() / "node", port=49280, seed=[49281], enrolled_only=True)
    with pytest.raises(rc.Rejected):
        net.serve(SimpleNamespace(**(args | setting)))
    assert not args["store"].exists()


@private_trial
def test_export_is_scoped_and_read_only():
    assert rc.TRIAL_BLOCK_LIMIT == 321
    for action in ("status", "mine", "submit", "wallet"):
        with pytest.raises(rc.Rejected):
            export.public_query({"action": action}, 49281)
    with pytest.raises(rc.Rejected, match="foreign_principal"):
        export.public_query(dict(action="inventory", offset=0, epoch=None, from_port=49282), 49281)


@pytest.mark.skipif(rc.SELECTOR != "policy-review", reason="public proofs belong to policy-review")
def test_enrolled_joiner_replays_321_retained_blocks(tmp_path, monkeypatch):
    """Test the shared enrolled transport at trial capacity in the proofs' own domain."""
    import threading

    proofs = json.loads((ROOT / "reports/integrated_policy_public_replay.json").read_bytes())["blocks"]
    limit = 321
    monkeypatch.setattr(rc, "TRIAL_BLOCK_LIMIT", limit)
    stores = [(tmp_path / name).resolve() for name in ("survivor", "joiner")]
    for store in stores:
        rc.operate(SimpleNamespace(command="init", store=store))
    source = net.Peer(stores[0], 49280, [49281], enrolled=True)
    joiner = net.Peer(stores[1], 49281, [49280], enrolled=True)
    for block in proofs[:limit]:
        source.submit("block", block)

    def local_export(endpoint, anchor, action, *, deadline, **params):
        assert endpoint == source.port and anchor == source.root
        operation, body = export.public_query(dict(action=action, **params), joiner.port)
        return source.handle(dict(action=operation, **body))

    monkeypatch.setattr(net, "request", local_export)
    stop = threading.Event()
    while len(joiner.blocks) < limit:
        before = len(joiner.blocks)
        joiner.pull(source.port, stop)
        assert 0 < len(joiner.blocks) - before <= 4
    assert joiner.view == source.view
    with pytest.raises(rc.Rejected, match="trial_journal_full_stop"):
        joiner.submit("block", proofs[limit])
    audit = rc.operate(SimpleNamespace(command="audit", store=stores[1]))
    assert audit["blocks"] == limit and audit["state_sha256"] == source.view["state_sha256"]
