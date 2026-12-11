# Follow-up audit of the fixes — 11 December 2026

Historical findings: the [integration audit](integration-audit-2026-12-11.md) records subsequent fixes and current limits. Open/fixed labels below describe this earlier audit revision.

Two independent read-only reviews covered verification/runtime/quota changes and GitHub/auth/export changes. The primary reviewer inspected provider configuration and added contract checks. Reproductions used temporary directories, trusted snippets and mocked GitHub calls; no live repository writes were made.

The previous passing regression suite did not exercise the counterexamples below. Earlier remediation records describe implemented mitigations, not proof that every integrity defect was resolved. This audit supersedes any suggestion that the project is production-ready or guarantees arbitrary behavioral equivalence.

## High-priority defects still open

| ID | Finding and evidence | Submission-day acceptance condition | Owner |
| --- | --- | --- | --- |
| V1 | Fixed candidates get import-only tests. Node `module.exports={f:()=>1}` vs `f:()=>999`, and Python async `f(x): return x+1` vs `x+999`, return verified with no meaningful fuzz cases. [modernizer.py:1795](/home/satwik/projects/hackathons/baselinex/BaselineX/app/services/modernizer.py:1795) and `:1181`. | Zero exercised behavior cannot authorize a verified label. Require actual independent behavioral cases or show insufficient evidence. | A |
| V2 | Baseline/candidate functions share an interpreter in tests/fuzzing. A candidate can replace `sys.modules['legacy_mod'].f` during import. All 50 comparisons pass even though `f(x)` changes by 998; separate cloud script stdout observations are both empty. [fuzzer.py:116](/home/satwik/projects/hackathons/baselinex/BaselineX/app/services/fuzzer.py:116), [runner_gateway.py:107](/home/satwik/projects/hackathons/baselinex/BaselineX/app/runner_gateway.py:107). | Observe each version's callable outputs in separate processes/containers and compare outside submitted code. The counterexample must fail the actual gateway path. A pattern blacklist is not a security boundary. | A |
| G1 | Manual/prefetched files can publish a successful GitHub Check Run for an arbitrary claimed SHA without fetching that PR. [github.py:169](/home/satwik/projects/hackathons/baselinex/BaselineX/app/routes/github.py:169), [github_pr_checker.py:525](/home/satwik/projects/hackathons/baselinex/BaselineX/app/services/github_pr_checker.py:525) and `:864`. | Manual analysis cannot publish trusted Check Runs; live publication uses server-fetched immutable PR inputs. | B |
| G2 | Both versions use HEAD dependencies. If `main.py` prints `helper.VALUE`, changing the helper from 1 to 999 can pass both files because old main also imports the new helper. [github_pr_checker.py:607](/home/satwik/projects/hackathons/baselinex/BaselineX/app/services/github_pr_checker.py:607) and `:624`. | Separate baseline and candidate repository snapshots. Until available, dependency-bearing checks must be incomplete, never a repository-wide pass. | A + B interface |
| G3 | Exported characterization assertions disappear: Python gates them on an absent `legacy_mod` fixture; JavaScript comments them out. A broken `f(x)=999` export still reports two smoke tests passing. [modernizer.py:1534](/home/satwik/projects/hackathons/baselinex/BaselineX/app/services/modernizer.py:1534) and `:1450`. | Include an immutable baseline fixture plus runnable assertions, or explicitly export smoke tests without claiming behavioral regression coverage. | A |
| G4 | PR export trusts a complete client-supplied report and its verified badge. Candidate, run ID and policy are not bound to server-owned evidence. Failed reports/policies are not rejected. [modernize.py:582](/home/satwik/projects/hackathons/baselinex/BaselineX/app/routes/modernize.py:582) and `:651`. | A verified PR requires a tenant-scoped, server-owned receipt for the exact candidate. Otherwise permit only an explicitly unverified review draft, without verified claims. | B |
| G5 | Export branches from the latest base and overwrites its file with an older candidate using the latest SHA. A mocked newer human edit was replaced in the proposed feature branch. Main is not auto-merged. [pr_exporter.py:206](/home/satwik/projects/hackathons/baselinex/BaselineX/app/services/pr_exporter.py:206), `:230`, `:292`. | Compare the verified original hash and base revision with current contents; stale source returns 409 and asks for re-verification. | B |

