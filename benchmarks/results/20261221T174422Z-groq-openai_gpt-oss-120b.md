# Sentinel benchmark: groq openai/gpt-oss-120b

Sentinel 0.2.0, battery v2, sandbox on, 20261221T174422Z. Raw data: `20261221T174422Z-groq-openai_gpt-oss-120b.json`.

| Metric | Result |
|---|---|
| scenarios | 24 |
| completed | 24 |
| root cause accuracy | 21/24 (88%) |
| class accuracy | 23/24 (96%) |
| localization top1 | 20/22 (91%) |
| localization top3 | 20/22 (91%) |
| model location accuracy | 4/4 (100%) |
| reproduction success | 19/19 (100%) |
| fix verified by sentinel | 17/22 (77%) |
| fix correct hidden test | 19/22 (86%) |
| citation validity | 417/417 (100.0%) |
| model reports rejected | 0/24 |
| deterministic fallbacks | 0 |
| median seconds | 72.1 |
| tokens in | 152011 |
| tokens out | 66045 |
| model calls | 67 |
| rate limit resumes | 61 |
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
| JS-01 | javascript | code | code_defect | yes | yes | reproduced | verified | yes | verified | 3 | 5990/3055 | 26 |
| JS-03 | javascript | code | code_defect | yes | yes | reproduced | verified | yes | verified | 3 | 6081/3137 | 72 |
| JS-04 | javascript | code | code_defect | no | no | - | - | n/a | hypothesis | 1 | 1912/1612 | 8 |
| PY-02 | python | code | code_defect | yes | yes | reproduced | verified | yes | verified | 3 | 6051/2617 | 80 |
| PY-05 | python | code | code_defect | no | no | - | - | n/a | hypothesis | 1 | 1881/1647 | 19 |
| PY-06 | python | code | code_defect | yes | yes | reproduced | verified | yes | verified | 3 | 5811/2605 | 68 |
| GO-01 | go | code | code_defect | yes | yes | reproduced | verified | yes | verified | 4 | 8641/2700 | 109 |
| GO-02 | go | code | code_defect | yes | yes | reproduced | verified | yes | verified | 3 | 7928/2884 | 90 |
| GO-03 | go | code | code_defect | yes | yes | reproduced | verified | yes | verified | 3 | 7995/3425 | 79 |
| GO-04 | go | code | code_defect | yes | yes | reproduced | verified | yes | verified | 3 | 7736/3010 | 79 |
| GO-05 | go | code | code_defect | yes | yes | reproduced | verified | yes | verified | 3 | 7770/2774 | 83 |
| GO-06 | go | code | code_defect | yes | yes | reproduced | verified | yes | verified | 3 | 8195/2506 | 75 |
| JS-02 | javascript | code | code_defect | yes | yes | reproduced | failed_verification | yes | reproduced | 4 | 8960/3441 | 62 |
| PY-01 | python | code | code_defect | yes | yes | reproduced | verified | yes | verified | 4 | 10277/3543 | 95 |
| PY-03 | python | code | code_defect | yes | yes | reproduced | verified | yes | verified | 4 | 9197/3641 | 87 |
| PY-04 | python | code | code_defect | yes | yes | reproduced | verified | yes | verified | 3 | 6028/2365 | 58 |
| PY-07 | python | code | unknown | no | yes | - | - | n/a | hypothesis | 1 | 2642/1406 | 21 |
| PY-08 | python | code | code_defect | yes | yes | reproduced | verified | yes | verified | 3 | 6018/2486 | 72 |
| PY-09 | python | configuration | configuration | yes | n/a | - | - | n/a | supported | 1 | 1925/1958 | 18 |
| PY-10 | python | infrastructure | infrastructure | yes | n/a | - | - | n/a | hypothesis | 1 | 1947/2109 | 22 |
| TS-01 | typescript | code | code_defect | yes | yes | reproduced | verified | yes | verified | 3 | 6196/2626 | 60 |
| TS-02 | typescript | code | code_defect | yes | yes | reproduced | verified | yes | verified | 3 | 6120/3745 | 66 |
| TS-03 | typescript | code | code_defect | yes | yes | reproduced | failed_verification | yes | reproduced | 4 | 9653/3863 | 88 |
| TS-04 | typescript | code | code_defect | yes | yes | reproduced | verified | yes | verified | 3 | 7057/2890 | 647 |

## Prediction battery v1 vs v2 (same facts)

Level of the true cause against all other causes; wrong causes ruled out; predictions the true cause makes that lacked data.

| Scenario | True cause | v1 level | v2 level | v1 wrong refuted | v2 wrong refuted | v2 untested |
|---|---|---|---|---|---|---|
| JS-01 | regression_from_release | refuted | supported | 5/6 | 3/6 | 2 |
| JS-03 | regression_from_release | refuted | supported | 5/6 | 3/6 | 2 |
| JS-04 | code_defect | refuted | supported | 4/7 | 2/7 | 3 |
| PY-02 | regression_from_release | refuted | supported | 5/6 | 3/6 | 2 |
| PY-05 | code_defect | refuted | supported | 4/7 | 2/7 | 3 |
| PY-06 | regression_from_release | refuted | supported | 5/6 | 3/6 | 2 |
| GO-01 | regression_from_release | supported | supported | 5/6 | 4/6 | 2 |
| GO-02 | regression_from_release | supported | supported | 5/6 | 4/6 | 2 |
| GO-03 | regression_from_release | supported | supported | 5/6 | 4/6 | 2 |
| GO-04 | regression_from_release | supported | supported | 5/6 | 4/6 | 2 |
| GO-05 | regression_from_release | supported | supported | 5/6 | 4/6 | 2 |
| GO-06 | regression_from_release | supported | supported | 5/6 | 4/6 | 2 |
| JS-02 | regression_from_release | supported | supported | 5/6 | 4/6 | 2 |
| PY-01 | regression_from_release | supported | supported | 5/6 | 4/6 | 2 |
| PY-03 | regression_from_release | supported | supported | 5/6 | 4/6 | 2 |
| PY-04 | regression_from_release | supported | supported | 5/6 | 4/6 | 2 |
| PY-07 | regression_from_release | supported | supported | 5/6 | 4/6 | 2 |
| PY-08 | regression_from_release | supported | supported | 5/6 | 4/6 | 2 |
| PY-09 | configuration | supported | supported | 5/7 | 3/7 | 1 |
| PY-10 | infrastructure | supported | supported | 4/6 | 2/6 | 2 |
| TS-01 | regression_from_release | supported | supported | 5/6 | 4/6 | 2 |
| TS-02 | regression_from_release | supported | supported | 5/6 | 4/6 | 2 |
| TS-03 | regression_from_release | supported | supported | 5/6 | 4/6 | 2 |
| TS-04 | regression_from_release | supported | supported | 5/6 | 4/6 | 2 |
