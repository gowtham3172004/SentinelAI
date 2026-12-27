# ADR-0025: LangGraph orchestrates the investigation; Sentinel keeps evidence, checks and state

- Status: Accepted
- Date: 2026-12-14
- Requirements affected: FR-08 to FR-12 (investigation, reproduction, patch proposal), NFR-05, NFR-06
- Amends: ADR-0001 / D2 §8.1 ("an explicit finite state machine we build ourselves")

## Context
- The owner asked for LangGraph "if it provides the best core graph architecture", and for the full loop: monitor, find the relevant code, reproduce in a sandbox, explain the root cause with evidence, and suggest a fix.
- The workflow is a graph with conditional routes and bounded loops:
  - code versus non-code conclusions;
  - report repair;
  - reproduction retry;
  - fix retry after a failed verification.
- D2 §8.1 chose a hand-built FSM for determinism, testability and durable resumption. It anticipated porting the handlers to a graph framework later.

## Decision
- **LangGraph `StateGraph` orchestrates the investigation.** Nodes (`services/graph.py`):
  - `gather`, `hypothesize`, `check` and `deterministic`;
  - `conclude`, `reproduce`, `suggest_fix` and `verify_fix`;
  - `finalize`.
  Conditional edges route between them, each loop has a fixed attempt limit, and the graph has a recursion limit.
- **Sentinel keeps what makes a run trustworthy:**
  - Evidence bundles are frozen and hashed before any model call.
  - Deterministic checks gate every model output: citations, rivals, precedence, scope, test paths.
  - Sentinel's own model gateway handles retries, parking and redaction (no LangChain model wrappers).
  - Persistence stays in PostgreSQL under row-level security, the audit chain and the outbox.
- **No LangGraph checkpointer.** A run is one queue job with at-least-once semantics. A failed job re-runs from the start, and every node is safe to repeat.
- **LangSmith tracing is forced off** in the process (`LANGSMITH_TRACING`, `LANGCHAIN_TRACING_V2`), so evidence and code can never leave through a tracing side channel, even if the environment enables it.
- **Reproduction and fixes:**
  - **Sandbox.** The sandbox (ADR-023: hardened Docker, optional gVisor or a separate Docker host) runs model-written tests with no network, no capabilities and resource limits. Sentinel never applies a fix to the user's repository; fixes are suggestions with a diff.
  - **Fix status.** A fix is `verified` only when the reproduction test fails before the change and passes after it, together with the regression command if one is configured. Otherwise it is labelled `unverified` or `failed_verification`.

## Consequences
- **Positive:**
  - The workflow is declared as a graph that people know how to read and extend.
  - Loops and limits are explicit.
  - Nodes test in isolation, and the whole graph runs in tests with a scripted model and a fake sandbox.
- **Negative:**
  - About 20 additional dependencies: `langgraph`, `langchain-core`, `langsmith` and their transitive dependencies. pip-audit covers them; licences are MIT.
  - AT-WF-03 (resume from the middle of a state) and AT-WF-06 (strict replay) are not met by this design: a run restarts from the beginning. They remain open requirements. Meeting them later means adding a checkpointer that stores state under RLS.
