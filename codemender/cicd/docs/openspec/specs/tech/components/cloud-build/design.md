<!--
sdd_spec_id: docs/openspec/specs/tech/components/cloud-build/spec.md
sdd_level: COMPONENT
sdd_implements:
  - docs/openspec/specs/tech/systems/codemender-runner/spec.md
  - docs/openspec/specs/tech/systems/distributed-execution-and-transit/spec.md
  - docs/openspec/specs/tech/systems/security-and-trust-zones/spec.md
sdd_extends:
  - docs/openspec/specs/tech/components/terraform/spec.md
  - docs/openspec/specs/tech/components/runner-container-packaging/spec.md
-->

# Cloud Build Component Design: Automated Container Image Build & Cloud Run Job Sync

## Context

In `execution_mode = "cloud_run"`, `terraform/modules/gcp` builds and pushes the initial `codemender-runner` container image during `terraform apply` (`terraform_data.cloud_build_runner_image`) so that `google_cloud_run_v2_job.runner` starts with a valid image on Day 0. However, without continuous build automation, subsequent commits to `main` modifying `codemender/cicd/docker/`, `codemender/cicd/.dockerignore`, `codemender/cicd/cloudbuild.yaml`, `codemender/cicd/packages/codemender/`, or `codemender/cicd/packages/launcher/` leave the deployed Cloud Run Job running an older image until an operator manually executes `make deploy-cloudrun` or `terraform apply`.

Governed by the [Cloud Build Component Specification](spec.md), the [Terraform Component Specification](../terraform/spec.md), the [Runner Container Packaging Specification](../runner-container-packaging/spec.md), and the [Security and Trust Zones System Design](../../systems/security-and-trust-zones/design.md), this design unifies `cloudbuild.yaml` and provisions an opt-in Cloud Build 2nd-generation repository link and push trigger executing under a dedicated least-privilege build service account.

## Decisions

### Decision 1: Unified `cloudbuild.yaml` With Commit-SHA Tagging and Conditional Job Rollout {#decision-1}

