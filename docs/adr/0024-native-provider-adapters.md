# ADR-0024: Native Claude adapter through the official SDK; OpenAI and Gemini as presets

- Status: Accepted
- Date: 2026-12-01
- Requirements affected: FR-23, NFR-05, NFR-06, NFR-08
- Amends: ADR-0017 ("a single `openai_compatible` adapter built on httpx, no vendor SDKs")

## Context
- The owner asked for Claude, OpenAI and Gemini support alongside the free-tier providers.
- OpenAI's own API is the chat-completions protocol, which the existing adapter already speaks.
- Gemini already works through Google's OpenAI-compatible endpoint, verified by live probe on 2026-11-03.
- Claude is served by the Anthropic Messages API, which has a different request shape, structured-output mechanism, error bodies and rate-limit headers. Anthropic publishes an official Python SDK and recommends it over hand-written HTTP.

## Decision
- **Adapter kinds.** `ProviderSpec.adapter` takes `openai_compatible` (unchanged) or `anthropic`. The kind is chosen per provider, so a user can register additional Claude endpoints in `providers.yaml`.
- **The `anthropic` adapter uses the official `anthropic` SDK.** This is the one exception to ADR-0017's "no vendor SDKs" rule. It keeps every gateway guarantee:
  - **Same port and error vocabulary.** It implements the same `LLMProvider` port and maps errors into the same `sentinelai.domain.llm` types.
  - **Retries.** The gateway owns retries, so the SDK runs with `max_retries=0`, and rate limits still park runs.
  - **Credential protection.** The key is registered with the process-wide log redaction filter. Provider-returned text is scrubbed of it.
  - **Base URL.** It is always passed explicitly, so `ANTHROPIC_BASE_URL` in the environment cannot redirect the key.
  - **Rate limits.** `anthropic-ratelimit-*` headers, whose resets are RFC 3339 timestamps, are parsed into the same `RateLimitSnapshot`.
  - **Structured output.**
    - JSON schema uses `output_config.format`, with objects closed by `additionalProperties: false`.
    - The JSON-object mode does not exist for Claude, so it raises `UnsupportedFeatureError` without a call, and the gateway falls through to prompt-only.
  - **No temperature.** Current Claude models reject sampling parameters.
- **OpenAI** is a preset on the `openai_compatible` adapter, using `max_completion_tokens` and sending no temperature: reasoning models accept only the default. Any provider can opt out of temperature with `send_temperature: false`.
- **Gemini** stays on its OpenAI-compatible preset. A native Gemini adapter is not needed until a feature requires it.

## Consequences
- **Positive:**
  - Claude, OpenAI and Gemini sit beside Groq, OpenRouter, Cerebras, Mistral, Ollama and LM Studio with one configuration model.
  - Claude gets schema-enforced output, rather than prompt-only JSON from a compatibility shim.
  - Adding another Claude endpoint is configuration, not code.
- **Negative:**
  - One more runtime dependency tree: `anthropic` and its `httpx2` transport. pip-audit and the hash-locked image cover it.
  - httpx2 is also picked up by Starlette's TestClient.
- **Verification:**
  - Fake-transport unit tests: request mapping, response mapping, errors, pagination, redaction.
  - A loopback credential-exposure test: a hostile Claude-shaped server echoes the key back.
  - Opt-in live tests for `anthropic` and `openai`. They skip unless the user's own key is configured.
  - A live pass proves reachability and schema-valid output for a trivial prompt, not model quality.
