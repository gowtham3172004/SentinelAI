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

24 scenarios: 10 Python, 4 JavaScript, 4 TypeScript and 6 Go. 21 are code defects (two of them latent), one is a configuration fault and one an infrastructure outage.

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

## Run it yourself

```sh
uv sync
sentinelai benchmark validate                               # scenarios are sound
sentinelai benchmark run --provider gemini --model gemini-3.6-flash
sentinelai benchmark run --provider groq --model openai/gpt-oss-120b --max-prompt-chars 16000
sentinelai benchmark run --only PY-01 --only GO-03          # a subset
```

Requirements:
- Docker. On Windows with Docker inside WSL, set `SENTINELAI_SANDBOX_DOCKER="wsl.exe -d Ubuntu-24.04 -- docker"`.
- The provider's key, in the environment or the Sentinel secrets file.

Results land in [`results/`](results): JSON with every number per scenario, plus a Markdown table.

## Limits

These are honest limits of this benchmark, not of production use:
- **Small projects.** Each scenario has one or two source files, so localization is easier than in a large codebase.
- **Non-code cases.** Only two of the 24 scenarios are non-code; class accuracy on non-code causes is measured on very few cases.
- **Model behaviour drifts.** Results depend on the model version on the day of the run. Every result file records the model and the date.

## Results

See [`results/`](results) and the summary below. Every number comes from a result file in this folder; nothing is estimated.
