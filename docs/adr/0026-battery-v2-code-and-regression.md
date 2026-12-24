# ADR-0026: Prediction battery v2: separate code defects from release regressions; missing evidence is unknown

- Status: Accepted (owner approval 2026-12-21)
- Date: 2026-12-21
- Requirements affected: FR-08, G2 (evidence quality), 03 §6.2, §6.4, §6.5
- Amends: ADR-0013 and 03 §6.4 (class expectation table, `battery_version=1`)

## Context

The 24-scenario benchmark (2026-12-16, `benchmarks/README.md`) and the clean-machine test found that battery v1 **refutes real code defects**. A refuted conclusion is rejected, so Sentinel falls back to the deterministic report and never attempts reproduction or a fix.

The cause is three rules in 03 §6.4 and one evaluation rule.

**R1: one column covers two different claims.** The 03 §6.4 table gives `code_defect` and `regression_from_release` a single "code" column. A general code defect makes no prediction about deploys, but the column carries the regression's predictions.

**R2: `release_correlated(primary_fp)` expects T for all code causes.** A latent bug that surfaces without a deploy is therefore refuted.
- Seen in PY-05 and JS-04: the bug shipped long ago and a new input triggered it.
- Seen in the clean-machine test: a new user who hasn't wired `send-deploy` gets a first report saying "refuted".

**R3: `in_suspect_range(top in-app frame)` expects T for all code causes.** The top in-app frame is where the error is *raised*, not where the defect was *introduced*. When a release changes a contract (renames a field, key or method), the crash happens in an unchanged caller.
- Seen in JS-01, PY-02 and PY-06: the true release regression is refuted.

**R4 (evaluation): absent history counts as a negative result.**
- `release_correlated` returns `false` when no deploy was ever recorded for the service.
- `config_change_precedes` returns `false` when no config change was ever recorded.
- `metric_shift` returns `false` when the service reports no request durations at all, so no latency signal could ever fire.

  In each case, missing evidence is treated as contradicting evidence. There is a further gap: the worker loads release events from a 2-hour window only, so "no history at all" and "no recent change" look the same to the battery.

## Decision

### 1. Battery v2 table: separate columns, one-sided expectations

Each cell now holds one of four expectations:

| Symbol | Meaning |
|---|---|
| `T`, `F` | **Hard.** The opposite result refutes the hypothesis; a matching result can confirm it. |
| `t` | **Soft (new).** A `true` result can confirm the hypothesis; a `false` result is ignored and never refutes it. Used where a positive result is evidence for the cause, but its absence proves nothing. |
| `.` | Indifferent. |

Columns: code_defect (CD), regression_from_release (RR), configuration (CFG), dependency_change (DEP), external_dependency (EXT), infrastructure (INF), resource_exhaustion (RES), performance (PERF).

| Query | CD | RR | CFG | DEP | EXT | INF | RES | PERF |
|---|---|---|---|---|---|---|---|---|
| `release_correlated(primary_fp)` | **·** (was T) | T | · | · | F | F | · | · |
| `in_suspect_range(top in_app frame)` | **t** (was T) | **t** (was T) | F | F | F | F | · | · |
| `precedes(error_onset, resource_onset)` | T | T | · | · | · | · | F | · |
| `config_change_precedes(30)` | · | · | T | · | F | F | · | · |
| `downstream_error_share ≥ 0.5` | F | F | · | · | T | · | · | · |
| `multi_service_errors(connection)` | F | F | · | · | · | T | · | · |
| `dependency_diff_nonempty` | · | · | · | T | · | · | · | · |
| `metric_shift(p95 latency, ×2)` | · | · | · | · | · | · | · | T |

Only bold cells change. All non-code columns are identical to v1.

### 2. Missing evidence is `insufficient_data`, never `false`

| Query | v1 result when evidence is missing | v2 result |
|---|---|---|
| `release_correlated` | `false` | `insufficient_data`: "no deploy has ever been recorded for this service" |
| `config_change_precedes` | `false` | `insufficient_data`: "no config change has ever been recorded for this service" |
| `metric_shift` | `false` | `insufficient_data` when there are too few request durations to compare (below) |

These queries stay `false` when the history exists but shows no recent change: that is real evidence.

**History flags come from existence checks over the whole history, not the worker's 2-hour window.** The worker loads release events from a 2-hour window for the timeline, which is unchanged. Separately, two `EXISTS` queries check `release_events` for the service:
- `deploys_recorded`: any `deploy` or `rollback` event with `occurred_at ≤ detected_at`, at any age;
- `config_changes_recorded`: the same for `config_change`.

