# Sentinel benchmark: no model

Sentinel 0.2.0, battery v2, sandbox off, 20261224T170254Z. Raw data: `20261224T170254Z-deterministic-none.json`.

| Metric | Result |
|---|---|
| scenarios | 24 |
| completed | 24 |
| root cause accuracy | 22/24 (92%) |
| class accuracy | 24/24 (100%) |
| localization top1 | 20/22 (91%) |
| localization top3 | 20/22 (91%) |
| model location accuracy | n/a |
| reproduction success | not run |
| fix verified by sentinel | not run |
| fix correct hidden test | 0/22 (0%) |
| citation validity | n/a |
| model reports rejected | 0/0 |
| deterministic fallbacks | 24 |
| median seconds | 22.4 |
| tokens in | 0 |
| tokens out | 0 |
| model calls | 0 |
| rate limit resumes | 0 |
| battery v1 true cause refuted | 6/24 |
| battery v1 true cause supported | 18/24 |
| battery v1 wrong classes refuted | 117/147 (80%) |
| battery v1 true cause untested predictions | 48 across 24 scenarios |
| battery v2 true cause refuted | 0/24 |
| battery v2 true cause supported | 24/24 |
| battery v2 wrong classes refuted | 85/147 (58%) |
| battery v2 true cause untested predictions | 49 across 24 scenarios |

| Scenario | Lang | Kind | Class | Root cause | Top-3 | Repro | Fix (Sentinel) | Fix (hidden test) | Level | Calls | Tokens in/out | s |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| GO-01 | go | code | regression_from_release | yes | yes | - | - | n/a | supported | 0 | 0/0 | 94 |
| GO-02 | go | code | regression_from_release | yes | yes | - | - | n/a | supported | 0 | 0/0 | 107 |
| GO-03 | go | code | regression_from_release | yes | yes | - | - | n/a | supported | 0 | 0/0 | 164 |
| GO-04 | go | code | regression_from_release | yes | yes | - | - | n/a | supported | 0 | 0/0 | 152 |
| GO-05 | go | code | regression_from_release | yes | yes | - | - | n/a | supported | 0 | 0/0 | 108 |
| GO-06 | go | code | regression_from_release | yes | yes | - | - | n/a | supported | 0 | 0/0 | 95 |
| JS-01 | javascript | code | regression_from_release | yes | yes | - | - | n/a | supported | 0 | 0/0 | 28 |
| JS-02 | javascript | code | regression_from_release | yes | yes | - | - | n/a | supported | 0 | 0/0 | 20 |
| JS-03 | javascript | code | regression_from_release | yes | yes | - | - | n/a | supported | 0 | 0/0 | 18 |
| JS-04 | javascript | code | code_defect | no | no | - | - | n/a | supported | 0 | 0/0 | 22 |
| PY-02 | python | code | regression_from_release | yes | yes | - | - | n/a | supported | 0 | 0/0 | 42 |
| PY-03 | python | code | regression_from_release | yes | yes | - | - | n/a | supported | 0 | 0/0 | 48 |
| PY-04 | python | code | regression_from_release | yes | yes | - | - | n/a | supported | 0 | 0/0 | 40 |
| PY-05 | python | code | code_defect | no | no | - | - | n/a | supported | 0 | 0/0 | 22 |
| PY-08 | python | code | regression_from_release | yes | yes | - | - | n/a | supported | 0 | 0/0 | 57 |
| PY-09 | python | configuration | configuration | yes | n/a | - | - | n/a | supported | 0 | 0/0 | 11 |
| PY-10 | python | infrastructure | infrastructure | yes | n/a | - | - | n/a | supported | 0 | 0/0 | 10 |
| TS-01 | typescript | code | regression_from_release | yes | yes | - | - | n/a | supported | 0 | 0/0 | 9 |
| TS-02 | typescript | code | regression_from_release | yes | yes | - | - | n/a | supported | 0 | 0/0 | 6 |
| TS-03 | typescript | code | regression_from_release | yes | yes | - | - | n/a | supported | 0 | 0/0 | 6 |
| TS-04 | typescript | code | regression_from_release | yes | yes | - | - | n/a | supported | 0 | 0/0 | 6 |
| PY-01 | python | code | regression_from_release | yes | yes | - | - | n/a | supported | 0 | 0/0 | 9 |
| PY-06 | python | code | regression_from_release | yes | yes | - | - | n/a | supported | 0 | 0/0 | 7 |
| PY-07 | python | code | regression_from_release | yes | yes | - | - | n/a | supported | 0 | 0/0 | 6 |

## Prediction battery v1 vs v2 (same facts)

Level of the true cause against all other causes; wrong causes ruled out; predictions the true cause makes that lacked data.

| Scenario | True cause | v1 level | v2 level | v1 wrong refuted | v2 wrong refuted | v2 untested |
|---|---|---|---|---|---|---|
| GO-01 | regression_from_release | supported | supported | 5/6 | 4/6 | 2 |
| GO-02 | regression_from_release | supported | supported | 5/6 | 4/6 | 2 |
| GO-03 | regression_from_release | supported | supported | 5/6 | 4/6 | 2 |
| GO-04 | regression_from_release | supported | supported | 5/6 | 4/6 | 2 |
| GO-05 | regression_from_release | supported | supported | 5/6 | 4/6 | 2 |
| GO-06 | regression_from_release | supported | supported | 5/6 | 4/6 | 2 |
| JS-01 | regression_from_release | refuted | supported | 5/6 | 3/6 | 2 |
| JS-02 | regression_from_release | supported | supported | 5/6 | 4/6 | 2 |
| JS-03 | regression_from_release | refuted | supported | 5/6 | 3/6 | 2 |
| JS-04 | code_defect | refuted | supported | 4/7 | 2/7 | 3 |
| PY-02 | regression_from_release | refuted | supported | 5/6 | 3/6 | 2 |
| PY-03 | regression_from_release | supported | supported | 5/6 | 4/6 | 2 |
| PY-04 | regression_from_release | supported | supported | 5/6 | 4/6 | 2 |
| PY-05 | code_defect | refuted | supported | 4/7 | 2/7 | 3 |
| PY-08 | regression_from_release | supported | supported | 5/6 | 4/6 | 2 |
| PY-09 | configuration | supported | supported | 5/7 | 3/7 | 1 |
| PY-10 | infrastructure | supported | supported | 4/6 | 2/6 | 2 |
| TS-01 | regression_from_release | supported | supported | 5/6 | 4/6 | 2 |
| TS-02 | regression_from_release | supported | supported | 5/6 | 4/6 | 2 |
| TS-03 | regression_from_release | supported | supported | 5/6 | 4/6 | 2 |
| TS-04 | regression_from_release | supported | supported | 5/6 | 4/6 | 2 |
| PY-01 | regression_from_release | supported | supported | 5/6 | 4/6 | 2 |
| PY-06 | regression_from_release | refuted | supported | 5/6 | 3/6 | 2 |
| PY-07 | regression_from_release | supported | supported | 5/6 | 4/6 | 2 |
