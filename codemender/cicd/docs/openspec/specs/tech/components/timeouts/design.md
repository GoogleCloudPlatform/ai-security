<!--
sdd_spec_id: docs/openspec/specs/tech/components/timeouts/spec.md
sdd_level: COMPONENT
sdd_implements:
  - docs/openspec/specs/tech/systems/codemender-runner/spec.md
  - docs/openspec/specs/tech/systems/distributed-execution-and-transit/spec.md
  - docs/openspec/specs/tech/systems/security-and-trust-zones/spec.md
sdd_extends: NONE
-->

# Design: Layered Execution Timeout Budgets & Package-Scoped Derivation

## Context

`codemender-runner` executes `cm` across three nested timeout layers:

1. **Layer 1 — Inner `cm` CLI subprocesses (`packages/codemender`):** `CmAdapter`
   spawns `cm` subcommands (`--version`, `init`, `report`, `find --diff`, `fix`,
   `verify`) inside the sandbox and captures timeout termination into structured
   results so each `cm-runner` command satisfies
   [ADR-0002](../../../../../adr/ADR-0002.md).
2. **Layer 2 — Outer per-task container execution (`packages/launcher`):**
   Sandbox launchers wrap each `cm-runner` container invocation, adding overhead
   for repository snapshot unpacking, finding import, working-tree reset, and
   `ArtifactCache` upload.
3. **Layer 3 — Sandbox job and CI workflow ceilings
   (`packages/launcher`, `packages/repohost`, `terraform/`, `.github/`):**
   Sandbox launcher job ceilings, Cloud Run Job `runner_timeout` defaults, and
   CI workflow `timeout-minutes` bound overall orchestration.

Previously, independent literals across Python, Terraform, and GitHub Actions
caused duplicate timeout definitions, cross-module private constant imports, and
zero-margin or inverted Layer 2 defaults where container timeouts did not leave
headroom above inner `cm` budgets or below outer job ceilings.

### Scope & Non-Goals
- **Local I/O, HTTP Socket Guards & PR Comment Lock TTLs Out of Scope:** Fast
  local Git helper timeouts (`codemender.vcs`), GitHub REST API request timeouts
  (`repohost.github`), and PR review-comment stale-lock markers
  ([GitHub](../github/spec.md)) are not execution timeout layers and remain
  owned by their respective components.
- **GitLab OIDC-Bounded Job Deadlines ([GitLab](../gitlab/spec.md)):**
  GitLab CI binds OIDC token lifetime to the job `timeout:` and enforces dynamic
  compute and publishing cutoffs, clamping `packages/launcher`'s Layer 2 task
  ceilings to the remaining compute deadline.

Governed by [Timeouts Specification](spec.md),
[ADR-0001](../../../../../adr/ADR-0001.md),
[ADR-0002](../../../../../adr/ADR-0002.md),
[ADR-0005](../../../../../adr/ADR-0005.md),
[CodeMender Runner System Design](../../systems/codemender-runner/design.md),
[Distributed Execution and Transit System Design](../../systems/distributed-execution-and-transit/design.md), and
[Security and Trust Zones System Design](../../systems/security-and-trust-zones/design.md).

---

## Decisions

### Decision 1: Package-Scoped Timeout Ownership Along the Dependency DAG {#decision-1}

