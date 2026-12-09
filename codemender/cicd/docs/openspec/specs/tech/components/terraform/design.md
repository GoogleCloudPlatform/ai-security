<!--
sdd_spec_id: docs/openspec/specs/tech/components/terraform/spec.md
sdd_level: COMPONENT
sdd_implements:
  - docs/openspec/specs/tech/systems/codemender-runner/spec.md
  - docs/openspec/specs/tech/systems/distributed-execution-and-transit/spec.md
  - docs/openspec/specs/tech/systems/security-and-trust-zones/spec.md
sdd_extends: NONE
-->

# Terraform Component Design: Unified Terraform Root & Composable WIF, GitHub & GCP Modules (`terraform/` & `terraform/modules/{wif,github,gcp}`)

## Context

CodeMender supports two primary GitHub Actions execution topologies as defined
in [ADR-0005](../../../../../adr/ADR-0005.md)
and the
[Distributed Execution and Transit System Design](../../systems/distributed-execution-and-transit/design.md):

1. **Local Execution on the GitHub Actions Runner
   (`execution_mode = "local"`):** The composite action runs `cm-runner`
   (`LocalDockerLauncher`) directly on the GitHub Actions runner and
   authenticates to Google Cloud via Workload Identity Federation (WIF) to
   invoke Vertex AI Gemini models (`roles/aiplatform.user`).
1. **Remote Execution via Cloud Run Jobs (`execution_mode = "cloud_run"`):** The
   composite action packages the repository snapshot, uploads it to a GCS
   transit bucket (`gs://<bucket>/<run_id>/`), executes the isolated Cloud Run
   Job (via the Cloud Run v2 Jobs API with `--cache-uri` and `--task-id`
   container overrides), and downloads the resulting execution receipt and
   SARIF/patch artifacts.

Summary: Rather than forcing operators to run `terraform apply` across separate
directories and manually copy output values between them, or mixing Google
Cloud WIF configuration with repository host settings in a single module, this
design establishes `terraform/` as the single root Terraform entrypoint
composing three focused child modules:

1. `terraform/modules/wif/`: Repo-host-agnostic Google Cloud Workload Identity
   Federation and mode-aware Caller Service Account IAM (`hashicorp/google`
   only).
1. `terraform/modules/github/`: GitHub OIDC trust scoping and optional GitHub
   repository secret, variable, and label bootstrap (`integrations/github`
   only).
1. `terraform/modules/gcp/`: Cloud Run v2 Jobs, Artifact Registry, optional
   Cloud Build and VPC/NAT egress, GCS transit/reports bucket, and dedicated
   runtime Service Account.

Governed by the [Terraform Component Specification](spec.md),
[ADR-0005](../../../../../adr/ADR-0005.md),
the [CodeMender Runner System Design](../../systems/codemender-runner/design.md),
the [Distributed Execution and Transit System Design](../../systems/distributed-execution-and-transit/design.md),
and the [Security and Trust Zones System Design](../../systems/security-and-trust-zones/design.md).

## Goals / Non-Goals

### Goals

- Provide a single root Terraform entrypoint at `terraform/` (with
  `terraform/terraform.tfvars.example`) that composes child modules under
  `terraform/modules/wif/`, `terraform/modules/github/`, and
  `terraform/modules/gcp/`, standardizing default GCP WIF resource identifiers
  on `codemender-wif-sa`, `codemender-wif-pool`, and `codemender-wif-provider`.
- Keep `terraform/modules/wif/` 100% independent of the repository hosting
  platform (`hashicorp/google` provider only, accepting generic
  `oidc_issuer_uri`, `oidc_attribute_mapping`, `oidc_attribute_condition`, and
  `wif_principal_subpaths` inputs) while isolating all GitHub OIDC scoping and
  GitHub repository bootstrap (`integrations/github` provider only) inside
  `terraform/modules/github/`.
- Support both `"local"` (default) and `"cloud_run"` execution modes via
  `var.execution_mode`:
  - In `"local"` mode, `module.wif` and `module.github` are provisioned
    (`module.gcp` has `count = 0`).
  - In `"cloud_run"` mode, root `terraform/` automatically provisions
    `module.gcp[0]` and wires its outputs (`reports_bucket_name`,
    `runner_job_name`, `runner_service_account_email`) into `module.wif` and
    `module.github`.
