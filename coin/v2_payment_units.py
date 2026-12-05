# SPDX-License-Identifier: Apache-2.0
"""Exact units of the isolated prospective payment-economics profile."""
import re

NETWORK = "L28-V2-DISPOSABLE-ATOMS-01"
PROFILE = "l28/v2-payment-economics/1"
SCALE = 1_000_000
MAX_ATOMS = 28_000_000 * SCALE


def checked(value, *, minimum=0):
    if type(value) is not int or not minimum <= value <= MAX_ATOMS:
        raise ValueError("invalid_atom_amount")
    return value


def display(amount):
    whole, fraction = divmod(checked(amount), SCALE)
    return f"{whole}.{fraction:06d}"


def parse_display(text):
    if type(text) is not str or len(text) > 15 or not re.fullmatch(r"(0|[1-9][0-9]{0,7})(\.[0-9]{1,6})?", text):
        raise ValueError("invalid_l28_display")
    whole, _, fraction = text.partition(".")
    return checked(int(whole) * SCALE + int(fraction.ljust(6, "0")))
