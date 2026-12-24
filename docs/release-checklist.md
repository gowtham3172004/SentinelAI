# Sentinel AI 0.2.0 release checklist

## Review and integration

Validation on [79b208f](https://github.com/gowtham3172004/SentinelAI/commit/79b208f61af17d7dafd1e70d6998b5e5f4848f90) on December 24, 2026

- [CI](https://github.com/gowtham3172004/SentinelAI/actions/runs/51631930287) passed all seven jobs. The coverage job passed 646 tests with 90.12% coverage. Its selection excludes eight live tests and one gVisor assertion.
- Local counts were 428 unit, 22 integration, 178 PostgreSQL, 14 demo and four Docker sandbox passes. The first database run timed out on a mismatched development port. The rerun used the published port through `SENTINELAI_DEV_DB_PORT`. The Docker host lacked runsc.
- Groq and Gemini passed live structured-response checks. No live Anthropic, OpenAI or Ollama calls were validated. See the [benchmark reruns](../benchmarks/README.md#release-validation-2026-12-24).
- A fresh Python 3.12 container installed the CLI from local source, built the image, initialized a sample project and started the deployment. On port 19127, ship sent 209 records without a URL override. The worker issued a supported code-defect report titled `TypeError on myshop`. Mailpit received two emails. No model or repository remote was configured.

Recheck these gates on the integrated release candidate.

- [ ] Review [ADR 0026](adr/0026-battery-v2-code-and-regression.md), [benchmark evidence](../benchmarks/README.md) and [sandbox limits](guides/sandbox.md). Record provider, model, dates, completed cases and quota failures. Keep historical runs intact.
- [ ] Require green CI on each current head. Inspect the diff against its actual base before merging. Preserve ancestry with merge commits.
- [ ] Merge #4 into main. Retarget #5 to main and verify its diff and checks. Repeat in order for #6, #7, #8 and M6. Keep each base branch until its child is retargeted.
- [ ] Run CI again on integrated main. Check Linux, Windows, macOS, PostgreSQL, coverage, image startup, import boundaries, Ruff, mypy, Bandit, pip-audit and full-history Gitleaks.
- [ ] On a clean host install and build from the same revision. Run init, deploy init, up, ship, incidents list and report. Check the actual service title and SMTP delivery to a private test inbox. Test a non-default port.
- [ ] Check Docker isolation and timeout tests. Record gVisor separately. Treat setup as networked code execution and the worker Docker socket as host-level access.
- [ ] Confirm generated environment files, logs, caches and databases are absent from Git. Review notification destinations, TLS, tenant isolation, frozen evidence and audit chain tests.

## Publication requires owner approval

- [ ] Date the changelog and confirm the package and CLI both report 0.2.0. Review the exact integrated commit and check that the tag is unused.
- [ ] Only after explicit publication approval, create an annotated `v0.2.0` tag on that commit and push just that tag. This triggers [release.yml](../.github/workflows/release.yml), which publishes a multi-architecture GHCR image and a GitHub Release with wheel and sdist.
- [ ] Verify the release assets, image provenance and SBOM. Test installation and anonymous image pull before removing the local build instructions. Review access separately if the image is private.
