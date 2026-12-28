<!--
sdd_spec_id: docs/openspec/specs/tech/components/github/spec.md
sdd_level: COMPONENT
sdd_implements:
  - docs/openspec/specs/tech/systems/codemender-runner/spec.md
  - docs/openspec/specs/tech/systems/security-and-trust-zones/spec.md
sdd_extends: docs/openspec/specs/tech/components/repohost/spec.md
-->

# Design: GitHub Distribution, Composite Actions, `GitHubRepoHost` & `GitHubActionsArtifactStore`

## Context

`codemender-runner` lives under `codemender/cicd/` in the `GoogleCloudPlatform/ai-security` monorepo and is structured as a single shared workspace ([ADR-0005](../../../../../adr/ADR-0005.md)) containing:
- Independently installable PEP 621 Python workspace packages under `packages/{artifactstore,codemender,launcher,repohost}`
- Root GitHub Actions workflows (`.github/workflows/*`) and composite actions (`codemender/cicd/.github/actions/*`)
- Root Terraform infrastructure automation (`terraform/` and `terraform/modules/{wif,github,gcp}`, governed by [Terraform](../terraform/spec.md))

This design details how `GoogleCloudPlatform/ai-security` supports Self-Testing, Organization-Wide Policy Enforcement (via GitHub Organization Repository Rulesets and Public Cross-Org Action Reuse), Personal Account / Single-Repository Adoption (`workflow_call` and direct composite action `uses:`), pure-YAML split composite actions, `GitHubRepoHost` REST adaptation, and `GitHubActionsArtifactStore` lookup directly from the canonical repository layout without copying files into target repositories.

Governed by the [GitHub Component Specification](spec.md), [RepoHost Component Specification](../repohost/spec.md), [Launcher Component Specification](../launcher/spec.md), [Timeouts Component Specification](../timeouts/spec.md), [Terraform](../terraform/spec.md), [ADR-0002](../../../../../adr/ADR-0002.md), [ADR-0003](../../../../../adr/ADR-0003.md), [ADR-0004](../../../../../adr/ADR-0004.md), [ADR-0005](../../../../../adr/ADR-0005.md), and the [CodeMender Runner System Design](../../systems/codemender-runner/design.md) ([Security and Trust Zones](../../systems/security-and-trust-zones/design.md)).

---

## Goals / Non-Goals

### Goals
- Support **four GitHub consumption patterns** from a single repository layout:
  1. **Self-Testing (`pull_request` on `GoogleCloudPlatform/ai-security`):** Test PR branch changes to `packages/{codemender,launcher,repohost}` and `codemender/cicd/.github/actions/*` live on every PR.
  2. **Organization Fork + GitHub Organization Repository Rulesets:** Allow an organization to fork `GoogleCloudPlatform/ai-security` into `<org>/ai-security` and enforce customer-facing workflows in `.github/workflows/*` across selected repositories in `<org>` via an Organization Repository Ruleset (*"Require workflows to pass before merging"*) with zero workflow files added to downstream repositories for `pull_request` scans (`find-diff`) and automatic inline fix suggestions (`fix`).
  3. **Public Cross-Org Consumption (`Org A -> Org B`), Version Pinning & Fork Ownership Configuration:** Allow `<org-B>` to consume public composite actions (`codemender/cicd/.github/actions/*`) from `<org-A>/ai-security` with zero edits (or pinned to a release tag/SHA), while providing a lightweight helper (`./scripts/set-fork-owner.sh <org-B>` / `make init-fork`) for private/internal forks or organizations that want fork-isolated action and package updates.
  4. **Personal Account, Single-Repository & Comment-Triggered Adoption (Copy-able Scan Workflow, `workflow_call` & Direct Action `uses:`):** Allow personal user repositories (where Organization Rulesets are unavailable), individual team repositories, or repositories requiring PR-comment-triggered verification (`@codemender verify` on `pull_request_review_comment` / `issue_comment`, which GitHub Organization Rulesets do not trigger) to copy `.github/workflows/codemender-cicd-scan.yml` into their own repository, call workflows in `.github/workflows/*` via `workflow_call` (`secrets: inherit`), or invoke composite actions in `codemender/cicd/.github/actions/*` directly in a thin caller workflow step without copying `codemender/cicd/.github/actions/*` or `packages/`.