Release events are never pruned, so a deploy recorded weeks earlier still counts as history.

**Recurring fingerprints.** The primary fingerprint may have first appeared before the incident timeline starts. The loader also looks up the latest deployment or rollback in the inclusive 30 minutes leading up to that first occurrence, capped at detection. It records the matching timestamp as `primary_deploy_at` for v2 replay. This does not change the incident timeline or the suspected release. Older transcripts without the field continue to use their recorded events.

**Minimum evidence for `metric_shift`.** A comparison needs at least `MIN_LATENCY_SAMPLES = 50` request durations in **each** of two windows:
- the **baseline window:** the hour before the first error;
- the **incident window:** from the first error to detection.

50 is the detector's own `latency_min_requests`, so the battery never claims "latency did not shift" on less data than the detector needs to say it did. Counts come from `request_windows` (the sum of each window's latency histogram). The rules:
- If a latency signal fired, the result is `true` or `false` by its ratio. The detector already enforced its sample floor.
- Otherwise, with ≥ 50 durations in both windows: `false` ("enough request durations; no latency shift").
- Otherwise: `insufficient_data`, with the counts in the detail.

The flags and counts are stored in the incident facts as a `history` record. Facts without one (built by older code) get `None`, which is handled as follows:
- deploy and config history are assumed only if the loaded list is non-empty;
- latency counts are treated as unknown, so `insufficient_data` unless a latency signal fired.

### 3. Assessment reports what was tested, not just the level

`assess()` returns three lists per hypothesis:
- **confirmations:** discriminating predictions that came out as expected;
- **refutations:** results that contradict a hard expectation;
- **untested:** predictions this hypothesis makes that lacked data.

The level rule in 03 §6.5 is unchanged: any refutation gives *refuted*; at least one confirmation and no refutation gives *supported*; otherwise *hypothesis*.

Reports show all three lists, so a reader can tell "contradicted" from "not tested". A soft `t` with result `false` appears in none of the lists.

### 4. Graph behaviour is unchanged

A model conclusion refuted by the battery is still rejected (one repair, then the deterministic fallback). Only the table and the missing-evidence handling change.

### 5. Versioning, v1 baseline and replay compatibility

- **Both versions are kept.**
  - The v1 table, v1 evaluation and v1 rendering are kept unchanged as `battery_version=1`. Battery text is part of the model prompt, so v1 rendering must stay byte-identical for replay.
  - New investigations use v2.
- **The version travels with the facts.**
  - The incident facts carry `battery_version`, which is recorded in every transcript.
  - Transcripts recorded before v2 have no such field and are read as v1.
- **Replay uses the recorded version.** A v1 investigation replays exactly under v1, with the same prompts, same levels and same report. `sentinelai replay` prints which battery version it used and whether that differs from the current one, for example: "battery v1 (as recorded; new investigations use v2)".
- **Reports state their version.** v2 reports name their battery version; v1 reports are unchanged so they replay identically.
- **Comparison mode.** The benchmark evaluates both versions on the same facts for every scenario, so v1 and v2 are compared on identical inputs.
- **Explicit mismatch.** If a caller requests a different battery for a replay or resume, the graph reports both versions before any external call and preserves the original transcript.

## What can still refute a code hypothesis (it is not "accept all")

- **`code_defect`** is refuted by:
  - a connection-class error raised in library code (`multi_service_errors(connection)` = true);
  - downstream errors in half or more of failing requests (when trace data exists);
  - an error that starts after a resource metric changed (when resource data exists).
- **`regression_from_release`** is refuted by all of the above, and also when deploy history exists but no deploy preceded the error by up to 30 minutes.
- **Reaching "supported"** still requires a confirmed discriminating prediction, for example:
  - the crashing code changed in the release;
  - the error is not a library connection error, when an infrastructure rival is considered.
- **Known limit:** with the lean ingest path (no traces or resource metrics yet), only one predicate can refute `code_defect`. The benchmark reports this directly: see the acceptance metric "wrong classes refuted".

## Consequences

- **Positive:**
  - Release-contract regressions and latent bugs are no longer refuted, so they get reproduction and fix attempts.
  - A first report without deploy history no longer says "refuted".
  - "Regression" now means a specific, testable claim (it followed a deploy), distinct from "code defect".
- **Negative:**
  - `code_defect` is harder to refute in the lean data path.
  - Fewer refutations can mean more wrong conclusions reach *hypothesis*, though not *supported*.
  - Measured by the benchmark's battery metrics below.