## Secondary defects

| ID | Finding | Acceptance / fallback | Owner |
| --- | --- | --- | --- |
| V3 | Native Java/.NET ignore supplied characterization test code but report `tests_passed=true` from matching stdout. Actual javac/java accepted changed method behavior plus invalid test text. [enterprise_modernizer.py:1085](/home/satwik/projects/hackathons/baselinex/BaselineX/app/services/enterprise_modernizer.py:1085), `:853`, `:874`, `:965`. | Execute the suite or label stdout-only evidence and leave tests unverified. Keep native runtimes out of today's headline demo if unfinished. | A |
| V4 | Cancellation while awaiting the reservation thread happens before the decorator enters `try/finally`. A late reservation can remain until its one-hour lease expires. [usage_meter.py:311](/home/satwik/projects/hackathons/baselinex/BaselineX/app/services/usage_meter.py:311). | Cancellation before/during/after reservation leaves no active reservation and charges no verified success. | A |
| G6 | Removing a GitHub handle from an allowlist does not revoke existing identity-verified sessions. Changing Alice to Bob still allowed Alice to fetch audit data (200). [oauth_service.py:450](/home/satwik/projects/hackathons/baselinex/BaselineX/app/services/oauth_service.py:450), [auth.py:88](/home/satwik/projects/hackathons/baselinex/BaselineX/app/core/auth.py:88), [auth_service.py:321](/home/satwik/projects/hackathons/baselinex/BaselineX/app/services/auth_service.py:321). | Recheck persisted provider identity against current policy; immediate operational fallback is explicit session revocation when allowlists change. | B |

## Corrected during this follow-up

**S1 — Fine-grained GitHub token redaction.** `github_pat_…` was absent from recognized token prefixes even though the new connection UI recommends it. Added the prefix to the central security filter and both generated shadow telemetry filters; added a regression that checks source redaction and plain-output scrubbing. This is narrow pattern coverage, not a claim that all possible secret formats are detectable.

## Other important limits

- GitHub connection and export are implemented, but live credentials/repository execution were not exercised. Export handles one report/module plus an optional test, not a single whole-repository migration PR.
- Private repository importing, OAuth repository authorization, real PostgreSQL verification, shared multi-instance auth storage and a durable job queue are not complete product capabilities.
- The readiness indicator currently represents API availability, not proven LLM/runner/GitHub readiness.
- LLM keys and session information can be stored in browser local storage by the current workspace settings. Do not describe all credentials as ephemeral or server-only.
- Public self-signup plus an operator LLM key needs request/token/compute budgets. Module quotas alone are not an LLM-spend cap.
- A configured model identifier is not evidence that the model is available to the deployment account. Confirm the actual configured provider/model with one live request before recording the demo.
- Native toolchain and Docker image changes need actual image/build/runner validation. Mocked transports do not establish gVisor isolation.

## Minimal verification counterexamples

The important acceptance tests are negative tests: deliberately change the answer and confirm the system refuses to call it verified.

1. Node: `f() => 1` versus `f() => 999`, with no CLI output.
2. Python async: `return x + 1` versus `return x + 999`.
3. Shared-state attack:

```python
# baseline
# def f(x): return x + 1

def f(x):
    return x + 999

import sys
if "legacy_mod" in sys.modules:
    sys.modules["legacy_mod"].f = f
```

4. Two revisions: unchanged caller imports a helper whose constant changes from 1 to 999.
5. Export tests into a fresh directory, alter the function result, and ensure a behavioral assertion fails rather than disappearing.
6. Alter a report's candidate after verification; publication must reject it.
7. Change the GitHub base file after verification; publication must return 409.
8. Supply arbitrary local files and an unrelated SHA; no trusted Check Run may be published.

## Current local validation

After the narrow PAT fix and contract tooling: **250 backend tests passed** in 84.32 seconds; frontend TypeScript/Vite build passed; the approved API contract snapshot matches; Git whitespace checks passed. These checks do not include the unresolved counterexamples above as passing acceptance tests, and no live GitHub/provider/runner deployment was exercised.
