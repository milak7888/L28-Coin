# SPDX-License-Identifier: Apache-2.0
"""Public RFC 10073 Appendix E vectors. No private keys, signing or PoW."""
import base64
import json
from pathlib import Path
import unittest

from cryptography.exceptions import InvalidSignature
from coin import v2_hybrid_ownership as hybrid


class PublicVectors(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        path = Path(__file__).parent / "fixtures/rfc10073_mldsa44_ed25519_public.json"
        cls.v = {k: base64.b64decode(v, validate=True) for k, v in json.loads(path.read_bytes()).items()}

    def test_published_composite(self):
        for field, context in (("s", b""), ("sWithContext", self.v["ctx"])):
            with self.subTest(field=field):
                hybrid.verify(self.v["pk"], self.v[field], self.v["m"], context)

    def test_reject_invalid_components(self):
        public, signature = self.v["pk"], self.v["s"]
        for offset in (0, 2420):
            damaged = bytearray(signature)
            damaged[offset] ^= 1
            with self.assertRaises(InvalidSignature):
                hybrid.verify(public, bytes(damaged), self.v["m"], b"")
        for damaged in (signature[:2420], signature[2420:], signature + b"\0"):
            with self.assertRaises(InvalidSignature):
                hybrid.verify(public, damaged, self.v["m"], b"")

    def test_key_substitution(self):
        for offset in (0, 1312):
            damaged = bytearray(self.v["pk"])
            damaged[offset] ^= 1
            self.assertNotEqual(hybrid.address(self.v["pk"]), hybrid.address(damaged))
            with self.assertRaises(InvalidSignature):
                hybrid.verify(bytes(damaged), self.v["s"], self.v["m"], b"")

    def test_context_and_message_binding(self):
        for message, context in ((self.v["m"], hybrid.CONTEXT), (b"", b""), (self.v["m"], self.v["ctx"])):
            with self.assertRaises(InvalidSignature):
                hybrid.verify(self.v["pk"], self.v["s"], message, context)
        with self.assertRaises(ValueError):
            hybrid.representative(self.v["m"], bytes(256))


if __name__ == "__main__":
    unittest.main()
