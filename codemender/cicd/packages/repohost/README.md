# `repohost` Package (Repository Hosting & CI CLIs)

## Overview

`packages/repohost` implements the repository hosting integrations and CI/CD
control-plane entrypoints that connect pull/merge requests to sandboxed
`cm-runner` execution:

- **`repohost.github` (`cm-github` console script):** Orchestrates GitHub
  Actions pull request pre-flight checks (`cm-github --preflight`), diff scans,
  sticky PR summary comment updates, inline ```` ```suggestion ```` vs. unified
  diff patch comment routing
  ([ADR-0004](../../docs/adr/ADR-0004.md)),
  and on-demand `@codemender verify` review comment workflows
  ([GitHub Component Specification](../../docs/openspec/specs/tech/components/github/spec.md)).
- **`repohost.base`, `repohost.models`, `repohost.testing` (`RepoHost`, `InMemoryRepoHost`):**
  Defines the [RepoHost Component Specification](../../docs/openspec/specs/tech/components/repohost/spec.md)
  and [CodeMender Runner System Design](../../docs/openspec/specs/tech/systems/codemender-runner/design.md)
  `RepoHost` abstraction boundary, domain models (`ChangeContext`, `SuggestedEdit`,
  `SecurityGate`), and hermetic test fake, keeping VCS credentials (`GITHUB_TOKEN`,
  `CODEMENDER_GITLAB_TOKEN`, PR/MR comments, and workflow artifacts) out of
  `packages/launcher` containers.
- **`repohost.gitlab` (`cm-gitlab` console script):** Runs GitLab CI merge
  request diff scans on Cloud Run Jobs, posts sticky MR summary notes, and
  delivers inline suggestions or unified diff patch comments
  ([GitLab Component Specification](../../docs/openspec/specs/tech/components/gitlab/spec.md)).

## Platform Setup Guides

- [GitHub Actions Setup & Usage Guide](../../.github/SETUP.md)
- [GitLab CI Setup & Usage Guide](../../docs/user-guides/gitlab-setup.md)

## Development & Testing

```bash
# Run the full test suite via Makefile (sets PYTHONPATH automatically):
make test

# Or after a one-time editable install in your virtualenv:
pip install -e ./packages/codemender -e ./packages/launcher -e "./packages/repohost[github,gitlab]" pytest setuptools
pytest packages/repohost
```

## Specifications & Architecture Decisions

- [RepoHost Component Specification](../../docs/openspec/specs/tech/components/repohost/spec.md)
  — Host-neutral CI workflow orchestration, `RepoHost` adapter contract, and two-tier `verify` SARIF hydration.
- [GitHub Component Specification](../../docs/openspec/specs/tech/components/github/spec.md)
  — GitHub Actions distribution models, split composite actions, `cm-github`, `GitHubRepoHost`, and `GitHubActionsArtifactStore`.
- [GitLab Component Specification](../../docs/openspec/specs/tech/components/gitlab/spec.md)
  — GitLab CI Cloud Run merge request scanning, remediation, verification, and `GitLabRepoHost`.
- [ADR-0004: Pull Request Remediation Routing and Security Quality
  Gate](../../docs/adr/ADR-0004.md)
  — Pull request remediation routing and security gate.
- [CodeMender Runner System
  Design](../../docs/openspec/specs/tech/systems/codemender-runner/design.md)
  — Abstraction layers, dependency injection seams, and per-host CLI wiring.
