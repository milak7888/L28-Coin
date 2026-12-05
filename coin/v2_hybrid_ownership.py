# SPDX-License-Identifier: Apache-2.0
"""Quarantined L28 ownership encoding using RFC 10073 id-MLDSA44-Ed25519-SHA512."""
import hashlib
import os

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric import ed25519, mldsa

LABEL = b"COMPSIG-MLDSA44-Ed25519-SHA512"
PREFIX = b"CompositeAlgorithmSignatures2025"
CONTEXT = b"L28/HYBRID-OWNERSHIP/1"
PUBLIC_SIZE = 1344
SIGNATURE_SIZE = 2484


def representative(message, context):
    if type(context) is not bytes or len(context) > 255:
        raise ValueError("invalid_composite_context")
    return PREFIX + LABEL + bytes([len(context)]) + context + hashlib.sha512(message).digest()


def verify(public, signature, message, context=CONTEXT):
    if len(public) != PUBLIC_SIZE or len(signature) != SIGNATURE_SIZE:
        raise InvalidSignature
    bound = representative(message, context)
    mldsa.MLDSA44PublicKey.from_public_bytes(public[:1312]).verify(signature[:2420], bound, LABEL)
    ed25519.Ed25519PublicKey.from_public_bytes(public[1312:]).verify(signature[2420:], bound)


def address(public):
    if len(public) != PUBLIC_SIZE:
        raise ValueError("invalid_composite_key")
    return "L28H1" + hashlib.sha256(CONTEXT + b"/ADDRESS\0" + public).hexdigest()


class SpendingKey:
    """Used only behind the existing wallet custody gate."""
    def __init__(self, seeds):
        if len(seeds) != 64 or seeds[:32] == seeds[32:]:
            raise ValueError("invalid_composite_seeds")
        self._seeds = seeds
        self._ml = mldsa.MLDSA44PrivateKey.from_seed_bytes(seeds[:32])
        self._ed = ed25519.Ed25519PrivateKey.from_private_bytes(seeds[32:])

    @classmethod
    def generate(cls):
        return cls(os.urandom(64))

    def public_bytes(self):
        return self._ml.public_key().public_bytes_raw() + self._ed.public_key().public_bytes_raw()

    def private_bytes_raw(self):
        return self._seeds

    def sign(self, message):
        from coin import v2_bootstrap_consensus as rc
        prefix = b"L28/V2/HYBRID-PRIVATE-TRIAL-01/" if rc.PRIVATE_TRIAL else b"L28/V2/HYBRID-OWNERSHIP-01/"
        domains = (b"TRANSFER\0", b"FEE\0", b"CHANNEL\0fund\0", b"CHANNEL\0update\0", b"CHANNEL\0close\0")
        if not message.startswith(tuple(prefix + domain for domain in domains)):
            raise ValueError("unsupported_spending_domain")
        bound = representative(message, CONTEXT)
        return self._ml.sign(bound, LABEL) + self._ed.sign(bound)
