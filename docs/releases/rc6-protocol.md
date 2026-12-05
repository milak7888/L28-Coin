# Prospective L28 production specification

[Frozen v1](../../PROTOCOL.md) remains the historical protocol record. The [unsigned production descriptor](../../release/v2_final_production_descriptor.json) defines the proposed v2 rules for L28-V2-PRODUCTION-01. The operator approved prospective recognition of the opening allocation. Production consensus adoption is on hold.

The opening recognizes 2,324,584 L28 under the original legacy key and permanently locks 500,000 L28. Opening issuance is zero. Historical mined-through height is 100,877 and the next prospective height is 100,878. PROVENANCE_NOT_ESTABLISHED. A one-way migration sweeps the full legacy balance to a hybrid owner. The original Ed25519 owner and the receiving Ed25519 + ML-DSA-44 owner must authorize the same body in their separate domains. No founder recovery override exists.

Validators select fully validated single-parent histories by cumulative work. The descriptor pins the initial target, 144-block retarget window and 600-second target interval. Tied leaders expose the common prefix. The proposed confirmation floors for funding, delivery and payout are six blocks each. Unilateral channel registration starts a 288-block challenge window. Confirmation remains probabilistic.

One L28 equals 1,000,000 integer atoms. Only coinbase issues new funds. Fees move existing atoms. The 28,000,000 L28 cap, 11,130,000 L28 emission ceiling and whole-L28 subsidy sequence 28/14/7/3/1/0 remain protected. Ordinary payments do not advance reward height. Disposable mining uses another chain and anchor; its rewards never enter the proposed production opening.

## Miner and node evaluation

Use the installed verifier to inspect the descriptor and opening before choosing a profile. The [offline miner guide](../v2_bootstrap_consensus_rc.md) documents disposable initialization, bounded nonce search, export and validation. Its clock and target values belong to its own profile. For an attended independent trial, agree on the disposable chain, miner identities, proof budget and private network boundary before starting processes. Production mining and startup remain locked.
