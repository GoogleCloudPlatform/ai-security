# Proposal: Package-Scoped Timeout Budgets & Layered Execution Buffer Invariants

**Change ID:** `layered-timeout-invariants` \
**Status:** Implemented \
**Target Spec:** [Timeouts](../../specs/tech/components/timeouts/spec.md), [Find-Diff](../../specs/tech/components/find-diff/spec.md), [Fix](../../specs/tech/components/fix/spec.md), [Verify](../../specs/tech/components/verify/spec.md), [Launcher](../../specs/tech/components/launcher/spec.md), [GitHub](../../specs/tech/components/github/spec.md)

## Why

Execution timeouts in `codemender-runner` are currently scattered as independent or drifted literals across `packages/codemender`, `packages/launcher`, `packages/repohost`, `terraform/`, and `.github/`, causing duplicate report/default timeout constants across modules, cross-module private constant coupling (`verify.py` importing `fix._CM_REPORT_TIMEOUT_SEC`), and inverted or zero-margin Layer 2 defaults (`packages/launcher/src/launcher/base.py` defining `DEFAULT_FIND_TIMEOUT_SECONDS = 3600`, `DEFAULT_FIX_TIMEOUT_SECONDS = 1800`, and `DEFAULT_VERIFY_TIMEOUT_SECONDS = 1800` against `3000s` inner `fix`/`verify` and `3600s` Cloud Run Job ceilings). Formalizing a package-scoped timeout hierarchy enforces `Layer 1 < Layer 2 < Layer 3` overhead buffers while preserving [ADR-0005](../../../adr/ADR-0005.md) package boundaries so inner timeouts always flush diagnostics, reset working trees, and emit receipts before outer containers, Cloud Run Jobs, or CI workflows terminate execution.

---

## What Changes

- **Layer 1 Inner `cm` CLI Timeout Module (`packages/codemender/src/codemender/timeouts.py`)**: Consolidate all inner `cm` binary invocation budgets (`CM_VERSION_TIMEOUT_SEC = 30.0`, `CM_INIT_TIMEOUT_SEC = 60.0`, `CM_REPORT_TIMEOUT_SEC = 60.0`, `FIND_DIFF_TIMEOUT_SEC = 1800.0`, `FIX_TIMEOUT_SEC = 3000.0`, `VERIFY_TIMEOUT_SEC = 3000.0`) at the root of `packages/codemender` (kept separate from `codemender.runner.config.OrchestratorConfig`, which manages `~/.codemender/config.yaml` injection inside the higher-level `runner` subpackage), eliminating duplicate report timeout definitions and `fix._CM_REPORT_TIMEOUT_SEC` private imports while keeping `codemender` free of container, launcher, or CI workflow concepts ([ADR-0005](../../../adr/ADR-0005.md)).
- **Layer 2 Container & Layer 3 Sandbox Job Derived Budgets (`packages/launcher/src/launcher/timeouts.py`)**: Define only sandbox container and job execution budgets inside `packages/launcher` as explicit arithmetic derivations from `codemender.timeouts`:
  - **Layer 2 (Per-Task Container Ceilings):** `CONTAINER_OVERHEAD_BUFFER_SEC = 300` (`5m`), yielding `FIND_DIFF_CONTAINER_TIMEOUT_SECONDS = 2100` (`35m`), `FIX_CONTAINER_TIMEOUT_SECONDS = 3300` (`55m`), and `VERIFY_CONTAINER_TIMEOUT_SECONDS = 3300` (`55m`). `LauncherConfig` defaults (`DEFAULT_FIND_TIMEOUT_SECONDS`, `DEFAULT_FIX_TIMEOUT_SECONDS`, `DEFAULT_VERIFY_TIMEOUT_SECONDS` in `launcher.base`) derive directly from these Layer 2 constants, and `Launcher` resolves task timeouts using 3-tier precedence (`explicit per-call timeout_seconds > explicit LauncherConfig / constructor timeout_seconds override > default_container_timeout(command)`), preserving backward compatibility with caller/test overrides while enforcing `2100s` / `3300s` per-command defaults when unset.
  - **Layer 3 (Sandbox Job Ceiling):** `JOB_OVERHEAD_BUFFER_SEC = 300` (`5m`), yielding `SANDBOX_JOB_TIMEOUT_SECONDS = 3600` (`60m`) for `LocalDockerLauncher`, `CloudRunLauncher`, `CloudRunClient`, and Cloud Run Job `runner_timeout` defaults, keeping `packages/launcher` free of CI-host workflow concepts.
