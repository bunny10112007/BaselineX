# Three-person submission plan — deadline 8:00 pm IST, 11 December 2026

Assumptions: project timezone Asia/Kolkata; teammate names/strengths not supplied. A, B and C are human work roles, not additional autonomous agents. Assign the strongest backend developer to A, strongest integrations developer to B, and frontend/product/deployment developer to C. C is the single integrator and contract owner.

At planning time it was about 4:20 pm IST. There are approximately 3 hours 40 minutes, not a full development day. If work starts later, drop stretch work; preserve the final submission buffer.

## Product sentence and demo scope

**BaseLineX turns a proposed legacy-code change into a reviewable migration with explicit behavioral evidence and a GitHub PR.**

The long-term positioning is an agent-neutral acceptance layer: candidates can come from a person, an LLM, Codex, Claude Code, or another coding agent. Importing arbitrary external patches as a first-class UI flow is a proposed enhancement, not a feature already finished.

Today's demo: one trusted Python invoice/payroll module, one correct proposal, one deliberately incorrect proposal that is blocked, a visible evidence panel and one PR to a disposable demo repository. Use a real provider key and real runner for a live cloud claim. If unavailable, present local trusted execution or a clearly labelled prior recording; never simulate a live success.

## Work division and file ownership

| Person | Main responsibility | Owns | Deliverables by 5:45 pm |
| --- | --- | --- | --- |
| A — Verification/evidence | Correct verdict semantics and the negative demo | `app/services/modernizer.py`, `fuzzer.py`, `runner_client.py`, `runner_entrypoint.py`, `app/runner_gateway.py`, `enterprise_modernizer.py`, `usage_meter.py`; verification-focused tests | Fix V1/V2 or fail closed on unsupported behavior; separate baseline/head execution contexts with B; preserve executable regression assertions or label smoke-only; expose real cases/count/scope. Native scope and cancellation fixes only after critical work. |
| B — GitHub/publication | Make the exact reviewed candidate reach the correct branch without false verified claims | `app/routes/github.py`, `app/services/github_connection.py`, `github_pr_checker.py`, `pr_exporter.py`, `app/core/github_access.py`; new receipt-storage service and GitHub tests | Block manual-source Check Run spoofing; bind publication to server-owned evidence; reject changed candidate/stale base; prove connect → repository → branch → PR in a demo repository. Until receipt support is ready, force unverified drafts and remove verified badges. |
| C — UI/integration/submission | Keep the whole demo working and explain evidence accurately | all `frontend/`, `app/main.py`, `app/routes/modernize.py`, `app/services/llm_provider.py`, docs, scripts, CI, dependency/lock/deployment files, shared contract models/snapshots | Compact evidence UI using real results, provider-key mode clarity, actionable readiness errors, integration, screen recording, pitch and submission assets. No page redesign or new language work. |

A and B must not edit `app/routes/modernize.py` independently. Send C the required service signature/call-site patch. B must not edit golden test construction inside A's modernizer file. Send A the required fixture/export behavior. Dependency changes and lockfiles go through C once.

## Schedule

| IST window | A | B | C |
| --- | --- | --- | --- |
| Now–4:35 pm | Confirm V1/V2 repros and minimal fix | Confirm publication/stale-base repros; inspect real GitHub access | Capture/review working-tree baseline; freeze contracts and demo story |
| 4:35–5:45 pm | Implement critical verification fixes and negative tests | Implement publication guards and stale-base rejection; prepare demo repo connection | Build compact evidence panel using agreed example payloads; draft pitch |
| 5:45–6:30 pm | Integrate service changes; run real negative checks | Integrate export; perform disposable-repo PR smoke test with authorized credentials | Merge reviewed changes sequentially, run full tests/build/contract checks and deploy chosen demo path |
| **6:30 pm** | **Feature freeze** | **Feature freeze** | **Feature freeze** |
| 6:30–7:10 pm | Fix critical regressions only | Verify actual PR matches demonstrated candidate | Rehearse and record 3–4 minute end-to-end demo; finish README and limitations |
| 7:10–7:40 pm | Review claim accuracy | Check links, branch, permissions and PR URL | Upload submission, verify playback/access, save backup copy |
| **7:40–8:00 pm** | **Submission buffer: no feature work** | **Submission buffer** | **Confirm submitted receipt** |

