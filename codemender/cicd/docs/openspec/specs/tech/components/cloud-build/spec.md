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

# Cloud Build Component Specification: Automated Container Image Build & Cloud Run Job Sync

**Implements Spec:** [CodeMender Runner](../../systems/codemender-runner/spec.md), [Distributed Execution and Transit](../../systems/distributed-execution-and-transit/spec.md), [Security and Trust Zones](../../systems/security-and-trust-zones/spec.md)

**Extends Spec:** [Terraform](../terraform/spec.md), [Runner Container Packaging](../runner-container-packaging/spec.md)

**Governing Journeys:** [User Journeys](../../../index.md#user-journeys) (`docs/openspec/specs/journeys/pr-automated-remediation/spec.md`, `docs/openspec/specs/journeys/pr-on-demand-verify/spec.md`)
- **CI / Security Operator (`ci-operator`)**: As an operator running CodeMender in Google Cloud Run mode (`execution_mode = "cloud_run"`), I require a unified Google Cloud Build pipeline and an opt-in 2nd-generation repository push trigger that automatically rebuilds the runner container image and updates the Cloud Run Job on branch pushes without storing repository personal access tokens in Terraform state or granting build privileges to the scan-time WIF identity.

## Overview

This specification defines the requirements for automated container image building, configurable CodeMender CLI (`cm`) version overrides, commit-SHA image tagging, least-privilege build service account isolation, and opt-in continuous Cloud Run Job image synchronization across `cloudbuild.yaml`, `Makefile`, `terraform/modules/gcp/`, and root `terraform/`.

This specification is governed by and references:

- [ADR-0001: Foundational Technical Stack, Build Tooling, and Engineering Conventions](../../../../../adr/ADR-0001.md)
- [ADR-0005: Single Multi-Platform Repository with Independently Installable Packages](../../../../../adr/ADR-0005.md)
- [CodeMender Runner System Specification](../../systems/codemender-runner/spec.md)
- [Distributed Execution and Transit System Specification](../../systems/distributed-execution-and-transit/spec.md)
- [Security and Trust Zones System Specification](../../systems/security-and-trust-zones/spec.md)
- [Terraform Component Specification](../terraform/spec.md)
- [Runner Container Packaging Component Specification](../runner-container-packaging/spec.md)
- [Design](design.md)

## Requirements

### REQ-0001: Unified Cloud Build Pipeline, Commit-SHA Tag Resolution & Conditional Cloud Run Job Update {#req-0001}

The `cloudbuild.yaml` pipeline and `Makefile` (`deploy-cloudrun`) MUST support initial Day-0 Terraform bootstrap, manual CLI deployments, and automated Cloud Build push triggers through a single pipeline contract:

1. **Substitution Contract:**
   - `cloudbuild.yaml` MUST require `_REGION` and `_REPO_NAME` substitutions (without hardcoded region or repository defaults), while defaulting `_IMAGE_TAG`, `_JOB_NAME`, and `_CM_VERSION` to `""`.
2. **Build Context Resolution, Commit-SHA Tagging, and Image Retention (TTL):**
   - `cloudbuild.yaml` MUST resolve `codemender/cicd` as the Docker build context and `codemender/cicd/docker/runner.Dockerfile` as the Dockerfile when triggered from the `ai-security` repository root, and resolve `.` and `docker/runner.Dockerfile` when invoked from inside `codemender/cicd/` (such as via `make deploy-cloudrun` or Day-0 `auto_build_image`).
   - When `_IMAGE_TAG` is non-empty (such as during Day-0 `terraform apply` or `make deploy-cloudrun`, which defaults `IMAGE_TAG` to `git rev-parse --short HEAD`), `cloudbuild.yaml` MUST use `_IMAGE_TAG` as the resolved image tag.
   - When `_IMAGE_TAG` is omitted or empty (such as during a Cloud Build push trigger run), `cloudbuild.yaml` MUST use Cloud Build's built-in `SHORT_SHA` commit hash substitution as the resolved image tag, relying on the trigger's `included_files` and `ignored_files` filters ([REQ-0003](#req-0003)) rather than custom file hashing.
   - `cloudbuild.yaml` MUST build the container image and push both the resolved tag (`:<resolved_tag>`) and `:latest` to `${_REGION}-docker.pkg.dev/${PROJECT_ID}/${_REPO_NAME}/codemender-runner`.
   - Container images in the `<resource_prefix>-runner` Artifact Registry repository MUST have **no automatic time-to-live (TTL)** (retained indefinitely with no automated expiration policy) so that the active image referenced by the Cloud Run Job never expires during periods without container source changes and prior `<SHORT_SHA>` images remain available for rollback.
3. **Conditional Cloud Run Job Rollout:**
   - When `_JOB_NAME` is empty (such as during initial `terraform apply` before the Cloud Run Job exists), `cloudbuild.yaml` MUST skip `gcloud run jobs update` and exit `0`.
   - When `_JOB_NAME` is non-empty (such as from `make deploy-cloudrun` or the Cloud Build push trigger), `cloudbuild.yaml` MUST update the target Cloud Run Job in `_REGION` to the newly pushed `${_REGION}-docker.pkg.dev/${PROJECT_ID}/${_REPO_NAME}/codemender-runner:<resolved_tag>` image.
   - `google_cloud_run_v2_job.runner` in `terraform/modules/gcp/compute.tf` MUST configure `lifecycle { ignore_changes = [template[0].template[0].containers[0].image] }` so subsequent `terraform apply` runs do not overwrite commit-SHA images deployed by the Cloud Build trigger or `make deploy-cloudrun`.

#### Scenario: Day-0 Bootstrap vs. Triggered Cloud Run Job Update in `cloudbuild.yaml`

- **GIVEN** `cloudbuild.yaml` is executed during initial `terraform apply` with `_JOB_NAME = ""` before the Cloud Run Job exists
- **WHEN** the build runs
- **THEN** the container image is built and pushed to Artifact Registry and the `gcloud run jobs update` step is skipped cleanly with exit code `0`
- **AND** when `cloudbuild.yaml` is subsequently executed by the Cloud Build trigger with `_JOB_NAME` set and `_IMAGE_TAG = ""`, `cloudbuild.yaml` tags the image with Cloud Build's built-in `SHORT_SHA` commit hash and updates the Cloud Run Job to the newly pushed image.

#### Scenario: Building From Repository Root vs. Toolkit Directory Context

- **GIVEN** `cloudbuild.yaml` is executed either from the `ai-security` repository root (Cloud Build push trigger) or from inside `codemender/cicd/` (`make deploy-cloudrun` or Day-0 `auto_build_image`)
- **WHEN** the build step runs
- **THEN** `cloudbuild.yaml` passes `codemender/cicd/docker/runner.Dockerfile` and context `codemender/cicd` when invoked from the repository root, and passes `docker/runner.Dockerfile` and context `.` when invoked from inside `codemender/cicd/`.

______________________________________________________________________

### REQ-0002: Dedicated Least-Privilege Cloud Build Service Account {#req-0002}

When `execution_mode = "cloud_run"`, `terraform/modules/gcp` and root `terraform/` MUST provision a dedicated user-managed Service Account for Cloud Build execution, isolated from both the Zone 1 WIF scan-caller identity (`codemender-wif-sa`) and the Zone 2 Cloud Run worker identity (`<resource_prefix>-runner-sa`):

1. **Service Account Provisioning & Outputs:**
   - `terraform/modules/gcp` MUST provision `<resource_prefix>-cloudbuild-sa` and export its email via `cloudbuild_service_account_email` (and root `cloud_run_cloudbuild_service_account`).
2. **Least-Privilege IAM Bindings:**
   - `<resource_prefix>-cloudbuild-sa` MUST be granted:
     - `roles/artifactregistry.writer` on the `<resource_prefix>-runner` Artifact Registry repository.
     - `roles/logging.logWriter` and `roles/storage.objectViewer` on the GCP project.
     - Job-scoped `roles/run.developer` on the `<resource_prefix>-runner` Cloud Run v2 Job resource alongside project-level `roles/run.viewer` (enabling `gcloud run jobs update` long-running operation polling via `run.operations.get` without granting mutation permissions on unrelated Cloud Run services or jobs).
     - `roles/iam.serviceAccountUser` (`iam.serviceAccounts.actAs`) on `<resource_prefix>-runner-sa`.

#### Scenario: Dedicated Cloud Build Service Account Receives Job-Scoped Run Developer IAM

- **GIVEN** `execution_mode = "cloud_run"` and `resource_prefix = "test-iam"`
- **WHEN** `terraform plan` or `terraform test` is executed
- **THEN** `<resource_prefix>-cloudbuild-sa` is planned with job-scoped `roles/run.developer` on the `<resource_prefix>-runner` Cloud Run v2 Job, project-level `roles/run.viewer`, `roles/iam.serviceAccountUser` on `<resource_prefix>-runner-sa`, and Artifact Registry writer permissions, while project-wide `roles/run.developer` is not granted to `<resource_prefix>-cloudbuild-sa`.

______________________________________________________________________

### REQ-0003: Opt-In Cloud Build 2nd-Generation Repository Link and Push Trigger {#req-0003}

When `execution_mode = "cloud_run"`, `terraform/modules/gcp` and root `terraform/` MUST support an opt-in regional Cloud Build 2nd-generation repository link and push trigger:

1. **Input Variables & Validation:**
   - Both root `terraform/` and `terraform/modules/gcp` MUST expose optional variables:
     - `cloudbuild_connection` (`string`, `default = ""`)
     - `cloudbuild_repo_uri` (`string`, `default = ""`, validated to be empty or start with `https://`)
     - `cloudbuild_repository_name` (`string`, `default = ""`)
     - `cloudbuild_repository_id` (`string`, `default = ""`, validated when non-empty to match `projects/<project>/locations/<region>/connections/<conn>/repositories/<repo>`)
     - `cloudbuild_trigger_branch_regex` (`string`, `default = "^main$"`, validated to be non-empty)
   - Setting both `cloudbuild_connection` and `cloudbuild_repository_id` simultaneously MUST fail plan precondition validation.
2. **Disabled-by-Default Behavior:**
   - When both `cloudbuild_connection` and `cloudbuild_repository_id` are empty (`""`), zero Cloud Build 2nd-generation repository or trigger resources MUST be planned, and `cloudbuild_trigger_id` (and root `cloud_run_cloudbuild_trigger_id`) MUST be `null`.
3. **2nd-Gen Repository & Trigger Provisioning:**
   - When `cloudbuild_connection` is set (accepting either a short connection name or a full `projects/.../locations/.../connections/...` resource ID), `terraform/modules/gcp` MUST provision a regional 2nd-generation Cloud Build repository targeting the HTTPS Git clone URI (defaulting in root `terraform/` to `https://github.com/<github_owner>/ai-security.git` when `cloudbuild_repo_uri` is empty and `github_owner` is non-empty, and failing plan precondition validation when both are empty) and a regional Cloud Build push trigger bound to `<resource_prefix>-cloudbuild-sa`.
   - When `cloudbuild_repository_id` is set instead, `terraform/modules/gcp` MUST attach the regional push trigger directly to that pre-linked repository without creating a duplicate `google_cloudbuildv2_repository` resource.
   - The push trigger MUST execute `codemender/cicd/cloudbuild.yaml` on branch pushes matching `cloudbuild_trigger_branch_regex`, filter `included_files` to container build inputs (`codemender/cicd/docker/runner.Dockerfile`, `codemender/cicd/.dockerignore`, `codemender/cicd/cloudbuild.yaml`, `codemender/cicd/packages/codemender/**`, `codemender/cicd/packages/launcher/**`) while excluding test files via `ignored_files` (`codemender/cicd/packages/codemender/**/*_test.py`, `codemender/cicd/packages/codemender/**/test_*.py`, `codemender/cicd/packages/codemender/**/testdata/**`, `codemender/cicd/packages/launcher/**/*_test.py`, `codemender/cicd/packages/launcher/**/test_*.py`, `codemender/cicd/packages/launcher/**/testdata/**`), and pass `_REGION`, `_REPO_NAME`, and `_JOB_NAME` substitutions.

#### Scenario: Default `cloud_run` Plan Omits Cloud Build Trigger Resources

- **GIVEN** `execution_mode = "cloud_run"`, `cloudbuild_connection = ""`, and `cloudbuild_repository_id = ""`
- **WHEN** `terraform plan` is executed
- **THEN** `<resource_prefix>-cloudbuild-sa` is planned, while zero Cloud Build 2nd-generation repository and push trigger resources are planned and `cloud_run_cloudbuild_trigger_id` is `null`.

#### Scenario: Configuring `cloudbuild_connection` Provisions Regional Repo Link and Push Trigger

- **GIVEN** `execution_mode = "cloud_run"`, `github_owner = "acme-org"`, and `cloudbuild_connection = "github-conn"` in root `terraform/`
- **WHEN** `terraform plan` is executed
- **THEN** a regional 2nd-generation Cloud Build repository is planned in `var.gcp_region` under connection `"projects/<project>/locations/<region>/connections/github-conn"` with remote URI `"https://github.com/acme-org/ai-security.git"`
- **AND** a regional Cloud Build push trigger is planned executing `"codemender/cicd/cloudbuild.yaml"` on branch pattern `"^main$"` with container input path filters, `_JOB_NAME` set to the runner Cloud Run Job name, and its service account bound to `<resource_prefix>-cloudbuild-sa`.

#### Scenario: Rejecting `cloudbuild_connection` Without Repository URI When `github_owner` Is Empty

- **GIVEN** `cloudbuild_connection = "gitlab-conn"` and `cloudbuild_repo_uri = ""` in `terraform/modules/gcp` (or in root `terraform/` with `github_owner = ""`)
- **WHEN** `terraform plan` is executed
- **THEN** Terraform fails precondition validation requiring `cloudbuild_repo_uri` to be specified.

______________________________________________________________________

### REQ-0004: Configurable CodeMender CLI Version Override {#req-0004}

Operators building or deploying the runner container via `cloudbuild.yaml` or `Makefile` MUST be able to override the packaged CodeMender CLI (`cm`) version ad hoc (for pre-release validation, canarying, or rollback) without maintaining a custom Dockerfile, while keeping `docker/runner.Dockerfile` (`CM_DEFAULT_VERSION`) as the steady-state source of truth and keeping Terraform strictly scoped to Day-0 infrastructure bootstrap:

1. **Cloud Build Pipeline Override & Validation (`_CM_VERSION`):**
   - When `_CM_VERSION` is `""` (the default), `cloudbuild.yaml` MUST build `docker/runner.Dockerfile` using its default `CM_DEFAULT_VERSION` argument.
   - When `_CM_VERSION` is non-empty, `cloudbuild.yaml` MUST validate that `_CM_VERSION` matches `^[A-Za-z0-9._-]+$`—failing with a non-zero exit status before building or pushing an image when invalid—and forward `--build-arg CM_VERSION=${_CM_VERSION}` to `docker/runner.Dockerfile`.
2. **`Makefile` CLI Override & Validation (`CM_VERSION`):**
   - `Makefile` MUST expose an optional `CM_VERSION` variable (defaulting to `""`) across `build-runner`, `build-cloudrun`, and `deploy-cloudrun`, forwarding `--build-arg CM_VERSION=$(CM_VERSION)` on local Docker builds when non-empty and `_CM_VERSION=$(CM_VERSION)` on `deploy-cloudrun`.
   - When `CM_VERSION` is non-empty and contains characters outside `^[A-Za-z0-9._-]+$` (including whitespace, commas, slashes, or shell/URL metacharacters), `build-runner`, `build-cloudrun`, and `deploy-cloudrun` MUST fail with a non-zero exit status before invoking `docker` or `gcloud`.
3. **Steady-State Source of Truth & Terraform Separation:**
   - Automated branch-push builds ([REQ-0003](#req-0003)) and Day-0 Terraform image bootstrap MUST omit or pass empty `_CM_VERSION` so steady-state builds use `CM_DEFAULT_VERSION` from `docker/runner.Dockerfile`, and `terraform/` (`terraform/modules/gcp/`) MUST NOT trigger Day-2 container builds or Cloud Run Job image rollouts.

#### Scenario: Ad-Hoc Cloud Run Rollout With Custom `CM_VERSION`

- **GIVEN** an existing `execution_mode = "cloud_run"` deployment and an operator invokes `make deploy-cloudrun CM_VERSION=0.21.0` (or `gcloud builds submit --config=cloudbuild.yaml ... --substitutions=...,_CM_VERSION=0.21.0`)
- **WHEN** the build executes
- **THEN** `cloudbuild.yaml` builds `docker/runner.Dockerfile` with `CM_VERSION=0.21.0`, pushes the image to Artifact Registry, and updates the Cloud Run Job to the newly built image, while subsequent automated push-trigger builds on `main` continue building `CM_DEFAULT_VERSION` from `docker/runner.Dockerfile`.

#### Scenario: Rejecting Unsafe CLI Version Identifiers Before Build Execution

- **GIVEN** `_CM_VERSION` in `cloudbuild.yaml` or `CM_VERSION` in `Makefile` is set to a non-empty value outside `^[A-Za-z0-9._-]+$` (for example, `"0.22.0,_JOB_NAME=other"` or `"../0.22.0"`)
- **WHEN** the Cloud Build step or `make` target (`build-runner`, `build-cloudrun`, or `deploy-cloudrun`) is invoked
- **THEN** validation fails with a non-zero exit status before building a container image or submitting a Cloud Build.
