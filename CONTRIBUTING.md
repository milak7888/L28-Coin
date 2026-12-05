# Contributing to L28

L28 is open to everyone. Anyone may download, inspect, verify, evaluate and contribute independently. No invitation or founder approval is required.

L28 Protocol v1.0.0 is frozen. Breaking protocol changes require a governed
v2.0.0 rather than silent reinterpretation of v1.0.0.

Contributions should begin with deterministic offline validation.

Run:

`PYTHON=python3 tools/uaii_community_conformance.sh integrity-only`

For the complete public UAII validation surface run:

`PYTHON=python3 tools/uaii_community_conformance.sh full`

Preserve the canonical protocol, economic record, historical evidence,
validation authority, UAII schemas, and fail-closed behavior.

Do not include private keys, seeds, mnemonics, wallet/RPC credentials,
tokens, production credentials, or private infrastructure details.

Ordinary contribution testing must not start or activate servers, nodes,
miners, wallets, networks, signing, broadcast, bridges, deployment,
public testnets, transaction submission, or settlement.

For ordinary issues or pull requests, include the affected revision,
minimal reproduction, expected behavior, observed behavior, and focused
tests where applicable.

Security vulnerabilities must follow [SECURITY.md](SECURITY.md) and should
not be disclosed publicly before appropriate handling.

Passing conformance tests is evidence only. It does not certify production
security or grant protocol, signing, deployment, or settlement authority.

## Independent operator trial

Anyone can review the [RC5 private-trial evidence](docs/releases/rc5-evaluation.md) or verify RC6 offline using the commands below. No registration, personal contact or public report is required. The separate physical trial requires three independently administered participants for A→B→C commerce, a fresh fourth node, two independent miners, a replacement wallet device, independently retained rollback witnesses and connectivity that survives founder disconnection.

## RC6 offline evaluation

You can complete verification alone, on your own schedule. Use a supported host with CPython 3.11, venv and ensurepip, and private storage with fsync and hard-link support. You do not need a funded wallet or mining equipment. For a decision to count toward independent acceptance, you must control your own host, trust pins, decision and records independently of the founder and the other validator.