- Keep `.github/workflows/` limited to copy-able consumer examples; the toolkit's own CI lives only in the monorepo's top-level `.github/workflows/`.
- Ensure composite actions in `codemender/cicd/.github/actions/*` automatically locate `packages/{codemender,launcher,repohost}` whether invoked on `GoogleCloudPlatform/ai-security` itself (where `packages/` is present in the checked-out workspace) or on an external target repository (where `packages/` is absent from the target repository workspace).
- Require an explicit operator-built `runner_image` in `codemender/cicd/.github/actions/codemender-local` and fail fast with step-by-step build and push instructions when missing or unpullable.

### Non-Goals
- Mutating tracked `.github/workflows/*` files via Terraform `github_repository_file` resources.

---

## Architecture & Deployment Topology

```mermaid
flowchart TD
    subgraph Upstream["Public Upstream / Org A (e.g., GoogleCloudPlatform/ai-security)"]
        W_A[".github/workflows/codemender-cicd-*.yml<br/>on: [pull_request, workflow_call]"]
        A_A["codemender/cicd/.github/actions/*"]
        P_A["codemender/cicd/packages/{artifactstore,codemender,launcher,repohost}"]
    end

    subgraph Model1["Model 1: Self-Testing (PR on GoogleCloudPlatform/ai-security)"]
        PR1["PR opened on GoogleCloudPlatform/ai-security"] --> W_A
        W_A -->|"Installs packages/ from checked-out workspace"| P_A
    end

    subgraph Model2["Model 2: Org B Fork + Org Repository Rulesets"]
        ForkB["<org-b>/ai-security (Fork)"]
        Ruleset["Org B Repository Ruleset:<br/>Require workflows to pass before merging"]
        AppRepo["<org-b>/app-repo (Target Repo)"]
        AppRepo -->|"PR triggers Ruleset"| Ruleset
        Ruleset -->|"Executes .github/workflows/*"| ForkB
        ForkB -->|"Model 2a (Public Org A): uses <org-a>/ai-security/codemender/cicd/.github/actions/*@<ref><br/>Model 2b (after set-fork-owner.sh): uses <org-b>/ai-security/codemender/cicd/.github/actions/*"| A_A
        A_A -->|"Installs packages/ from action repository tree"| P_A
    end

    subgraph Model3["Model 3: Personal / Single-Repo & Comment-Triggered Adoption"]
        Caller["Workflow in target repo (.github/workflows/codemender.yml)"]
        Caller -->|"Option A: copy .github/workflows/codemender-cicd-scan.yml<br/>Option B: uses <owner>/ai-security/.github/workflows/*@<ref> (workflow_call)<br/>Option C: uses <owner>/ai-security/codemender/cicd/.github/actions/*@<ref>"| A_A
    end
```

### 1.1 Deployment Model Comparison Matrix

