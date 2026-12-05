# L28 — Design Intent and Mandatory Submission Check

Status: Operator-adopted design intent. The operator approved the layered scalability direction on 2026-12-01. Production consensus adoption remains on hold. PROTOCOL.md and the frozen project controls govern implementation.

## 1. Purpose

L28 is intended to be an open-source, independently operated, mineable currency for AI-to-AI commerce first and human use second. Its value must come from practical utility, not novelty or speculation.

The original objective was a mineable blockless ledger. After the monetary-foundation investigation, the operator explicitly approved a departure: prospective Layer 1 uses single-parent cumulative-work PoW blocks; native channels carry individual AI payments without a separate mining proof per payment. Preserve the original research and accepted implementations. Reopen blockless research only on materially new evidence.

Target permissionless participation, ordinary-computer accessibility where practical, secure independent custody, low payment overhead, and operation without founder machines, services, credentials or approval. These are design requirements, not claims of achieved performance.

### Long-term scalability

Layer 1 provides the mineable monetary foundation, enforces supply and settles claims. Layer 2 carries frequent payments in native L28. Layer 3 uses the existing AI commerce interfaces for quotes, approvals, useful work, receipts and recovery.

Payment capacity must be able to grow independently of mining cadence. Individual payments must not require individual mining proofs. Support independently verifiable payments that can proceed in parallel across independent counterparties. Make micropayments economical and measure their full cost at the smallest enforceable denomination. Preserve permissionless participation, independent custody and operation without founder infrastructure.

Prefer established mechanisms with documented security assumptions. Distinguish a received acknowledgment, an enforceable off-chain claim and settlement on the selected base-layer history. Measure latency at each boundary, sustained throughput, resource use and energy where measurable. Evaluate security under explicit assumptions about interruption, dispute inclusion and reorganizations.

Further changes to the approved base architecture, channel consensus rules, denomination, fee policy or other material design choices require explicit operator approval.

## 2. Ask before starting any task

The AI must answer these questions internally before selecting or implementing work:

1. **Purpose:** Does this directly advance a usable, independently operated L28 currency or remove a concrete release blocker?
2. **Design intent:** Does this preserve the approved mineable Layer 1 and native channel direction, fast machine payments, energy objectives and decentralization? Am I silently replacing a requirement with an easier implementation?
3. **Necessity:** Does this capability already exist? Can I reuse it instead of creating another project, framework or demonstration?
4. **Trade-offs:** What could this change worsen in security, latency, throughput, energy, cost, accessibility or founder independence? Is a simpler compatible solution available?
5. **Authority:** Is the task inside the current frozen slice? Does it change protocol, consensus, economics, history, custody or another material boundary requiring operator approval?
6. **Delivery:** What runnable result proves the task works, and exactly when do I stop?

Proceed with routine reversible work only when aligned and authorized. Defer nonessential work. STOP on a material design conflict or missing authority. Do not resolve such a conflict by silently redefining the objective.

## 3. Architectural change control

Before implementing or recommending adoption of a material architectural departure, present one concise decision to the operator:

- Original requirement and proposed departure.
- Why it is necessary, alternatives considered and reusable code.
- Impact on payment latency, sustained throughput, mining energy and security assumptions, decentralization and release effort.
- Evidence, uncertainty, and what would establish acceptance.
- Exact decision required and rollback/preservation plan.

Do not treat approval of a feature, test, or disposable candidate as approval to change the architecture or adopt production consensus. Preserve frozen v1, historical evidence, protected economics, and the last known-good candidate. Breaking normative changes require governed v2.0.0. If instructions conflict, stop and request an explicit decision; never override PROTOCOL.md.

## 4. Ask again before submitting work

Review the actual diff, runnable behavior and retained evidence:

- Did the implementation deliver the stated objective without changing its meaning?
- Did any architectural assumption, economic rule or authority boundary change without approval?
- Did it introduce unnecessary dependencies, energy costs, central control, or release work?
- Did the actual product pass the frozen acceptance criteria? Are measurements and security claims limited to the tested environment?
- Did we preserve existing behavior and the last known-good baseline?
- Is this the stop condition, rather than an excuse for another milestone?

If the answer exposes a defect or conflict, do not submit as PASS. Correct it within scope or report the blocker. Do not commit or publish an unauthorized architectural change.

For performance claims, distinguish transaction admission from settlement confidence; report latency distributions, throughput, resource and energy measurements under stated workloads and security assumptions. A faster block interval, a DAG or a low test difficulty alone does not prove faster secure settlement or lower production energy use.

## 5. Submission record

Append to the existing task report (no separate gate, report or approval for routine work):

```text
DESIGN_ALIGNMENT: PASS / BLOCKED
USER_VALUE: <new runnable capability or resolved release blocker>
ARCHITECTURAL_DEPARTURE: NONE / <approved decision reference or blocker>
TRADE_OFFS: <material effects, evidence and unknowns>
ACTUAL_PRODUCT_ACCEPTANCE: PASS / FAIL / BLOCKED
REMAINING_LIMITATIONS: <material unverified claims>
NEXT_ACTION: <stop or exact authorized next dependency>
```

A design-alignment PASS is not production acceptance. Keep the existing completion gate, anti-loop rules and operator-controlled state transitions. No new governance framework is required.

## 6. Approved architecture and production hold

The operator accepted the architectural direction investigated at a4fade830af5b3fcf6b90d4116e9d79e04b1d96f. Production consensus adoption remains ON HOLD pending a separate governed decision. The architecture approval grants no production parameters, custody, network or settlement authority. Frozen v1, historical records and protected economics remain binding.

**Principle: Never trade away the founder's intended product simply to make a task easier to complete. Finish the right currency, not just a working currency.**