- **Risk:** soft expectations add a fourth symbol to the table. The rule is narrow (soft cells never refute) and unit-tested.
- **Migration:**
  - No database migration: the history record is computed when facts are loaded and stored inside the transcript JSON.
  - v1 investigations stay readable and replay exactly under v1.

## Measured results (2026-12-21)

The full numbers are in `benchmarks/README.md` and `benchmarks/results/`.

**Same 24 scenarios, same facts, no model:**

| | v1 | v2 |
|---|---|---|
| True cause refuted | 6/24 | 0/24 |
| True cause supported | 18/24 | 24/24 |
| Wrong classes refuted | 117/147 (80%) | 85/147 (58%) |
| Untested predictions of the true cause | 48 | 49 |

Every one of the 32 refutations v1 made and v2 doesn't comes from changes R2 and R4:
- 24 `performance`: no request durations in the logs;
- 7 `configuration`: no config change ever recorded;
- 1 `code_defect`: PY-09, no recent deploy.

v2 makes no refutation that v1 didn't.

**Groq gpt-oss-120b on the same 22 scenarios, v1 run 2026-12-16 vs v2 run 2026-12-21:**
- reproduced 13 → 17;
- fix verified by Sentinel 11 → 16;
- fix passes the hidden test 14 → 17;
- refuted reports and deterministic fallbacks 3 → 0;
- root cause 19 → 19.

The v2 run also completed all 24 scenarios.

**One scenario regressed: PY-07.** The battery evidence is identical under v1 and v2: the code cause is supported, nothing is refuted. The model returned no conclusion this time.

**PY-07 re-run:** attempted on 2026-12-21 to tell model variance apart from a reaction to the v2 battery text. It was blocked by repeated Groq rate limits (the daily token budget was spent by the full run), so it is **unresolved**. Re-run it with `sentinelai benchmark run --provider groq --model openai/gpt-oss-120b --max-prompt-chars 12000 --only PY-07` once the quota resets.

**December 24 follow-up.** The [repeat run](../../benchmarks/README.md#release-validation-2026-12-24) matched all 24 no-model comparisons. Groq reproduced PY-07 and verified a correct fix. The model returned an unknown class on TS-03. These runs cannot isolate the effect of prompt changes from sampling variability.

## Alternatives considered

- **Drop `in_suspect_range` for code entirely:** loses the strongest positive evidence for code causes. Rejected; soft `t` keeps it.
- **Make the battery advisory, never rejecting a conclusion:** rejected. Real contradictions (a library connection error) must still stop a code-patch recommendation.
- **Check "changed code anywhere on the stack":** doesn't help. The renamed field's producer is usually not on the stack (PY-02, JS-01).
- **Treat empty deploy lists as unknown without a history flag:** misses real evidence when deploys exist but are older than the 2-hour window. Rejected in favour of the existence check.
- **Widen the worker's release window instead:** changes the timeline and prompt size for every investigation. It also still has a horizon, so it isn't an existence check. Rejected.
- **Replace v1 in place:** breaks exact replay of investigations recorded under v1. Rejected; both versions are kept.

## Acceptance

- **Unit tests:**
  - every v2 cell, and that v1 is unchanged;
  - the soft-expectation rule;
  - missing history evaluates to `insufficient_data`;
  - history older than the 2-hour window still counts;
  - the latency sample floor: 49 and 50 durations in each window, and a fired signal;
  - the confirmed, contradicted and untested lists.
- **Scenario regression tests for JS-01, PY-02, PY-06, PY-05 and JS-04:**
  - built from each real scenario repository and a real-shaped stack trace, through the production fact and localisation path;
  - under v2, each with the scenario's deploy history and with none:
    - the true class is not refuted;
    - the deterministic report's evidence level is not `refuted`;
  - under v1, the same inputs reproduce the false refutation (documents the baseline).
- **Negative controls** (real contradictions must still refute under v2):
  - a connection-class error raised in library code refutes `code_defect` and `regression_from_release`;
  - with deploy history but no deploy in the 30 minutes before the error, `regression_from_release` is refuted while `code_defect` is not;
  - a changed top frame still refutes configuration, dependency, external and infrastructure.
- **Replay:**
  - a transcript recorded under v1, with no version field, replays identically under v1;
  - a v2 transcript replays identically.
- **Benchmark, no model:** all 24 scenarios, real failures in Docker, both versions evaluated on the same facts. Reported separately per version:
  - true cause refuted (target 0);
  - true cause supported;
  - wrong classes refuted (share of non-true classes refuted);
  - untested predictions for the true cause.
- **Benchmark, with a real model:** the five affected scenarios, then all 24 if quotas permit, compared with the 2026-12-16 Groq baseline. Incomplete runs are labelled partial.
