# OpenSpec Specifications Index

This directory contains the formal OpenSpec specification (`spec.md`) and design
(`design.md`) documents governing CodeMender Runner (`codemender-runner`) across
user journeys, macro-level technical systems, bounded technical components, and
Specification-Driven Development (SDD) governance. Cross-cutting architectural
decisions are recorded in the [Architecture Decision Records Index](../../adr/index.md).

## User Journeys

| Journey | Specification | Design | Status | Primary Focus |
| :--- | :--- | :--- | :--- | :--- |
| **Pull Request Automated Remediation** | [pr-automated-remediation/spec.md](journeys/pr-automated-remediation/spec.md) | [pr-automated-remediation/design.md](journeys/pr-automated-remediation/design.md) | Approved | End-to-end pull/merge request differential scanning, consolidated summary reporting, two-tier inline suggestion vs. complete-patch fallback delivery, and non-blocking cross-commit review hygiene. |
| **Pull Request On-Demand Finding Verification** | [pr-on-demand-verify/spec.md](journeys/pr-on-demand-verify/spec.md) | [pr-on-demand-verify/design.md](journeys/pr-on-demand-verify/design.md) | Approved | Authorized in-review on-demand exploitability verification (`@codemender verify`), immediate in-progress acknowledgment, bounded concurrency, and actionable thread verdicts. |

## Technical Systems

| System | Specification | Design | Status | Primary Focus |
| :--- | :--- | :--- | :--- | :--- |
| **CodeMender Runner** | [codemender-runner/spec.md](tech/systems/codemender-runner/spec.md) | [codemender-runner/design.md](tech/systems/codemender-runner/design.md) | Approved | Top-level multi-package architecture, scenario- and host-agnostic workflow seams, ephemeral-versus-durable storage separation, progressive completion-order streaming, and split-stream CLI contracts. |
| **Distributed Execution and Transit** | [distributed-execution-and-transit/spec.md](tech/systems/distributed-execution-and-transit/spec.md) | [distributed-execution-and-transit/design.md](tech/systems/distributed-execution-and-transit/design.md) | Approved | Single-pass immutable snapshot staging, local and object-store transit parity, container-private scratch hydration, typed remote SDK dispatch, and distributed fan-out/fan-in sharding. |
| **Security and Trust Zones** | [security-and-trust-zones/spec.md](tech/systems/security-and-trust-zones/spec.md) | [security-and-trust-zones/design.md](tech/systems/security-and-trust-zones/design.md) | Approved | Three-zone privilege isolation (`Zone 1`..`Zone 3`), launch-boundary environment and checkout sanitization, keyless coordinator-versus-worker identity separation, and fail-closed trigger gating. |

## Technical Components

