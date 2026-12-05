# L28 experimental, valueless RC5 · sanitized publication build

Use native CPython 3.11 on macOS ARM64 or Linux ARM64/x86-64 (glibc 2.34 or
newer). Obtain the manifest digest through an independently trusted copy
of the local candidate commit. Verify that digest, then compare the SHA-256
of the unopened platform kit to the corresponding manifest entry. The
manifest is unsigned. Its source inventory binds the runtime to the publication
inputs and identifies the packaging inputs, descriptors and dependency lock.

Extract the verified kit in a new private directory outside the checkout.
Verify the application wheel against the same manifest. With the selected
kit as your working directory and a clean shell, run:

```sh
python3.11 -m venv .venv
.venv/bin/python -I -m pip --isolated --disable-pip-version-check install --no-index --find-links ./deps --require-hashes -r dependencies.lock
.venv/bin/python -I -m pip --isolated --disable-pip-version-check install --no-index --no-deps ./l28_independent_rc-2.0.0rc5-py3-none-any.whl
.venv/bin/python -I -m pip --isolated --disable-pip-version-check check
L28_V2_PROFILE=atoms L28_SERVICE_PRICE_ATOMS=1 .venv/bin/python -I verify_installed.py
```

The verifier reconstructs temporary stores from published proofs and checks
the original signed receipts and disputed channel closes. Match its three
commitments to the accepted records (25 economics blocks and 322 review
blocks, plus the 302-block hybrid ownership history). The two descriptors both use 1,000,000 atoms per L28 and have
distinct anchors and signing domains. Keep existing records in their original
profile. Public replay requires no spending identity or live rollback witness.

## Private hybrid trial enrollment

Only CPython 3.11 on macOS ARM64 and Linux ARM64 is supported. The separately
pinned trial uses L28_V2_PROFILE=hybrid-private-trial and L28_RC_TRIAL_ANCHOR=
f14a05677392e768a0893ff2054468b4ef45bc865434a5e3aac3d633ddaecf0f
(set the value without a newline). Use fresh stores and keys under this profile.

For a separately authorized physical trial use the SSH restrictions and port
mapping in SSH-TRANSPORT.md. Its old network, anchor, economic parameters,
spending examples and run limits belong to the historical trial. Enroll each
operator out of band. Pin each host key and restrict each SSH user key to that
neighbor's loopback read-only export and, only where required, its dedicated
service endpoint. Use the private Tailscale address solely as the SSH destination.
Verify effective restrictions on every host. Never forward node administration,
wallets or witnesses. Each node requires --enrolled-only and explicit --seed
logical loopback ports. Inventory is paginated; joiners validate from the opening.
Keep a global trial budget across all miners, including unsuccessful searches.

Use distinct OS principals for spending and service provision. The payer separately
enrolls a classical requester credential with create-service and selects its
absolute private directory via L28_TRIAL_REQUESTER_DIRECTORY before authorizing
a grant. The provider pins --payer (that classical public key), --payer-owner
(the full committed hybrid spending address) and --payout (the hybrid payee).
Exchange and authenticate this correspondence independently. Each grant restricts
provider, payout, service, input, nonce and budget. Approve the exact quote before
payment. The wallet signs monetary operations with both ownership components.
A classical request, quote, result or receipt alone conveys no spending authority.

The physical trial is unauthorized. Its proposal covers eight composite monetary
authorizations and eighteen classical application signatures (34 primitive calls),
321 templates and 328704 trials. SSH handshakes, reconnection, identity enrollment
and witness authentication must be inventoried separately before execution.
Use existing signed artifacts for negative checks. Any additional signatures,
templates, retries or enrollment proofs require a reconciled authorization.
Confirm independent operators, witness administrators, replacement hardware,
surviving routes and an independent joiner before scheduling.

## Witness-bound recovery of an enrolled disposable atom wallet

Keep the enrollment pin, live rollback-resistant witness, current selected
validator store, encrypted archive and recovery credential available after
device loss. Retain the device and recovery credentials outside the wallet
and witness directories with separate access controls. Preserve the original
channel and fee fences and bindings. Use absolute private paths. Configure
L28_CUSTODY_PIN, L28_CUSTODY_WITNESS and L28_CUSTODY_STORE for the original
enrollment. L28_CUSTODY_DEVICE points to the current device credential;
use a distinct replacement credential for takeover. Configure L28_CUSTODY_RECOVERY
only for the authorized recovery operator. Retain any channel tender location
required by the original grants. Supply the archive passphrase privately on an
inherited file descriptor (3 below).

```sh
.venv/bin/l28-wallet backup --wallet "$original" --archive "$archive" --passphrase-fd 3
.venv/bin/l28-wallet restore --wallet "$replacement" --archive "$archive" --passphrase-fd 3
.venv/bin/l28-wallet resume-restored --wallet "$replacement" --store "$L28_CUSTODY_STORE"
```

Use the original atom profile for each command. Run backup on the enrolled
device before loss. Restore into a fresh directory on the replacement.
Restoration leaves spending disabled until the live witness authenticates
the snapshot and grants exclusive authority. Stop on a missing witness,
stale snapshot or ambiguous outcome and preserve the records. The compliant
signer fences the retired device. Exported keys and simultaneous compromise
of all trusted state are outside this guarantee.

Production startup is locked. Exact production-domain verification,
independent physical custody, public peer operation, independent miner
challenge inclusion, founder-offline mining and synchronization, and
independent A→B→C commerce remain open. The private physical trial remains
unauthorized. The 1% fee target was missed and sustainable fee demand remains
unverified. Governance, release signing and publication require separate
authorization. The assurance model is open-source public review. The earlier
security plugin failed to initialize. No independent security certification
has been obtained.
