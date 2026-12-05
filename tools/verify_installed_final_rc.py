# SPDX-License-Identifier: Apache-2.0
"""Replay the pinned public economics history and policy history and accepted hybrid history with the installed private-trial kit."""
import hashlib
from importlib.metadata import distribution
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import tempfile
from types import SimpleNamespace
from unittest.mock import patch
from zipfile import ZipFile

from coin import v2_atom_custody as custody
from coin import v2_channel_observer as observer
from coin import v2_channel_wallet as signer
from coin import v2_native_commerce as commerce
from coin import v2_peer_network as node

wallet = commerce.w
rc = wallet.rc
EXPECTED = "3b1efad37230d2fad6c2f2f7d6d9119fee7d81525fb1d80215bdda1423c25fa4"
PUBLIC_SHA = "35373c3f4b97dc81801ea2aa0de8bb9ca3f73877a5a8dc3fffd801a6542a8e4b"
PROVIDER = "e4442f6eee040c247a36716db64977095eccd13b5acb100928367d22ea804432"


def check(ok, message):
    if not ok:
        raise ValueError(message)


def cli(name, *args, profile="atoms", error=None, settings=None):
    executable = Path(sys.prefix, "bin", name)
    run = subprocess.run([executable, *args], env=dict(os.environ, L28_V2_PROFILE=profile) | (settings or {}),
                         stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=90)
    if error:
        check(run.returncode != 0 and error in run.stderr, f"{name} failed to reject: {run.stderr}")
        return
    check(run.returncode == 0, f"{name}: {run.stderr}")
    return json.loads(run.stdout)


REVIEW_ANCHOR = "7608199c54d998aa3fed5d11dcd43796874e9881aabbfd4aee164754df1a94dd"
REVIEW_STATE = "0f12050760ed29d77424be47113c3b0faf757200255a27eeb723ade961b5b323"
PRODUCTION_PROPOSAL = "91fbf5b67dc4056d093b06d0e287bbff3a772ee4117a710af4b878ee0b8dd6a1"
REVIEW_PUBLIC_SHA = "5df5d39ad5a9c1db7efaef3b8bafcd5056b73850a08a85de202320b297f29374"


def verify_hybrid(temp):
    import tarfile
    check(rc.SELECTOR == "hybrid-ownership", "wrong historical hybrid profile")
    archive = Path(__file__).with_name("hybrid_ownership_public_execution.tar.gz")
    check(hashlib.sha256(archive.read_bytes()).hexdigest() ==
          "879f21e89c834a7e2a03766a7b7f32a6bf6dcec1004d912c1dc6eac370ebfacf",
          "hybrid public archive mismatch")
    store = temp / "hybrid"
    view = rc.operate(SimpleNamespace(command="init", store=store))
    with tarfile.open(archive, "r:gz") as proofs:
        for height in range(1, 303):
            payload = proofs.extractfile(f"block-{height}.json").read(rc.MAX_BYTES + 1)
            check(len(payload) <= rc.MAX_BYTES, "oversized block")
            view = rc.operate(SimpleNamespace(command="submit", store=store),
                              public_block=json.loads(payload), peer_base=view)
    audit = cli("l28-ledger", "audit", "--store", store, profile="hybrid-ownership")
    check(audit["blocks"] == 302 and audit["full_replay_agrees"] and audit["state_sha256"] ==
          "5e0d05e58ecca9f505541d60d419a313683a25db0870840e739daec2885a0732", "hybrid replay mismatch")
    settings = {"L28_RC_TRIAL_ANCHOR": rc.PRIVATE_TRIAL_PIN}
    trial = cli("l28-ledger", "profile", "effective", profile="hybrid-private-trial", settings=settings)
    check(trial["anchor"] == rc.PRIVATE_TRIAL_PIN and trial["descriptor"]["network"] ==
          rc.PRIVATE_TRIAL_NETWORK and trial["issued_unit"] == "atoms", "private descriptor mismatch")
    cli("l28-ledger", "status", "--store", store, profile="hybrid-private-trial",
        settings=settings, error="store_profile_mismatch")
    cli("l28-node", "serve", "--port", "49280", "--store", temp / "unused", "--enrolled-only",
        "--seed", "49281", "--public-peers", profile="hybrid-private-trial", settings=settings,
        error="restricted_loopback_peers_required")
    check(not (temp / "unused").exists(), "unexpected peer initialization")
    return dict(audit=audit, trial_anchor=trial["anchor"], rejected_foreign_store=True,
                rejected_public_peering=True)


