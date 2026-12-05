# Independent L28 testnet candidate 2.0.0rc1

## Install offline

Authenticate the release checksum with the operator who supplied the candidate. Use a new private directory and a clean CPython 3.11 environment. The Mac arm64 ZIP includes all three locked third-party wheels. Verify its SHA-256 against the separately obtained checksum before extraction. For Linux glibc x86-64 or arm64, supply matching CPython 3.11 wheels from your own trusted distribution to `deps/`, alongside the application wheel and `dependencies.lock`. Linux wheel hashes are pinned, but this candidate was installed and verified on macOS arm64.

```sh
umask 077
python3.11 -m venv .venv
. .venv/bin/activate
python -m pip --isolated --disable-pip-version-check install --no-index --no-deps --require-hashes --find-links ./deps -r dependencies.lock
python -m pip --isolated --disable-pip-version-check install --no-index --no-deps ./l28_independent_rc-2.0.0rc1-py3-none-any.whl
python -m pip check
l28-node --help
l28-wallet --help
l28-commerce --help
```

Rebuild with `python3.11 tools/build_independent_rc.py OUT --mac-wheelhouse DEPS` from the candidate source. The builder accepts only locked dependencies and fixes entry order, timestamps, modes and archive encoding. It embeds the original public ratification and opening. Each operator can distribute the verified bytes offline.

## Decision on consensus

Proposed chain **L28-V2-INDEPENDENT-TESTNET-RC-01**. Exact first parent **c91a6b22790e686c34f2cba3f99f8a6c3fa218bad4414000ca347e62cfc97d96**. This domain excludes transactions and blocks from earlier demonstrations. Each operator explicitly selects this anchor. The chain independently verifies the signed opening, digest `1e0b10dfc577bb311b8bf9d5e4b84b802424c6fbfb76a81b3c70922365dc3a4e`, artifact `c5ea7c23f3a0e66926c85607b63c5be6fb28dc81998d77672a68d06975afa6de`, ratifier `5022361621451d20874298b1101c689fd8b3d74ccc940cfbc56f18d22f646cd6`. Its signature authenticates the opening allocation. Adoption of the new chain parameters is a separate operator decision.

Single SHA-256 PoW, target initially and maximally 2^246−1, minimum 2^238−1, eight-block retarget with 30-second intervals and elapsed time clamped to 52–840 seconds over seven intervals. Epoch 1795737600, positive integer child steps of at most 600 seconds. Headers, body commitments, retarget rounding and state rules are specified in the bundled consensus guide. Blocks are limited to 65,536 bytes and 64 transfers. Greatest cumulative validated work wins, ties expose the common prefix. Service delivery requires a unique selected chain and depth two including the payment block. Partitions and heavier competing branches can reverse an observation.

Historical accounting 2,824,584 includes 2,324,584 prospective creator allocation and 500,000 permanently locked. Opening issuance zero, first prospective height 100878 after reference height 100877. Hard cap 28,000,000, emission ceiling 11,130,000, coinbase-only rewards 28/14/7/3/1/0 at 210,000-height intervals. No administrator can select a winner or mint. Original historical consensus provenance remains unestablished. Frozen v1 history and balances retain their original status.

## Independent operators, after separate execution approval

Use dedicated trusted operator hosts. Every node owns its installation, private store, transport credentials and disposable test wallet. The overlay uses ordinary OpenSSH with independently exchanged host and account public keys. Assign distinct logical node ports in 49280–49343. Enroll up to 16 direct neighbors per node, with at least two surviving non-founder paths. Authenticate the artifact checksum, anchor, host key, public client key, address, logical port and service provider key out of band. Any two operators can enroll each other. No central enrollment server is required.

For each shell running a role, activate the installation and select the approved trial:

```sh
export L28_RC_TRIAL_ANCHOR=c91a6b22790e686c34f2cba3f99f8a6c3fa218bad4414000ca347e62cfc97d96
export NODE_STORE="$PWD/node" WALLET="$PWD/disposable-wallet"
```

Example A=49280, B=49281, C=49282. On B, start the node and one read-only export per admitted neighbor in separate terminals:

```sh
l28-node serve --enrolled-only --port 49281 --store "$NODE_STORE" --seed 49280 --seed 49282
l28-peer-export --node 49281 --for-peer 49280
l28-peer-export --node 49281 --for-peer 49282
```

Each export binds 127.0.0.1 on port `49400 + neighbor logical port − 49280`. It handles only inventory from that enrollment and public block/transaction lookup. The node's ordinary submit/status port and wallet stay local. Give every remote participant a separate restricted SSH account or key with a distinct destination list. Bind the SSH daemon to the operator's private test interface and firewall it to enrolled hosts. Use independently authenticated Ed25519 host-key entries in a dedicated known_hosts file. On B, require these effective sshd settings for the incoming A account before opening any channel:

```text
Match User l28-peer-a
    AuthenticationMethods publickey
    PasswordAuthentication no
    KbdInteractiveAuthentication no
    MaxSessions 0
    AllowTcpForwarding local
    AllowStreamLocalForwarding no
    PermitOpen 127.0.0.1:49400 127.0.0.1:49501
    PermitListen none
    PermitTunnel no
    AllowAgentForwarding no
    X11Forwarding no
    PermitTTY no
    PermitUserRC no
    GatewayPorts no
```

Pin A's key in that account's authorized_keys with options `restrict,port-forwarding,permitopen="127.0.0.1:49400",permitopen="127.0.0.1:49501"`. The second destination is B's dedicated summary HTTP provider for A. Omit it from both restrictions for a peer without service access. Give C its own export destination, 49402. Operators verify effective settings with `sshd -T -C user=l28-peer-a,host=localhost,addr="$A_PRIVATE_IP"` on B. A fresh account with no other authorized keys or login methods is required. Fail closed if effective restrictions or key pins differ. Only the SSH transport account may use these forwards. Keep wallet and ledger directories under a separate OS owner.