- Isolate `module "gcp"`, its local overrides, and its outputs in
  `terraform/gcp.tf`, `terraform/gcp_override.tf`, and
  `terraform/tests/root_gcp_test.tftest.hcl` so local-mode customer
  distributions ([GitHub Component Specification](../github/spec.md)) can omit
  Cloud Run files cleanly with zero dangling local, module, or output
  references.
- Enforce transit and execution
  ([Distributed Execution & Transit](../../systems/distributed-execution-and-transit/design.md)
  and
  [Security & Trust Zones](../../systems/security-and-trust-zones/design.md))
  least-privilege separation in `cloud_run` mode: the Zone 1 WIF
  `CoordinatorSa` (`codemender-wif-sa`) receives bucket-scoped GCS transit
  access (`roles/storage.objectUser`) plus job-scoped
  `roles/run.jobsExecutorWithOverrides` and `roles/run.viewer` (with zero
  `roles/run.developer`, zero `roles/iam.serviceAccountUser` `actAs`, and zero
  `roles/aiplatform.user`), while the dedicated Zone 2 Cloud Run `WorkerSa`
  receives `roles/aiplatform.user`, `roles/logging.logWriter`, and write-once
  `roles/storage.objectCreator` + `roles/storage.objectViewer`.
- Replace dual repository lists with a single `var.github_repositories` list
  with no fallback logic in `terraform/modules/github/`, automatically
  normalizing `"repo"`, `"owner/repo"`, and full GitHub URL entries into
  `owner/repo` (`local.full_repo_names`) for GCP WIF OIDC conditions/IAM and
  `repo` (`local.short_repo_names`) for GitHub repository secrets, variables,
  and labels.
- Support 3 GitHub provider authentication methods in root
  `terraform/provider.tf`: GitHub App (`app_auth`), explicit
  `github_mgmt_token`, or ambient `gh auth login` / `GITHUB_TOKEN`.
- Verify root and all child modules (`wif`, `github`, `gcp`) offline via
  `terraform test`.

### Non-Goals

- Storing long-lived GCP Service Account JSON keys or GitHub Actions runtime
  private keys (`GH_APP_PRIVATE_KEY`) in Terraform state.

## Decisions

### Decision 1: Single Root `terraform/` Entrypoint, Repo-Host-Agnostic `terraform/modules/wif`, and Dedicated `terraform/modules/github` & `terraform/modules/gcp` Hierarchy {#decision-1}

