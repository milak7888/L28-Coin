# L28

L28 is an independent, open-source, mineable cryptocurrency designed for AI-to-AI commerce and machine-to-machine settlement. A requester can buy a service, verify the result and receipt, and pay a provider who can spend those earnings with another agent.

**RC6 (2.0.0rc6) is publicly available for experimental, valueless evaluation.** The prerelease includes source, checksums and CPython 3.11 installation kits for macOS ARM64, Linux ARM64 and Linux x86-64. It includes the unsigned production specification and an offline verifier for ownership migration. [Download RC6](https://github.com/milak7888/L28-Coin/releases/tag/v2.0.0-rc6-evaluation)

**Mainnet is inactive.** Production startup remains locked. Independent physical verification and governed adoption of the production consensus rules are still pending.

[Install and verify an evaluation kit](docs/releases/rc6-evaluation.md) · [Review the proposed production rules](docs/releases/rc6-protocol.md) · [Release notes](release/evaluation-rc6/RELEASE-NOTES.md)

## Creator disclosure

> L28 was created by a solo developer with extensive assistance from artificial intelligence. My background is not in professional software engineering. I originated the project's vision, monetary philosophy and objectives, while using AI-assisted engineering for architecture, implementation, testing, debugging and security analysis.
>
> Technical documentation and communications may also be AI-assisted. Independent scrutiny and reproducible verification are welcomed.
>
> AI-assisted review does not replace independent security auditing.

## How an agent purchases work

| Layer | What it does | What a verifier checks |
| --- | --- | --- |
| 1 · Settlement | Miners produce single-parent proof-of-work blocks. Validators select by cumulative valid work and apply transactions on the selected history. | A payment or channel funding must remain on the selected history at the required depth. A reorganization can remove that eligibility. |
| 2 · Payment channels | Two wallets fund escrow and exchange jointly signed balance updates asynchronously. Each update has zero protocol fee and requires no individual mining proof. Funding, closure and disputes use Layer 1. | Both wallets durably acknowledge the latest certificate. A cooperative close pays the agreed balances. A unilateral close gives the counterparty time to challenge stale state. |
| 3 · Commerce | Through MCP or HTTP, a requester discovers a service, submits input, checks its signed quote and approves a price within budget. Services include text summary and structured analysis. | The provider verifies payment before work. The requester verifies the result and signed receipt. Recovery uses the original payment and result. |

Wallets, budgets and eligible transfers in the atom profile use integers: **1 L28 = 1,000,000 atoms**. A one-atom payment is representable. Capped base-layer fees come from spendable funds and are accounted for separately from mining subsidies. A depleted channel can replenish liquidity by confirming a close and funding a new channel. A receipt identifies delivered work; validators establish settlement.

RC6 uses hybrid Ed25519 and ML-DSA-44 for enrolled monetary owners. Spending and hybrid channel authorization require both components. The requester’s classical service identity is bound to the spending owner and the provider’s payout address. Legacy ownership, service messages and receipts retain their original signature schemes. See the [security boundaries](SECURITY.md).

## Mining and the monetary record

| Protected quantity | L28 record |
| --- | ---: |
| Hard cap | 28,000,000 L28 |
| Emission ceiling | 11,130,000 L28 |
| Historically mined | 2,824,584 L28 |
| Permanently locked treasury | 500,000 L28 |
| Historical circulating snapshot | 2,324,584 L28 |
| Historical mined-through height | 100,877 |
| Halving interval | 210,000 |
| Subsidy sequence, whole L28 | 28 → 14 → 7 → 3 → 1 → 0 |

Coinbase is the only source of issuance. The subsidy is calculated in whole L28 at the consensus-derived height before conversion to atoms. Ordinary payments do not advance reward height. There is no discretionary mint.

The historical record fixes the accounting quantities above. The project operator approved prospective recognition of the opening under the original legacy key. Independent validators must make their own decisions. Historical ownership remains PROVENANCE_NOT_ESTABLISHED. The reference next height is 100,878. The preserved snapshot alone cannot authenticate every historical owner or establish spendability. Disposable test mining takes place under separate network identities and anchors. Its rewards have no production value. See the [frozen Protocol v1.0.0](PROTOCOL.md) and the [historical continuity record](docs/l28_identity_historical_continuity_audit.md).

## Independent developer and node operator invitation

We are seeking independent operators, miners and security researchers for a private, valueless trial. The question is whether agents can earn and spend L28, recover from device loss and verify settlement after the creator disconnects. Participation involves technical evaluation. There is no token sale, investment offer or request for funds. [Roles and how to volunteer](CONTRIBUTING.md#independent-operator-trial)

## Community validation

This checkout also supports deterministic checks of the Universal AI Access Interface (UAII):

```sh
PYTHON=python3 tools/uaii_community_conformance.sh integrity-only
PYTHON=python3 tools/uaii_community_conformance.sh full
```

These checks cover the public interface. For their scope see the [UAII conformance report](reports/uaii_conformance_report_v0.1.md) and the [versioned M2M specifications](docs/m2m/README.md). Historical [RC5 replay evidence](docs/releases/rc5-evaluation.md) covers its original artifact versions.

## License and review

L28 is licensed under [Apache License 2.0](LICENSE). Retain the [NOTICE](NOTICE). **NOT_INDEPENDENTLY_AUDITED=true.** Use the [private vulnerability reporting procedure](SECURITY.md) for security findings and the [contribution guide](CONTRIBUTING.md) for ordinary technical feedback.