On A, bring up this tunnel to B, substituting operator-provisioned paths and B's private address. Use an empty dedicated loopback port for each forward. Keep the process attended and stop on a forwarding failure:

```sh
ssh -F /dev/null -N -T -o BatchMode=yes -o ExitOnForwardFailure=yes \
  -o StrictHostKeyChecking=yes -o GlobalKnownHostsFile=/dev/null \
  -o UserKnownHostsFile="$PINNED_HOSTS" -o UpdateHostKeys=no \
  -o IdentitiesOnly=yes -o IdentityAgent=none -o HostKeyAlgorithms=ssh-ed25519 \
  -o ServerAliveInterval=15 -o ServerAliveCountMax=2 -i "$TEST_TRANSPORT_ID" \
  -L 127.0.0.1:49281:127.0.0.1:49400 -L 127.0.0.1:49501:127.0.0.1:49501 \
  "l28-peer-a@$B_PRIVATE_IP"
```

For B→A use local 49280 and A's export for B at 49401. For B→C use local 49282 and C's export for B at 49401; add C's analysis port 49502 only for B. Apply the same mapping for all other directed neighbor connections. Start A and C with their own port and pinned `--seed` entries. Peer advertisements cannot enroll new destinations. To enroll a new operator, a survivor authorizes its transport pin and export, provisions the reciprocal tunnel and restarts its node with the added seed using the same store. Other survivors continue. A joining node independently validates from the signed opening.

## Mine, receive, spend and recover

Run the following commands only in the approved isolated testnet. Each participant creates one disposable wallet in a fresh directory. Exchange only the resulting public address/key. Private test keys are unencrypted owner-only files and remain on their own trusted hosts. Stop before payments until independent nodes report the same unique selected state. For mining, use the wallet's actual public address and the **local** node port:

```sh
l28-wallet create --wallet "$WALLET"
l28-wallet identity --wallet "$WALLET"
l28-node status --port "$LOCAL_PEER_PORT"
l28-node mine --store "$NODE_STORE" --port "$LOCAL_PEER_PORT" --address "$REWARD_ADDRESS"
l28-wallet balance --wallet "$WALLET" --store "$NODE_STORE"
```

The first reward funds A. B serves `l28.service.text_summary/v0.1` and C serves `l28.service.structured_text_analysis/v0.1`. For B put its payer A's public key and port 49501 in the provider command. For C use payer B and port 49502.

```sh
l28-commerce provider --wallet "$WALLET" --store "$NODE_STORE" --port "$SERVICE_PORT" \
  --payer "$PAYER_PUBLIC_KEY" --service "$SERVICE_ID"
l28-wallet authorize --wallet "$WALLET" --provider "$PROVIDER_PUBLIC_KEY" --service "$SERVICE_ID" \
  --input-sha256 "$INPUT_SHA256" --max-price 28
l28-commerce mcp --wallet "$WALLET" --store "$NODE_STORE" --grant "$GRANT_TOKEN" \
  --peer "$LOCAL_PEER_PORT" --port "$FORWARDED_SERVICE_PORT"
```

Use the exact UTF-8 input digest and token from the operator's local grant. The MCP client calls `l28_native_discover`, `l28_native_quote`, `l28_native_pay`, then `l28_native_collect` after independent confirmations. Use `l28_native_recover` for an existing transaction only. The signed offer, selected payment, signed service result and receipt must agree on the provider, input, ID and amount. An uncertain handoff consumes the grant. Stop and reconcile without resubmission. The existing Python UAII SDK is available as `coin.uaii_python_sdk.UaiiPythonClient` for its offline interface; native service transport uses the existing HTTP/JSON and MCP interfaces.

## Bounded independent acceptance

One decision must authorize this exact anchor and a private, valueless run on independently administered hosts. Record operator pins separately. Use A, B and C on independent hosts, a fresh joiner D, and isolate any founder systems from **all** surviving routes and artifact distribution during the outage phase. Use fresh stores. No historical signing or balance activation.

1. A, B and C install verified artifacts independently. Record wheel, dependency hashes and signed-opening readbacks. Confirm reciprocal routes and a common selected tip.
2. A mines test rewards and buys one summary from B for 28. B proves receipt and uses those earnings for one 28-unit analysis from C. Verify both payments and signed deliveries against independent journals.
3. Disconnect every founder-operated host and service. Record before/after peer connections. Surviving independent operators mine additional work, execute one further test purchase using earned funds, and verify a new tip, payment and receipt.
4. While founder systems remain offline, D installs from a survivor's authenticated artifact, obtains enrollment from a survivor and synchronizes from an empty store. Restart two survivors. Require matching selected tip, cumulative work, journal commitment, balances, three distinct payments and protected treasury. Record opening plus scheduled coinbase as the entire issued supply.
5. Stop after these three purchases, or immediately on uncertain delivery, conflicting pins, divergent state, exceeded budgets or a custody failure. Aim for at most 24 accepted blocks including forks. The local 32-block journal ceiling stops new validation and spending before unbounded replay. A full journal is an operational stop, never an alternate fork winner. Keep all evidence; do not reset or repeat payments.

A modest miner can control this candidate's inexpensive PoW. Enrollment limits access; it provides no Sybil resistance to a permissionless release. Two confirmations are reversible. The release is for a bounded private trial with mutually enrolled operators, trusted local hosts, and disposable assets. Independent physical execution, public security and production custody remain unverified.
