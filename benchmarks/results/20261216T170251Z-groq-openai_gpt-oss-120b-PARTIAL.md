# Sentinel benchmark: groq openai/gpt-oss-120b (PARTIAL)

**Partial run.** 22 of 24 scenarios completed. TS-03 was interrupted and TS-04 never started: the Groq free tier's daily token limit (200,000 tokens per day) was used up, and the run was stopped. Neither scenario is counted anywhere; none are reported as successful. They can be completed later with `--resume`.

**Read with these caveats:**
- **Refuted fallbacks counted as correct.** JS-01, PY-02 and PY-06 count as class-correct, but their reports are deterministic fallbacks with the evidence level `refuted`:
  - The release renamed something, and the crash happened in an unchanged caller.
  - Battery v1 (03 §6.4) expects the top in-app frame to be in the changed code, so it refuted the code/regression conclusion. Sentinel then used the deterministic fallback (counted under deterministic fallbacks). This run's "model reports rejected" figure (0/28) was computed before battery refutations were counted, so it excludes them. The harness now counts them.
  - As a result, no reproduction or fix was attempted. This is a known battery issue.
- **Latent bugs.** PY-05 and JS-04 are latent bugs (no deploy). Battery v1 expects code causes to follow a deploy, which refutes `code_defect` and likely pushed the model to another class.
- **Conservative verification.** Sentinel's own fix verification is stricter than the hidden test: PY-07, TS-02 and GO-06 had correct fixes that Sentinel did not mark as verified.
- **Rate limits.** 49 rate-limit waits were resumed from the transcript without repeating model calls.

Sentinel 0.2.0, battery v1, sandbox on, 20261216T170251Z. Raw data: `20261216T170251Z-groq-openai_gpt-oss-120b-PARTIAL.json`.

| Metric | Result |
|---|---|
| scenarios | 22 |
| completed | 22 |
| root cause accuracy | 19/22 (86%) |
| class accuracy | 19/22 (86%) |
| localization top1 | 18/20 (90%) |
| localization top3 | 18/20 (90%) |
| model location accuracy | 4/4 (100%) |
| reproduction success | 13/14 (93%) |
| fix verified by sentinel | 11/20 (55%) |
| fix correct hidden test | 14/20 (70%) |
| citation validity | 411/411 (100.0%) |
| model reports rejected | 0/28 |
| deterministic fallbacks | 3 |
| median seconds | 71.5 |
| tokens in | 143141 |
| tokens out | 66943 |
| model calls | 61 |
| rate limit resumes | 49 |

| Scenario | Lang | Kind | Class | Root cause | Top-3 | Repro | Fix (Sentinel) | Fix (hidden test) | Level | Calls | Tokens in/out | s |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| GO-01 | go | code | code_defect | yes | yes | reproduced | verified | yes | verified | 3 | 7722/2449 | 177 |
| GO-02 | go | code | code_defect | yes | yes | reproduced | verified | yes | verified | 4 | 11515/2982 | 162 |
| GO-03 | go | code | code_defect | yes | yes | reproduced | verified | yes | verified | 3 | 7960/2520 | 122 |
| GO-04 | go | code | code_defect | yes | yes | reproduced | verified | yes | verified | 3 | 7496/2452 | 118 |
| GO-05 | go | code | code_defect | yes | yes | reproduced | verified | yes | verified | 3 | 7674/2770 | 121 |
| GO-06 | go | code | code_defect | yes | yes | not_reproduced | unverified | yes | hypothesis | 4 | 8813/4438 | 100 |
| JS-01 | javascript | code | regression_from_release | yes | yes | - | - | n/a | refuted | 2 | 5865/3382 | 44 |
| JS-02 | javascript | code | code_defect | yes | yes | reproduced | verified | yes | verified | 4 | 6674/3356 | 83 |
| JS-03 | javascript | code | data_issue | no | yes | - | - | n/a | hypothesis | 2 | 5795/3643 | 62 |
| JS-04 | javascript | code | unknown | no | no | - | - | n/a | hypothesis | 2 | 4454/3879 | 61 |
| PY-01 | python | code | code_defect | yes | yes | reproduced | verified | yes | verified | 3 | 6684/2654 | 77 |
| PY-02 | python | code | regression_from_release | yes | yes | - | - | n/a | refuted | 2 | 5766/3447 | 62 |
| PY-03 | python | code | code_defect | yes | yes | reproduced | verified | yes | verified | 3 | 5955/2295 | 51 |
| PY-04 | python | code | code_defect | yes | yes | reproduced | verified | yes | verified | 3 | 5912/2370 | 69 |
| PY-05 | python | code | data_issue | no | no | - | - | n/a | hypothesis | 2 | 4367/2731 | 35 |
| PY-06 | python | code | regression_from_release | yes | yes | - | - | n/a | refuted | 2 | 5774/3491 | 71 |
| PY-07 | python | code | code_defect | yes | yes | reproduced | failed_verification | yes | reproduced | 4 | 9716/4261 | 114 |
| PY-08 | python | code | code_defect | yes | yes | reproduced | verified | yes | verified | 3 | 5990/2889 | 64 |
| PY-09 | python | configuration | configuration | yes | n/a | - | - | n/a | supported | 1 | 1871/1631 | 18 |
| PY-10 | python | infrastructure | infrastructure | yes | n/a | - | - | n/a | supported | 1 | 1890/2433 | 28 |
| TS-01 | typescript | code | code_defect | yes | yes | reproduced | verified | yes | verified | 3 | 6234/2865 | 72 |
| TS-02 | typescript | code | code_defect | yes | yes | reproduced | failed_verification | yes | reproduced | 4 | 9014/4005 | 94 |
