# ci - pinned counts and CI policy data

Data files the CI gates read. The workflows are in `.github/workflows/`; the checking scripts are in `scripts/ci/`.

## Read for

| Task | Open |
|---|---|
| Expected Python and Rust test counts | `ci/expected-counts.json` |
| Allowed GitHub actions and checkout rules | `ci/workflow-policy.json` |
| Pinned Python dependency versions | `ci/python-constraints.txt` |
| The one tolerated protected-name entry | `ci/inherited-protected.sha256` |
| Workflow definitions | `.github/workflows/ci.yml`, `.github/workflows/dependency-review.yml` |
| Repository content policy | `scripts/ci/check_repo_policy.py` |
| Workflow policy checker | `scripts/ci/check_workflows.py` |

When tests are added or removed, update `ci/expected-counts.json` in the same pull request and say why. An unexplained count change fails the gate. The gate counts only modules it runs: read `docs/audit-2026-11-12/git-prep/verify/python-exclusions.json` (the modules the Python gate skips) before you work out a new number. A new third-party action also needs `ci/workflow-policy.json` updated (owner review).

## Do not load

- `docs/audit-2026-11-12/`: the audit and gate scripts the workflow calls; large and rarely needed. The one file to open is `docs/audit-2026-11-12/git-prep/verify/python-exclusions.json`.
- `ci/inherited-protected.sha256` contents: a hash list, nothing to read.
- Environment files (see `AGENTS.md`).

## Commands

From the repo root:

- `python scripts/ci/check_repo_policy.py` (tracked tree has no data, build output or oversized files)
- `python scripts/ci/check_workflows.py .github/workflows` (needs PyYAML)
- `python -m pytest tests/test_ci_repo_policy.py tests/test_ci_checkout_identity.py -q`
- `python scripts/check_all.py` (all local gates before a push)
