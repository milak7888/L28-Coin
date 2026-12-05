# Prospective v2 offline node and miner

This release candidate starts from the ratified prospective allocation. The original 2025 branch selection remains unauthenticated. The project ratification authenticates the opening only. The following chain parameters are proposals for offline verification. Public adoption needs a separate decision.

## Bootstrap and accounting

Every invocation verifies the existing candidate in `docs/v2_opening_state_candidate_v0.1.json` and the public Ed25519 signature in `release/v2_rc_opening_ratification.json`. The independently pinned project key is `5022361621451d20874298b1101c689fd8b3d74ccc940cfbc56f18d22f646cd6`. The opening digest is `1e0b10dfc577bb311b8bf9d5e4b84b802424c6fbfb76a81b3c70922365dc3a4e` and the signed artifact digest is `c5ea7c23f3a0e66926c85607b63c5be6fb28dc81998d77672a68d06975afa6de`. Operators can initialize independently without enrollment or a running ratifier.

The first parent is SHA-256 of the canonical descriptor constructed by `bootstrap()`. Its policy, profile, RC network, ratifier, artifact, opening and rule parameters identify this chain. The opening represents 2,824,584 previously issued units once, including 2,324,584 at the creator address and 500,000 under a permanent lock with no signing address. First child height is 100878. Coinbase is mandatory at positive scheduled reward, otherwise forbidden. The existing canonical validator enforces the 210,000-height schedule, 28/14/7/3/1/0 rewards, 11,130,000 emission ceiling and 28,000,000 hard cap.

## Blocks and work

Objects hash as UTF-8 JSON with recursively sorted keys, compact separators, exact decimal integers and no NaN. A block contains exactly `header` and an ordered `transactions` array. The block ID is SHA-256 of the header. Header fields are profile, network, policy, checkpoint (first parent), parent, height, timestamp, target, nonce, transactions (array digest) and state (post-state digest). State commits height, issued supply, address balances and ordered canonical transaction IDs. The first seven text fields and four integers follow the existing offline header encoding. Nonces are uint64. Unknown fields and duplicate input keys reject.

One SHA-256 header trial succeeds if its unsigned big-endian value is at most the required target. The initial and easiest target is 2^246 − 1, averaging 1,024 trials on a laptop. The lower bound of 2^238 − 1 limits the offline cost to an expected 262,144 trials. These values give measurable work over short runs. Eight-block windows permit retarget testing locally. Every eighth parent after the anchor sets the next target to floor(parent target × clamped elapsed / 210), using the last eight timestamps, seven proposed 30-second intervals, and elapsed clamped to [52, 840] seconds. Clamp the result to the target bounds. Other heights inherit the target.

The fixed timestamp origin is 2026-11-27 00:00:00 UTC. Each child advances its parent by 1–600 whole seconds. This gives a deterministic twenty-interval upper bound independent of a host clock. These offline timestamps do not establish wall-clock finality. Canonical block size is at most 65,536 bytes with at most 64 transfers, bounding each offline validation unit.

Positive coinbase appears first, built by the existing coinbase builder with nonce zero, timestamp and height from the header, RC network, parent ID tag and matching native receiver/miner. Work nonce lives in the header. Transfers then apply in listed order. A transfer has exactly network, checkpoint, sender, receiver, public_key, amount, timestamp, nonce, signature and id. Native addresses are L28 followed by the first forty lowercase hex digits of SHA-256 of the raw Ed25519 public key. The signing input is ASCII `L28/V2/BOOTSTRAP-RC-01/TRANSFER`, one zero byte and the canonical JSON of all fields except signature and id. Nonces are 32-byte lowercase hex, unique per sender on the branch. The existing canonical ID includes the signature. Transfer timestamps are within the inclusive range from the anchor to the block timestamp. The RC requires signatures, available funds and the canonical validator. No CLI manages keys.

## Forks, persistence and synchronization

Rank fully validated branches by the sum of floor(2^256 / (target+1)). A unique leader wins. Equal-work leaders expose their deepest common ancestor as the selected ledger, retaining all competing blocks. This extends the existing pending-equal-work rule with an arrival-order-independent balance view. Unselected rewards and transfers confer no balance or replay state on the selected branch. The next strictly heavier branch wins, with no administrator override.

Each private node directory stores accepted public blocks and a digest of the selected view in a single SQLite transaction. The store is a block journal. On restart, the node verifies the anchor again and rebuilds branch state through the existing sharded ledger writer in disposable scratch space. All leaves are checked before exposing a view. This reference implementation trades restart time and disk writes for independent validation. Deep or numerous branches can make restart expensive. Offline synchronization uses status to identify tips and work, export for blocks by ID, and submit in parent-first order. Unknown parents reject until their ancestry is supplied. There is no network listener.

## Offline commands

From the checkout, choose a new directory under an existing private scratch directory. Initialize a second store independently if needed. Use an explicitly disposable native mining address.

```sh
python -m coin.v2_bootstrap_consensus init --store "$NODE_A"
python -m coin.v2_bootstrap_consensus mine --store "$NODE_A" --miner "$DISPOSABLE_ADDRESS" --timestamp 1795737630 > first-block.json
python -m coin.v2_bootstrap_consensus submit --store "$NODE_A" --block first-block.json
python -m coin.v2_bootstrap_consensus status --store "$NODE_A"
python -m coin.v2_bootstrap_consensus export --store "$NODE_A" --id "$BLOCK_ID"
```

Use an explicit side-branch `--parent` to extend it while a tie is pending. Mining only produces a public block file. A separate submit command admits it to the chosen isolated store.
