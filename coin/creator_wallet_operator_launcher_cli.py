"""Mac offline launcher for one public control challenge."""

import ctypes
from datetime import datetime
from decimal import Decimal
import errno
import json
import os
from pathlib import Path
import re
import resource
import stat
import subprocess
import sys

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from . import creator_wallet_control_proof as contract
from . import creator_wallet_operator_signer_cli as signer


MAX_WALLET_BYTES = 4096
MAX_METADATA_INTEGER = 2**63 - 1
REQUIRED_FIELDS = {"name", "address", "public_key", "private_key"}
HISTORICAL_DATE = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}"
    r"(?:[T ][0-9]{2}:[0-9]{2}(?::[0-9]{2}(?:\.[0-9]{1,6})?)?"
    r"(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])?)?"
)
SIGNER = "coin.creator_wallet_operator_signer_cli"


def _require_private_file(fd: int) -> None:
    info = os.fstat(fd)
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) not in (0o400, 0o600)
            or info.st_nlink != 1 or not 0 < info.st_size <= MAX_WALLET_BYTES):
        raise ValueError("unsafe file")
    # Darwin mode bits alone do not describe the extended ACL. Query the same
    # open file; only ENOENT (no extended ACL on this descriptor) is accepted.
    libc = ctypes.CDLL("/usr/lib/libSystem.B.dylib", use_errno=True)
    get_acl = libc.acl_get_fd_np
    get_acl.argtypes = [ctypes.c_int, ctypes.c_int]
    get_acl.restype = ctypes.c_void_p
    acl = get_acl(fd, 0x100)  # ACL_TYPE_EXTENDED
    if acl:
        libc.acl_free.argtypes = [ctypes.c_void_p]
        libc.acl_free(acl)
        raise ValueError("extended ACL")
    if ctypes.get_errno() != errno.ENOENT:
        raise ValueError("unknown ACL")


def _valid_metadata(field: str, value: object) -> bool:
    if field in ("balance", "locked_in_treasury"):
        if isinstance(value, Decimal):
            return (value.is_finite() and 0 <= value <= MAX_METADATA_INTEGER
                    and value == value.to_integral_value())
        return type(value) is int and 0 <= value <= MAX_METADATA_INTEGER
    if field in ("entries_mined", "treasury_lock_height"):
        return type(value) is int and 0 <= value <= MAX_METADATA_INTEGER
    if not isinstance(value, str):
        return False
    if field == "note":
        return not value or value.isprintable()
    if field == "status":
        return value.isprintable() and bool(value.strip())
    if field == "treasury_address":
        return contract.ADDRESS_RE.fullmatch(value) is not None
    if field in ("allocation_date", "updated_date") and HISTORICAL_DATE.fullmatch(value):
        # Check calendar and clock values after checking the timestamp syntax.
        try:
            datetime.fromisoformat(value)
        except ValueError:
            return False
        return True
    return False


def _read_wallet(path: Path) -> dict:
    if sys.platform != "darwin" or path.anchor != "/" or ".." in path.parts:
        raise ValueError("expected absolute local Mac path")
    flags = os.O_RDONLY | os.O_NOFOLLOW_ANY | os.O_NONBLOCK | os.O_CLOEXEC
    with os.fdopen(os.open(path, flags), "rb") as source:
        _require_private_file(source.fileno())
        raw = source.read(MAX_WALLET_BYTES + 1)
    if len(raw) > MAX_WALLET_BYTES:
        raise ValueError("oversize")
    # Preserve decimal digits so rounding cannot admit a fractional quantity.
    wallet = json.loads(raw.decode("utf-8"), parse_float=Decimal,
                        parse_constant=contract._reject_constant,
                        object_pairs_hook=contract._pairs_no_duplicates)
    if (not isinstance(wallet, dict) or not REQUIRED_FIELDS <= wallet.keys()
            or not all(isinstance(wallet[k], str) for k in REQUIRED_FIELDS) or not wallet["name"].strip()
            or not contract.HEX64_RE.fullmatch(wallet["private_key"])
            or not contract.HEX64_RE.fullmatch(wallet["public_key"])
            or not contract.ADDRESS_RE.fullmatch(wallet["address"])):
        raise ValueError("invalid schema")
    for field in wallet.keys() - REQUIRED_FIELDS:
        if not _valid_metadata(field, wallet[field]):
            raise ValueError("invalid metadata")
    return {field: wallet[field] for field in REQUIRED_FIELDS}


def _check_mode_identity(public: str, address: str, *, creator_only: bool) -> None:
    if creator_only:
        contract._validate_identity({"public_key": public, "address": address})
    elif public == contract.FIXED_CREATOR_PUBLIC_KEY:
        raise ValueError("synthetic-only mode")


def _run_signer(path: Path, arguments: list[str], *, creator_only: bool, timeout: int):
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    wallet = _read_wallet(path)
    seed = bytearray.fromhex(wallet.pop("private_key"))
    try:
        public = Ed25519PrivateKey.from_private_bytes(seed).public_key().public_bytes_raw().hex()
        address = contract._derive_address(public)
        if public != wallet["public_key"] or address != wallet["address"]:
            raise ValueError("identity mismatch")
        _check_mode_identity(public, address, creator_only=creator_only)
        child = subprocess.run(
            [sys.executable, "-E", "-s", "-B", "-m", SIGNER, *arguments],
            cwd=Path(__file__).resolve().parents[1], env={}, input=seed,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, close_fds=True,
            check=True, timeout=timeout,
        )
    finally:
        seed[:] = bytes(len(seed))
    return public, address, child.stdout


def _launch_transfer(path: Path, payload_path: Path) -> str:
    payload = signer.approved_payload(payload_path)
    if not sys.stdin.isatty():
        raise ValueError("interactive launcher required")
    public, _, output = _run_signer(path, [signer.TRANSFER_FLAG, str(payload_path)], creator_only=True, timeout=180)
    if re.fullmatch(rb"[0-9a-f]{128}\n", output) is None:
        raise ValueError("unexpected signer output")
    signature = output[:-1].decode("ascii")
    Ed25519PublicKey.from_public_bytes(bytes.fromhex(public)).verify(bytes.fromhex(signature), payload)
    return signature


def _launch(path: Path, challenge: str, *, creator_only: bool = False) -> dict:
    public, address, output = _run_signer(path, ["--challenge-id", challenge], creator_only=creator_only, timeout=10)
    proof = contract._parse(output)
    contract._validate_schema(proof)
    if (proof["challenge_id"], proof["public_key"], proof["address"]) != (challenge, public, address):
        raise ValueError("unexpected proof")
    contract._verify_signature(proof)
    return proof


def main() -> int:
    args = sys.argv[1:]
    creator_only = args[:1] == ["--creator-only"]
    if creator_only:
        args = args[1:]
    if creator_only and len(args) == 4 and args[0] == "--wallet" and args[2] == signer.TRANSFER_FLAG:
        try:
            print(_launch_transfer(Path(args[1]), Path(args[3])))
        except Exception:
            print("Offline transfer signature unavailable.", file=sys.stderr)
            return 1
        return 0
    if (len(args) != 4 or args[0] != "--wallet" or args[2] != "--challenge-id"
            or not contract.HEX64_RE.fullmatch(args[3])):
        print("Expected [--creator-only] --wallet PATH --challenge-id HEX64.", file=sys.stderr)
        return 2
    try:
        proof = _launch(Path(args[1]), args[3], creator_only=creator_only)
        print(json.dumps(proof, separators=(",", ":")))
    except Exception:
        print("Offline wallet proof unavailable.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