- **GitHub Actions Host Ceiling Alignment (`packages/repohost/src/repohost/github/gha_runner.py`)**: Replace standalone `FIX_TIMEOUT_SECONDS = 55 * 60` with `FIX_CONTAINER_TIMEOUT_SECONDS` / `Launcher` per-command dispatch from `launcher.timeouts`, and define `WORKFLOW_TIMEOUT_MINUTES = SANDBOX_JOB_TIMEOUT_SECONDS // 60` (`60`) inside `packages/repohost`.
- **Cross-Language Parity & Invariant Verification**: Introduce hermetic unit tests (anchored to `docs/openspec/specs/tech/components/timeouts/spec.md#req-0001`, `#req-0002`, and `#req-0003`) asserting Layer 1 subprocess budgets and `ADR-0005` package isolation, strict monotonic buffer ordering (`0 < Layer 1 < Layer 2 < Layer 3`), and static parity across `terraform/variables.tf`, `terraform/modules/gcp/variables.tf`, `terraform/modules/gcp/compute.tf`, `terraform/terraform.tfvars.example` (`runner_timeout = "3600s"`), `.github/workflows/cm-merge-scan.yml`, and `.github/SETUP.md` (`timeout-minutes: 60`), alongside `terraform test` assertions in `terraform/tests/root_gcp_test.tftest.hcl` and `terraform/modules/gcp/tests/compute_test.tftest.hcl`.
- **OpenSpec Drift Reconciliation**: Reconcile timeout references across `Find-Diff`, `Fix`, `Verify`, `Launcher`, and `GitHub` component specs/designs to delegate timeout budgets and Layer 2/Layer 3 invariants to `Timeouts`.

---

## Capabilities (The Core Contract)

### New Capabilities
- `inner-cm-cli-timeout-budgets`: Finite execution budgets and [ADR-0002](../../../adr/ADR-0002.md) stream/exit-code failure semantics for inner `cm` CLI calls (`--version`, `init`, `report`, `find-diff`, `fix`, `verify`). Maps to `docs/openspec/specs/tech/components/timeouts/spec.md#req-0001`.
- `layered-container-and-job-buffers`: Strict monotonic timeout ordering (`inner cm timeout < per-command task container timeout < sandbox job ceiling`) with positive staging/cleanup overhead buffers, programmatic derivation, and 3-tier caller override precedence. Maps to `docs/openspec/specs/tech/components/timeouts/spec.md#req-0002`.
- `infra-and-workflow-ceiling-parity`: Parity invariants requiring Cloud Run Job Terraform `runner_timeout` defaults and reference GitHub Actions workflow ceilings (`timeout-minutes`) to remain synchronized with the derived Layer 3 ceiling. Maps to `docs/openspec/specs/tech/components/timeouts/spec.md#req-0003`.

### Modified Capabilities
- `find-diff-timeout-contract`: Delegate scan and report budgets in `find-diff/spec.md` to `Timeouts` and remove drifted sibling `fix`/`verify` timeout literals from `find-diff/design.md`. Maps to `docs/openspec/specs/tech/components/find-diff/spec.md#req-0003`, `#req-0006`, and `#req-0007`.
- `fix-timeout-contract`: Delegate report/import and `cm fix` budgets to `Timeouts`. Maps to `docs/openspec/specs/tech/components/fix/spec.md#req-0004`.
- `verify-timeout-contract`: Eliminate cross-module private `fix._CM_REPORT_TIMEOUT_SEC` coupling, delegating budgets to `Timeouts`. Maps to `docs/openspec/specs/tech/components/verify/spec.md#req-0004`.
- `launcher-timeout-defaults`: Derive `LauncherConfig` default per-command timeouts and Layer 3 fallback ceilings programmatically from `Timeouts`. Maps to `docs/openspec/specs/tech/components/launcher/spec.md#req-0003`, `#req-0004`, `#req-0005`, and `#req-0007`.
- `github-timeout-ceiling-contract`: Reference `Timeouts` for Layer 2 container execution and Layer 3 workflow ceiling parity across `.github/workflows/cm-merge-scan.yml` and `cm-github`. Maps to `docs/openspec/specs/tech/components/github/spec.md#req-0007` and `docs/openspec/specs/tech/components/timeouts/spec.md#req-0003`.

---

## Impact

- **Proposed Code, Infrastructure & Documentation Paths:**
  - `packages/codemender/src/codemender/timeouts.py` & `packages/codemender/` `cm` subprocess callers
  - `packages/launcher/src/launcher/timeouts.py` & `packages/launcher/` (`base.py`, `local/local_docker.py`, `cloudrun/cloud_run.py`, `cloudrun/client.py`)
  - `packages/repohost/src/repohost/github/gha_runner.py`
  - Hermetic unit and `terraform test` suites verifying Layer 1–3 budgets, `terraform/` `runner_timeout` defaults (`"3600s"`), and `.github/workflows/cm-merge-scan.yml` / `.github/SETUP.md` (`timeout-minutes: 60`)
- **Dependencies:**
  - None. Uses existing workspace dependency edges (`repohost -> launcher -> codemender`).
- **Breaking Changes:**
  - None. Pure internal consolidation and cross-layer invariant enforcement (`INTERNAL_CLEANUP`).
