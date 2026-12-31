<!--
sdd_spec_id: docs/openspec/specs/tech/components/terraform/spec.md
sdd_level: COMPONENT
sdd_implements:
  - docs/openspec/specs/tech/systems/codemender-runner/spec.md
  - docs/openspec/specs/tech/systems/distributed-execution-and-transit/spec.md
  - docs/openspec/specs/tech/systems/security-and-trust-zones/spec.md
sdd_extends: NONE
-->

# Terraform Component Specification: Unified Terraform Root & Composable WIF, GitHub & GCP Modules (`terraform/` & `terraform/modules/{wif,github,gcp}`)

**Implements Spec:** [CodeMender Runner](../../systems/codemender-runner/spec.md), [Distributed Execution and Transit](../../systems/distributed-execution-and-transit/spec.md), [Security and Trust Zones](../../systems/security-and-trust-zones/spec.md)

**Extends Spec:** None

**Governing Journeys:** [User Journeys](../../../index.md#user-journeys) (`docs/openspec/specs/journeys/pr-automated-remediation/spec.md`, `docs/openspec/specs/journeys/pr-on-demand-verify/spec.md`)
- **CI / Security Operator (`ci-operator`)**: As an operator provisioning Google Cloud and CI/CD repository infrastructure, I want a single mode-aware `terraform/` root module composing repo-host-agnostic Workload Identity Federation, isolated GitHub trust and repository bootstrap automation, and least-privilege coordinator/worker service account isolation so that `local` and `cloud_run` deployments require zero static service account keys or over-privileged runtime roles.

## Overview

This specification defines the functional requirements, root-and-child module
hierarchy, input variables, validation rules, least-privilege IAM topologies,
automatic `terraform/modules/gcp` composability contract, GitHub provider
authentication modes, repository bootstrap behavior, and verification test
suites for the unified Terraform root module (`terraform/`) and its child
modules (`terraform/modules/wif/`, `terraform/modules/github/`, and
`terraform/modules/gcp/`).

Summary: `terraform/` serves as the single root entrypoint where operators run
`terraform init`, `terraform plan`, `terraform apply`, and `terraform test`
with a single `terraform/terraform.tfvars` file. Under the hood, root
`terraform/` composes:

1. `terraform/modules/wif/`: Repo-host-agnostic Google Cloud Workload Identity
   Federation (WIF) Pool, OIDC Provider, and mode-aware Caller Service Account
   IAM (`hashicorp/google` provider only).
1. `terraform/modules/github/`: GitHub OIDC trust scoping (`oidc_issuer_uri`,
   `oidc_attribute_mapping`, `oidc_attribute_condition`, and
   `wif_principal_subpaths`) and
   optional GitHub repository secret, variable, and label bootstrap
   (`integrations/github` provider only).
1. `terraform/modules/gcp/` (when `var.execution_mode == "cloud_run"`): Cloud
   Run Jobs, Artifact Registry, optional Cloud Build and VPC/NAT egress, GCS transit/reports bucket, and runtime Service Accounts.

Governed by `var.execution_mode` (`"local"` or `"cloud_run"`):

1. **Local Execution Mode (`execution_mode = "local"`):** GitHub
   Actions runs `cm-runner` directly on the runner (`LocalDockerLauncher`) and
   calls Vertex AI Gemini models using the WIF-federated Service Account
   (`codemender-wif-sa`). `terraform/modules/wif` enables
   `aiplatform.googleapis.com` and grants `roles/aiplatform.user` to the WIF
   Service Account without provisioning Cloud Run infrastructure or GCS transit
   permissions.
1. **Cloud Run Execution Mode (`execution_mode = "cloud_run"`):** Root
   `terraform/` automatically provisions `module.gcp`
   (`terraform/modules/gcp`) and wires its outputs (`reports_bucket_name`,
   `runner_job_name`, `runner_service_account_email`) into `module.wif`
   (`terraform/modules/wif`) and `module.github` (`terraform/modules/github`).
   GitHub Actions acts purely as an orchestrator client that stages repository
   snapshots to the GCS transit bucket, triggers the remote Cloud Run Job
   (via the Cloud Run v2 Jobs API with `--cache-uri` and `--task-id` container overrides), and downloads the resulting
   execution receipt and SARIF/patch artifacts. In this mode, the Zone 1 WIF
   `CoordinatorSa` (`codemender-wif-sa`) receives bucket-scoped
   `roles/storage.objectUser`, job-scoped `roles/run.jobsExecutorWithOverrides`,
   project-level `roles/run.viewer` (for operation polling), and
   `roles/iam.serviceAccountUser` (`actAs`) scoped strictly to `WorkerSa` for
   per-run container overrides—with zero `roles/aiplatform.user` and zero
   `roles/run.developer`—while
   the dedicated Zone 2 Cloud Run `WorkerSa` receives `roles/aiplatform.user`,
   `roles/logging.logWriter`, and write-once `roles/storage.objectCreator` plus
   `roles/storage.objectViewer` in accordance with
   [Security and Trust Zones](../../systems/security-and-trust-zones/spec.md#req-0004) and the
   [Distributed Execution and Transit System Design](../../systems/distributed-execution-and-transit/design.md).

This specification is governed by and references:

- [ADR-0002: Machine-Readable Output Contract](../../../../../adr/ADR-0002.md)
- [ADR-0005: Single Multi-Platform Repository with Independently Installable Packages](../../../../../adr/ADR-0005.md)
- [CodeMender Runner System Specification](../../systems/codemender-runner/spec.md)
- [Distributed Execution and Transit System Design](../../systems/distributed-execution-and-transit/design.md)
- [Security and Trust Zones System Specification](../../systems/security-and-trust-zones/spec.md)
- [Design](design.md)

## Requirements

### REQ-0001: Root `terraform/` Entrypoint, Repo-Host-Agnostic `terraform/modules/wif/`, and Dedicated `terraform/modules/github/` & `terraform/modules/gcp/` Child Hierarchy {#req-0001}

`terraform/` MUST remain the unified multi-host root entrypoint for integrated
platforms, composing shared Google Cloud modules (`terraform/modules/wif/` and
`terraform/modules/gcp/`) with per-platform modules under
`terraform/modules/<platform>/`. Standalone platform example roots under
`terraform/examples/<platform>/` MAY compose the same child modules when
isolating a platform's provider from unrelated root runs:

1. **Root & Child Module Directory Hierarchy:**
   - `terraform/` MUST be the unified root Terraform module containing
     `main.tf`, `gcp.tf`, `gcp_override.tf`, `variables.tf`, `outputs.tf`,
     `provider.tf`, `terraform.tfvars.example`, `.terraform.lock.hcl`,
     `tests/root_test.tftest.hcl`, and `tests/root_gcp_test.tftest.hcl`.
   - Child modules MUST reside at:
     - `terraform/modules/wif/` (`apis.tf`, `iam.tf`, `outputs.tf`,
       `provider.tf`, `variables.tf`, `tests/wif_test.tftest.hcl`), declaring
       only `hashicorp/google` in `required_providers` and containing zero
       platform-specific resources or variables (omitting `gcp_region`).
     - `terraform/modules/github/` (`github.tf`, `outputs.tf`, `provider.tf`,
       `variables.tf`, `tests/github_test.tftest.hcl`), declaring only
       `integrations/github` in `required_providers` and owning GitHub
       repository normalization, GitHub OIDC trust scoping outputs, and GitHub
       repository secrets, variables, and labels.
     - `terraform/modules/gcp/` (`apis.tf`, `compute.tf`, `iam.tf`,
       `outputs.tf`, `provider.tf`, `storage.tf`, `variables.tf`, `vpc.tf`,
       `tests/*.tftest.hcl`).
     - Optional additional platform child modules under
       `terraform/modules/<platform>/`.
   - Child modules under `terraform/modules/*` MUST NOT declare concrete
     `provider` blocks; they MUST declare only `required_version` (`>= 1.9.0`)
     and `required_providers`. Concrete `provider` blocks MUST live only in
     root `terraform/provider.tf` or in standalone example roots under
     `terraform/examples/<platform>/`.
1. **Automatic Host Activation:**
   - Root `terraform/` MUST activate each repository host strictly from its
     configured input variables:
     - When only GitHub inputs are set, Terraform MUST provision only GitHub.
       Existing GitHub `terraform.tfvars` files MUST keep working unchanged.
     - When another platform's inputs are set without GitHub inputs, Terraform
       MUST provision only that platform and MUST NOT require GitHub inputs or
       GitHub credentials (making zero GitHub API calls when no ambient `gh`
       CLI session or `GITHUB_*` environment variables are present).
     - When inputs for multiple platforms are set, Terraform MUST provision all
       configured platforms, sharing one Cloud Run job and transit bucket when
       in `"cloud_run"` mode. Each active platform MUST receive its own Workload
       Identity Pool, OIDC Provider, and coordinator service account.
     - When zero repository platforms are configured, `terraform plan` MUST
       fail with a clear error stating that at least one host is required.
1. **Default Resource IDs & Length Limits in `terraform/modules/wif`:**
   - `var.gcp_service_account_id` MUST default to `"codemender-wif-sa"` and be
     validated at plan time to at most `30` characters.
   - `var.gcp_wif_pool_id` MUST default to `"codemender-wif-pool"` and be
     validated at plan time to at most `32` characters.
   - `var.gcp_wif_provider_id` MUST default to `"codemender-wif-provider"` and
     be validated at plan time to at most `32` characters.
1. **Repo-Host-Agnostic OIDC Pool, Provider & Principal Binding in
   `terraform/modules/wif`:**
   - `terraform/modules/wif` MUST accept generic OIDC and principal binding
     inputs:
     - `var.oidc_issuer_uri` (`string`)
     - `var.oidc_allowed_audiences` (`list(string)`, `default = []`, resolving
       to `null` when empty so Google Cloud's default audience is preserved)
     - `var.oidc_attribute_mapping` (`map(string)`)
     - `var.oidc_attribute_condition` (`string`, validated as non-empty CEL)
     - `var.wif_principal_subpaths` (`list(string)`, `default = []`, validated
       as `attribute.<name>/<value>` entries without `*` wildcards or whitespace)
   - `terraform/modules/wif` MUST provision a Workload Identity Pool and OIDC
     Provider configured with `var.oidc_issuer_uri`,
     `var.oidc_allowed_audiences` (when non-empty),
     `var.oidc_attribute_mapping`, and `var.oidc_attribute_condition`, bind
     `roles/iam.workloadIdentityUser` on the WIF Service Account to
     `principalSet://iam.googleapis.com/<pool_name>/<subpath>` for each unique
     subpath in `var.wif_principal_subpaths`, and export
     `gcp_workload_identity_provider`, `gcp_service_account`, and
     `execution_mode`.
1. **Single Repository List (`var.github_repositories`) & GitHub OIDC Scoping
   in `terraform/modules/github`:**
   - Both `terraform/variables.tf` and `terraform/modules/github/variables.tf`
     MUST define a single `var.github_repositories` (`list(string)`,
     `default = []`) variable and MUST NOT define `wif_allowed_repositories` or
     `target_github_repositories` or any fallback logic between multiple list
     variables.
   - Entries in `var.github_repositories` MAY be formatted as `"repo"`,
     `"owner/repo"`, or `http(s)://github.com/owner/repo(.git)` URLs (and
     `var.github_owner` URL prefixes and trailing `/` MUST likewise be stripped).
     `terraform/modules/github` MUST normalize each entry into:
     - Canonical `"owner/repo"` repository paths (exported as `full_repo_names`)
       for GitHub OIDC `attribute_condition` and per-repository principal
       subpaths.
     - Unique short `"repo"` names (exported as `short_repo_names`)
       for GitHub repository secrets, variables, and labels.
   - `terraform/modules/github` MUST support `var.github_scope_type` values of
     `"org"`, `"user"`, and `"repositories"` and export OIDC outputs consumed
     by `module.wif`:
     - `oidc_issuer_uri = "https://token.actions.githubusercontent.com"`
     - `oidc_attribute_mapping` mapping `google.subject`, `attribute.actor`,
       `attribute.repository`, and `attribute.repository_owner`.
     - `oidc_attribute_condition`:
       - When `var.github_scope_type` is `"org"` or `"user"`,
         `assertion.repository_owner == '<normalized_github_owner>'`.
       - When `var.github_scope_type` is `"repositories"`,
         `assertion.repository in <json_array_of_owner_repo_strings>`.
     - `wif_principal_subpaths`:
       - When `var.github_scope_type` is `"org"` or `"user"`,
         `["attribute.repository_owner/<normalized_github_owner>"]`.
       - When `var.github_scope_type` is `"repositories"`, one
         `"attribute.repository/<owner>/<repo>"` entry per normalized repository.

#### Scenario: Default Resource Naming in Root `terraform/` and `terraform/modules/wif`

- **GIVEN** a caller initializes `terraform/` with required variables
  (`gcp_project_id = "test-project"`, `github_owner = "test-org"`)
- **WHEN** `terraform plan` is executed
- **THEN** the planned WIF Service Account ID is `"codemender-wif-sa"`, the
  Workload Identity Pool ID is `"codemender-wif-pool"`, and the OIDC Provider ID
  is `"codemender-wif-provider"`.

#### Scenario: Single `github_repositories` List Normalizes Mixed `"repo"`, `"owner/repo"`, and URL Entries Across `module.github` and `module.wif`

- **GIVEN** `var.github_owner = "test-org"`,
  `var.github_scope_type = "repositories"`, and
  `var.github_repositories = ["repo-a", "test-org/repo-b", "https://github.com/test-org/repo-c.git"]`
- **WHEN** `terraform plan` is executed
- **THEN** `module.github.oidc_attribute_condition` (wired to the WIF OIDC
  provider) is `assertion.repository in ["test-org/repo-a","test-org/repo-b","test-org/repo-c"]`
- **AND** three `roles/iam.workloadIdentityUser` principal bindings are planned
  in `module.wif` for
  `"attribute.repository/test-org/repo-a"`,
  `"attribute.repository/test-org/repo-b"`, and
  `"attribute.repository/test-org/repo-c"`
- **AND** GitHub repository resources in `module.github` are keyed by the short
  names `"repo-a"`, `"repo-b"`, and `"repo-c"`.

#### Scenario: Automatic Host Activation and Zero-Host Plan Failure

- **GIVEN** an operator configures `gcp_project_id = "test-project"` in root
  `terraform/`
- **WHEN** `terraform plan` runs with only GitHub inputs, with both GitHub and
  GitLab inputs in `"cloud_run"` mode, or with zero host inputs
- **THEN** GitHub-only plans only GitHub resources
- **AND** both hosts together plan separate sign-in pools, OIDC providers, and
  coordinator accounts sharing one Cloud Run job and transit bucket
- **AND** zero host inputs fail at plan time.

______________________________________________________________________

### REQ-0002: Execution Mode Selection, Single-List Validation & GitHub Provider Authentication {#req-0002}

Root `terraform/variables.tf`, `terraform/modules/wif/variables.tf`, and
`terraform/modules/github/variables.tf` MUST expose `var.execution_mode`,
repository scoping validation, Cloud Run integration inputs, and flexible
GitHub provider authentication variables:

1. **`var.execution_mode`:**
   - Type: `string`, required (defined in root `terraform/variables.tf`,
     `terraform/modules/wif/variables.tf`, and
     `terraform/modules/github/variables.tf`; only
     `terraform/terraform.tfvars.example` pre-populates `"cloud_run"`).
   - Validation rule: MUST restrict values to `"local"` or `"cloud_run"`. Any other value
     MUST fail Terraform validation with a descriptive error message.
1. **`var.github_repositories` & `var.github_owner` Validation:**
   - Type: `list(string)`, default: `[]`.
   - GitHub is active whenever any non-sensitive GitHub identity or repository
     input is non-default: `var.github_owner`, `var.github_repositories`, or
     `var.github_scope_type` (excluding sensitive GitHub auth variables so host
     activation keys are never tainted at plan time).
   - When GitHub is active, `var.github_repositories` MUST contain at least one
     repository if `var.github_scope_type == "repositories"`. When
     `var.github_scope_type` is `"org"` or `"user"`, `var.github_repositories`
     MAY be empty (`[]`).
   - In `terraform/modules/github/variables.tf`, `var.github_owner` MUST be
     non-empty (after trimming whitespace) whenever `var.github_scope_type` is
     `"org"` or `"user"`, or whenever `var.github_repositories` contains short
     repository names without an explicit `"owner/"` prefix.
1. **Additional Platform Inputs & Mode Rules:**
   - Each repository platform integrated into root `terraform/` beyond GitHub
     MUST use one nullable object variable that defaults to `null` (such as
     `var.gitlab`). Platforms composed via standalone example roots under
     `terraform/examples/<platform>/` declare their inputs in those roots while
     still enforcing their required `execution_mode`.
   - When multiple platforms are active, `var.execution_mode` MUST satisfy the
     strictest active platform. For example, activating any Cloud Run-only
     platform requires `execution_mode = "cloud_run"`.
1. **Cloud Run Integration Variables & Child Validation:**
   - In root `terraform/variables.tf`:
     - `var.gcp_region` MUST default to `"us-central1"`. When
       `var.execution_mode == "cloud_run"`, `var.gcp_region` MUST NOT be empty,
       whitespace-only, or `"global"` at plan time regardless of which
       repository host is active.
     - `var.gcs_transit_bucket_name` (`string`, `default = ""`),
       `var.cloud_run_job_name` (`string`, `default = ""`), and
       `var.cloud_run_runtime_sa_emails` (`list(string)`, `default = []`) MUST
       be optional overrides so operators running `execution_mode = "cloud_run"`
       from root `terraform/` do not have to set them manually in
       `terraform.tfvars` when `module.gcp` is present.
   - In child `terraform/modules/wif/variables.tf`:
     - `var.gcs_transit_bucket_name` (`string`, `default = ""`),
       `var.cloud_run_job_name` (`string`, `default = ""`), and
       `var.cloud_run_job_location` (`string`, `default = ""`) MUST each
       validate that when `var.execution_mode == "cloud_run"`, the value is
       non-empty (after trimming whitespace).
     - `var.cloud_run_runtime_sa_emails` (`list(string)`, `default = []`) MUST
       be defined for Cloud Run runtime SA `actAs` authorization.
   - In child `terraform/modules/github/variables.tf`:
     - `var.gcs_transit_bucket_name` (`string`, `default = ""`) MUST validate
       that when `var.execution_mode == "cloud_run"`,
       `var.gcs_transit_bucket_name` is non-empty (after trimming whitespace).
     - `var.cloud_run_job_name` (`string`, `default = ""`) and `var.gcp_region`
       (`string`, `default = "global"`) MUST be defined for
       Cloud Run GitHub repository variable provisioning.
1. **Root GitHub Provider Authentication (`terraform/variables.tf` &
   `terraform/provider.tf`):**
   - Root `terraform/variables.tf` MUST define:
     - `var.github_app_id` (`string`, `default = ""`)
     - `var.github_app_installation_id` (`string`, `default = ""`)
     - `var.github_app_pem_file` (`string`, `default = ""`, `sensitive = true`)
     - `var.github_mgmt_token` (`string`, `default = null`, `sensitive = true`)
   - Root `terraform/provider.tf` MUST normalize `var.github_owner` by
     stripping `http(s)://github.com/` prefixes and trailing slashes, setting
     `owner = null` when empty.
   - Root `terraform/provider.tf` MUST accept either a file path (`~` expanded)
     or inline PEM text in `var.github_app_pem_file`.
   - When GitHub is inactive, root Terraform MUST ignore unused GitHub inputs
     (including `var.github_owner`, `var.github_mgmt_token`, and
     `var.github_app_*`) so non-GitHub runs require no GitHub credentials and
     make zero GitHub API calls when no ambient `gh` CLI session or `GITHUB_*`
     environment variables are present.
   - Authentication precedence MUST be:
     1. GitHub App `app_auth` (`token = null`) when `github_app_id`,
        `github_app_installation_id`, and `github_app_pem_file` are all
        non-empty.
     1. Explicit `github_mgmt_token` when GitHub App authentication is inactive
        and `github_mgmt_token` is non-empty.
     1. Ambient `gh auth login` session or `GITHUB_TOKEN` environment variable
        when both are omitted.

#### Scenario: Rejecting Invalid `execution_mode`

- **GIVEN** `var.execution_mode = "gke"`
- **WHEN** `terraform plan` or `terraform test` is executed
- **THEN** Terraform fails input validation on `var.execution_mode`.

#### Scenario: Rejecting `"global"` or Empty `gcp_region` in `cloud_run` Mode

- **GIVEN** `var.execution_mode = "cloud_run"` and `var.gcp_region = "global"`
  (or `""`) in root `terraform/` with any active host
- **WHEN** `terraform plan` or `terraform test` is executed
- **THEN** Terraform fails input validation on `var.gcp_region`.

#### Scenario: Rejecting Empty `github_repositories` When `github_scope_type = "repositories"`

- **GIVEN** `var.github_scope_type = "repositories"` and
  `var.github_repositories = []`
- **WHEN** `terraform plan` or `terraform test` is executed
- **THEN** Terraform fails input validation on `var.github_repositories`.

#### Scenario: Rejecting `cloud_run` Mode With Empty `gcs_transit_bucket_name` in `terraform/modules/wif`

- **GIVEN** `var.execution_mode = "cloud_run"` and
  `var.gcs_transit_bucket_name = ""` in `terraform/modules/wif` (or `terraform/modules/github`)
- **WHEN** `terraform plan` or `terraform test` is executed
- **THEN** Terraform fails input validation on `var.gcs_transit_bucket_name`
  with an error stating that `gcs_transit_bucket_name` is required when
  `execution_mode` is `"cloud_run"`.

#### Scenario: Selecting GitHub App Provider Authentication

- **GIVEN** `var.github_app_id = "12345"`,
  `var.github_app_installation_id = "67890"`, and
  `var.github_app_pem_file = "MOCK_PEM"` in root `terraform/`
- **WHEN** `terraform plan` or `terraform test` evaluates the root GitHub provider configuration
- **THEN** GitHub App authentication is activated and
  `provider "github"` configures the `app_auth` block while setting
  `token = null`.

______________________________________________________________________

### REQ-0003: Local Execution Mode APIs & Least-Privilege Vertex AI IAM (`execution_mode = "local"`) {#req-0003}

When `var.execution_mode == "local"`, `terraform/modules/wif`
MUST provision only the GCP APIs and IAM bindings required for GitHub Actions
runners executing `cm-runner` locally (`LocalDockerLauncher`) against Vertex AI:

1. **Enabled GCP APIs:**
   - MUST enable `cloudresourcemanager.googleapis.com`, `iam.googleapis.com`,
     `iamcredentials.googleapis.com`, `sts.googleapis.com`, and
     `aiplatform.googleapis.com`.
   - MUST NOT enable `run.googleapis.com` or `storage.googleapis.com`.
1. **Vertex AI IAM Binding (`LocalWifSa`, default `codemender-wif-sa`):**
   - MUST grant `roles/aiplatform.user` on `var.gcp_project_id` to the WIF
     Service Account.
1. **Absence of Cloud Run & GCS Bindings:**
   - MUST NOT create Cloud Run IAM bindings (`roles/run.jobsExecutorWithOverrides`, `roles/run.viewer`).
   - MUST NOT create the GCS transit bucket IAM binding.
   - MUST NOT create `roles/iam.serviceAccountUser` (`actAs`) bindings on
     `var.cloud_run_runtime_sa_emails`.

#### Scenario: Local Mode Enables Vertex AI and Omits Cloud Run / GCS Permissions

- **GIVEN** `var.execution_mode = "local"`
- **WHEN** `terraform plan` is executed
- **THEN** planned project API services include
  `aiplatform.googleapis.com` and do not include `run.googleapis.com` or
  `storage.googleapis.com`
- **AND** `roles/aiplatform.user` on `var.gcp_project_id` is planned for the
  WIF Service Account (`LocalWifSa`)
- **AND** zero Cloud Run caller IAM, GCS transit bucket IAM, or runtime SA
  `actAs` resources are planned.

______________________________________________________________________

### REQ-0004: Cloud Run Mode Coordinator & Worker Service Account IAM Split (`execution_mode = "cloud_run"`) {#req-0004}

When `var.execution_mode == "cloud_run"`, `terraform/modules/wif` and
`terraform/modules/gcp` MUST
provision the exact APIs and predefined IAM bindings required for active CI
orchestrators (such as GitHub Actions or GitLab CI) to stage repository
snapshots to GCS, trigger and poll Cloud Run Job
executions, and read back receipts—enforcing strict Zone 1 (`CoordinatorSa`)
versus Zone 2 (`WorkerSa`) identity separation without creating custom roles or granting
direct Vertex AI or `roles/run.developer` access to the WIF caller identity, per
[Security and Trust Zones REQ-0004](../../systems/security-and-trust-zones/spec.md#req-0004)
and [REQ-0005](../../systems/security-and-trust-zones/spec.md#req-0005):

1. **Enabled Coordinator GCP APIs (`terraform/modules/wif`):**
   - MUST enable `cloudresourcemanager.googleapis.com`, `iam.googleapis.com`,
     `iamcredentials.googleapis.com`, `sts.googleapis.com`,
     `run.googleapis.com`, and `storage.googleapis.com`.
   - MUST NOT enable `aiplatform.googleapis.com` in `terraform/modules/wif`
     (`terraform/modules/gcp` enables Cloud Run, Artifact Registry, Cloud
     Build, Cloud Storage, and `aiplatform.googleapis.com`).
1. **Zone 1 `CoordinatorSa` Least-Privilege IAM (`terraform/modules/wif`, default `codemender-wif-sa`):**
   - MUST NOT grant `roles/aiplatform.user` to the WIF coordinator Service Account.
   - MUST grant `roles/run.jobsExecutorWithOverrides` scoped to the target Cloud
     Run Job (to execute the job with `--cache-uri` and `--task-id` container
     overrides and cancel timed-out or aborted executions), project-level
     `roles/run.viewer` (to poll execution and long-running operation status,
     since `run.operations.get` is evaluated at project scope), and
     `roles/iam.serviceAccountUser` (`iam.serviceAccounts.actAs`) scoped
     strictly to `var.cloud_run_runtime_sa_emails` (`WorkerSa`) for per-run
     container overrides, and MUST NOT grant `roles/run.developer`.
   - MUST grant `roles/storage.objectUser` scoped strictly to the GCS transit
     bucket (`var.gcs_transit_bucket_name`).
1. **Zone 2 `WorkerSa` Runtime Isolation (`terraform/modules/gcp`, default `<resource_prefix>-runner-sa`):**
   - MUST provision a dedicated Cloud Run Job runtime Service Account bound
     directly to the Cloud Run v2 Job definition at deploy time
     (`EXECUTION_ENVIRONMENT_GEN2`, `max_retries = 0`, zero repository host
     credentials).
   - MUST grant `WorkerSa` strictly `roles/aiplatform.user`,
     `roles/logging.logWriter`, and write-once `roles/storage.objectCreator`
     plus `roles/storage.objectViewer` on the short-lived GCS transit bucket
     (omitting `roles/storage.objectUser` overwrite/delete privileges; see
     [ArtifactCache REQ-0005](../artifact-cache/spec.md#req-0005)).

#### Scenario: Cloud Run Mode Isolates CoordinatorSa From WorkerSa Without `run.developer`

- **GIVEN** `var.execution_mode = "cloud_run"`,
  `var.gcs_transit_bucket_name = "cm-transit-bucket"`,
  `var.cloud_run_job_name = "codemender-runner"`, and
  `var.cloud_run_job_location = "us-central1"`
- **WHEN** `terraform plan` is executed across `module.wif` and `module.gcp`
- **THEN** `module.wif` enables `run.googleapis.com` and
  `storage.googleapis.com` without `aiplatform.googleapis.com`, grants
  `CoordinatorSa` (`codemender-wif-sa`) job-scoped
  `roles/run.jobsExecutorWithOverrides`, project-level `roles/run.viewer`,
  transit-bucket `roles/storage.objectUser`, and `WorkerSa`-scoped
  `roles/iam.serviceAccountUser`, and plans zero `roles/aiplatform.user` and
  zero `roles/run.developer` bindings on `CoordinatorSa`
- **AND** `module.gcp` binds the Cloud Run v2 Job to the dedicated `WorkerSa`
  with `roles/aiplatform.user`, `roles/logging.logWriter`, and transit-bucket
  `roles/storage.objectCreator` + `roles/storage.objectViewer`.

______________________________________________________________________

### REQ-0005: Automatic Root Composition & Distribution-Friendly `terraform/gcp.tf` / `terraform/gcp_override.tf` Isolation {#req-0005}

Root `terraform/`, `terraform/modules/gcp/`, `terraform/modules/wif/`, and
`terraform/modules/github/` MUST maintain a clean dependency boundary where
root `terraform/` automatically wires `module.gcp` outputs into `module.wif`
and `module.github` when `execution_mode == "cloud_run"`, and wires
`module.github` OIDC scoping outputs into `module.wif` and `module.wif`
identity outputs into `module.github`, while isolating `module "gcp"`, its
hook overrides, and its outputs inside `terraform/gcp.tf` and
`terraform/gcp_override.tf` so local-mode customer distributions
([GitHub Component Specification](../github/spec.md)) can omit
Cloud Run files cleanly without leaving dangling references:

1. **Resource Ownership & Outputs in `terraform/modules/gcp`:**
   - `terraform/modules/gcp` MUST retain ownership of the Cloud Run v2 Job
     (`EXECUTION_ENVIRONMENT_GEN2`, `max_retries = 0`, default `"8Gi"` memory and
     `"3600s"` timeout), Artifact Registry repository, optional Cloud Build image
     automation (`cloudbuild.yaml`) and VPC/NAT egress, the GCS bucket (`7`-day
     default TTL), and the dedicated Cloud Run `WorkerSa`.
   - `terraform/modules/gcp/outputs.tf` MUST export
     `runner_service_account_email`
     alongside
     `reports_bucket_name`, `reports_bucket_url`, `runner_job_name`, `region`,
     `nat_ip`, `artifact_registry_repository` /
     `cloud_run_artifact_registry_repository`, `runner_image_uri` /
     `cloud_run_image_uri`, and `next_step_cloud_build_command`.
1. **Automatic Root Composition & Native Override Wiring (`terraform/main.tf`,
   `terraform/outputs.tf`, `terraform/gcp.tf`, & `terraform/gcp_override.tf`):**
   - **Automatic host wiring:** Root `terraform/` MUST connect each active
     platform's OIDC trust settings to its WIF identity (passing the transit
     bucket, Cloud Run job name, and regional `cloud_run_job_location`), and
     pass the resulting WIF provider, service account, transit bucket, and
     Cloud Run job back to that platform.
   - **Root outputs (`terraform/outputs.tf`):** MUST export `execution_mode`,
     a per-host `wif_hosts` map, and the legacy GitHub outputs (returning
     `null` when GitHub is inactive):
     - `gcp_workload_identity_provider`
     - `gcp_service_account`
     - `next_step_private_key_injection`
   - **Conditional Cloud Run provisioning (`terraform/gcp.tf`):** MUST
     provision `module "gcp"` whenever `var.execution_mode == "cloud_run"`,
     wiring its outputs into active hosts automatically. When provisioned, it
     MUST export:
     - `cloud_run_reports_bucket_name`
     - `cloud_run_job_name`
     - `cloud_run_artifact_registry_repository`
     - `cloud_run_image_uri`
     - `next_step_cloud_build_command`
   - When `terraform/modules/gcp/`, `terraform/gcp.tf`,
     `terraform/gcp_override.tf`, and
     `terraform/tests/root_gcp_test.tftest.hcl` are removed (for local-mode
     customer distribution stripping),
     `terraform/main.tf`, `terraform/outputs.tf`, and
     `terraform/tests/root_test.tftest.hcl` MUST contain zero dangling local,
     module, or output references and MUST pass `terraform init`,
     `terraform validate`, and `terraform test` without modification.

#### Scenario: Automatic Root Wiring Between `module.gcp`, `module.wif`, and `module.github`

- **GIVEN** an operator configures root `terraform/` with
  `gcp_project_id = "test-project"`, `github_owner = "test-org"`, and
  `execution_mode = "cloud_run"` (without manually specifying
  `gcs_transit_bucket_name`, `cloud_run_job_name`, or
  `cloud_run_runtime_sa_emails`)
- **WHEN** `terraform plan` is executed in `terraform/`
- **THEN** `module.gcp` is planned and its outputs
  (`reports_bucket_name`, `runner_job_name`, and
  `[runner_service_account_email]`) are automatically wired into `module.wif`
  and `module.github`, while `module.github` OIDC scoping outputs are wired
  into `module.wif` and `module.wif` identity outputs are wired into
  `module.github` with zero circular dependencies.

______________________________________________________________________

### REQ-0006: Mode-Aware GitHub Repository Bootstrap (`terraform/modules/github/`) & Self-Documenting `terraform/terraform.tfvars.example` {#req-0006}

When `var.github_repositories` is non-empty, `terraform/modules/github/github.tf`
MUST bootstrap the repository labels, secrets, and mode-specific configuration
required by the CodeMender GitHub Action across each normalized short `"repo"` name
(and export `next_step_private_key_injection`), and
root `terraform/terraform.tfvars.example` MUST document all configuration
options across three structured sections (with per-host subsections under
Section 3):

1. **Zero GitHub API Calls When `var.github_repositories = []`:**
   - When `var.github_scope_type` is `"org"` or `"user"` and
     `var.github_repositories = []`,
     `terraform/modules/github` MUST create zero GitHub repository
     resources.
1. **Common GitHub Resources (`var.github_repositories` non-empty, Both `local`
   and `cloud_run` Modes):**
   - Creates the `codemender-scan` label
     in each target repository.
   - Sets `CODEMENDER_WORKLOAD_IDENTITY_PROVIDER`
     to `var.gcp_workload_identity_provider`.
   - Sets `CODEMENDER_SERVICE_ACCOUNT` to
     `var.gcp_service_account`.
   - Sets `CODEMENDER_GCP_PROJECT_ID`
     to `var.gcp_project_id`.
   - Sets `GH_APP_ID` to `var.github_app_id`
     when `var.github_app_id != ""`.
1. **Cloud Run Mode GitHub Repository Variables
   (`execution_mode == "cloud_run"`):**
   - Sets `CODEMENDER_GCS_TRANSIT_BUCKET` to
     `var.gcs_transit_bucket_name` in each target repository when `var.execution_mode == "cloud_run"`.
   - Sets `CODEMENDER_CLOUD_RUN_JOB_NAME` to
     `var.cloud_run_job_name` in each target repository
     when `var.execution_mode == "cloud_run"` and `var.cloud_run_job_name != ""`.
   - Sets `CODEMENDER_GCP_REGION` to `var.gcp_region`
     in each target repository when
     `var.execution_mode == "cloud_run"` and `var.gcp_region != ""` and
     `var.gcp_region != "global"`.
1. **Self-Documenting Root `terraform/terraform.tfvars.example`:**
   - `terraform/terraform.tfvars.example` MUST be organized into 3 clearly
     commented sections with per-host subsections under Section 3:
     1. **Section 1: GCP Project & Identity Naming** (`gcp_project_id`,
        `gcp_region`, `gcp_service_account_id`, `gcp_wif_pool_id`,
        `gcp_wif_provider_id`).
     1. **Section 2: Execution Mode & Cloud Run Infrastructure**
        (`execution_mode = "cloud_run"` sample with `"local"` alternative,
        explaining that `"cloud_run"` automatically provisions
        `terraform/modules/gcp` and wires its outputs into active hosts, plus
        optional overrides and Cloud Run sizing/image settings).
     1. **Section 3: Configure Repo Host** (introductory header instructing
        operators to configure the subsection(s) for their repository host):
        - **Section 3.1: GitHub Configuration:** `github_scope_type`,
          `github_owner`, the single `github_repositories` list, a summary of
          bootstrapped repository secrets, variables, and labels, ambient
          `gh auth login` or `GITHUB_TOKEN` default auth, and the explicit
          `github_mgmt_token` override alongside root `github_app_*` support
          in [REQ-0002](#req-0002).
        - **Section 3.2: GitLab Configuration** (optional `gitlab` object with
          `url`, `allowed_group_ids`, and `allowed_project_ids`, plus
          `GITLAB_TOKEN` and post-apply manual setup notes).

#### Scenario: Bootstrapping Cloud Run Variables in Target Repositories

- **GIVEN** `var.execution_mode = "cloud_run"`,
  `var.github_repositories = ["repo-a", "test-org/repo-b"]`,
  `var.gcs_transit_bucket_name = "cm-transit-bucket"`,
  `var.cloud_run_job_name = "codemender-runner"`, and
  `var.gcp_region = "us-central1"` in `terraform/modules/github`
- **WHEN** `terraform plan` is executed
- **THEN** repository variables `CODEMENDER_GCS_TRANSIT_BUCKET`,
  `CODEMENDER_CLOUD_RUN_JOB_NAME`, and `CODEMENDER_GCP_REGION`
  are planned for both `"repo-a"` and
  `"repo-b"` alongside the standard WIF secrets and `codemender-scan` label.

______________________________________________________________________

### REQ-0007: Hermetic Terraform Test Suites {#req-0007}

The unified root `terraform/` module, `terraform/modules/wif/`,
`terraform/modules/github/`, and `terraform/modules/gcp/` MUST be verified by
hermetic `terraform test` suites:

1. **Root Hermetic Test Suites (`terraform/tests/root_test.tftest.hcl` &
   `terraform/tests/root_gcp_test.tftest.hcl`):**
   - `terraform/tests/root_test.tftest.hcl` (retained in distributed repos)
     MUST pass `terraform test` offline using `mock_provider "google"`,
     `mock_provider "google-beta"`, `mock_provider "github"`, and
     `mock_provider "gitlab"` without
     referencing `module.gcp`, covering:
     1. `execution_mode = "local"` (`module.wif` provisions
        `roles/aiplatform.user`, `module.github` wires OIDC scoping into
        `module.wif`, and GitHub App authentication is inactive).
     1. GitHub App provider authentication activation
        when `github_app_id`, `github_app_installation_id`, and
        `github_app_pem_file` are provided.
     1. Zero-host plan failure when no repository platform is configured,
        rejection of `"global"` or empty `gcp_region` in `cloud_run` mode for
        any active host, and multi-host root composition with GitHub and GitLab
        active together.
   - `terraform/tests/root_gcp_test.tftest.hcl` (excluded in local-mode
     distribution stripping alongside `terraform/modules/gcp/`,
     `terraform/gcp.tf`, and `terraform/gcp_override.tf`) MUST pass
     `terraform test` offline covering:
     1. `execution_mode = "cloud_run"` (`module.gcp` has count `1` and its
        bucket, job name, runtime SA, Artifact Registry, image URI, and Cloud
        Build command outputs resolve and wire into
        `module.wif` and `module.github`).
1. **WIF Child Module Hermetic Test Suite
   (`terraform/modules/wif/tests/wif_test.tftest.hcl`):**
   - MUST pass `terraform test` offline using only `mock_provider "google"`
     (with zero `github` provider dependencies) covering:
     1. `execution_mode = "local"` (verifying `codemender-wif-*` default
        IDs, generic OIDC pool/provider attributes, `roles/aiplatform.user`,
        principal subpath binding, and zero Cloud Run/GCS bindings).
     1. `execution_mode = "cloud_run"` (verifying `run.googleapis.com` and
        `storage.googleapis.com` enabled, `roles/aiplatform.user` omitted on
        `CoordinatorSa`, job-scoped `roles/run.jobsExecutorWithOverrides`,
        project-level `roles/run.viewer`, GCS transit bucket
        `roles/storage.objectUser`, and `WorkerSa`-scoped
        `roles/iam.serviceAccountUser` bindings with zero `roles/run.developer`
        per [REQ-0004](#req-0004)).
     1. Multiple principal subpaths (`wif_principal_subpaths` creating one
        `roles/iam.workloadIdentityUser` binding per subpath).
     1. Validation failures (`expect_failures = [var.gcs_transit_bucket_name]`
        when `execution_mode = "cloud_run"` and `gcs_transit_bucket_name = ""`,
        `expect_failures = [var.execution_mode]` on invalid mode, empty
        `oidc_attribute_condition`, and wildcard `wif_principal_subpaths`).
1. **GitHub Child Module Hermetic Test Suite
   (`terraform/modules/github/tests/github_test.tftest.hcl`):**
   - MUST pass `terraform test` offline using only `mock_provider "github"`
     (with zero `google` provider dependencies) covering:
     1. `execution_mode = "local"` (verifying org-scoped OIDC outputs,
        GitHub secrets/variables/label from `var.github_repositories`, and zero
        Cloud Run repository variables).
     1. `execution_mode = "cloud_run"` (verifying Cloud Run GitHub repository
        variables `CODEMENDER_GCS_TRANSIT_BUCKET`,
        `CODEMENDER_CLOUD_RUN_JOB_NAME`, and `CODEMENDER_GCP_REGION`).
     1. Repository list scoping (`github_scope_type = "repositories"` and
        `github_repositories` normalization of mixed `"repo"`, `"owner/repo"`,
        and full GitHub URL entries into `full_repo_names`, `short_repo_names`,
        `oidc_attribute_condition`, and `wif_principal_subpaths`).
     1. Validation failures (`expect_failures = [var.github_repositories]` when
        `github_scope_type = "repositories"` and `github_repositories = []`,
        missing `github_owner` when required, and
        `expect_failures = [var.gcs_transit_bucket_name]` when
        `execution_mode = "cloud_run"` and `gcs_transit_bucket_name = ""`).
1. **GCP Child Module Hermetic Test Suites
   (`terraform/modules/gcp/tests/*.tftest.hcl`):**
   - MUST pass `terraform test` offline in `terraform/modules/gcp`.

#### Scenario: Running `terraform test` Across Root and Child Modules

- **GIVEN** `terraform/`, `terraform/modules/wif`,
  `terraform/modules/github`, and `terraform/modules/gcp` are initialized with
  `terraform init -backend=false`
- **WHEN** `terraform test` is executed in `terraform/`,
  `terraform/modules/wif`, `terraform/modules/github`, and
  `terraform/modules/gcp`
- **THEN** all test suites pass with 0 failures.
