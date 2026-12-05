# Security Policy

Report suspected L28 protocol vulnerabilities privately through GitHub's
private vulnerability-reporting feature for this repository when available.
If it is unavailable, contact the repository owner privately through their
verified GitHub account and request a secure reporting channel.

Do not publish exploit details, private keys, wallet credentials, unpatched
vulnerabilities, or destructive reproductions in a public issue.

Testing must:

- use temporary or explicitly disposable ledger state;
- avoid the historical canonical ledger and allocation records;
- avoid starting mining or network services during test discovery;
- avoid accessing systems or data not owned by the tester;
- preserve the 28,000,000 L28 cap and frozen v1.0.0 invariants.

Include the affected revision, minimal reproduction, expected and observed
behavior, impact, and any proposed mitigation. Reporting an issue does not
grant authorization to operate nodes, access wallets, alter ledgers, or test
third-party infrastructure.

## RC6 ownership and assurance

The experimental private-trial profile binds the Ed25519 and ML-DSA-44 public keys to a single owner commitment. Both signatures are required for hybrid spending. Channel terms bind both participants, and messages are separated by network and signing domain. Historical keys and signatures keep their original meaning. Quotes, results, receipts and transport credentials retain classical exposure. No complete post-quantum security claim is made.

Recovery depends on the live rollback witness, authenticated enrollment and current selected history. A replacement restores read-only until the compliant signer can reconcile state and take exclusive authority. That mechanism cannot revoke an exported key or protect against simultaneous compromise or rollback of every trusted copy.

Assessment has included AI-assisted engineering and review. A security plugin failed to initialize in an earlier review. **NOT_INDEPENDENTLY_AUDITED=true.** Exact production-domain verification, independent custody recovery and timely challenge inclusion by independent miners remain open. The opening ratification authenticates a prospective declaration. Historical provenance remains PROVENANCE_NOT_ESTABLISHED. The retained migration used disposable keys in its own domain. The offline verifier checks signatures and commitments. Live exact-domain enforcement and governed adoption are outstanding. See the [RC6 evaluation guide](docs/releases/rc6-evaluation.md).

For private reporting, start at the repository's [Security page](https://github.com/milak7888/L28-Coin/security) and use **Report a vulnerability** if offered. If a private reporting route is unavailable, request a private contact method from the maintainer without disclosing the vulnerability. Include the profile and artifact digest if relevant. Redact credentials, wallet backups and personal or infrastructure identifiers.
