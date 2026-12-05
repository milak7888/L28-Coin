# Run the prospective v2 loopback peer network

Each node needs the release checkout, its own private store and a free IPv4 loopback port from 49280 through 49343. A fresh store path is created exclusively. An existing RC store is verified on startup. Use a resolved absolute path under an existing private directory. Give each running peer sole write access to its store. Miners may read it concurrently.

In separate terminals, start the peers below. Replace the store paths with your own. Any reachable participant can be the initial contact. Repeat `--seed` to supply additional contacts.

```sh
python -m coin.v2_peer_network serve --store /absolute/scratch/node-a --port 49280
python -m coin.v2_peer_network serve --store /absolute/scratch/node-b --port 49281 --seed 49280
python -m coin.v2_peer_network serve --store /absolute/scratch/node-c --port 49282 --seed 49281
```

A separate miner process reads its synchronized local journal, obtains pending public transactions and offers its block once to the specified peer. The reward address must be a disposable native L28 address. An explicit `--parent BLOCK_ID` builds an empty-transfer block on a known competing branch.

```sh
python -m coin.v2_peer_network status --port 49281
python -m coin.v2_peer_network mine --store /absolute/scratch/node-b --port 49281 --address "$DISPOSABLE_ADDRESS"
python -m coin.v2_peer_network submit --port 49282 --kind transaction --file /absolute/scratch/signed-disposable-transfer.json
```

Network messages bind the peer profile, RC network and locally verified opening anchor. Endpoints are literal IPv4 loopback on the fixed port range. The transport uses bounded, length-prefixed canonical JSON and a deadline. Peer lists advertise up to 16 ports. Peers announce journal IDs in parent-first pages of 16, then answer requests for individual blocks. A new process epoch resets the receiver's inventory offset. A receiver checks the announced ID, validates the full block locally, and only then advances its cursor. Advertised state and peer counts have no vote in fork choice.

Pending transfers are checked against the selected ancestry and earlier pending spends with the existing signature, nonce, balance and ledger checks. Block acceptance revalidates the local pool after selection or reorganization. Pending transactions, learned contacts and inventory offsets live in memory. Restart revalidates the persistent accepted-block journal and rediscovers peers through configured seeds or incoming contacts. After an interrupted submission, inspect the journal or pending inventory before taking further action.

This candidate assumes a trusted local host. Any local process can present public objects for validation. It provides no remote-operator authentication, denial-of-service resistance for public ingress, or public network activation. See the [accepted consensus specification](v2_bootstrap_consensus_rc.md) for block rules and full-replay scaling limits.
