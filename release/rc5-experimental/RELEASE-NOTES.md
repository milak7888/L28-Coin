# L28 RC5 experimental private trial

**Experimental and valueless.** This candidate is prepared for independent technical evaluation. Production startup is locked. Production consensus adoption remains on hold. Proposed prerelease tag `l28-v2.0.0-rc5-experimental`.

L28 was created by a solo developer with extensive AI assistance across design, implementation, testing and security analysis. The [creator disclosure](../../README.md#creator-disclosure) gives the developer’s background. **NOT_INDEPENDENTLY_AUDITED=true.** An earlier security plugin failed to initialize. Independent physical operation and production-domain verification remain outstanding.

## What changed for publication

The accepted RC5 baseline is `81d519ca96a2ae5499721c20b0d9e1fc4e526a0c`. The replacement kits retain the same RC5 version. Their hashes identify the sanitized build. All three contain the same replacement application wheel. Use the [publication manifest](publication-manifest.json), [ZIP checksums](SHA256SUMS) and [offline evaluation guide](../../docs/releases/rc5-evaluation.md).

Legacy live LAN modes require the operator to enroll two distinct RFC1918 addresses locally in `L28_LAN_WRITER_IPV4` and `L28_LAN_FOLLOWER_IPV4`. Both hosts must use the same pair. The LAN launcher also checks the operator’s `L28_LAN_SSID` enrollment. The existing explicit encrypted-route mode retains its separate opt-in and private-address restrictions. In-memory fixtures use demonstration addresses.

For the legacy HTTPS private-origin opt-in, enroll `L28_PRIVATE_ORIGIN_IPV4` locally. Every DNS result set must contain exactly the enrolled shared-space IPv4 address. TLS still checks the approved hostname, CA and provider pin. The physical mTLS edge also requires a distinct `L28_PRIVATE_CLIENT_IPV4` and `L28_PRIVATE_ORIGIN_HOST`. The application receives no default site identity. The separate RC5 trial transport remains restricted to enrolled loopback peers.

This public source snapshot has no Git parents. It excludes the historical operator logs and private development ancestry. The original artifacts, historical monetary records, license, opening and ratification evidence remain preserved. The [original RC5 manifest](../hybrid-private-trial-rc5/candidate-manifest.json) identifies the earlier build.

## Verification and limits

Two builds produced byte-identical replacement ZIPs for macOS ARM64, Linux ARM64 and Linux x86-64. A fresh offline macOS ARM64 install verified all 47 installed product files and independently reproduced the economics, policy-review and hybrid state commitments. The verifier checked original receipts, dispute outcomes, locked production startup and disabled default public peering. See the [installed replay](installed-replay.json). Linux kits were rebuilt and inspected. Native Linux installation results in earlier evidence describe the original RC5 bytes.

The 1% fee target was missed in the measured workload. Sustainable fee demand, independent physical custody, timely challenge inclusion, founder-offline mining and joining, and independent A-to-B-to-C commerce remain unverified. Service identities and receipts retain classical signature exposure. See [security disclosures](../../SECURITY.md) and the [operator invitation](../../CONTRIBUTING.md).