**1. Obtain and authenticate the release.** Use a non-root account and a POSIX shell. Authenticate RC6 revision `769b5b611b0b91b08117a02b3039a65b615c1ca5`, selected kit SHA-256, project ratifier public key, opening and descriptor pins through an independently trusted channel before running supplied code. The published release checksums are unsigned. The [released validator guide](https://github.com/milak7888/L28-Coin/blob/769b5b611b0b91b08117a02b3039a65b615c1ca5/docs/releases/rc6-evaluation.md) lists the pins. Run steps 1 and 2 in the same shell. Step 3 is optional. Linux requires glibc 2.34 or newer.

```sh
set -eu
umask 077
case "$(uname -s)/$(uname -m)" in
  Darwin/arm64)  target=macos-arm64; digest=fdd57cceac37972a2824f9ea99ba3159702ba5108d187d818cb0d1c863101fef ;;
  Linux/aarch64) target=linux-arm64; digest=a03f69d4e24b8d77e1029e2012bfe83b166b546b6450055e271af8d84d24c648 ;;
  Linux/x86_64)  target=linux-x86_64; digest=d15f9ad81720ceb7f8b9d9b0a7c4d4c218a9372f230437395b09d2e12238afd3 ;;
  *) echo "A native RC6 kit is unavailable for this platform" >&2; exit 1 ;;
esac
work=$(mktemp -d)
cd "$work"
kit="l28-candidate-2.0.0rc6-$target-cp311.zip"
curl --fail --silent --show-error --location --proto '=https' --proto-redir '=https' \
  --output "$kit" "https://github.com/milak7888/L28-Coin/releases/download/v2.0.0-rc6-evaluation/$kit"
python3.11 -I -c 'import hashlib,pathlib,sys; sys.exit(0 if hashlib.sha256(pathlib.Path(sys.argv[1]).read_bytes()).hexdigest()==sys.argv[2] else "Kit digest mismatch")' "$kit" "$digest"
```

**2. Verify offline.** All remaining steps run offline. Generate your own public validator alias locally. Keep it with your record for later readback. Start with a new store. If it already exists, preserve it and inspect any prior decision using the readback command below.

```sh
python3.11 -I -m zipfile -e "$kit" kit
python3.11 -I -m venv "$work/venv"
py="$work/venv/bin/python"
cd "$work/kit"
"$py" -IB -m pip --isolated --disable-pip-version-check install --no-index --no-cache-dir --require-hashes --find-links=deps -r dependencies.lock
"$py" -IB -m pip --isolated --disable-pip-version-check install --no-index --no-cache-dir --no-deps ./l28_independent_rc-2.0.0rc6-py3-none-any.whl
"$py" -IB verify_evaluation.py
validator=$("$py" -I -c 'from uuid import uuid4; print("validator-" + uuid4().hex)')
store="$HOME/l28-opening-$validator"
printf 'Keep this store path for readback: %s\n' "$store"
mkdir -m 700 "$store"
opening=1e0b10dfc577bb311b8bf9d5e4b84b802424c6fbfb76a81b3c70922365dc3a4e
ratifier=5022361621451d20874298b1101c689fd8b3d74ccc940cfbc56f18d22f646cd6
artifact=c5ea7c23f3a0e66926c85607b63c5be6fb28dc81998d77672a68d06975afa6de
descriptor=884485eaed633ee57401e588d6cdca418a15db773ab6601ed7099cfe2767078e
printf '{"validator":"%s","scope":"project","opening_sha256":"%s","ratifier_key":"%s"}\n' \
  "$validator" "$opening" "$ratifier" > "$store/policy.json"
"$py" -IB -m coin.v2_ratification verify --store "$store" --artifact v2_rc_opening_ratification.json
"$py" -IB -m coin.v2_bootstrap_consensus profile final-production > "$store/profile.json"
"$py" -IB -m json.tool "$store/profile.json"
```

Require `INSTALLED_EVALUATION_PASS`, production startup `LOCKED`, and `signature_verified_against_local_pin` in project scope with the exact artifact digest above. In `profile.json`, require `anchor` equal to the descriptor digest, `descriptor.opening` equal to the opening pin, network `L28-V2-PRODUCTION-01`, and `production_adopted: false`. Review the [proposed protocol](docs/releases/rc6-protocol.md) and the complete descriptor before deciding. Stop on any mismatch.

| Protected term | Expected value |
| --- | --- |
| Denomination, hard cap, emission ceiling | 1,000,000 atoms/L28; 28,000,000 L28; 11,130,000 L28 |
| Opening balances | 2,324,584 L28 under the named original legacy key plus 500,000 L28 permanently locked equals 2,824,584 L28 previously issued |
| Opening issuance and escrow | Both zero. Historical provenance remains `PROVENANCE_NOT_ESTABLISHED` |
| Mining | Historical mined-through 100,877; next height 100,878; coinbase-only issuance; 210,000-height halvings; subsidies 28/14/7/3/1/0 L28 |
| Ownership and settlement | Full-balance migration requires both owners; fees transfer existing funds; six confirmations for funding, delivery and payout; 288-block dispute window |

**3. Optionally record your decisions.** Verification is complete after step 2. Only a participant who chooses to adopt the opening runs the first command. Retain the local record. After an interruption use `readback` before attempting anything further.

```sh
"$py" -IB -m coin.v2_ratification adopt --store "$store" --artifact v2_rc_opening_ratification.json --artifact-sha256 "$artifact"
"$py" -IB -m coin.v2_ratification readback --store "$store" --artifact-sha256 "$artifact"
```

RC6 records opening adoption in `adoption.json`. For the *descriptor*, record your own verdict separately. This dated operator statement expresses your review decision. It has no effect on consensus or startup. A participant who declines or defers the opening can omit the adopt commands and retain that decision privately.

```sh
printf 'Your verdict on the exact proposed production descriptor (accept/decline/defer): '
IFS= read -r verdict </dev/tty
case "$verdict" in accept|decline|defer) ;; *) exit 1 ;; esac
( set -C; printf 'validator=%s\nutc=%s\ndescriptor_sha256=%s\nopening_sha256=%s\ndescriptor_review=%s\n' \
    "$validator" "$(date -u +%FT%TZ)" "$descriptor" "$opening" "$verdict" > "$store/descriptor-review.txt" )
cat "$store/descriptor-review.txt"
```

You may keep all results private. To share evidence voluntarily, you can publish a technical report on a channel you control or submit it as an ordinary repository issue. Include the RC6 revision, platform, kit digest, opening readback or verdict, descriptor digest and verdict, and any discrepancy. Keep original records locally and omit credentials, private paths and infrastructure details. Report vulnerabilities privately as described in [SECURITY.md](SECURITY.md).

For production acceptance, reviewers must be able to authenticate the origin of each independent decision. For opening agreement compare distinct validator IDs and the same `decision=adopt`, project scope, ratifier key, opening and artifact commitments. Each adoption digest identifies its own record. For descriptor agreement require two explicit acceptances of the same descriptor digest. A missing, deferred or conflicting verdict leaves that gate open. Two local stores or two unverified aliases alone cannot demonstrate independent administration. Governed v2 adoption and activation require separate decisions.

### Remaining activation requirements

1. Establish independent agreement from two separately administered operators using the opening records and descriptor verdicts above. Founder-controlled runs cannot satisfy this requirement.
2. With separate trial authority, demonstrate valueless mining and synchronization by independent miners, physical wallet recovery with independently retained rollback witnesses, timely dispute challenge and reinclusion, founder-offline operation and a fresh node joining a surviving peer. Verify that A can pay B and B can spend those earnings with C, with independent settlement and receipt readback.
3. Obtain separately authorized proof-bearing evidence for exact production-domain enforcement against the pinned descriptor and opening. Trial-domain proofs do not satisfy this requirement.
4. Resolve blocking security findings, seal the final source and reproducible production artifacts, and obtain governed v2 adoption, release-integrity signing, production publication and explicit activation authority. The existing public RC6 prerelease completes experimental publication only.