def verify_trial(temp):
    # Exercise the installed validator with a genuine, previously accepted foreign block.
    import tarfile
    from coin import v2_peer_export
    anchor, _ = rc.bootstrap()
    check(rc.PRIVATE_TRIAL and anchor["id"] == rc.PRIVATE_TRIAL_PIN, "unbound trial")
    with tarfile.open(Path(__file__).with_name("hybrid_ownership_public_execution.tar.gz")) as archive:
        block = json.load(archive.extractfile("block-3.json"))
    retained = next(tx for tx in block["transactions"] if tx.get("public_key"))
    store = temp / "trial"
    before = rc.operate(SimpleNamespace(command="init", store=store))
    def rejects(callback, *args, **kwargs):
        try:
            callback(*args, **kwargs)
        except rc.Rejected:
            return
        raise ValueError("foreign evidence or authority accepted")
    rejects(rc.operate, SimpleNamespace(command="submit", store=store), public_block=block)
    rejects(rc.verify_transfer, retained)
    rejects(wallet.verify_grant_owner, {"payer": retained["public_key"]}, {"payer_owner": retained["receiver"]})
    check(rc.operate(SimpleNamespace(command="status", store=store)) == before, "foreign history mutated trial")
    for action in ("status", "mine", "submit", "wallet"):
        rejects(v2_peer_export.public_query, {"action": action}, 49280)
    return dict(anchor=anchor["id"], foreign_block_rejected=True, foreign_payment_rejected=True,
                wrong_grant_owner_rejected=True, export_restricted=True, store_unchanged=True)


def installed_files():
    dist = distribution("l28-independent-rc")
    check(dist.version == "2.0.0rc5", "unexpected installed version")
    wheel = Path(__file__).with_name("l28_independent_rc-2.0.0rc5-py3-none-any.whl")
    with ZipFile(wheel) as archive:
        names = [n for n in archive.namelist() if n.startswith("coin/")]
        for name in names:
            path = Path(dist.locate_file(name)).resolve()
            check(path.is_relative_to(Path(sys.prefix).resolve())
                  and path.read_bytes() == archive.read(name), f"installed file mismatch: {name}")
    return len(names)


def verify_review(temp):
    check(rc.QUARANTINE and rc.bootstrap()[0]["id"] == REVIEW_ANCHOR, "wrong review network")
    public = Path(__file__).with_name("integrated_policy_public_replay.json").read_bytes()
    check(hashlib.sha256(public).hexdigest() == REVIEW_PUBLIC_SHA, "wrong public review history")
    data = json.loads(public)
    store = temp / "review"
    view = rc.operate(SimpleNamespace(command="init", store=store))
    for block in data["blocks"]:
        view = rc.operate(SimpleNamespace(command="submit", store=store), public_block=block, peer_base=view)
    audit = cli("l28-ledger", "audit", "--store", store, profile="policy-review")
    check(audit == data["audit"] and audit["full_replay_agrees"] and audit["blocks"] == 322
          and audit["state_sha256"] == REVIEW_STATE, "review replay mismatch")
    purchase = data["purchase"]
    offer = json.loads(purchase["offer_wire"])
    payment = purchase["transaction"]["id"]
    handoff = dict(offer=offer, payment_id=payment)
    delivery = json.loads(data["delivery_wire"])
    confirmed = commerce.verify_delivery(handoff, data["provider"], delivery, store)
    check(confirmed["payment_id"] == payment and confirmed["state_sha256"] == REVIEW_STATE
          and confirmed["depth"] >= 6, "payment not confirmed")
    cert = data["certificate"]
    report = observer.inspect_channel(store, rc.digest(cert["terms"]), cert)
    leader, = report["leaders"]
    check(report["state_sha256"] == REVIEW_STATE and report["fork_choice"] == "selected"
          and leader["status"] == "closed_matching_certificate" and leader["locked"] == 0
          and leader["last_operation"] == "finalize" and leader["last_operation_depth"] >= 6,
          "incorrect disputed close")
    cli("l28-ledger", "status", "--store", store, profile="atoms", error="store_commitment_mismatch")
    return dict(anchor=REVIEW_ANCHOR, audit=audit, payment_id=payment,
                receipt_id=delivery["receipt"]["receipt_id"], dispute=leader["status"],
                escrow=leader["locked"], last_operation=leader["last_operation"])


