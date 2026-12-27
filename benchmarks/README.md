# Sentinel benchmark

A reproducible measurement of what Sentinel's investigations actually get right, on real code with real failures, scored against ground truth the model never sees.

## What a scenario is

Each file in [`scenarios/`](scenarios) is a small project in Python, JavaScript, TypeScript or Go:
- **`files`**: the code at the previous release.
- **`fault`**: the change that shipped in the new release. With `latent: true`, the bug was already in the long-running release.
- **`trigger`**: traffic that exercises the code and logs like a real service (plain-text logs with stack traces).
- **`changes`**: deploy and config events. Non-code scenarios use these, for example a timeout lowered by a config change.
- **Ground truth:** `truth_class`, `acceptable_classes`, `locations` (where a correct fix may go), `root_cause`.
- **`hidden_test`**: a test of the intended behaviour, never shown to Sentinel.
- **`reference_fix`**: proves the hidden test is fair.

24 scenarios cover 10 Python, 4 JavaScript, 4 TypeScript and 6 Go projects. They include 20 release regressions, two latent code defects, one configuration fault and one infrastructure outage.

## How a run works

For every scenario, `sentinelai benchmark run`:
1. **Repository.** Builds a git repository with the release history and a read-only mirror of it.
2. **Real failure.** Runs the traffic **at the deployed revision in the sandbox**, so the logs and stack traces are produced by the real runtime, not written by hand.
3. **Facts.** Turns the logs into incident facts through the **same parser, redaction, normaliser and deterministic classifier** as production.
4. **Investigation.** Runs the **full investigation graph** with the chosen model and the sandbox:
   - evidence bundle, system prediction battery and rival hypotheses;
   - reproduction test, suggested fix and verification.
   After a rate limit or a provider outage, it waits and **resumes from the transcript**, so no model call is paid for twice.
5. **Scoring.** Compares the outcome with the ground truth. A suggested fix is applied to the deployed code and checked by the **hidden test**.

`sentinelai benchmark validate` checks each scenario before it is used:
- the traffic produces a real error;
- a ground-truth location is on the stack;
- the hidden test fails without a fix and passes with the reference fix.

All 24 pass.

## Metrics

| Metric | Definition |
|---|---|
| Root-cause accuracy | The cause class is acceptable **and**, for code defects, the location the report concludes on is a ground-truth location. "Plausible" doesn't count. |
| Class accuracy | The cause class alone (code vs configuration vs infrastructure vs ...). |
| Localization top-1 / top-3 | A ground-truth file is the first / among the first three ranked code locations (deterministic pre-ranker). |
| Model location accuracy | The model's concluding hypothesis names a ground-truth file. |
| Reproduction success | The sandbox test failed with the production exception in the production function (signature match). |
| Fix verified by Sentinel | The reproduction test passes with the suggested fix, in the sandbox. |
| **Fix correct (hidden test)** | The suggested fix, applied to the deployed code, passes the hidden test. Sentinel never saw that test. |
| Citation validity | Cited evidence IDs that exist in the frozen bundle, over **all** model outputs, including rejected ones. |
| Reports rejected | Model reports that failed Sentinel's checks: invalid citations, no non-code rival, refuted by the battery, ... |
| Deterministic fallbacks | Runs where no model report survived the checks and the deterministic report was used. |
| Latency, tokens, calls | Wall time per scenario (including sandbox setup), model tokens in and out, and model calls. |

**Prediction battery metrics** ([ADR-0026](../docs/adr/0026-battery-v2-code-and-regression.md)):
- They are computed for **every battery version on the same facts** for each scenario: the real failure's logs, release history and code localisation.
- They need no model. They cover every scenario whose failure was triggered, even if its model run didn't finish.

| Metric | Definition |
|---|---|
| True cause refuted | The battery contradicts the ground-truth cause, assessed against every other battery cause as rivals. Target: 0. |
| True cause supported | At least one prediction confirmed the true cause and ruled out a rival, with no contradiction. |
| Wrong classes refuted | Of the battery causes that are *not* acceptable answers, the share the battery contradicts: its power to rule causes out. |
| Untested predictions | Predictions the true cause makes that lacked data (`insufficient_data`), so tested nothing. |

## Run it yourself