**Implements:** [REQ-0001](spec.md#req-0001)

- **Choice:** Use Cloud Build Trigger path filtering (`included_files` and `ignored_files` prefixed with `codemender/cicd/`) to determine when a build should run, resolve the Docker build context in `cloudbuild.yaml` dynamically (`codemender/cicd` from the repository root or `.` when invoked inside `codemender/cicd/`), and resolve the image tag using `${_IMAGE_TAG}` when non-empty and falling back to `${SHORT_SHA}` on triggered builds. Retain container images in `<resource_prefix>-runner` with no automatic TTL, gate the `update-cloudrun-job` step on `[ -n "${_JOB_NAME}" ]`, set `IMAGE_TAG ?= $(shell git rev-parse --short HEAD)` in `Makefile`, and configure `lifecycle { ignore_changes = [template[0].template[0].containers[0].image] }` on `google_cloud_run_v2_job.runner`.
- **Alternatives Considered:**
  - *Compute a custom 12-character Python SHA-256 content hash over source files inside `cloudbuild.yaml` and `Makefile`:* Unnecessarily complex when Cloud Build triggers natively filter changed paths via `included_files` / `ignored_files` and provide `SHORT_SHA` directly.
  - *Configure a time-based cleanup TTL on Artifact Registry images:* Rejected because the `<resource_prefix>-runner` Cloud Run Job continuously references the most recently built image URI; an age-based TTL would delete the active container image if no container-affecting commits are pushed during the TTL window.
- **Rationale:** Relying on Cloud Build's native `included_files` / `ignored_files` trigger filters and `SHORT_SHA` commit hash eliminates custom Python file-hashing scripts from `cloudbuild.yaml` and `Makefile`, makes the deployed Git commit immediately visible on the Cloud Run Job image URI, preserves the active image across quiet release periods (with no automatic TTL), and allows Day-0 `terraform apply` and Day-2+ deployments to share a single `cloudbuild.yaml`.

### Decision 2: Dedicated `<resource_prefix>-cloudbuild-sa` With Job-Scoped `roles/run.developer` + Project `roles/run.viewer` {#decision-2}

**Implements:** [REQ-0002](spec.md#req-0002)

- **Choice:** Provision a dedicated user-managed Service Account (`<resource_prefix>-cloudbuild-sa`) in `terraform/modules/gcp/iam.tf` and grant it:
  1. `roles/artifactregistry.writer` on `<resource_prefix>-runner`,
  2. `roles/logging.logWriter` and `roles/storage.objectViewer` on the project,
  3. Job-scoped `roles/run.developer` (`google_cloud_run_v2_job_iam_member`) on `google_cloud_run_v2_job.runner` plus project-level `roles/run.viewer`, and
  4. `roles/iam.serviceAccountUser` (`actAs`) on `<resource_prefix>-runner-sa`.
- **Alternatives Considered:**
  - *Lazy scan-time image check and Cloud Build fallback inside the CI workflow (`CloudRunLauncher`):* Rejected because it requires granting the Zone 1 WIF scan-caller identity (`codemender-wif-sa`) `roles/cloudbuild.builds.editor`, Artifact Registry write access, and `roles/run.developer`, violating the least-privilege scan dispatcher boundary ([Security and Trust Zones REQ-0005](../../systems/security-and-trust-zones/spec.md#req-0005)) and risking 5–10 minute container build latency during pull request scans.
  - *Granting `<resource_prefix>-cloudbuild-sa` job-scoped `roles/run.developer` without project-level `roles/run.viewer`:* Fails during `gcloud run jobs update` with `PERMISSION_DENIED` on `run.operations.get` because Cloud Run v2 evaluates long-running operation polling above the individual job resource.
- **Rationale:** Isolates container build and job-update privileges strictly to the build control plane (`<resource_prefix>-cloudbuild-sa`) and scopes mutation permissions (`roles/run.developer`) to the single `codemender-runner` Cloud Run Job.

### Decision 3: Opt-In 2nd-Generation Host Connection Reference (`cloudbuild_connection` / `cloudbuild_repository_id`) {#decision-3}

**Implements:** [REQ-0003](spec.md#req-0003)

- **Choice:** Accept an existing Cloud Build 2nd-generation host connection (`cloudbuild_connection`, short name or full resource ID) to provision `google_cloudbuildv2_repository.runner_repo` and `google_cloudbuild_trigger.runner_image` in `terraform/modules/gcp/cloudbuild.tf` (auto-deriving `https://github.com/<github_owner>/ai-security.git` in root `terraform/gcp.tf` when `cloudbuild_repo_uri` is empty, and targeting `codemender/cicd/cloudbuild.yaml` with `codemender/cicd/`-prefixed path filters), or accept a pre-linked `cloudbuild_repository_id`. Keep both empty (`""`) by default so Day-0 `terraform apply` works with zero prior Console setup.
- **Alternatives Considered:**
  - *Provisioning `google_cloudbuildv2_connection` and Secret Manager PATs in Terraform:* Rejected because GCP's 2nd-gen connection creation API requires storing a raw VCS Personal Access Token in Secret Manager (and `terraform.tfstate`) even though the Google Cloud Build GitHub App must still be installed interactively in the browser.
- **Rationale:** Referencing a browser-OAuth-established 2nd-generation host connection keeps `terraform.tfstate` completely free of Git credentials while automating repository linking, path filtering (`included_files` / `ignored_files`), and trigger creation in Terraform.

### Decision 4: Scoping CLI Version Overrides (`_CM_VERSION` / `CM_VERSION`) to Build & CLI Paths While Keeping `Dockerfile` as Steady-State Source of Truth {#decision-4}

**Implements:** [REQ-0001](spec.md#req-0001), [REQ-0004](spec.md#req-0004)

- **Choice:** Keep `ARG CM_DEFAULT_VERSION` in `docker/runner.Dockerfile` as the single steady-state source of truth for automated branch builds (mirroring `.github/workflows/build_runner_image.yml`), and scope CodeMender CLI (`cm`) version overrides strictly to ad-hoc build and rollout invocations:
  1. Default `_CM_VERSION` to `""` in `cloudbuild.yaml`, validate non-empty values against `^[A-Za-z0-9._-]+$` before building, and pass `--build-arg CM_VERSION=${_CM_VERSION}` to `docker/runner.Dockerfile`.
  2. Expose `CM_VERSION ?=` (defaulting to `""` and validated against `^[A-Za-z0-9._-]+$` when non-empty) in `Makefile` across `build-runner`, `build-cloudrun`, and `deploy-cloudrun`.
  3. Keep Terraform (`terraform/` and `terraform/modules/gcp/`) strictly responsible for infrastructure provisioning and one-time Day-0 image bootstrap—without a `cm_version` Terraform variable, without `_CM_VERSION` on `google_cloudbuild_trigger.runner_image` (so merges to `main` always build `CM_DEFAULT_VERSION`), and without Day-2 container builds in `terraform apply`.
- **Alternatives Considered:**
  - *Managing `cm_version` in Terraform and triggering Day-2 container builds / Cloud Run Job updates from `terraform_data.cloud_build_runner_image`:* Rejected because mixing ongoing container deployments into `terraform apply` introduces three failure modes: (a) changing `cm_version` alongside a job setting (`runner_memory`, `runner_timeout`) in one `terraform apply` causes `google_cloud_run_v2_job.runner`'s subsequent `PATCH` (where `ignore_changes = [image]` freezes the pre-apply image URI during refresh) to overwrite and revert the newly deployed image; (b) `gcloud builds submit .` during Day-2 `terraform apply` uploads the operator's local working tree, risking uncommitted edits or wrong-branch deployments; and (c) distinguishing Day-0 from Day-2 inside a pre-Job bootstrap resource requires runtime `gcloud run jobs` probing and extra IAM ordering edges.
  - *Exposing `var.cm_version` in Terraform only for Day-0 bootstrap and Cloud Build push-trigger substitutions (without Day-2 `terraform apply` builds):* Rejected because changing `cm_version` in `terraform.tfvars` and running `terraform apply` would update trigger metadata (or no-op when triggers are disabled) while leaving the live Cloud Run Job running the previous `cm` binary until a separate `make deploy-cloudrun` or `main` push occurs.
- **Rationale:** Matches `.github/workflows/build_runner_image.yml`'s `workflow_dispatch` override model, preserves the clean separation between Day-0 infrastructure provisioning (`terraform apply`) and Day-2+ container releases (`cloudbuild.yaml` trigger / `make deploy-cloudrun`) established in [Decision 1](#decision-1) and [Decision 3](#decision-3), and prevents comma-substitution, shell, and Artifact Registry URL injection via strict `^[A-Za-z0-9._-]+$` validation.

## Architecture

```mermaid
flowchart TD
    subgraph Day0["Day-0 Provisioning (terraform apply)"]
        tf_apply["terraform_data.cloud_build_runner_image\n(_IMAGE_TAG=initial, _JOB_NAME='')"]
    end

    subgraph Day2["Day-2+ Continuous Sync (Push to main)"]
        gh_push["Git Push Modifying Container Inputs\n(included_files / ignored_files filter)"]
        v2_repo["google_cloudbuildv2_repository.runner_repo"]
        v2_trig["google_cloudbuild_trigger.runner_image\n(SA: {prefix}-cloudbuild-sa, _JOB_NAME={prefix}-runner)"]
        gh_push --> v2_repo --> v2_trig
    end

    subgraph AdHoc["Ad-Hoc CLI Rollout (make deploy-cloudrun)"]
        make_deploy["gcloud builds submit\n(_IMAGE_TAG={sha}, _JOB_NAME={prefix}-runner, _CM_VERSION={CM_VERSION})"]
    end

    subgraph Pipeline["Unified cloudbuild.yaml Pipeline"]
        step1["Step 1: Validate _CM_VERSION, Resolve Context (codemender/cicd or .), Build runner.Dockerfile & Push\n(:{TAG} where TAG=_IMAGE_TAG or SHORT_SHA, :latest)"]
        step2{"Step 2: _JOB_NAME != ''?"}
        update_job["gcloud run jobs update {prefix}-runner\n--image=...:{TAG}"]
        skip_job["Skip Job Update (Day-0 Bootstrap)"]
        step1 --> step2
        step2 -->|"Yes (Trigger / make deploy-cloudrun)"| update_job
        step2 -->|"No (Day-0 terraform apply)"| skip_job
    end

    tf_apply --> step1
    v2_trig --> step1
    make_deploy --> step1
```
