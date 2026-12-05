# Native wallet commerce on the loopback RC

Each participant operates a separate disposable wallet and a synchronized local node store. The node and miner commands are in [the peer guide](v2_peer_network_rc.md). Use resolved absolute paths in an owner-controlled directory outside Git. These wallet commands create test identities for the prospective RC. Never point them at an existing production wallet.

## Wallet and provider

Create each wallet once. Its public key identifies the service participant and its native address receives mining rewards and transfers. The existing service identity and the native address are both derived from the same Ed25519 public key. The local key file is owner-only, unencrypted and intended for disposable testing on a trusted host. The wallet checks file ownership, permissions, link count and ACLs before use.

```sh
python -m coin.v2_commerce_wallet create --wallet "$WALLET"
python -m coin.v2_commerce_wallet identity --wallet "$WALLET"
python -m coin.v2_commerce_wallet balance --wallet "$WALLET" --store "$LOCAL_NODE"
```

An enrolled provider serves one existing service over HTTP/JSON on IPv4 loopback. Use port 0 for an OS-selected port. The startup line reports the port and public provider key. Verify the provider key independently for the requester grant.

```sh
python -m coin.v2_native_commerce provider --wallet "$PROVIDER_WALLET" --store "$PROVIDER_NODE" \
  --port 0 --payer "$PAYER_PUBLIC_KEY" --service l28.service.text_summary/v0.1
```

## Requester and payment

The operator computes SHA-256 of the exact intended UTF-8 text and issues one local grant. The grant fixes the payer, provider key, service, input digest, RC network and budget. The MCP requester uses its own independently validating node. Its trusted startup configuration chooses all paths and peers.

```sh
python -m coin.v2_commerce_wallet authorize --wallet "$PAYER_WALLET" \
  --provider "$PROVIDER_PUBLIC_KEY" --service "$SERVICE_ID" \
  --input-sha256 "$INPUT_SHA256" --max-price 28
python -m coin.v2_native_commerce mcp --wallet "$PAYER_WALLET" --store "$PAYER_NODE" \
  --grant "$GRANT_TOKEN" --peer "$LOCAL_PEER_PORT" --port "$PROVIDER_HTTP_PORT"
```

Through MCP stdio, call `l28_native_discover` with empty arguments, then `l28_native_quote` with `text`. Inspect the service, price, provider, expiry and input digest. To approve, call `l28_native_pay` with the returned quote ID and approval handle, the independently computed input digest, and the maximum price. A local wallet process rechecks the signed offer and operator grant. It durably consumes the grant and retains the public handoff before the one submission. Submission returns a payment ID. It cannot release work.

The payment nonce commits to the RC network, ratified opening, provider key and exact signed quote ID. The quote commits to the signed request and its input. The service uses its existing signed result and receipt formats with the actual native transaction ID.

## Confirmation, delivery and recovery

The candidate application policy requires a unique selected branch and a payment depth of at least two (inclusion plus one descendant). Both the requester and provider reopen and validate their own chain journal. They verify the selected payment's ID, amount, sender, receiver, network, checkpoint and quote-bound nonce. This is a point-in-time observation. The policy adds no consensus finality. Local state can lag during a partition.

Call `l28_native_collect` with `payment_id` after confirmation. The first work claim must also arrive before the signed quote expires. The provider durably reserves the job, executes the service, and records the signed delivery. A crash between reservation and publication leaves the job uncertain and prevents another execution. A confirmed payment whose quote expires before first collection requires operator reconciliation.

After a lost response or restart, call `l28_native_recover` with the original payment ID and the same startup grant. This reads the existing delivery and checks the chain again. An absent, disputed or insufficiently deep payment withholds the result. A receipt records verified service delivery at the time of observation. It cannot grant a balance. If payment submission returns uncertainty, inspect the original grant's public handoff and selected ledger; keep the grant consumed.

The acceptance run used the deterministic extractive summary and structured analysis services. [Public evidence](../reports/v2_wallet_native_commerce_rc.json) includes the signed artifacts, all mined public blocks, the fork, wallet balance observations and three restarted node commitments.