```sh
uv sync
uv run sentinelai benchmark run --no-sandbox --out out/battery  # no LLM provider configured
sentinelai benchmark validate                               # scenarios are sound
sentinelai benchmark run --provider gemini --model gemini-3.6-flash
sentinelai benchmark run --provider groq --model openai/gpt-oss-120b --max-prompt-chars 16000
sentinelai benchmark run --only PY-01 --only GO-03          # a subset
```

The no-model run still uses Docker to produce real failures. Both batteries score the same facts. Reproduction and fix verification are disabled and citation validity is inapplicable. The historical hidden-test score of 0/22 counts absent fixes. It does not measure attempted patches.

Requirements:
- Docker. On Windows with Docker inside WSL, set `SENTINELAI_SANDBOX_DOCKER="wsl.exe -d Ubuntu-24.04 -- docker"`.
- For model runs, the provider's key in the environment or the Sentinel secrets file.

Results land in [`results/`](results): JSON with every number per scenario, plus a Markdown table.

## Limits

These are honest limits of this benchmark, not of production use:
- **Small projects.** Each scenario has one or two source files, so localization is easier than in a large codebase.
- **Non-code cases.** Only two of the 24 scenarios are non-code; class accuracy on non-code causes is measured on very few cases.
- **Model behaviour drifts.** Results depend on the model version on the day of the run. Every result file records the model and the date.

## Results

See [`results/`](results). Every number comes from a result file in this folder; nothing is estimated. Runs that stopped early are labelled PARTIAL, and scenarios that didn't finish are not counted anywhere.

### Release validation, 2026-12-24

The [no-model rerun](results/20261224T170254Z-deterministic-none.md) matched the December 21 battery results on every scenario. The first pass completed 21 cases. PY-01 and PY-07 produced no parseable stack trace and Docker copy failed for PY-06. Resuming in the Linux service image completed those three. Each scenario counts once.

The [Groq rerun](results/20261224T170546Z-groq-openai_gpt-oss-120b.md) used `openai/gpt-oss-120b`, a 12,000-character prompt cap and sandbox verification. JS-01, JS-04, PY-02, PY-05 and PY-06 ran first. All five classes were acceptable. The three release cases reproduced, verified and passed hidden tests. The two latent defects lacked a suspected release and scored no location.

Resuming with the remaining 19 cases completed **24/24** after 35 rate-limit resumes. Root cause scored 21/24, class 23/24, reproduction 19/19 attempted, verification 17/22 and hidden tests 19/22. All 366 citation IDs resolved. PY-07 passed on this run, while TS-03 returned an unknown class. The change illustrates model variability. The battery supported both. The timestamp in the result name and historical `finished_at` field identifies the original run start, including when resumed.

### Battery v2, 2026-12-21

| Run | Done | Root cause | Top-3 | Reproduced | Fix verified by Sentinel | Fix correct (hidden test) | Citations valid | Fallbacks |
|---|---|---|---|---|---|---|---|---|
| [Groq `openai/gpt-oss-120b`](results/20261221T174422Z-groq-openai_gpt-oss-120b.md) | **24/24** | 21/24 (88%) | 20/22 (91%) | 19/19 attempted | 17/22 (77%) | 19/22 (86%) | 417/417 | 0 |
| [No model (deterministic)](results/20261221T173648Z-deterministic-none.md) | 24/24 | 22/24 (92%) | 20/22 (91%) | not run | not run | not run | n/a | n/a |

The Groq run used two invocations into one results file: the six scenarios v1 refuted, then the remaining 18 with `--resume`. Same code, same settings (`--max-prompt-chars 12000`, sandbox on).

**Battery v1 vs v2 on the same facts** (all 24 scenarios, real failures, no model):

| Metric | v1 | v2 |
|---|---|---|
| True cause refuted | 6/24 (JS-01, JS-03, JS-04, PY-02, PY-05, PY-06) | **0/24** |
| True cause supported | 18/24 | 24/24 |
| Wrong classes refuted | 117/147 (80%) | 85/147 (58%) |
| Untested predictions of the true cause | 48 | 49 |

**Why v2 rules out fewer wrong causes.** All 32 refutations v1 made and v2 doesn't come from the rules ADR-0026 changed:
- 24 × `performance`: v1 read "no latency signal" as proof, but these scenarios' logs contain **no request durations at all**.
- 7 × `configuration`: v1 read "no config change in 30 min" as proof, but **no config change was ever recorded**.
- 1 × `code_defect` (in PY-09): "no recent deploy" no longer refutes a general code defect; it still refutes `regression_from_release`.

