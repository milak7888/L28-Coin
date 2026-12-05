# SPDX-License-Identifier: Apache-2.0
"""Reproduce the CPython 3.11 candidate wheel using only the standard library."""
import argparse
import base64
import csv
import hashlib
import io
from pathlib import Path
from zipfile import ZIP_STORED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[1]
NAME = "l28_independent_rc"
VERSION = "2.0.0rc6"
WHEEL = f"{NAME}-{VERSION}-py3-none-any.whl"
INFO = f"{NAME}-{VERSION}.dist-info"

# Reviewed import closure of the runtime entry points and the UAII SDK.
MODULES = """__init__ creator_wallet_control_proof creator_wallet_operator_launcher_cli
creator_wallet_operator_signer_cli disposable_offline_transfer_demo disposable_testnet_identity
disposable_testnet_option_a_policy durable_restart_safe_service_demo ledger limited_testnet_service_demo
mining offline_consensus_validator_a offline_consensus_validator_b offline_consensus_vectors
persistent_disposable_testnet_node prospective_settlement_demo public_testnet_service_demo
synthetic_claim_recognition transaction_builder two_agent_service_external_access_demo
two_agent_service_transaction_demo tx_validation uaii_json uaii_python_sdk uaii_reference_core
uaii_resource_limits uaii_signed_receipt v2_bootstrap_consensus v2_commerce_wallet
v2_controlled_creator_transfer v2_isolated_opening_ledger v2_native_commerce v2_opening_state
v2_peer_network v2_peer_export v2_branch_index v2_atom_custody v2_wallet_backup v2_ratification
v2_production_specification v2_hybrid_ownership v2_payment_units v2_payment_channel v2_channel_wallet v2_channel_commerce v2_channel_observer""".split()
ASSETS = ("docs/v2_opening_state_candidate_v0.1.json", "release/v2_rc_opening_ratification.json",
          "release/v2_final_production_descriptor.json")


def archive(path, entries):
    with ZipFile(path, "w", compression=ZIP_STORED) as out:
        for name, data in sorted(entries.items()):
            item = ZipInfo(name, (1980, 1, 1, 0, 0, 0))
            item.create_system = 3
            item.external_attr = 0o100644 << 16
            out.writestr(item, data)


def build(directory):
    directory.mkdir(parents=True, exist_ok=True)
    files = {f"coin/{mod}.py": (ROOT / "coin" / (mod + ".py")).read_bytes() for mod in MODULES}
    for path in ASSETS:
        files["coin/_rc/" + path] = (ROOT / path).read_bytes()
    for name in ("LICENSE", "NOTICE"):
        files[f"{INFO}/{name}"] = (ROOT / name).read_bytes()
    files[f"{INFO}/METADATA"] = (
        f"Metadata-Version: 2.1\nName: {NAME}\nVersion: {VERSION}\n"
        "Summary: Experimental valueless L28 evaluation candidate\n"
        "License: Apache-2.0\nRequires-Python: >=3.11,<3.12\n"
        "Requires-Dist: cryptography==49.0.0\n\n").encode()
    files[f"{INFO}/WHEEL"] = b"Wheel-Version: 1.0\nGenerator: l28-rc\nRoot-Is-Purelib: true\nTag: py3-none-any\n"
    files[f"{INFO}/entry_points.txt"] = b"""[console_scripts]
l28-node = coin.v2_peer_network:main
l28-ledger = coin.v2_bootstrap_consensus:main
l28-wallet = coin.v2_commerce_wallet:main
l28-commerce = coin.v2_native_commerce:main
l28-channel-wallet = coin.v2_channel_wallet:main
l28-channel-observer = coin.v2_channel_observer:main
l28-peer-export = coin.v2_peer_export:main
"""
    rows = io.StringIO(newline="")
    writer = csv.writer(rows, lineterminator="\n")
    for name, data in sorted(files.items()):
        digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).decode().rstrip("=")
        writer.writerow((name, "sha256=" + digest, len(data)))
    record = f"{INFO}/RECORD"
    writer.writerow((record, "", ""))
    files[record] = rows.getvalue().encode()
    output = directory / WHEEL
    archive(output, files)
    return output


def platform_kit(wheel, wheelhouse, target):
    release = ROOT / "release/independent-v2-rc1"
    lock = (release / "dependencies.lock").read_bytes()
    files = {"dependencies.lock": lock, wheel.name: wheel.read_bytes(),
             "INSTALL.md": (ROOT / "docs/releases/rc6-evaluation.md").read_bytes(),
             "verify_evaluation.py": (ROOT / "tools/verify_evaluation.py").read_bytes(),
             "production_migration_execution.json": (ROOT / "reports/production_migration_execution.json").read_bytes(),
             "v2_rc_opening_ratification.json": (ROOT / "release/v2_rc_opening_ratification.json").read_bytes()}
    for line in lock.decode("ascii").splitlines():
        pin, *hashes = line.split()
        name, version = pin.split("==")
        prefix = f"{name}-{version}-"
        def compatible(path):
            if path.name.endswith("-py3-none-any.whl"):
                return True
            _, python_tag, abi, platforms = path.stem.rsplit("-", 3)
            if python_tag != "cp311" or abi not in ("cp311", "abi3"):
                return False
            if target == "macos-arm64":
                return "macosx_11_0_arm64" in platforms.split(".")
            architecture = {"linux-arm64": "aarch64", "linux-x86_64": "x86_64"}[target]
            return any(tag.startswith("manylinux") and tag.endswith("_" + architecture) for tag in platforms.split("."))
        candidates = [p for p in wheelhouse.glob(prefix + "*.whl") if compatible(p)]
        if len(candidates) != 1:
            raise ValueError(f"expected one {target} CPython 3.11 wheel for {pin}")
        data = candidates[0].read_bytes()
        if "--hash=sha256:" + hashlib.sha256(data).hexdigest() not in hashes:
            raise ValueError(f"dependency hash mismatch for {pin}")
        files["deps/" + candidates[0].name] = data
    kit = wheel.parent / f"l28-candidate-{VERSION}-{target}-cp311.zip"
    archive(kit, files)
    return kit


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("directory", type=Path)
    cli.add_argument("--mac-wheelhouse", type=Path, help="assemble an offline kit from locally supplied locked wheels")
    cli.add_argument("--linux-arm64-wheelhouse", type=Path)
    cli.add_argument("--linux-x86-64-wheelhouse", type=Path)
    args = cli.parse_args()
    wheel = build(args.directory)
    artifacts = [wheel]
    if args.mac_wheelhouse:
        artifacts.append(platform_kit(wheel, args.mac_wheelhouse, "macos-arm64"))
    if args.linux_arm64_wheelhouse:
        artifacts.append(platform_kit(wheel, args.linux_arm64_wheelhouse, "linux-arm64"))
    if args.linux_x86_64_wheelhouse:
        artifacts.append(platform_kit(wheel, args.linux_x86_64_wheelhouse, "linux-x86_64"))
    for result in artifacts:
        print(hashlib.sha256(result.read_bytes()).hexdigest(), result.name)
