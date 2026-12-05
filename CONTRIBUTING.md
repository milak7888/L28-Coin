# Contributing to L28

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

L28 seeks participants for a private, valueless trial with the existing RC5 software. Three independently administered participants will exercise commerce: A earns L28 and buys useful work from B, then B spends verified earnings with C. A fourth operator joins from a fresh node through a surviving peer after the founder disconnects. Two of the participants may also be independent miners. The trial needs a replacement wallet device, separately administered live rollback witnesses, and connectivity that survives founder disconnection.

To volunteer, open an ordinary issue titled **Independent operator trial** with your preferred role, OS, CPU architecture and whether you administer the host. A role alias is sufficient. Share only what you intend to make public. Exchange enrollment details privately after the trial is scheduled. Security researchers should use the private procedure in [SECURITY.md](SECURITY.md).

For an RC5 review, identify the candidate revision, platform, kit digest, reproduced state commitments and any discrepancy. Separate installation or fixture replay findings from observations on independently operated machines. The [evaluation guide](docs/releases/rc5-evaluation.md) lists the evidence and open gates.

## RC6 offline evaluation

Independent developers, miners and operators can start with the [RC6 installation and validator instructions](docs/releases/rc6-evaluation.md). Report the source revision, kit digest, architecture and observed result. Each validator controls its own trust pin, adoption decision and evidence. A later private, valueless physical trial needs separately administered miners, custody witnesses and a fresh joining node. Participation and feedback confer no L28 and require no funds.