v2 refutes nothing that v1 didn't. The lower rate is the honest one, but it is a real loss of discrimination when a service sends no durations or config events. Sending them restores it.

**Groq, v1 (2026-12-16) vs v2 (2026-12-21), the same 22 scenarios v1 completed:**

| | v1 | v2 |
|---|---|---|
| Root cause | 19/22 | 19/22 |
| Reproduced (code scenarios) | 13/20 | 17/20 |
| Fix verified by Sentinel | 11/20 | 16/20 |
| Fix correct (hidden test) | 14/20 | 17/20 |
| Valid citations (references resolve to evidence IDs) | 411/411 | 376/376 |
| Reports ending `refuted` / deterministic fallbacks | 3 / 3 | 0 / 0 |

- **What improved:**
  - JS-01, PY-02, PY-06 (refuted under v1) and JS-03 (misclassified) are now reproduced, with verified fixes that pass the hidden test.
  - GO-06 and TS-02 also improved; those are model run-to-run differences, not the battery.
- **What got worse:**
  - PY-07 is a code defect the battery supports equally in v1 and v2. This time the model returned no conclusion; see the re-run note below.
  - JS-02's fix failed Sentinel's verification this time, though it still passes the hidden test.
  - PY-10 is still correctly classified as infrastructure, but its level dropped from supported to hypothesis. v1's support came from "no config change", and this service has never recorded one.
- **PY-07 re-run:** attempted on 2026-12-21 to tell model variance apart from a reaction to the v2 battery text. It was blocked by repeated Groq rate limits (the daily token budget was spent by the full run), so it is **unresolved**. Re-run it with `sentinelai benchmark run --provider groq --model openai/gpt-oss-120b --max-prompt-chars 12000 --only PY-07` once the quota resets.
- **Not fixed by v2: latent bugs.** JS-04 and PY-05 are now classified `code_defect`, which is correct, but get no code location, reproduction or fix. That is a separate gap: code localisation needs a suspected deploy, see the known issue below.

### Earlier runs (battery v1, 2026-12-16; baseline, kept unchanged)

| Run | Done | Root cause | Top-3 | Reproduced | Fix verified by Sentinel | Fix correct (hidden test) | Citations valid |
|---|---|---|---|---|---|---|---|
| [Groq `openai/gpt-oss-120b`](results/20261216T170251Z-groq-openai_gpt-oss-120b-PARTIAL.md) | 22/24 (daily token limit) | 19/22 (86%) | 18/20 (90%) | 13/14 (93%) | 11/20 (55%) | 14/20 (70%) | 411/411 |
| [Gemini `gemini-3.6-flash`](results/20261216T152002Z-gemini-gemini-3.6-flash-PARTIAL.md) | 4/24 (daily quota; 8 more recorded as rate-limited) | 4/4 | 4/4 | 4/4 | 4/4 | 4/4 | 62/62 |
| [Gemini `gemini-3.5-flash-lite`](results/20261216T161304Z-gemini-gemini-3.5-flash-lite-PARTIAL.md) | 5/24 (persistent HTTP 503) | 5/5 | 5/5 | 4/5 | 4/5 | 5/5 | 59/59 |

These files predate the battery comparison columns, and their "reports rejected" figures don't count battery refutations (see the note in the Groq file).

The December 16 Flash report incorrectly describes Flash-Lite as complete. Both Gemini runs are partial. The original files are retained unchanged.

### Known issue: no code location without a suspected deploy

Code localisation, reproduction and fixes start from the deployed revision of a *suspected release*: a deploy shortly before the error. Without one, the report still explains and classifies the incident, but has no code location, reproduction or fix. This applies to:
- latent bugs (JS-04, PY-05);
- services that never report deploys.

This predates battery v2 and is not changed by it. A fix would localise at the latest known deployed revision instead; it needs its own decision.

### Resolved: battery v1 refuted real code bugs

Battery v1 refuted the true cause in 6 of 24 scenarios:
- releases that crash an unchanged caller;
- latent bugs.

Battery v2 ([ADR-0026](../docs/adr/0026-battery-v2-code-and-regression.md)) fixes this: 0 of 24 refuted.
