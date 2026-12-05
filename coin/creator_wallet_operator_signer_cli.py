"""Sign one offline L28 control challenge using a raw Ed25519 seed on stdin."""

import hashlib
import io
import json
import os
import resource
from pathlib import Path
import stat
import sys

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from . import creator_wallet_control_proof as contract


APPROVED_SHA256 = "50a3ef8d41247af8145a4476bd8866335f0f110c765740dfd23cfffe0fe4ecbf"
TRANSFER_FLAG = "--approved-v2-transfer"
DOMAIN = b"L28/V2/ISOLATED-CREATOR-TRANSFER/v0.1\x00"
# Public review terms. The binary pin additionally covers both public keys,
# version, timestamp, serialization, and every byte of the domain separator.
TERMS = {
    "sender": "L28d7d0903ab9e10e706c418c31fac95109577cdea6",
    "receiver": "L28fd78dcd51b16c4572c21b54f81f2767fe6ac57f0",
    "amount": 28, "network": "L28-V2-PROSPECTIVE-OPENING-CANDIDATE-01",
    "opening_sha256": "1e0b10dfc577bb311b8bf9d5e4b84b802424c6fbfb76a81b3c70922365dc3a4e",
    "replay_id": "dec9d122fab5430327aa2ecf7c39374ae79bae1076470171c8919a7920cc403c",
}


def approved_payload(path: Path) -> bytes:
    if sys.platform != "darwin" or not path.is_absolute() or ".." in path.parts:
        raise ValueError("expected absolute Mac payload path")
    flags = os.O_RDONLY | os.O_NOFOLLOW_ANY | os.O_NONBLOCK | os.O_CLOEXEC
    with os.fdopen(os.open(path, flags), "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size != 614:
            raise ValueError("invalid payload file")
        payload = stream.read(615)
    if len(payload) != 614 or hashlib.sha256(payload).hexdigest() != APPROVED_SHA256:
        raise ValueError("unapproved payload")
    if not payload.startswith(DOMAIN):
        raise ValueError("wrong transfer domain")
    body = json.loads(payload[len(DOMAIN):])
    if any(body.get(field) != value for field, value in TERMS.items()):
        raise ValueError("wrong transfer terms")
    return payload


def _confirm_transfer() -> None:
    # stdin is reserved for the anonymous seed pipe. The decision is read
    # from the controlling terminal independently of stdin, stdout and stderr.
    phrase = "SIGN 28 L28 " + APPROVED_SHA256[:12]
    fd = os.open("/dev/tty", os.O_RDWR | os.O_NOCTTY | os.O_CLOEXEC)
    with os.fdopen(fd, "rb", buffering=0) as reader:
        if not os.isatty(fd):
            raise ValueError("interactive terminal required")
        prompt = ("One offline creator signature.\n" + json.dumps(TERMS, indent=2)
                  + "\n614 bytes, SHA-256 " + APPROVED_SHA256 + "\nType exactly: " + phrase + "\n> ")
        os.write(fd, prompt.encode("ascii"))
        if reader.readline(128) != (phrase + "\n").encode("ascii"):
            raise ValueError("operator did not approve")


def _key_from_pipe() -> Ed25519PrivateKey:
    if not stat.S_ISFIFO(os.fstat(0).st_mode):
        raise ValueError("pipe required")
    # Disable core files before reading any input. Leave room for one excess byte.
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    seed = bytearray(33)
    view = memoryview(seed)
    try:
        used = 0
        with io.FileIO(0, "rb", closefd=False) as stream:
            while used < len(seed):
                count = stream.readinto(view[used:])
                if count == 0:
                    break
                if count is None:
                    raise ValueError("blocking pipe required")
                used += count
        if used != 32:
            raise ValueError("invalid seed length")
        key = Ed25519PrivateKey.from_private_bytes(view[:32])
    finally:
        seed[:] = bytes(len(seed))

    return key


def _sign_approved_transfer(path: Path) -> str:
    payload = approved_payload(path)
    _confirm_transfer()
    key = _key_from_pipe()
    public = key.public_key()
    public_hex = public.public_bytes_raw().hex()
    contract._validate_identity({"public_key": public_hex, "address": contract._derive_address(public_hex)})
    signature = key.sign(payload)
    public.verify(signature, payload)
    return signature.hex()


def _sign_from_pipe(challenge_id: str) -> dict[str, str]:
    key = _key_from_pipe()
    public_key = key.public_key().public_bytes_raw().hex()
    proof = {
        "proof_version": contract.PROOF_VERSION,
        "domain": contract.PROOF_DOMAIN,
        "challenge_id": challenge_id,
        "public_key": public_key,
        "address": contract._derive_address(public_key),
    }
    proof["signature"] = key.sign(contract._signature_preimage(proof)).hex()
    return proof


def main() -> int:
    args = sys.argv[1:]
    if len(args) == 2 and args[0] == TRANSFER_FLAG:
        try:
            print(_sign_approved_transfer(Path(args[1])))
        except Exception:
            print("Offline transfer signature unavailable.", file=sys.stderr)
            return 1
        return 0
    if len(args) != 2 or args[0] != "--challenge-id" or not contract.HEX64_RE.fullmatch(args[1]):
        print("Expected --challenge-id followed by 64 lowercase hex digits.", file=sys.stderr)
        return 2
    try:
        proof = _sign_from_pipe(args[1])
        print(json.dumps(proof, separators=(",", ":")))
    except Exception:
        # Exceptions and arguments must never be interpolated into diagnostics.
        print("Offline control proof unavailable.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
