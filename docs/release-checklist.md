# Sentinel AI 0.2.0 release checklist

## Review and integration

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
