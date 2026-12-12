# Product direction: an acceptance layer for modernization

## What is implemented, and what is a proposed advantage?

BaseLineX implements repository scanning, structured LLM proposals, selected parity/fuzz checks, audit records, policy evaluation, quotas and token-connected GitHub PR export. The follow-up audit records remaining correctness defects. A UI and a passing suite do not yet establish trustworthy proof for arbitrary code.

Codex can run cloud coding tasks in reusable environments and let users inspect changes/checks and open PRs ([official docs](https://learn.chatgpt.com/docs/cloud)). Claude Code reads/edits code, runs commands, writes tests and integrates with developer workflows ([official docs](https://code.claude.com/docs/en/overview)). Antigravity provides agent workflows across terminal/editor/browser/cloud surfaces, with verification/artifacts and orchestration features ([official docs](https://antigravity.google/docs/overview/)).

Therefore “AI writes code, runs tests and opens a PR” is not a defensible exclusive differentiator. There is no measured basis here to claim higher code quality, stronger security, lower cost or better verification than these products.

The proposed focused advantage is a repeatable acceptance workflow for a team migrating legacy behavior: exact baseline, independent candidate observations, explicit coverage limits, organizational policy and evidence tied to the exact commit under review. These are product/workflow advantages only if reliably implemented and demonstrated; coding agents can also be configured to perform many of these tasks.

**Positioning:** “Use your preferred coding agent to propose a migration; use BaseLineX to collect behavioral evidence and decide whether your team should accept it.”

## Initial customer and narrow job

Start with consultancies or internal teams migrating business-critical Python batch jobs, ETL scripts, invoice/payroll calculators and reporting utilities. Choose a workload with deterministic inputs/outputs and a controllable test environment. Avoid promising universal modernization of arbitrary monoliths on day one.

User: the developer doing the migration. Approver: a tech lead/domain owner who needs to know exactly what was checked. Buyer later: the team responsible for a migration program and regression risk.

Job: “Before I approve this rewrite, show me which representative behaviors remained the same, which changed, what was not tested, and whether this PR contains that exact checked version.”

## LLM ownership and economics

Current code supports operator credentials from environment configuration, plus per-request BYO keys. Supported adapters are Gemini and OpenAI-compatible chat completion endpoints; native Anthropic API integration is not present. A Claude Code/ChatGPT/Antigravity subscription is not automatically an API credential usable here. Cloud destinations remain operator-configured.

For the submission, provide one configured model/key so judges can run the demo without setup; keep BYO as an advanced option. Do not force judges to create a provider account. Test the actual configured model identifier before recording.

Later offer both modes:

- Hosted mode: BaseLineX owns the provider account and bills/limits usage. Track generation attempts, model usage and runner compute separately from successful verification counts.
- BYO mode: the customer supplies their provider key; BaseLineX charges for the workflow, verification compute and team features. Show who pays and where code is sent before running.
- Private mode later: customer-controlled endpoint/worker and deployment. Do not claim current local URL overrides amount to production private-cloud support.

Module quotas are not an inference-cost cap: failed generation can still cost money. Add per-run/request budgets, concurrency/rate limits and administrative spending controls before exposing an operator-funded key to open signup. Do not invent pricing or savings figures without observed workload data.

## Brainstormed roadmap — proposals, not shipped claims

| # | Idea | User value | Priority / dependency |
| --- | --- | --- | --- |
| 1 | Explicit pass/fail/insufficient/unavailable evidence | Prevents smoke tests being mistaken for behavioral verification | Today: essential |
| 2 | Independent per-version callable observations | Prevents candidates changing the baseline in shared memory | Today: integrity fix; otherwise narrow claims |
| 3 | Commit-bound evidence receipt | Reviewer knows which exact source/candidate/tests were checked | Today: essential or unverified-draft fallback |
| 4 | Negative demo with a wrong rounding/tax answer | Demonstrates that the gate can reject plausible wrong code | Today: high impact, small UI effort |
| 5 | Real PR showing evidence plus executable tests | Makes the output tangible and reviewable | Today: use disposable repo; no merge |
| 6 | Readiness panel for model, runner and GitHub | Replaces vague “API ready” with actionable setup | Today: modest UI improvement; no fake readiness |
| 7 | External-candidate upload/verify API and CLI | Works with Codex/Claude/Antigravity-generated changes | First extension after core integrity |
| 8 | Baseline capture studio with user-approved cases | Domain owners define behavior before AI changes it | Next: strong differentiation |
| 9 | Counterexample explorer and input minimization | Shows the smallest input exposing a regression | Next: high demo/product value |
| 10 | Versioned baseline datasets and rerun/replay | Makes verification repeatable across future migrations | Next: hash/environment storage required |
| 11 | Whole-repository atomic migration PR | Tests combined changes and sends one coherent review | Later: separate snapshots + integration tests first |
| 12 | GitHub App with repository installation | Easier scoped installation and lifecycle than pasted PATs | Later: secure callback/install/revocation workflow |
| 13 | Private repository import | Removes ZIP workaround for private code | Later: permission, size and source-provenance controls |
| 14 | Independent existing-test and mutation-test evaluation | Shows whether tests can actually catch wrong behavior | Later: not another model grading itself |
| 15 | Behavioral contract extraction for APIs/files/databases | Extends beyond script stdout | Later: deterministic fixtures and effect isolation |
| 16 | User-approved normalization rules | Permits intended timestamp/order changes without hiding regressions | Later: explicit review and versioned rules |
| 17 | Domain-specific migration packs | Repeatable playbooks for Python runtime upgrades, ETL and dependency fixes | Later: narrow corpus, real measured outcomes |
| 18 | Real PostgreSQL verification | Replaces dialect approximation with target-engine evidence | Later: seeded real DB isolation and fixture ownership |
| 19 | Dependency graph plus risk-ranked migration waves | Helps a lead sequence work rather than inspect isolated files | Later: reliable graph/integration coverage |
| 20 | Replay captured requests against isolated old/new services | Tests realistic production-shaped behavior | Later: consent, anonymization and side-effect isolation |
| 21 | Canary/shadow rollout and one-click revert proposal | Extends confidence into deployment | Later: infrastructure integration; do not auto-revert live systems casually |
| 22 | Team approvals, policy packs, organization audit export | Gives approvers consistent governance | Later: roles, durable storage and receipt integrity |
| 23 | CI/GitHub required-check integration | Fits an existing review process | Later: only after immutable source binding is correct |
| 24 | Measured token/compute budgets and spend visibility | Avoids unpredictable operator cost and supports pricing | Early production requirement |
| 25 | Resumable queue, cancellation and tenant scheduling | Handles real repos without losing work or quota | Early production requirement |
| 26 | Agent adapters / MCP interface | Lets coding agents request independent checks as a tool | Later: candidates remain untrusted inputs |
| 27 | Migration portfolio dashboard | Shows progress, verified changes and remaining untested areas | Later: honest aggregates, not cosmetic success rates |
| 28 | Reproducible challenge benchmark | Gives evidence of detected regressions and missed cases | Later: publish protocol and failures; no invented superiority |

## What could become extraordinary?

A developer asks an existing coding agent for a migration, submits the candidate, and sees an actual failing input: “invoice 155 at 10% changed from 15 to 16.” BaseLineX shows the baseline/candidate observations, test/environment identity and limits, proposes a reviewable correction, then attaches a receipt to a PR. Editing the candidate or changing the base invalidates the evidence and asks for a rerun.

The memorable feature is a concrete counterexample and an enforceable connection between checked code and reviewed code. More providers, chat windows, languages and decorative scores do not establish that trust.

## Why a team might choose this over a prompt

Potential value: consistent setup, reusable domain baselines, explicit acceptance policy, evidence receipts, approval workflows and repeatable reruns across a migration portfolio. A highly skilled developer can assemble similar workflows with a coding agent; BaseLineX must make the reliable workflow cheaper to repeat and easier to review. Validate that advantage with observed user tasks rather than asserting an intelligence advantage.

## Productization sequence

1. Submission: reliable narrow demonstration and honest limitations.
2. Pilot: test one migration category with a small number of actual teams; measure setup time, review time, regressions found, verification misses and required manual work.
3. Reliable product: durable shared storage/queue, reproducible runner images, role-based approvals, secure credential lifecycle, cost/rate controls, logging/privacy and operational monitoring.
4. Expansion: agent adapters, migration packs, target-database verification, whole-repo PRs and organization dashboards.

Avoid claiming compliance certification, unlimited safety, universal equivalence or guaranteed savings before independent evidence exists.