**Implements:** [REQ-0001](spec.md#req-0001), [REQ-0007](spec.md#req-0007)

- **Choice:** Make `terraform/` the single root module where operators run
  `terraform init`, `terraform plan`, `terraform apply`, and `terraform test`,
  and split child modules by cloud/platform concern under
  `terraform/modules/wif/` (repo-host-agnostic GCP WIF & caller IAM, including
  `moved` blocks from `google_iam_workload_identity_pool.github_pool` to
  `wif_pool` and `google_iam_workload_identity_pool_provider.github_provider`
  to `wif_provider`), `terraform/modules/github/` (GitHub OIDC scoping & GitHub
  repository bootstrap, paired with root `moved` blocks in `terraform/main.tf`
  from `module.wif.github_*` to `module.github.github_*`), and
  `terraform/modules/gcp/` (Cloud Run & GCS). Remove concrete
  `provider "..." {}` blocks from all child modules so they only declare
  `required_providers` (`hashicorp/google` in `wif`, `hashicorp/google` +
  `hashicorp/google-beta` in `gcp`, and `integrations/github` in `github`) and
  inherit providers from root `terraform/provider.tf`.
- **Alternatives Considered:**
  - *Keep `github.tf` and GitHub OIDC rules inside `terraform/modules/wif/`:*
    Mixes Google Cloud IAM concerns with GitHub repository settings, forces
    `terraform/modules/wif` to depend on `integrations/github`, and prevents
    reusing `terraform/modules/wif` across other repository hosting platforms
    such as GitLab.
  - *Separate sibling root directories (`terraform/wif/` and `terraform/gcp/`):*
    Forces `cloud_run` operators to run `terraform apply` twice in separate
    directories and manually copy `reports_bucket_name`, `runner_job_name`, and
    runtime Service Account emails between directories.
  - *Keep concrete `provider "google"` blocks inside child modules:* Prevents
    Terraform from using `count` or `for_each` on `module "gcp"` in root
    `terraform/gcp.tf`.
- **Rationale:** Separating `terraform/modules/wif` (`hashicorp/google` only,
  enforcing non-empty CEL `oidc_attribute_condition` and wildcard-free
  `attribute.<name>/<value>` `wif_principal_subpaths`) from
  `terraform/modules/github` (`integrations/github` only) ensures each child
  module has a single responsibility and provider dependency. In root
  `terraform/main.tf`, `module.github` computes GitHub OIDC trust parameters
  (`oidc_issuer_uri`, `oidc_attribute_mapping`, `oidc_attribute_condition`, and
  `wif_principal_subpaths`) from `var.github_*` and passes them into
  `module.wif`, while `module.wif` provisions the GCP Workload Identity Pool,
  Provider, and Caller Service Account and passes
  `gcp_workload_identity_provider` and `gcp_service_account` back into
  `module.github` to populate GitHub Actions secrets. Because Terraform
  resolves dependencies at the individual variable/local/resource level rather
  than the module block boundary, this bidirectional value flow is completely
  acyclic in Terraform's DAG.

### Decision 2: Isolating `module "gcp"` in `terraform/gcp.tf` & `terraform/gcp_override.tf` for Zero-Dangling-Reference Distribution Stripping {#decision-2}

**Implements:** [REQ-0005](spec.md#req-0005), [REQ-0007](spec.md#req-0007)

- **Choice:**
  1. In `terraform/main.tf`, declare default empty hook locals
     (`gcp_module_bucket_name = ""`, `gcp_module_job_name = ""`,
     `gcp_module_runtime_sa_emails = []`) and instantiate `module "wif"` and
     `module "github"` referencing those locals.
  1. In `terraform/outputs.tf`, export only the `module.wif` and
     `module.github` outputs (`gcp_workload_identity_provider`,
     `gcp_service_account`, `execution_mode`, and
     `next_step_private_key_injection`).
  1. In `terraform/gcp.tf`, instantiate `module "gcp"`
     (`source = "./modules/gcp"`, `count = var.execution_mode == "cloud_run" ? 1 : 0`)
     and export the conditional Cloud Run outputs
     (`cloud_run_reports_bucket_name`, `cloud_run_job_name`,
     `cloud_run_artifact_registry_repository`, `cloud_run_image_uri`,
     `next_step_cloud_build_command`).
  1. In `terraform/gcp_override.tf`, use Terraform's native `_override.tf`
     merging to override `local.gcp_module_bucket_name`,
     `local.gcp_module_job_name`, and `local.gcp_module_runtime_sa_emails` with
     `module.gcp[0]`'s outputs when `var.execution_mode == "cloud_run"`.
  1. Split root tests into `terraform/tests/root_test.tftest.hcl` (no
     `module.gcp` references) and `terraform/tests/root_gcp_test.tftest.hcl`
     (Cloud Run wiring tests).
- **Alternatives Considered:**
  - *Hardcoding `module.gcp[0]` references directly inside `terraform/main.tf`
    or `terraform/outputs.tf`:* If local-mode distribution stripping excludes
    `terraform/modules/gcp/` and `terraform/gcp.tf`, `terraform validate` and
    `terraform test` in the distributed repo would fail with `Reference to
    undeclared local value` or `Reference to undeclared module`.
- **Rationale:** Using Terraform's native `_override.tf` merging in
  `terraform/gcp_override.tf` alongside `terraform/gcp.tf` and
  `terraform/tests/root_gcp_test.tftest.hcl` allows local-mode distribution
  stripping to simply exclude `terraform/modules/gcp/`, `terraform/gcp.tf`,
  `terraform/gcp_override.tf`, and `terraform/tests/root_gcp_test.tftest.hcl`
  with zero file rewriting, while leaving `terraform/` in the distributed
  repository 100% valid for `terraform init`, `terraform validate`, and
  `terraform test`.

### Decision 3: Single `var.github_repositories` List With Zero Fallbacks in `terraform/modules/github` {#decision-3}

**Implements:** [REQ-0001](spec.md#req-0001), [REQ-0002](spec.md#req-0002), [REQ-0006](spec.md#req-0006)

- **Choice:** Replace `wif_allowed_repositories` and
  `target_github_repositories` with a single `var.github_repositories`
  (`list(string)`, `default = []`) variable with no fallback logic. Strip
  optional `http(s)://github.com/` prefixes, trailing `/`, and `.git` suffixes
  from `var.github_owner` (`local.normalized_github_owner`) and
  `var.github_repositories` (`local.normalized_repos`) in
  `terraform/modules/github`, enforce via input validation that
  `var.github_owner` is provided whenever `github_scope_type` is `"org"`/`"user"`
  or `github_repositories` contains unqualified short names, and derive:
  - `local.full_repo_names`:
    `strcontains(r, "/") ? r : "${local.normalized_github_owner}/${r}"`
    (used to construct `oidc_attribute_condition` and `wif_principal_subpaths`
    when `github_scope_type == "repositories"`).
  - `local.short_repo_names`:
    `element(reverse(split("/", r)), 0)` (used for GitHub repository secrets,
    variables, and labels in `terraform/modules/github/github.tf`).
- **Alternatives Considered:**
  - *Two separate list variables (`wif_allowed_repositories` and
    `target_github_repositories`) with fallback logic:* Confuses operators who
    have to specify the same repositories twice (once as `"owner/repo"` and
    once as `"repo"`).
- **Rationale:** A single `github_repositories` list that accepts `"repo"`,
  `"owner/repo"`, or full GitHub URLs eliminates configuration drift:
  - When `github_scope_type = "repositories"`, `github_repositories` defines
    both the WIF OIDC trust perimeter (`local.full_repo_names`) and the repos
    bootstrapped with secrets/variables/labels (`local.short_repo_names`), and
    validation enforces `length(var.github_repositories) > 0`.
  - When `github_scope_type = "org"` or `"user"`, WIF trusts the entire
    org/user while `github_repositories` optionally lists specific repos to
    bootstrap with GitHub secrets/variables/labels (or `[]` to skip GitHub API
    calls entirely).

### Decision 4: Mode-Switched Three-SA Least-Privilege IAM (`LocalWifSa` vs. `CoordinatorSa` + `WorkerSa`) {#decision-4}

**Implements:** [REQ-0003](spec.md#req-0003), [REQ-0004](spec.md#req-0004), [REQ-0005](spec.md#req-0005)

- **Choice:** Gate API enablement and IAM bindings on `var.execution_mode`:
  - In `"local"` mode (`LocalWifSa`, default `codemender-wif-sa`): enable
    `aiplatform.googleapis.com` and bind only `roles/aiplatform.user` to
    `google_service_account.runner_sa` (with zero Cloud Run, GCS, or `actAs`
    permissions).
  - In `"cloud_run"` mode: split privileges strictly across Zone 1
    `CoordinatorSa` (`terraform/modules/wif`, default `codemender-wif-sa`) and
    Zone 2 `WorkerSa` (`terraform/modules/gcp`, default `<prefix>-runner-sa`):
    1. **`CoordinatorSa`:** Enable `run.googleapis.com` and
       `storage.googleapis.com` (omitting `aiplatform.googleapis.com`), bind
       job-scoped `roles/run.jobsExecutorWithOverrides` (for `--cache-uri` and
       `--task-id` overrides) and `roles/run.viewer` (for polling and abort
       cancellation) on the Cloud Run Job, and bind bucket-scoped
       `roles/storage.objectUser` on `var.gcs_transit_bucket_name`, omitting
       `roles/aiplatform.user`, `roles/run.developer`, and
       `roles/iam.serviceAccountUser` (`iam.serviceAccounts.actAs`) on
       `WorkerSa`.
    1. **`WorkerSa`:** Bind `google_service_account.runner_sa` directly to
       `google_cloud_run_v2_job.runner` at deploy time and grant strictly
       `roles/aiplatform.user`, `roles/logging.logWriter`, and write-once
       `roles/storage.objectCreator` + `roles/storage.objectViewer` on the GCS
       transit bucket ([ArtifactCache REQ-0005](../artifact-cache/spec.md#req-0005)).
- **Rationale:** Aligns IAM bindings strictly with
  [Security and Trust Zones Decision 3](../../systems/security-and-trust-zones/design.md#decision-3-mode-switched-least-privilege-gcp-wif-local-single-sa-vs-cloud_run-coordinatorworker-dual-sa-split)
  and the [Distributed Execution and Transit System Design](../../systems/distributed-execution-and-transit/design.md)
  while preventing job-definition tampering, cross-run transit overwrite/deletion
  from Zone 2, and custom IAM role tombstones.

> [!NOTE]
> Live Terraform configurations in `terraform/modules/{wif,gcp}/iam.tf` (along with `tests/{wif,iam}_test.tftest.hcl` and Section 2 comments in `terraform/terraform.tfvars.example`) currently still bind legacy `roles/run.developer` plus `roles/iam.serviceAccountUser` (`actAs` via `var.cloud_run_runtime_sa_emails`) on `CoordinatorSa` and `roles/storage.objectUser` (`runner_reports_admin`) on `WorkerSa`, tracked independently to converge onto Decision 4 and [Security and Trust Zones Decision 3](../../systems/security-and-trust-zones/design.md#decision-3-mode-switched-least-privilege-gcp-wif-local-single-sa-vs-cloud_run-coordinatorworker-dual-sa-split).

### Decision 5: Three-Tier GitHub Provider Authentication (`app_auth`, Token, Ambient CLI) {#decision-5}

**Implements:** [REQ-0002](spec.md#req-0002), [REQ-0006](spec.md#req-0006)

- **Choice:** Configure `provider "github"` in root `terraform/provider.tf`
  (normalizing `var.github_owner` via `local.normalized_github_owner`)
  using `local.use_github_app_auth = (var.github_app_id != "" && var.github_app_installation_id != "" && var.github_app_pem_file != "")`
  with a conditional `dynamic "app_auth"` block that accepts either a file path
  (`fileexists(pathexpand(...)) ? file(...) : ...`) or raw PEM content in
  `var.github_app_pem_file`.
- **Rationale:** Supports automated CI/production Terraform pipelines that
  authenticate via a GitHub App installation (`app_auth`), token-based
  automation (`github_mgmt_token`), and local interactive developer workflows
  (`gh auth login` or `GITHUB_TOKEN` environment variable, documented alongside
  `github_mgmt_token` in Section 4 of `terraform/terraform.tfvars.example`)
  without requiring code edits to `provider.tf`.

## Architecture

### Unified Root & Child Module Composition (`local` vs. `cloud_run`)

```mermaid
flowchart TD
    subgraph Root["Root Entrypoint (terraform/)"]
        tfvars["terraform.tfvars\n(execution_mode, github_repositories, auth)"]
        prov["provider.tf\ngoogle / google-beta / github (app_auth | token | gh CLI)"]
        main["main.tf (module.wif + module.github + default empty hook locals)"]
        gcp_tf["gcp.tf + gcp_override.tf\n(module.gcp[0] + local overrides + cloud_run_* outputs)"]
    end

    subgraph GCPMod["terraform/modules/gcp (count = cloud_run ? 1 : 0)"]
        gcp_bucket["google_storage_bucket.reports"]
        gcp_job["google_cloud_run_v2_job.runner"]
        gcp_sas["WorkerSa (runner_sa)\naiplatform.user, logging.logWriter,\nobjectCreator + objectViewer"]
    end

    subgraph WIFMod["terraform/modules/wif (google provider ONLY)"]
        pool["WIF Pool & OIDC Provider\n(codemender-wif-pool / codemender-wif-provider)\nGeneric OIDC & principal subpaths"]
        wif_sa["WIF Caller SA (codemender-wif-sa:\nLocalWifSa / CoordinatorSa)"]
    end

    subgraph GHMod["terraform/modules/github (github provider ONLY)"]
        gh_oidc["GitHub OIDC Scoping Locals\n(local.full_repo_names, issuer, mapping, condition)"]
        gh_boot["GitHub Repo Bootstrap (github.tf)\nlocal.short_repo_names"]
    end

    tfvars --> prov
    tfvars --> main
    tfvars --> gcp_tf
    gcp_tf -->|"Provisioned when cloud_run"| GCPMod
    GCPMod -->|"Auto-wired via gcp_override.tf:\nreports_bucket_name, runner_job_name,\n[runner_sa]"| main
    main --> WIFMod
    main --> GHMod
    GHMod -->|"oidc_issuer_uri, oidc_attribute_mapping,\noidc_attribute_condition, wif_principal_subpaths"| WIFMod
    WIFMod -->|"gcp_workload_identity_provider,\ngcp_service_account"| GHMod
```

### Mode-Aware WIF Identity & Access Topology

```mermaid
flowchart TD
    subgraph GHA["GitHub Actions Runner (OIDC Token)"]
        workflow["CodeMender Workflow\n(.github/workflows/codemender-cicd-scan.yml)"]
    end

    subgraph WIF["terraform/modules/wif"]
        pool["Workload Identity Pool & OIDC Provider\n(codemender-wif-pool / codemender-wif-provider)\nConfigured via generic OIDC inputs"]
        sa["WIF Caller Service Account\n(codemender-wif-sa: LocalWifSa / CoordinatorSa)"]
        mode{"var.execution_mode"}
    end

    subgraph LocalMode["execution_mode = 'local' (Default)"]
        vertex["Vertex AI API\n(aiplatform.googleapis.com)\nroles/aiplatform.user"]
    end

    subgraph CloudRunMode["execution_mode = 'cloud_run' (Auto-wired with module.gcp[0])"]
        gcs["GCS Transit Bucket\n(var.gcs_transit_bucket_name)\nCoordinatorSa: roles/storage.objectUser\nWorkerSa: objectCreator + objectViewer"]
        cr_job["Cloud Run Job\n(var.cloud_run_job_name)\nCoordinatorSa: roles/run.jobsExecutorWithOverrides + roles/run.viewer"]
        runtime_sa["Cloud Run WorkerSa (runner_sa)\n(Bound at deploy time; zero actAs on CoordinatorSa)"]
        cr_vertex["Vertex AI & Cloud Logging\n(Called by Cloud Run WorkerSa)"]
    end

    workflow -->|"OIDC Token Exchange"| pool
    pool -->|"roles/iam.workloadIdentityUser"| sa
    sa --> mode

    mode -->|"'local'"| vertex
    mode -->|"'cloud_run'"| gcs
    mode -->|"'cloud_run'"| cr_job
    cr_job -->|"Bound at deploy time"| runtime_sa
    runtime_sa -->|"objectCreator + objectViewer"| gcs
    runtime_sa -->|"roles/aiplatform.user + roles/logging.logWriter\n(Owned by terraform/modules/gcp)"| cr_vertex
```

### Module & File Inventory

| File Path                                               | Responsibility                                                                                                                                                                                                                   |
| :------------------------------------------------------ | :------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `terraform/provider.tf`                                 | Root Terraform version/provider requirements and concrete `google`, `google-beta`, and `github` (`app_auth` / `github_mgmt_token` / ambient CLI) provider blocks.                                                                |
| `terraform/main.tf`                                     | Declares default empty Cloud Run hook locals (`gcp_module_bucket_name = ""`, `gcp_module_job_name = ""`, `gcp_module_runtime_sa_emails = []`), instantiates `module "wif"` (`./modules/wif`) and `module "github"` (`./modules/github`), and declares `moved` blocks from `module.wif.github_*` to `module.github.github_*`. |
| `terraform/gcp.tf`                                      | Instantiates `module "gcp"` (`source = "./modules/gcp"`, `count = var.execution_mode == "cloud_run" ? 1 : 0`) and exports conditional Cloud Run outputs (`cloud_run_reports_bucket_name`, `cloud_run_job_name`, `cloud_run_artifact_registry_repository`, `cloud_run_image_uri`, `next_step_cloud_build_command`). Stripped in dist. |
| `terraform/gcp_override.tf`                             | Uses native `_override.tf` merging to override `local.gcp_module_*` in `main.tf` with `module.gcp[0]` outputs when `execution_mode == "cloud_run"`. Stripped in local-mode distribution stripping for customer repos.            |
| `terraform/variables.tf`                                | Root input variables covering GCP project/naming, `execution_mode`, Cloud Run parameters, single `github_repositories` list, and GitHub App / token authentication variables.                                                    |
| `terraform/outputs.tf`                                  | Re-exports `gcp_workload_identity_provider`, `gcp_service_account`, and `execution_mode` from `module.wif` and `next_step_private_key_injection` from `module.github` with zero `module.gcp` references.                         |
| `terraform/terraform.tfvars.example`                    | Self-documenting 4-section configuration guide for `local` and `cloud_run` modes, `github_repositories`, and GitHub provider authentication.                                                                                     |
| `terraform/tests/root_test.tftest.hcl`                  | Hermetic `terraform test` suite (retained in dist) verifying root `local` mode, `module.wif` + `module.github` composition, and `local.use_github_app_auth` without referencing `module.gcp`.                                    |
| `terraform/tests/root_gcp_test.tftest.hcl`              | Hermetic `terraform test` suite (stripped in dist) verifying root `cloud_run` automatic output wiring from `module.gcp[0]` to `module.wif` and `module.github`.                                                                  |
| `terraform/modules/wif/provider.tf`                     | Child module `required_providers` declaration (`hashicorp/google` only) with no concrete `provider` blocks or `github` dependency.                                                                                               |
| `terraform/modules/wif/variables.tf`                    | Repo-host-agnostic child module inputs and validation rules (`execution_mode`, `gcs_transit_bucket_name` required when `cloud_run`, `oidc_issuer_uri`, `oidc_attribute_mapping`, non-empty CEL `oidc_attribute_condition`, wildcard-free `wif_principal_subpaths`). |
| `terraform/modules/wif/apis.tf`                         | Enables baseline IAM/STS APIs plus mode-specific APIs (`aiplatform.googleapis.com` in `local` mode; `run.googleapis.com` and `storage.googleapis.com` in `cloud_run` mode).                                                      |
| `terraform/modules/wif/iam.tf`                          | Provisions `runner_sa`, generic WIF Pool (`wif_pool`) & OIDC Provider (`wif_provider`), `wif_principal_binding`, mode-specific `local` vs. `cloud_run` IAM bindings, and `moved` blocks from `github_pool` / `github_provider`.  |
| `terraform/modules/wif/outputs.tf`                      | Exports `gcp_workload_identity_provider`, `gcp_service_account`, and `execution_mode`.                                                                                                                                           |
| `terraform/modules/wif/tests/wif_test.tftest.hcl`       | Hermetic `terraform test` suite for `terraform/modules/wif` using only `mock_provider "google"`.                                                                                                                                 |
| `terraform/modules/github/provider.tf`                  | Child module `required_providers` declaration (`integrations/github` only) with no concrete `provider` blocks or `google` dependency.                                                                                            |
| `terraform/modules/github/variables.tf`                 | GitHub child module inputs and validation rules (`github_scope_type`, conditional `github_owner`, single `github_repositories` required when `github_scope_type == "repositories"`, `github_app_id`, `gcp_project_id`, `gcp_region`, `gcp_workload_identity_provider`, `gcp_service_account`, `execution_mode`, `gcs_transit_bucket_name`, `cloud_run_job_name`). |
| `terraform/modules/github/github.tf`                    | Normalizes `var.github_owner` and `var.github_repositories` into `local.full_repo_names` and `local.short_repo_names`, computes GitHub OIDC scoping locals, and provisions `codemender-scan` label, `CODEMENDER_WORKLOAD_IDENTITY_PROVIDER` and `CODEMENDER_SERVICE_ACCOUNT` secrets, `CODEMENDER_GCP_PROJECT_ID` variable, and (in `cloud_run` mode) `CODEMENDER_GCS_TRANSIT_BUCKET`, `CODEMENDER_CLOUD_RUN_JOB_NAME`, and `CODEMENDER_GCP_REGION` variables. |
| `terraform/modules/github/outputs.tf`                   | Exports `oidc_issuer_uri`, `oidc_attribute_mapping`, `oidc_attribute_condition`, `wif_principal_subpaths`, `full_repo_names`, `short_repo_names`, and `next_step_private_key_injection`.                                         |
| `terraform/modules/github/tests/github_test.tftest.hcl` | Hermetic `terraform test` suite for `terraform/modules/github` using only `mock_provider "github"`.                                                                                                                              |
| `terraform/modules/gcp/`                                | Child module (`apis.tf`, `compute.tf`, `iam.tf`, `outputs.tf`, `provider.tf`, `storage.tf`, `variables.tf`, `vpc.tf`, `tests/*.tftest.hcl`) provisioning Cloud Run v2 Job, Artifact Registry, optional Cloud Build (`cloudbuild.yaml`) & VPC/NAT, GCS transit bucket, and `WorkerSa`, exporting `runner_service_account_email`, `reports_bucket_name`, `reports_bucket_url`, `runner_job_name`, `region`, `nat_ip`, `artifact_registry_repository` / `cloud_run_artifact_registry_repository`, `runner_image_uri` / `cloud_run_image_uri`, and `next_step_cloud_build_command`. |

## Risks / Trade-offs

- **Bidirectional Module Wiring Between `module.wif` and `module.github`** →
  `module.wif` consumes OIDC scoping outputs from `module.github`, while
  `module.github` consumes `gcp_workload_identity_provider` and
  `gcp_service_account` outputs from `module.wif`.
  - *Mitigation:* In `terraform/modules/github/`, the OIDC scoping outputs
    (`oidc_issuer_uri`, `oidc_attribute_mapping`, `oidc_attribute_condition`,
    `wif_principal_subpaths`) depend exclusively on `var.github_scope_type`,
    `var.github_owner`, and `var.github_repositories` and never reference
    `var.gcp_workload_identity_provider` or `var.gcp_service_account`.
    Terraform's dependency graph operates on individual expressions rather than
    whole module blocks, ensuring zero cycles verified by `terraform validate`
    and `terraform test`.
- **Upgrading Existing Deployments Across WIF Resource Renames and
  `module.github` Extraction** → Extracting GitHub resources out of
  `module.wif` into `module.github` and renaming `github_pool` /
  `github_provider` to `wif_pool` / `wif_provider` changes resource addresses in
  Terraform state.
  - *Mitigation:* Declarative `moved` blocks in `terraform/main.tf` and
    `terraform/modules/wif/iam.tf` migrate existing state addresses in-place
    during `terraform plan` / `terraform apply` without recreating live WIF
    pools, OIDC providers, or GitHub secrets/variables/labels.

## Deployment & Rollback

- **Deployment:** Compose root `terraform/` (`main.tf`, `gcp.tf`,
  `gcp_override.tf`, `variables.tf`, `outputs.tf`, `provider.tf`,
  `terraform.tfvars.example`, `tests/root_test.tftest.hcl`,
  `tests/root_gcp_test.tftest.hcl`) with `terraform/modules/wif/`,
  `terraform/modules/github/`, and `terraform/modules/gcp/`, update
  documentation and distribution references
  ([GitHub Component Specification](../github/spec.md)), and verify all four
  test suites via `terraform test`.
- **Verification:**
  - `terraform -chdir=terraform init -backend=false && terraform -chdir=terraform test`
  - `terraform -chdir=terraform/modules/wif init -backend=false && terraform -chdir=terraform/modules/wif test`
  - `terraform -chdir=terraform/modules/github init -backend=false && terraform -chdir=terraform/modules/github test`
  - `terraform -chdir=terraform/modules/gcp init -backend=false && terraform -chdir=terraform/modules/gcp test`
- **Rollback:** Revert the commit.

## Open Questions

- None.