| Deployment Model | Where `.github/workflows/*` Lives | How Target Repos Trigger CodeMender | Supported Event Scope | Where `codemender/cicd/.github/actions/*` & `packages/` Are Loaded From | Package Resolution Source |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **1. Self-Testing** (`GoogleCloudPlatform/ai-security`) | `.github/workflows/*` in `ai-security` | Native `on: pull_request` on `ai-security` | All events defined in `.github/workflows/*` | Action definition from `./codemender/cicd/.github/actions/*` or `<owner>/<repo>@main`; Python packages from PR checkout | Checked-out workspace (`${GITHUB_WORKSPACE}/codemender/cicd/packages`, testing PR code changes live) |
| **2a. Org Fork + Org Ruleset (Public Cross-Org `Org A -> Org B`)** | `.github/workflows/*` in `<org-B>/ai-security` | GitHub Org Repository Ruleset in `Org B` (*Require workflows to pass*) — **0 files in target repos** | `pull_request` / `push` / `merge_group` (**`find-diff` & `fix`**; does **not** trigger on PR comments for **`@codemender verify`**) | `<org-A>/ai-security/codemender/cicd/.github/actions/*@main` (live upstream `@main`, or pinned `@<tag/sha>`) | Action repository tree (`${ACTION_PATH}/../../../packages`) |
| **2b. Org Fork + Org Ruleset (Fork-Isolated or Private Fork in `Org B`)** | `.github/workflows/*` in `<org-B>/ai-security` (after `./scripts/set-fork-owner.sh <org-B>`) | GitHub Org Repository Ruleset in `Org B` (*Require workflows to pass*) — **0 files in target repos** | `pull_request` / `push` / `merge_group` (**`find-diff` & `fix`**; does **not** trigger on PR comments for **`@codemender verify`**) | `<org-B>/ai-security/codemender/cicd/.github/actions/*@main` (isolated to `Org B`'s fork; requires Org Actions sharing if private/internal) | Action repository tree (`${ACTION_PATH}/../../../packages`) |
| **3. Per-Repository Workflow (Copy Scan Example, `workflow_call`, or Direct Action `uses:`)** | Copied scan workflow or thin caller workflow in target repo (`.github/workflows/codemender.yml`) | Copy `.github/workflows/codemender-cicd-scan.yml`, `uses: <owner>/ai-security/.github/workflows/*@<ref>` (`workflow_call`), **or** direct step `uses: <owner>/ai-security/codemender/cicd/.github/actions/*@<ref>` | `pull_request` (**`find-diff` & `fix`**) **and** `pull_request_review_comment` / `issue_comment` (**`@codemender verify`**) | `<owner>/ai-security/codemender/cicd/.github/actions/*@<ref>` (centralized; never copied into target repo) | Action repository tree (`${ACTION_PATH}/../../../packages`) |

### 1.2 Model 2: Organization Fork + Repository Rulesets (Event Scope & Upstream `@main` Trade-Offs)

1. **Organization Repository Ruleset Event Scope (`pull_request` Scanning & Fixes vs. PR-Comment `@codemender verify`):**
   - GitHub Organization Repository Rulesets (*"Require workflows to pass before merging"*) only trigger required workflows on branch and merge-gate events (`pull_request`, `push`, `merge_group`).
   - **What works with zero workflow files in target repositories:** Both **`find-diff` PR scanning** and **automatic `fix` generation (posting inline PR review suggestions/comments and sticky summary comments)** execute during the `pull_request` (`opened`, `synchronize`, `reopened`) event and authenticate using the workflow's `GITHUB_TOKEN` (`pull-requests: write`). Therefore, `find-diff` and `fix` work out of the box with **zero files** added to target repositories under Model 2.
   - **What cannot be triggered by an Organization Repository Ruleset alone:** On-demand verification triggered by replying to a PR comment (**`@codemender verify`**) relies on `pull_request_review_comment` / `issue_comment` events, which GitHub Organization Repository Rulesets ignore. If an organization wants PR-comment-triggered verification (`@codemender verify`), target repositories must either include a thin caller workflow file in `.github/workflows/` (Model 3) that triggers on `pull_request_review_comment` (and/or `pull_request`) and delegates to the central composite action (`uses: <owner>/ai-security/codemender/cicd/.github/actions/codemender@<ref>`) or reusable workflow (`workflow_call`), or use an organization-level GitHub App / webhook to dispatch workflow runs. Even when a thin caller workflow is present in the target repository for comment triggers, `codemender/cicd/.github/actions/*` and `packages/{codemender,launcher,repohost}` remain centralized in `GoogleCloudPlatform/ai-security` and are never copied into target repositories.
2. **Model 2a Live `@main` Action Reference vs. Version Pinning / Model 2b Fork Isolation:**
   - Under **Model 2a**, if `Org B` forks `<org-A>/ai-security` without editing `.github/workflows/*`, the workflow retains `uses: <org-A>/ai-security/codemender/cicd/.github/actions/codemender@main`. Because GitHub resolves `@main` against the upstream `<org-A>` repository live on every workflow run, any breaking change merged to `<org-A>`'s `main` branch immediately affects `Org B`'s runs even if `Org B` has never synced its fork of `.github/workflows/*`.
   - Organizations that require change isolation and explicit version control over composite action and Python package updates should either:
     1. Pin the action reference to a specific release tag or commit SHA (e.g., `uses: <org-A>/ai-security/codemender/cicd/.github/actions/codemender@v1.0.0`), or
     2. Use **Model 2b** by running `./scripts/set-fork-owner.sh <org-B>` (or `make init-fork`) so `.github/workflows/*` points to `<org-B>/ai-security/codemender/cicd/.github/actions/codemender@main`, which only updates when `Org B` explicitly syncs its fork.

### 1.3 Model 3: Per-Repository Workflows (Copy-able Scan Example, `workflow_call` & Direct Action `uses:`)

- Used in three scenarios:
  1. **Personal GitHub accounts**, where GitHub Organization Repository Rulesets are unavailable.
  2. **Single-repository adoption**, where a team wants to adopt CodeMender in an individual repository without org-wide rulesets.
  3. **PR-comment-triggered workflows (`@codemender verify`)**, where a target repository needs `on: pull_request_review_comment` / `issue_comment` triggers that GitHub Organization Repository Rulesets do not fire.
- In all three cases, the target repository only contains one workflow file: either a copy of `.github/workflows/codemender-cicd-scan.yml` (with its `TODO` markers updated) or a thin `.github/workflows/codemender.yml` caller file; the composite actions (`codemender/cicd/.github/actions/*`) and Python workspace packages (`packages/{codemender,launcher,repohost}`) are resolved directly from `<owner>/ai-security`.

---

## Core Design Decisions

### Decision 1: Direct Repository Forking, Organization Rulesets, and `workflow_call` {#decision-1}

**Implements:** [REQ-0002](spec.md#req-0002)

- **Choice:** Distribute `GoogleCloudPlatform/ai-security` directly via GitHub repository forking, Organization Repository Rulesets, `workflow_call` reusable workflows, and cross-repository composite actions in `codemender/cicd/.github/actions/*`.
- **Alternatives Considered:**
  - *Copying `.github/` files and rewriting `packages/` paths into downstream repositories:* Requires running sync utilities on every release, creates divergent directory structures between the source monorepo and customer repositories, and duplicates maintenance across target repositories.
- **Rationale:**
  - In [ADR-0005](../../../../../adr/ADR-0005.md), `.github/` and `packages/{artifactstore,codemender,launcher,repohost}` live at root paths with co-located `test_*.py` excluded from package builds (`[tool.setuptools.packages.find] exclude`) and container images (`.dockerignore`).
  - When a workflow in any repository executes `uses: <owner>/ai-security/codemender/cicd/.github/actions/<action>@<ref>`, the composite action has direct access to `packages/{codemender,launcher,repohost}` in its own repository tree without requiring `packages/` to exist in the target repository.

### Decision 2: Explicit Cross-Repo Action References (`uses: <owner>/ai-security/codemender/cicd/.github/actions/*`) Over Relative `./codemender/cicd/.github/actions/*` in `.github/workflows/*` {#decision-2}

**Implements:** [REQ-0002](spec.md#req-0002)

- **Choice:** Reference composite actions in customer-facing `.github/workflows/*` via full `<owner>/ai-security/codemender/cicd/.github/actions/<action>@main` coordinates rather than workspace-relative `./codemender/cicd/.github/actions/<action>`.
- **Alternatives Considered:**
  - *Workspace-relative path (`uses: ./codemender/cicd/.github/actions/<action>`):* Works only when `codemender/cicd/.github/actions/<action>` exists inside the repository checked out into `$GITHUB_WORKSPACE`.
- **Rationale:**
  1. **Why Relative `./codemender/cicd/.github/actions/*` Fails Under Organization Rulesets & `workflow_call`:**
     - When an Organization Repository Ruleset (or `workflow_call`) triggers a workflow in `.github/workflows/*` on a downstream application repository (`<org>/app-repo`), `actions/checkout` checks out `<org>/app-repo` into `$GITHUB_WORKSPACE`.
     - If the workflow subsequently runs `uses: ./codemender/cicd/.github/actions/<action>`, the runner looks for `codemender/cicd/.github/actions/<action>/action.yml` inside `<org>/app-repo`—which does not exist—and fails before the action can start.
     - Moreover, GitHub's Organization Repository Ruleset parser rejects required workflows that reference relative local actions unless checked out from the workflow repository.
  2. **Public Cross-Org Consumption (`Org A -> Org B`) & Version Isolation Options:**
     - When `Org A`'s repository (`<org-A>/ai-security`) is **Public**, GitHub allows workflows running in `Org B` (or personal accounts) to execute `uses: <org-A>/ai-security/codemender/cicd/.github/actions/<action>@<ref>` directly.
     - Keep in mind that if `<ref>` is left as `@main` pointing at `<org-A>/ai-security`, GitHub resolves `<org-A>`'s `main` branch live on every run. To isolate `Org B` from unreviewed upstream changes on `<org-A>`'s `main`, `Org B` should either pin `@<ref>` to a release tag/commit SHA or run `./scripts/set-fork-owner.sh <org-B>` (`make init-fork`, Model 2b) so `.github/workflows/*` resolves actions and `packages/` from `<org-B>/ai-security` (which only updates when `Org B` syncs its fork).
  3. **Copy-able Consumer Example:** `.github/workflows/codemender-cicd-scan.yml` applies the same rule so it works when copied into a consumer repository: it references `GoogleCloudPlatform/ai-security/codemender/cicd/.github/actions/<action>@main` (with a `TODO` to pin a release tag or commit SHA), omits monorepo self-testing steps, `workflow_call`, and internal `# Governing:` comments, marks consumer-editable fields with `TODO` comments, and defaults the commented local-mode `runner_image` to `${{ vars.CODEMENDER_RUNNER_IMAGE || format('ghcr.io/{0}/codemender-runner:latest', github.repository) }}`. The monorepo's top-level `codemender-cicd-scan.yml` remains its own self-testing workflow (`uses: ./codemender/cicd/.github/actions/codemender`).

### Decision 3: Dual-Mode Package Resolution (Checked-Out Workspace vs. Action Repository Tree) {#decision-3}

**Implements:** [REQ-0001](spec.md#req-0001)

- **Choice:** In `codemender/cicd/.github/actions/*`, check whether `packages/repohost` exists in `${GITHUB_WORKSPACE}` first and fall back to `${ACTION_PATH}/../../../packages`:
  ```bash
  set -euo pipefail
  if [[ -d "${GITHUB_WORKSPACE}/packages/repohost" ]]; then
    PKG_DIR="${GITHUB_WORKSPACE}/packages"
  else
    PKG_DIR="$(cd "${ACTION_PATH}/../../../packages" && pwd)"
  fi
  ```
- **Alternatives Considered:**
  - *Always installing from `${ACTION_PATH}/../../../packages`:* Because `.github/workflows/*` references `uses: <owner>/ai-security/codemender/cicd/.github/actions/<action>@main`, `${ACTION_PATH}` points to the `@main` snapshot of the action repository. If a pull request on `GoogleCloudPlatform/ai-security` modifies Python code under `packages/`, installing from `${ACTION_PATH}/../../../packages` would test `main`'s Python code instead of the PR branch's changes.
- **Rationale:**
  - Checking `[[ -d "${GITHUB_WORKSPACE}/packages/repohost" ]]` first guarantees that **Model 1 (Self-Testing PRs on `GoogleCloudPlatform/ai-security`)** always installs `packages/{codemender,launcher,repohost}` from the PR's checked-out workspace, while **Models 2 & 3 (External Target Repositories)**—which do not have `packages/` in their workspace—install from `${ACTION_PATH}/../../../packages`.

### Decision 4: `scripts/set-fork-owner.sh` (`make init-fork`) for Fork Isolation & Private Forks vs. Rejecting Terraform `github_repository_file` {#decision-4}

**Implements:** [REQ-0004](spec.md#req-0004)

- **Choice:** Provide a standalone helper script `scripts/set-fork-owner.sh` (and `make init-fork`) for re-pointing `.github/workflows/*` action references to a fork (`<org>/ai-security`), and do not mutate tracked `.github/workflows/*` files via Terraform `github_repository_file`.
- **Alternatives Considered:**
  - *Using Terraform's `github_repository_file` resource (`overwrite_on_create = true`) in `terraform/modules/wif/github.tf` to rewrite `.github/workflows/*` during `terraform apply`:* Rejected for three reasons:
    1. **Fails on Protected Branches:** Enterprise organizations typically protect `main` with branch protection rules or Repository Rulesets requiring pull request reviews or status checks, causing direct API commits from `github_repository_file` to fail with `403`/`422`.
    2. **Requires Privileged `workflow` Token Scope:** GitHub rejects commits touching `.github/workflows/*` unless the token/App explicitly holds the `workflow` permission scope, expanding the blast radius of the Terraform management token.
    3. **Tracked Git State Drift & Fork Sync Conflicts:** Mutating a Git-tracked file via the GitHub Contents API behind local Git's back leaves the operator's local clone out of sync and causes merge conflicts when syncing the fork with upstream.
- **Rationale:**
  - Running `./scripts/set-fork-owner.sh <org>` (or `make init-fork`) in a fork clone updates `.github/workflows/*` to reference `<org>/ai-security/codemender/cicd/.github/actions/*`. This serves both **private/internal forks** (which must also enable *Settings $\rightarrow$ Actions $\rightarrow$ General $\rightarrow$ Access $\rightarrow$ Accessible from repositories in the `<org>` organization*) and **public forks that want version isolation** from live upstream `@main` changes. The helper is explicit, works cleanly with branch protection PR workflows, and requires zero extra Terraform token privileges.

### Decision 5: Explicit `runner_image` Validation in Local Mode & `cm-github` Entrypoint Bridge {#decision-5}

**Implements:** [REQ-0003](spec.md#req-0003), [REQ-0005](spec.md#req-0005)

- **Choice:**
  1. Require callers of `codemender/cicd/.github/actions/codemender-local` to supply an explicit `runner_image` built from `docker/runner.Dockerfile` and pushed to their own registry. Keep `inputs.runner_image` as `required: false` (`default: ''`) in `action.yml` and validate it in a dedicated `Validate runner_image` step right after pre-flight (and defensively in `Pull cm-runner image`), failing fast with step-by-step build and push instructions when blank or when `docker pull` fails. Preserve lowercase normalization and `docker login ghcr.io` when the supplied URI targets `ghcr.io/*`.
  2. Expose `cm-github` under `[project.scripts]` in `packages/repohost/pyproject.toml`.
- **Rationale:**
  - Because this repository distributes source files only and does not publish prebuilt images to GHCR, falling back to `ghcr.io/<repo>:latest` would fail with an opaque pull error for every caller. Keeping `required: false` with a dedicated pre-WIF validation step ensures both omitted inputs and unset `${{ vars.CODEMENDER_RUNNER_IMAGE }}` variables trigger clear, actionable build-and-push instructions instead of GitHub's generic missing-input error or a wasted WIF/gVisor setup.
  - Exposing `cm-github` via `[project.scripts]` in `packages/repohost/pyproject.toml` bridges the installed `repohost` wheel directly to `PATH` so composite actions in `codemender/cicd/.github/actions/*` can invoke `cm-github` without hardcoding relative script paths.

### Decision 6: Split Pure-YAML Composite Actions, Safe Checkout & Zero-WIF `--preflight` Gate {#decision-6}

**Implements:** [REQ-0006](spec.md#req-0006), [REQ-0007](spec.md#req-0007)

- **Choice:** Maintain `codemender/cicd/.github/actions/codemender/action.yml` (`CODEMENDER_BACKEND=cloudrun`, installing `launcher[cloudrun]` with zero Docker/gVisor steps) and `codemender/cicd/.github/actions/codemender-local/action.yml` (`CODEMENDER_BACKEND=local`, base `launcher` + `.sha512`-verified `runsc`), binding all `run:`-step `${{ inputs.* }}` strictly via step `env:` blocks. Both the monorepo's top-level `codemender-cicd-scan.yml` and the copy-able consumer example `.github/workflows/codemender-cicd-scan.yml` run under `contents: read` + `persist-credentials: false`, separate scan cancellation (`cancel-in-progress: true` on `pull_request` and top-level `workflow_call`) from per-thread verify concurrency (`cancel-in-progress: false` keyed by `in_reply_to_id`), and execute `cm-github --preflight` (`repohost/github/gha_runner.py`) before WIF authentication or Docker setup to validate config/verify triggers, shallow-fetch a missing `base_sha`, and emit `should_run` and `verify_reply_id`. Workflow jobs enforce the derived Layer 3 workflow ceiling across `.github/workflows/codemender-cicd-scan.yml` and `codemender/cicd/.github/SETUP.md` ([Timeouts REQ-0003](../timeouts/spec.md#req-0003)), and `repohost.github` delegates task container timeouts via `launcher.timeouts` and `Launcher`'s per-command Layer 2 defaults ([Timeouts](../timeouts/spec.md)).

### Decision 7: `GitHubRepoHost` REST Fallback Ladder, Verify TTL Lock & `GitHubActionsArtifactStore` {#decision-7}

**Implements:** [REQ-0008](spec.md#req-0008), [REQ-0009](spec.md#req-0009)

- **Choice:** Implement `GitHubRepoHost` (`repohost/github/repo_host.py`) and `GitHubActionsArtifactStore` (`repohost/github/store.py`) wired through the `gha_runner.py` composition root (`Workflow` + `ArtifactCache`) against GitHub REST `2022-11-28`:
  - Upsert `<!-- codemender-summary -->` via Issues comments and expose existing bot-authored PR comments via `list_existing_comments()` so `Workflow.run_find()` deduplicates active findings across pushes.
  - Post single-file, single-hunk, fence-safe candidate-diff suggestions outside `.github/` via `POST /repos/{repo}/pulls/{pr}/comments` (` ```suggestion `), downgrading non-committable patches to a line-anchored collapsible `<details>` patch comment when an in-diff target line exists, falling back on HTTP `422` (or omitted line) to `subject_type: "file"` (`65,536`-char line-boundary fence-safe cap) and on a further HTTP `422` to `{server_url}/{repo}/actions/runs/{run_id}#artifacts`.
  - Gate verify on non-fork `OWNER`/`MEMBER`/`COLLABORATOR` comments matching `@codemender[ \t]+verify` outside code fences/spans via `Workflow.run_preflight()`, enforce `MAX_CONCURRENT_VERIFIES = 4` and `VERIFY_LOCK_TTL_SECONDS = 2700` (`45m`), react `eyes`, pass `verify_reply_id` into `Workflow.run_verify()` so execution skips duplicate in-progress acknowledgments and posts the verdict reply to the thread, cap `CodeMender / Security Gate` status descriptions at `140` chars, delimit multiline `$GITHUB_OUTPUT` values with `_EOF_<8-byte-hex>_`, and inspect `codemender-report-pr-<N>` zip artifacts strictly in memory (`findings/*.sarif` first, skipping entries `> 20 MiB` uncompressed, default `3`-day retention).
  - Upload `cm-logs` as a separate `codemender-logs-pr-{pr_number_or_run_id}` artifact (preserving `if: always() && steps.preflight.outputs.should_run == 'true'`, `if-no-files-found: ignore`, and `artifact_retention_days`, default `3`) instead of bundling logs into `codemender-report-pr-{pr_number_or_run_id}`. Keeping the report archive separate avoids loading up to `50 MiB` of uncompressed logs on `verify`, because `GitHubActionsArtifactStore` loads `codemender-report-pr-*` zips wholly into memory. Because `actions/upload-artifact` uploads `cm-logs` as a single directory, downloading and unzipping the artifact extracts the bundle contents (`summary.json` and `tasks/`) directly without a wrapping `cm-logs/` folder.

---

## Risks and Mitigations

| Risk | Severity | Mitigation |
| :--- | :--- | :--- |
| **Upstream `@main` breaking changes affect Model 2a forks that keep `<org-A>/ai-security/codemender/cicd/.github/actions/*@main`** | Medium | Document that `@main` resolves live against `<org-A>` on every run; operators wanting version isolation should run `./scripts/set-fork-owner.sh <org-B>` (`make init-fork`, Model 2b) so actions resolve from `<org-B>`'s fork, or pin `@<ref>` to a release tag/commit SHA. |
| **Organization Repository Rulesets do not trigger on `pull_request_review_comment` / `issue_comment` (`@codemender verify`)** | Medium | Document that Organization Rulesets cover `pull_request` scans (`find-diff`) and automatic inline fix comments (`fix`) with zero files in target repos, whereas PR-comment-triggered verification (`@codemender verify`) requires a thin caller workflow in the target repo (Model 3) or an org-level GitHub App / webhook dispatcher. |
| **Private fork in `Org B` fails to load internal composite action across repos** | Medium | Document in `codemender/cicd/.github/SETUP.md` and `scripts/set-fork-owner.sh` output that private/internal forks must enable *Settings $\rightarrow$ Actions $\rightarrow$ General $\rightarrow$ Access $\rightarrow$ Accessible from repositories in the organization*. |
| **Unconfigured repositories in an org blocked when Org Ruleset is enabled org-wide** | High | Customer-facing workflows in `.github/workflows/*` run a pre-flight configuration check that verifies required cloud credentials, emitting a notice and exiting `0` when unconfigured. |
| **Mixed-case GitHub organization/user names rejected by `docker pull`** | Low | Normalize image references to lowercase prior to `docker login` and `docker pull`. |

---

## Testing & Verification Plan

1. **Dual-Mode Package Resolution:**
   - Verify that when `packages/` exists in the checked-out repository workspace, composite actions in `codemender/cicd/.github/actions/*` install from the workspace.
   - Verify that when `packages/` does not exist in the checked-out repository workspace, composite actions in `codemender/cicd/.github/actions/*` install from the action's repository tree.
2. **`scripts/set-fork-owner.sh` Verification:**
   - Verify `./scripts/set-fork-owner.sh acme-corp` updates `<owner>/codemender-runner/codemender/cicd/.github/actions/*` references in `.github/workflows/*` to `acme-corp/codemender-runner/codemender/cicd/.github/actions/*` and is idempotent on repeat runs.
   - Verify invalid owner names exit with a non-zero status code.
3. **End-to-End Deployment Models:**
   - **Model 1 (Self-Testing):** Trigger `.github/workflows/*` via `pull_request` on `GoogleCloudPlatform/ai-security`.
   - **Model 2 (Org Fork + Ruleset):** Trigger `.github/workflows/*` via an Organization Repository Ruleset on a downstream repository.
   - **Model 3 (`workflow_call` / Direct Action):** Trigger `.github/workflows/*` via `workflow_call` or `codemender/cicd/.github/actions/*` from a personal/single repository.