def verify(temp):
    check(sys.version_info[:2] == (3, 11) and sys.prefix != sys.base_prefix, "fresh CPython 3.11 venv required")
    components = (node, signer, wallet, commerce, observer)
    for module in components:
        check(Path(module.__file__).resolve().is_relative_to(Path(sys.prefix).resolve()), "source checkout import")
    profile = cli("l28-ledger", "profile", "effective")
    anchor = profile["anchor"]
    terms = profile["descriptor"]
    check(terms["atoms_per_l28"] == 1_000_000 and terms["network"] == rc.units.NETWORK
          and terms["profile"] == rc.units.PROFILE and rc.digest(terms) == anchor, "descriptor mismatch")
    check(profile["issued_unit"] == "atoms" and profile["issued"] == 2824584 * rc.SCALE, "opening units mismatch")
    for component in components:
        effective, _ = component.rc.bootstrap()
        check(effective == dict(terms, id=anchor) and component.rc.SCALE == terms["atoms_per_l28"],
              f"{component.__name__} profile mismatch")
    public = Path(__file__).with_name("payment_economics_execution.json").read_bytes()
    check(hashlib.sha256(public).hexdigest() == PUBLIC_SHA, "wrong retained history")
    record = json.loads(public)
    store = temp / "validator"
    check(cli("l28-ledger", "init", "--store", store)["anchor"] == anchor, "wrong opening")
    blocks = record["blocks_in_submission_order"]
    for block in blocks:
        path = temp / "public-block.json"
        path.write_bytes(rc.encode(block))
        cli("l28-ledger", "submit", "--store", store, "--block", path)
    audit = cli("l28-ledger", "audit", "--store", store)
    check(audit == record["run"]["disputed"] and audit["state_sha256"] == EXPECTED
          and audit["blocks"] == len(blocks) == 25 and audit["full_replay_agrees"], "public replay mismatch")
    cli("l28-ledger", "status", "--store", store, profile="verification", error="store_commitment_mismatch")
    purchase = json.loads(record["public_purchase_wire"])
    request, quote = wallet.verify_offer(purchase["offer"], PROVIDER)
    delivery = purchase["delivery"]
    cert = purchase["certificate"]
    payment = rc.digest(cert)
    check(payment == purchase["payment_id"] and hashlib.sha256(wallet.wire(delivery)).hexdigest()
          == purchase["delivery_sha256"], "payment or delivery mismatch")
    wallet.svc.verify_service_receipt(delivery["receipt"], request=request, quote=quote,
                                      service_result=delivery["service_result"], payment_tx_id=payment, **wallet.PRICING)
    check(delivery["service_result"]["output"] == wallet.svc.text_summary(request["input"]["text"]),
          "summary mismatch")
    try:
        wallet.svc.verify_service_quote(quote, request=request)  # Original whole-L28 interface.
    except wallet.svc.DemoError:
        pass
    else:
        raise ValueError("atom quote accepted in whole-L28 interface")
    challenge = next(t for b in reversed(blocks) for t in b["transactions"] if t.get("op") == "challenge")
    channel_terms = challenge["terms"]
    before = cert["previous"]["state"]
    after = signer.ch.next_state(channel_terms, before, 0, quote["amount"], wallet.payment_nonce(purchase["offer"]))
    check(after == cert["state"], "quote binding mismatch")
    signer.ch.verify_pair("fund", channel_terms, before, cert["previous"]["signatures"])
    signer.ch.verify_pair("update", channel_terms, after, cert["signatures"])
    channel = rc.digest(channel_terms)
    path = temp / "certificate.json"
    path.write_bytes(rc.encode({k: challenge[k] for k in ("terms", "state", "signatures")}))
    outcome = cli("l28-channel-observer", "--store", store, "--channel", channel, "--certificate", path)
    leader, = outcome["leaders"]
    check(outcome["state_sha256"] == EXPECTED and leader["status"] == "closed_matching_certificate"
          and leader["last_operation"] == "finalize" and leader["locked"] == 0, "disputed payout mismatch")
    # Exercise witness-bound resume with a real private directory but no key or live witness.
    claimant = temp / "claimant"
    claimant.mkdir(mode=0o700)
    settings = dict(L28_CUSTODY_PIN="1"*64, L28_CUSTODY_WITNESS=str(temp / "absent-witness"),
                    L28_CUSTODY_STORE=str(store))
    # As a positive control, validate the same paths before removing the empty
    # fixture witness. This isolates the missing prerequisite from CLI error redaction.
    witness = Path(settings["L28_CUSTODY_WITNESS"])
    witness.mkdir(mode=0o700)
    with patch.dict(os.environ, settings):
        check(custody.context(claimant) == (witness, store), "invalid witness control")
        witness.rmdir()
        try:
            custody.resume(claimant, store)
        except rc.Rejected as exc:
            check(str(exc) == "private_directory_required", "unexpected recovery rejection")
        else:
            raise ValueError("takeover accepted without live witness")
    cli("l28-wallet", "resume-restored", "--wallet", claimant, "--store", store,
        settings=settings, error="wallet_operation_rejected")
    check(not list(claimant.iterdir()) and not (temp / "absent-witness").exists(), "unexpected custody write")
    cli("l28-ledger", "profile", "effective", profile="production",
        error="production_profile_has_no_governed_adoption")
    cli("l28-node", "serve", "--port", "49280", "--store", temp / "unused-node",
        "--peer-listen", "8.8.8.8:49350", error="private_peer_endpoint_required")
    check(not (temp / "unused-node").exists(), "unexpected peer store")
    check(rc.digest(rc.integrated_proposal()) == PRODUCTION_PROPOSAL, "production descriptor mismatch")
    review = subprocess.run([sys.executable, "-I", str(Path(__file__).resolve()), "--review"],
                            env=dict(os.environ, L28_V2_PROFILE="policy-review"), check=True,
                            stdout=subprocess.PIPE, text=True, timeout=1800)
    hybrid = subprocess.run([sys.executable, "-I", str(Path(__file__).resolve()), "--hybrid"],
                            env=dict(os.environ, L28_V2_PROFILE="hybrid-ownership"), check=True,
                            stdout=subprocess.PIPE, text=True, timeout=1800)
    trial = subprocess.run([sys.executable, "-I", str(Path(__file__).resolve()), "--trial"],
                           env=dict(os.environ, L28_V2_PROFILE="hybrid-private-trial",
                                    L28_RC_TRIAL_ANCHOR=rc.PRIVATE_TRIAL_PIN), check=True,
                           capture_output=True, text=True, timeout=90)
    return dict(trial=json.loads(trial.stdout), hybrid=json.loads(hybrid.stdout), system=platform.system(), machine=platform.machine(), python=platform.python_version(),
                anchor=anchor, network=terms["network"], profile=terms["profile"], atoms_per_l28=rc.SCALE,
                components=[m.__name__ for m in components], audit=audit, payment_id=payment,
                delivery_sha256=purchase["delivery_sha256"], receipt_id=delivery["receipt"]["receipt_id"],
                dispute=leader["status"], final_operation=leader["last_operation"], escrow=leader["locked"],
                witness_reconciled=outcome["witness_reconciled"], mixed_store_rejected=True,
                mixed_unit_quote_rejected=True, missing_witness_resume_rejected=True,
                production_locked=True, public_peers_default_disabled=True, review=json.loads(review.stdout),
                verified_installed_files=installed_files())


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as private:
        result = {(): verify, ("--review",): verify_review, ("--hybrid",): verify_hybrid,
                  ("--trial",): verify_trial}[tuple(sys.argv[1:])]
        print(json.dumps(result(Path(private).resolve()), sort_keys=True))