**Implements:** [REQ-0001](spec.md#req-0001), [REQ-0002](spec.md#req-0002), [REQ-0003](spec.md#req-0003)

- **Choice:** Split timeout ownership along the one-way package DAG
  (`repohost -> launcher -> codemender`) so each timeout lives in the package
  that enforces or consumes it:
  1. **`packages/codemender` ([`codemender.timeouts`](../../../../../../packages/codemender/src/codemender/timeouts.py)):**
     Owns Layer 1 inner `cm` CLI subcommand budgets and defines zero container,
     Cloud Run, or CI workflow concepts.
  2. **`packages/launcher` ([`launcher.timeouts`](../../../../../../packages/launcher/src/launcher/timeouts.py) & `Launcher` / `LauncherConfig`):**
     Imports Layer 1 budgets from `codemender.timeouts`, derives per-command
     Layer 2 container ceilings (`Layer 1 + container overhead buffer`) and the
     Layer 3 sandbox job ceiling (`max(Layer 2) + job overhead buffer`), and
     resolves task timeouts in 3-tier order (`explicit per-call override >
     launcher-level configured override > derived per-command default`, falling
     back to the Layer 3 job ceiling for non-task dispatches).
  3. **`packages/repohost` ([`repohost.github.gha_runner`](../../../../../../packages/repohost/src/repohost/github/gha_runner.py)):**
     Imports sandbox ceilings from `launcher.timeouts` to derive the GitHub
     Actions workflow ceiling without leaking CI-host concepts into
     `packages/launcher`.
- **Alternatives Considered:**
  - *Defining all three layers in `packages/codemender`:* Rejected because
    placing container, Cloud Run Job, and CI workflow ceilings inside
    `packages/codemender` leaks host orchestration concerns into the standalone
    sandbox package ([ADR-0005](../../../../../adr/ADR-0005.md)).
  - *Storing CLI subprocess timeouts in `OrchestratorConfig`
    ([`codemender/runner/config.py`](../../../../../../packages/codemender/src/codemender/runner/config.py)):*
    Rejected because `OrchestratorConfig` lives inside the higher-level
    `codemender.runner` subpackage to manage `~/.codemender/config.yaml`
    baseline configuration, whereas lower-level `CmAdapter` (`codemender.cm`) and downstream
    `packages/launcher` need static subprocess budgets without inverting
    `codemender.cm -> codemender.runner` internal layering.
  - *Using a single uniform container timeout across all commands:* Rejected
    because `find-diff` and `fix`/`verify` have different Layer 1 budgets; a
    single default either collapses `Layer 2 == Layer 3` or starves longer
    subcommands unless callers pass manual overrides on every call.
- **Why:** Each package owns only its own execution layer, explicit caller and
  `LauncherConfig` overrides continue to work unchanged, and tuning any upstream
  budget automatically recalculates downstream Python ceilings.

### Decision 2: Boundary Sizing Constraints {#decision-2}

**Implements:** [REQ-0001](spec.md#req-0001), [REQ-0003](spec.md#req-0003)

- **Choice:** Size the Layer 1 `find-diff` budget above `cm find --diff`'s
  per-file session timeout (`--diff-job-timeout`) and keep the derived Layer 3
  workflow ceiling within the Google Cloud Workload Identity Federation token
  lifetime.
- **Why:** Setting Layer 1 `find-diff` below `cm`'s per-file timeout aborts
  multi-file differential scans before `cm` can finish or cancel remote LROs
  ([Find-Diff Design](../find-diff/design.md)), whereas exceeding the WIF
  impersonation token lifetime causes cloud API calls to fail mid-run
  ([Security and Trust Zones System Design](../../systems/security-and-trust-zones/design.md)).
  Incremental fix streaming ([RepoHost REQ-0003](../repohost/spec.md#req-0003))
  posts each completed suggestion as soon as its container finishes, so runs
  reaching the workflow ceiling terminate cleanly on `SIGTERM` without losing
  completed work.

### Decision 3: Hermetic Manifest Parity Tests Instead of Code Generation {#decision-3}

**Implements:** [REQ-0002](spec.md#req-0002), [REQ-0003](spec.md#req-0003)

- **Choice:** Keep `terraform/` and `.github/` timeout defaults in static,
  human-readable manifests and verify that they match the Python-derived Layer 3
  ceilings via hermetic `pytest` suites
  ([`codemender/test_timeouts.py`](../../../../../../packages/codemender/src/codemender/test_timeouts.py),
  [`launcher/test_timeouts.py`](../../../../../../packages/launcher/src/launcher/test_timeouts.py),
  [`test_timeouts_parity.py`](../../../../../../packages/repohost/src/repohost/github/test_timeouts_parity.py))
  and `terraform test` checks (leaving customer copy-paste setup examples free
  of internal `# Governing:` comments).
- **Alternatives Considered:**
  - *Generating `terraform/` variables and `.github/workflows/` files from
    Python:* Introduces a build/templating step for root files that operators
    inspect and fork directly ([GitHub](../github/spec.md),
    [Terraform](../terraform/spec.md),
    [ADR-0005](../../../../../adr/ADR-0005.md)).
- **Why:** Static infrastructure and workflow manifests remain directly readable
  and forkable, while `make test` deterministically fails any change where
  Python, Terraform, and GitHub Actions timeout ceilings diverge.

---

## Architecture

```mermaid
flowchart BT
    subgraph PKG_CM["packages/codemender (codemender.timeouts)"]
        L1["Layer 1: cm CLI subcommand budgets"]
    end

    subgraph PKG_LAUNCHER["packages/launcher (launcher.timeouts & Launcher)"]
        L2["Layer 2: per-command container ceilings"]
        DISP["Launcher 3-tier timeout dispatch"]
        L3["Layer 3: sandbox job ceiling"]
    end

    subgraph PKG_HOST["packages/repohost + Static Infra/CI Manifests"]
        WF["Layer 3: GitHub Actions workflow ceiling"]
        STATIC["terraform/ runner_timeout & .github/ timeout-minutes"]
    end

    L1 -->|"+ container buffer"| L2
    L2 --> DISP
    L2 -->|"max + job buffer"| L3
    DISP --> PKG_HOST
    L3 --> WF
    L3 & WF -.->|"hermetic parity tests (#req-0003)"| STATIC
```
