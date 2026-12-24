# Sentinel benchmark: groq openai/gpt-oss-120b

Sentinel 0.2.0, battery v2, sandbox on, 20261224T170546Z. Raw data: `20261224T170546Z-groq-openai_gpt-oss-120b.json`.

| Metric | Result |
|---|---|
| scenarios | 24 |
| completed | 24 |
| root cause accuracy | 21/24 (88%) |
| class accuracy | 23/24 (96%) |
| localization top1 | 20/22 (91%) |
| localization top3 | 20/22 (91%) |
| model location accuracy | 8/8 (100%) |
| reproduction success | 19/19 (100%) |
| fix verified by sentinel | 17/22 (77%) |
| fix correct hidden test | 19/22 (86%) |
| citation validity | 366/366 (100.0%) |
| model reports rejected | 0/24 |
| deterministic fallbacks | 0 |
| median seconds | 71.0 |
| tokens in | 153195 |
| tokens out | 65447 |
| model calls | 68 |
| rate limit resumes | 35 |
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
| JS-01 | javascript | code | code_defect | yes | yes | reproduced | verified | yes | verified | 3 | 5952/2678 | 60 |
| JS-04 | javascript | code | code_defect | no | no | - | - | n/a | hypothesis | 1 | 1911/1952 | 27 |
| PY-02 | python | code | code_defect | yes | yes | reproduced | verified | yes | verified | 4 | 8930/4047 | 118 |
| PY-05 | python | code | code_defect | no | no | - | - | n/a | hypothesis | 1 | 1880/1538 | 39 |
| PY-06 | python | code | code_defect | yes | yes | reproduced | verified | yes | verified | 3 | 5862/2470 | 97 |
| GO-01 | go | code | code_defect | yes | yes | reproduced | verified | yes | verified | 3 | 7755/2559 | 181 |
| GO-02 | go | code | code_defect | yes | yes | reproduced | verified | yes | verified | 3 | 7969/2287 | 212 |
| GO-03 | go | code | code_defect | yes | yes | reproduced | verified | yes | verified | 3 | 8068/2564 | 239 |
| GO-04 | go | code | code_defect | yes | yes | reproduced | failed_verification | yes | reproduced | 4 | 11538/3013 | 127 |
| GO-05 | go | code | code_defect | yes | yes | reproduced | verified | yes | verified | 3 | 7798/3239 | 104 |
| GO-06 | go | code | code_defect | yes | yes | reproduced | verified | yes | verified | 3 | 8165/2596 | 76 |
| JS-02 | javascript | code | code_defect | yes | yes | reproduced | verified | yes | verified | 3 | 5896/3195 | 51 |
| JS-03 | javascript | code | code_defect | yes | yes | reproduced | verified | yes | verified | 3 | 6077/2674 | 62 |
| PY-01 | python | code | code_defect | yes | yes | reproduced | verified | yes | verified | 4 | 9875/3206 | 99 |
| PY-03 | python | code | code_defect | yes | yes | reproduced | failed_verification | yes | reproduced | 4 | 9693/4061 | 94 |
| PY-04 | python | code | code_defect | yes | yes | reproduced | verified | yes | verified | 3 | 6034/2460 | 64 |
| PY-07 | python | code | code_defect | yes | yes | reproduced | verified | yes | verified | 3 | 6188/3109 | 58 |
| PY-08 | python | code | code_defect | yes | yes | reproduced | verified | yes | verified | 3 | 5970/2732 | 65 |
| PY-09 | python | configuration | configuration | yes | n/a | - | - | n/a | supported | 1 | 1923/1496 | 13 |
| PY-10 | python | infrastructure | infrastructure | yes | n/a | - | - | n/a | hypothesis | 1 | 1948/1477 | 10 |
| TS-01 | typescript | code | code_defect | yes | yes | reproduced | verified | yes | verified | 3 | 6241/2919 | 71 |
| TS-02 | typescript | code | code_defect | yes | yes | reproduced | verified | yes | verified | 4 | 6892/3813 | 69 |
| TS-03 | typescript | code | unknown | no | yes | - | - | n/a | hypothesis | 1 | 2725/1728 | 11 |
| TS-04 | typescript | code | code_defect | yes | yes | reproduced | verified | yes | verified | 4 | 7905/3634 | 100 |

## Prediction battery v1 vs v2 (same facts)

Level of the true cause against all other causes; wrong causes ruled out; predictions the true cause makes that lacked data.

| Scenario | True cause | v1 level | v2 level | v1 wrong refuted | v2 wrong refuted | v2 untested |
|---|---|---|---|---|---|---|
| JS-01 | regression_from_release | refuted | supported | 5/6 | 3/6 | 2 |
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
| JS-03 | regression_from_release | refuted | supported | 5/6 | 3/6 | 2 |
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