If a critical fix misses 5:45, C narrows the demo and disables the affected verified/publication claim. A controlled failure is preferable to presenting a false pass. Do not trade the upload buffer for a new feature.

## Three improvements worth shipping today

1. **Evidence that can say “insufficient.”** Show actual behavioral case count, mismatches, runtime/scope and execution provenance. Zero cases cannot become a green behavioral-verification badge. Demonstrate a changed answer being rejected.
2. **A PR tied to the exact checked change.** Receipt + source/candidate hashes + base revision; a later edit or tampered report blocks trusted publication. A real PR link is more valuable than another mock integration.
3. **A clear run story.** Proposed → executing → evidence outcome → policy outcome → review draft/PR. Display operator-provided AI/BYO/offline, and explain missing runner/key as setup states.

Only add a first-class external-candidate verification endpoint if critical integrity and publication paths are finished early. That is the strongest next extension because it lets existing coding agents feed BaseLineX rather than competing with them as another editor.

## Definition of done

- Contract snapshot check, full backend tests, frontend production build, and meaningful negative tests pass on the exact submission revision.
- Wrong function answers are not certified just because imports/empty stdout match.
- Baseline and candidate do not share mutable interpreter/module state for behavior comparison.
- Manual/prefetched analysis cannot publish trusted GitHub status for unverified repository content.
- Candidate edits and base-file edits after verification are detected; no stale file replacement is labelled verified.
- Exported regression assertions actually execute in a fresh checkout, or the UI calls the artifact smoke-only.
- No token appears in report, PR body, screenshot, logs or recording. Demo token is limited to the demo repository.
- The real GitHub PR contains the file shown in the demo and is left for human review; no automatic merge.
- README identifies what was actually exercised, key ownership, runner requirements, projection/native limitations, and costs of configured hosting.
- Deployment URL, recording, source revision and submission links are accessible to judges.

## Integration discipline

1. Before branching, C reviews the large existing dirty tree and records a baseline commit containing intended work only. No reset, stash, clean, dependency regeneration or blanket overwrite of others' edits. All teammates start from that exact SHA.
2. Each person uses one branch and their owned files. Keep focused commits; no automatic formatting across the repository.
3. Any wire-contract change is proposed to C with one JSON example, exact fields, failure codes and affected tests. C approves one synchronized contract revision.
4. Handoff format: commit SHA; files; service/API contract changes; tests run; unresolved concerns. Passing a mock is identified as a mock.
5. C integrates A then B then UI adapters in the agreed dependency order, rerunning contracts and targeted tests after each merge. Merge conflicts in owned files go back to the owner.
6. After 6:30 pm, only release-blocking fixes. C controls the submission revision and deployment; everyone else reviews/records instead of editing that revision concurrently.

## Handoff artifacts already prepared

- Follow-up audit: [reproduced findings and acceptance tests](/home/satwik/projects/hackathons/baselinex/BaselineX/docs/fix-audit-followup-2026-12-11.md).
- Team contracts: [wire shapes, ownership and proposed evidence interface](/home/satwik/projects/hackathons/baselinex/BaselineX/docs/contracts/TEAM_CONTRACTS.md).
- Strategy: [positioning and 28 prioritized improvement ideas](/home/satwik/projects/hackathons/baselinex/BaselineX/docs/PRODUCT_STRATEGY.md).
- Executable contract gate is installed in CI and pytest. Current local baseline: **250 backend tests passed**, frontend build passed. Known audit blockers remain assigned above.