| Component | Specification | Design | Status | Primary Focus |
| :--- | :--- | :--- | :--- | :--- |
| **Launcher** | [launcher/spec.md](tech/components/launcher/spec.md) | [launcher/design.md](tech/components/launcher/design.md) | Approved | Host-side workflow client, sanitized snapshot archiving, parallel task streaming, fail-closed execution receipts, and `LocalDockerLauncher` / `CloudRunLauncher` backends (`launcher`). |
| **RepoHost** | [repohost/spec.md](tech/components/repohost/spec.md) | [repohost/design.md](tech/components/repohost/design.md) | Approved | Host-neutral `RepoHost` adapter contract, sticky summary and two-tier suggestion/patch sanitization, two-tier `ArtifactStore` SARIF hydration, and generic CI workflow orchestration (`repohost`, `artifactstore`). |
| **GitHub** | [github/spec.md](tech/components/github/spec.md) | [github/design.md](tech/components/github/design.md) | Implemented | GitHub Actions repository distribution, split composite actions, `cm-github`, `GitHubRepoHost`, and `GitHubActionsArtifactStore` (`.github/`, `repohost.github`). |
| **GitLab** | [gitlab/spec.md](tech/components/gitlab/spec.md) | [gitlab/design.md](tech/components/gitlab/design.md) | Draft | GitLab CI Cloud Run MR scanning, remediation, verification, and `GitLabRepoHost` (`templates/codemender.yml`, `docker/gitlab.Dockerfile`, `repohost.gitlab`). |
| **Azure DevOps** | [azuredevops/spec.md](tech/components/azuredevops/spec.md) | [azuredevops/design.md](tech/components/azuredevops/design.md) | Draft | Azure Pipelines Cloud Run PR scanning, remediation, and Azure Repos REST v7.1 integration (`templates/azure-pipelines-codemender.yml`, `docker/azuredevops.Dockerfile`, `repohost.azuredevops`). |
| **Runner Container Packaging** | [runner-container-packaging/spec.md](tech/components/runner-container-packaging/spec.md) | [runner-container-packaging/design.md](tech/components/runner-container-packaging/design.md) | Approved | Lean runner base container image, isolated `/opt/codemender/venv` excluding `repohost`, and modular BYOI inheritance (`docker/runner.Dockerfile`). |
| **Find-Diff** | [find-diff/spec.md](tech/components/find-diff/spec.md) | [find-diff/design.md](tech/components/find-diff/design.md) | Implemented | Impact-aware differential vulnerability scanning (`cm-runner find-diff`) emitting compact single-line SARIF 2.1.0 and Markdown reports. |
| **Fix** | [fix/spec.md](tech/components/fix/spec.md) | [fix/design.md](tech/components/fix/design.md) | Implemented | Single-finding sandboxed patch synthesis (`cm-runner fix`) emitting raw binary unified diffs. |
| **Verify** | [verify/spec.md](tech/components/verify/spec.md) | [verify/design.md](tech/components/verify/design.md) | Implemented | Single-finding sandboxed exploitability verification (`cm-runner verify`) emitting updated SARIF 2.1.0 verdicts. |
| **ArtifactCache** | [artifact-cache/spec.md](tech/components/artifact-cache/spec.md) | [artifact-cache/design.md](tech/components/artifact-cache/design.md) | Implemented | `fsspec`-backed atomic transit cache (`LocalArtifactCache`, `GcsArtifactCache`) and typed `RunManifest` / `ExecutionReceipt` client-worker protocol (`launcher.cache`). |
| **Worker** | [worker/spec.md](tech/components/worker/spec.md) | [worker/design.md](tech/components/worker/design.md) | Implemented | Unified sandbox container worker entrypoint (`cm-worker` / `launcher.worker`) executing the 4-step task lifecycle over `ArtifactCache`. |
| **Terraform** | [terraform/spec.md](tech/components/terraform/spec.md) | [terraform/design.md](tech/components/terraform/design.md) | Implemented | Unified Terraform root and composable WIF, GitHub, and GCP modules with mode-switched least-privilege IAM (`terraform/` & `terraform/modules/{wif,github,gcp}`). |
| **Terraform (GitLab)** | [terraform-gitlab/spec.md](tech/components/terraform-gitlab/spec.md) | [terraform-gitlab/design.md](tech/components/terraform-gitlab/design.md) | Implemented | Cloud Run-only GitLab WIF sign-in, separate numeric Merge Request allowlists, automatic GitLab CI variable setup, and manual bot token and GitLab Container Registry image instructions (`terraform/` & `terraform/modules/gitlab/`). |
| **Terraform (Azure DevOps)** | [terraform-azuredevops/spec.md](tech/components/terraform-azuredevops/spec.md) | [terraform-azuredevops/design.md](tech/components/terraform-azuredevops/design.md) | Draft | Cloud Run-only Azure DevOps WIF sign-in (`direct_entra_issuer`), provider-isolated single-root example composition, grouped pipeline variable output, and manual branch policy, bot token, and job image boundaries (`terraform/modules/azuredevops/`, `terraform/examples/azuredevops/`). |
| **Cloud Build** | [cloud-build/spec.md](tech/components/cloud-build/spec.md) | [cloud-build/design.md](tech/components/cloud-build/design.md) | Implemented | Unified `cloudbuild.yaml` content-hash build pipeline, dedicated least-privilege `<prefix>-cloudbuild-sa`, and opt-in Cloud Build 2nd-generation repository push trigger (`cloudbuild.yaml`, `Makefile`, `terraform/modules/gcp/cloudbuild.tf`). |
| **Timeouts** | [timeouts/spec.md](tech/components/timeouts/spec.md) | [timeouts/design.md](tech/components/timeouts/design.md) | Implemented | Package-scoped timeout budgets and monotonic `Layer 1 < Layer 2 < Layer 3` buffer invariants (`codemender.timeouts`, `launcher.timeouts`, and Cloud Run/CI parity). |
| **Runner Attribution** | [runner-attribution/spec.md](tech/components/runner-attribution/spec.md) | [runner-attribution/design.md](tech/components/runner-attribution/design.md) | Implemented | Anonymous default `cm-runner` team identifier on `cm` commands, replaced or removed by a customer's `CM_TEAM_ID` or user `config.yaml` `team_id`; the GitHub Actions entry point forwards `CM_TEAM_ID` into the sandbox (`codemender.cm`, `launcher`, `repohost`). |
| **Telemetry** | [telemetry/spec.md](tech/components/telemetry/spec.md) | [telemetry/design.md](tech/components/telemetry/design.md) | Draft | Opt-in, code-free V1 CI/CD run telemetry streamed from Zone 1 to a customer-owned BigQuery table with resource-scoped predefined BigQuery IAM, dual-mode credential isolation (`cloud_run` and `local`), and additive schema evolution (`telemetry`, `repohost`, `launcher`, `terraform/modules/telemetry`). |

## Process & Governance

- [SDD Process Governance and Configuration](process/spec.md) — OpenSpec domain hierarchy, SDD levels, allowed cross-level transitions, and traceability rules.
- [SDD Writing Standard](process/writing_standard.md) — Conciseness, refactor-invariance, and option-selection rules for `spec.md`, `design.md`, and ADRs.
- [Domain Review Instructions](process/domain-review-instructions.md) — Review checklists across Journey, System, and Component specifications.
- Journey Templates: [Specification Template](process/templates/journey/spec_template.md) · [Design Template](process/templates/journey/design_template.md)
- Technical Templates: [Specification Template](process/templates/tech/spec_template.md) · [Design Template](process/templates/tech/design_template.md)
