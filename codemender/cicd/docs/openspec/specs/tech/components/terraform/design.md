<!--
sdd_spec_id: docs/openspec/specs/tech/components/terraform/spec.md
sdd_level: COMPONENT
sdd_implements:
  - docs/openspec/specs/tech/systems/codemender-runner/spec.md
  - docs/openspec/specs/tech/systems/distributed-execution-and-transit/spec.md
  - docs/openspec/specs/tech/systems/security-and-trust-zones/spec.md
sdd_extends: NONE
-->

# Terraform Component Design: Unified Multi-Host Terraform Root & Composable WIF, Platform & GCP Modules (`terraform/` & `terraform/modules/{wif,github,gitlab,gcp}`)

## Context

CodeMender supports two primary execution topologies across supported CI/CD
platforms as defined in [ADR-0005](../../../../../adr/ADR-0005.md) and the
[Distributed Execution and Transit System Design](../../systems/distributed-execution-and-transit/design.md):

1. **Local Execution on the GitHub Actions Runner
   (`execution_mode = "local"`):** The GitHub Actions composite action runs
   `cm-runner` (`LocalDockerLauncher`) directly on the runner and authenticates
   to Google Cloud via Workload Identity Federation (WIF) to invoke Vertex AI
   Gemini models (`roles/aiplatform.user`).
1. **Remote Execution via Cloud Run Jobs (`execution_mode = "cloud_run"`):** The
   CI/CD workflow packages the repository snapshot, uploads it to a GCS transit
   bucket (`gs://<bucket>/<run_id>/`), executes the isolated Cloud Run Job (via
   the Cloud Run v2 Jobs API with `--cache-uri` and `--task-id` container
   overrides), and downloads the resulting execution receipt and SARIF/patch
   artifacts.

Summary: Rather than forcing operators to run `terraform apply` across separate
directories and manually copy output values between them, or mixing Google
Cloud WIF configuration with repository host settings in a single module, this
design establishes `terraform/` as the single multi-host root Terraform
entrypoint composing focused child modules:

1. `terraform/modules/wif/`: Repo-host-agnostic Google Cloud Workload Identity
   Federation and mode-aware Caller Service Account IAM (`hashicorp/google`
   only).
1. `terraform/modules/github/`: GitHub OIDC trust scoping and optional GitHub
   repository secret, variable, and label bootstrap (`integrations/github`
   only).
1. `terraform/modules/gitlab/`: GitLab OIDC trust scoping and GitLab group and
   project CI/CD variable setup (`gitlabhq/gitlab` only; see
   [Terraform (GitLab) Component Design](../terraform-gitlab/design.md)).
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

- Provide a single multi-host root Terraform entrypoint at `terraform/` (with
  `terraform/terraform.tfvars.example`) that composes child modules under
  `terraform/modules/wif/`, `terraform/modules/github/`,
  `terraform/modules/gitlab/`, and `terraform/modules/gcp/`, preserving
  GitHub's default GCP WIF identifiers (`codemender-wif-sa`,
  `codemender-wif-pool`, `codemender-wif-provider`) while isolating GitLab onto
  `codemender-gitlab-wif-*` identifiers.
- Keep `terraform/modules/wif/` 100% independent of the repository hosting
  platform (`hashicorp/google` provider only, accepting generic
  `oidc_issuer_uri`, `oidc_attribute_mapping`, `oidc_attribute_condition`, and
  `wif_principal_subpaths` inputs) while isolating each platform's OIDC scoping
  and bootstrap in its own child module (`terraform/modules/github/` with
  `integrations/github` only, and `terraform/modules/gitlab/` with
  `gitlabhq/gitlab` only).
- Support both `"local"` and `"cloud_run"` execution
  modes via `var.execution_mode`:
  - In `"local"` mode, `module.wif["github"]` and `module.github[0]` are
    provisioned (`module.gcp` has `count = 0`).
  - In `"cloud_run"` mode, root `terraform/` automatically provisions
    `module.gcp[0]` and wires its outputs (`reports_bucket_name`,
    `runner_job_name`, `runner_service_account_email`) into every active
    `module.wif[<host>]` and active platform module (`module.github[0]` and/or
    `module.gitlab[0]`).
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
- Verify root and all child modules (`wif`, `github`, `gitlab`, `gcp`) offline
  via `terraform test`.

### Non-Goals

- Storing long-lived GCP Service Account JSON keys or runtime repository-host
  credentials (`GH_APP_PRIVATE_KEY`) in Terraform state.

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
  from `module.wif` to `module.wif["github"]` and `module.github` to
  `module.github[0]`), and
  `terraform/modules/gcp/` (Cloud Run & GCS). See [Decision 6](#decision-6)
  for input-driven host activation and per-host WIF wiring. Remove concrete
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
     `gcp_module_runtime_sa_emails = []`) and feed those hooks into every
     active `module.wif[<host>]` and active platform child module.
  1. In `terraform/outputs.tf`, keep the legacy top-level GitHub outputs
     (`gcp_workload_identity_provider`, `gcp_service_account`, and
     `next_step_private_key_injection`) and resolve them to `null` when GitHub
     is inactive. Also export `execution_mode` and the per-host `wif_hosts` map
     without referencing `module.gcp`.
  1. In `terraform/gcp.tf`, instantiate `module "gcp"`
     (`source = "./modules/gcp"`, `count = var.execution_mode == "cloud_run" ? 1 : 0`)
     and export the conditional Cloud Run outputs
     (`cloud_run_reports_bucket_name`, `cloud_run_job_name`,
     `cloud_run_artifact_registry_repository`, `cloud_run_image_uri`, and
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
> Live `terraform/modules/wif/iam.tf` implements job-scoped `roles/run.jobsExecutorWithOverrides` plus project-level `roles/run.viewer` (for `run.operations.get` polling) on `CoordinatorSa` without `roles/run.developer`, while retaining `roles/iam.serviceAccountUser` (`actAs`) scoped strictly to `var.cloud_run_runtime_sa_emails` (`WorkerSa`) so `jobs:run` with container overrides remains authorized. Live `terraform/modules/gcp/iam.tf` (`runner_reports_admin`) temporarily retains `roles/storage.objectUser` on `WorkerSa` until per-run unique GCS paths allow switching to write-once `roles/storage.objectCreator` + `roles/storage.objectViewer` without `403 Forbidden` on same-commit re-runs.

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
  `github_mgmt_token` in Section 3.1 of `terraform/terraform.tfvars.example`)
  without requiring code edits to `provider.tf`. When GitHub is not
  configured, `provider "github"` sets `owner = null`, `token = ""`
  (suppressing direct `GITHUB_TOKEN` fallback), and omits `app_auth` so
  non-GitHub runs require no GitHub credentials. Because `integrations/github`
  v6 still probes `gh auth token` when `gh` is on `PATH` (reading
  `GITHUB_TOKEN` or a saved login) and reads ambient `GITHUB_OWNER`,
  `GITHUB_ORGANIZATION`, or `GITHUB_APP_*` environment variables, non-GitHub
  runs make zero GitHub API calls only when those ambient CLI/environment
  settings are absent.

### Decision 6: Activate Repository Hosts From Configured Inputs {#decision-6}

**Implements:** [REQ-0001](spec.md#req-0001), [REQ-0002](spec.md#req-0002), [REQ-0005](spec.md#req-0005)

- **Choice:**
  - Activate each host from its configured inputs. Keep flat `github_*`
    variables for backward compatibility (checking only non-sensitive
    `var.github_owner`, `var.github_repositories`, and non-default
    `var.github_scope_type` so sensitive auth variables never taint
    `local.enabled_hosts`), and configure every new platform via
    one nullable object variable defaulting to `null` (such as `gitlab`).
  - Build a var-only `local.enabled_hosts` set (`["github"]`, `["gitlab"]`,
    both, or `[]`). Use stateless root variable `validation` blocks to reject
    zero enabled hosts, enforce the strictest active `var.execution_mode`, and
    require a regional `var.gcp_region` whenever
    `var.execution_mode == "cloud_run"`.
  - Gate each platform child module under `terraform/modules/<platform>/` with
    `count`, and run `module "wif"` with `for_each = local.enabled_hosts`.
    Resolve per-host OIDC outputs inside module arguments (never in
    `for_each`) so the Terraform DAG stays acyclic.
  - Preserve existing GitHub state with `moved` blocks (`module.wif` to
    `module.wif["github"]`, `module.github` to `module.github[0]`).
  - Gate `provider "github"` on GitHub activation. Export a per-host
    `wif_hosts` map alongside legacy top-level GitHub outputs (`null` when
    GitHub is inactive).
  - **Standalone example escape hatch:** When adding a VCS provider to root
    `terraform/provider.tf` would introduce extra provider downloads, sentinel
    credentials, or ambient CLI probes (such as `integrations/github` v6's
    `gh auth token` probe) on unrelated runs, a platform MAY compose the same
    child modules (`modules/gcp`, `modules/wif`, and `modules/<platform>`) from
    standalone roots under `terraform/examples/<platform>/` (as used by
    [Terraform (Azure DevOps)](../terraform-azuredevops/design.md#decision-1)).
    Because `modules/<platform>/` still exports the shared OIDC contract,
    integrating it into root `terraform/` later remains reversible.
- **Alternatives Considered:**
  - *Single-choice host selector (`repo_host = "github" | "gitlab"`) with two
    workspaces for dual-host teams:* Forces dual-host teams into two Terraform
    states. It also requires keeping a selector flag in sync with host
    variables.
  - *Separate thin `terraform/<vcs>/` root per platform:* Isolates providers
    and state per host, but duplicates Cloud Run variables, `gcp.tf` wiring,
    `Makefile` parsing, and root tests for every VCS added.
  - *Flat prefixed `<vcs>_*` variables instead of a nullable `<vcs>` object:*
    Adds many top-level root variables per new VCS and makes presence checks
    fragile across defaults. It also complicates self-contained validation.
- **Rationale:**
  - **Configured inputs match provisioned hosts:** Operators configure GitHub,
    GitLab, or multiple hosts together in one apply, while empty configs fail
    fast at plan time.
  - **Extensible to future VCS platforms:** Adding a new VCS takes one child
    module implementing the 4-output OIDC contract, one nullable `<vcs>`
    variable, and one entry in `local.enabled_hosts`.
  - **Safe upgrades:** `moved` blocks preserve live GitHub state in-place.

## Architecture

### Unified Root & Child Module Composition (`local` vs. `cloud_run`)

```mermaid
flowchart TD
    subgraph Root["Root Entrypoint (terraform/)"]
        tfvars["terraform.tfvars\n(execution_mode, github_*, gitlab, auth)"]
        prov["provider.tf\ngoogle / google-beta / github / gitlab"]
        main["main.tf (module.wif[host], module.github[0], module.gitlab[0])"]
        gcp_tf["gcp.tf + gcp_override.tf\n(module.gcp[0] + local overrides + cloud_run_* outputs)"]
    end

    subgraph GCPMod["terraform/modules/gcp (count = cloud_run ? 1 : 0)"]
        gcp_bucket["google_storage_bucket.reports"]
        gcp_job["google_cloud_run_v2_job.runner"]
        gcp_sas["WorkerSa (runner_sa)\naiplatform.user, logging.logWriter,\nobjectCreator + objectViewer"]
    end

    subgraph WIFMod["terraform/modules/wif[host] (google provider ONLY)"]
        pool["WIF Pool & OIDC Provider\nGeneric OIDC & principal subpaths"]
        wif_sa["WIF Caller SA\n(LocalWifSa / CoordinatorSa)"]
    end

    subgraph GHMod["terraform/modules/github[0] (github provider ONLY)"]
        gh_oidc["GitHub OIDC Scoping Locals\n(local.full_repo_names, issuer, mapping, condition)"]
        gh_boot["GitHub Repo Bootstrap (github.tf)\nlocal.short_repo_names"]
    end

    subgraph GLMod["terraform/modules/gitlab[0] (gitlab provider ONLY)"]
        gl_oidc["GitLab OIDC Scoping Locals\n(numeric IDs, issuer, mapping, condition)"]
        gl_boot["GitLab CI Variable Setup\n(group & project variables)"]
    end

    tfvars --> prov
    tfvars --> main
    tfvars --> gcp_tf
    gcp_tf -->|"Provisioned when cloud_run"| GCPMod
    GCPMod -->|"Auto-wired via gcp_override.tf:\nreports_bucket_name, runner_job_name,\n[runner_sa]"| main
    main --> WIFMod
    main --> GHMod
    main --> GLMod
    GHMod -->|"oidc_issuer_uri, oidc_attribute_mapping,\noidc_attribute_condition, wif_principal_subpaths"| WIFMod
    GLMod -->|"oidc_issuer_uri, oidc_attribute_mapping,\noidc_attribute_condition, wif_principal_subpaths"| WIFMod
    WIFMod -->|"gcp_workload_identity_provider,\ngcp_service_account"| GHMod
    WIFMod -->|"gcp_workload_identity_provider,\ngcp_service_account"| GLMod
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

    subgraph LocalMode["execution_mode = 'local'"]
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

## Risks / Trade-offs

- **Bidirectional Module Wiring Between `module.wif` and Platform Modules** ->
  `module.wif[<host>]` consumes OIDC scoping outputs from the active platform
  module, while the platform module consumes `gcp_workload_identity_provider`
  and `gcp_service_account` outputs from `module.wif[<host>]`.
  - *Mitigation (`for_each` DAG invariant):* `module "wif"` iterates strictly over
    the var-only `local.enabled_hosts` set and resolves per-host OIDC outputs
    inside its module arguments (never inside the `for_each` expression). In
    `terraform/modules/github/`, the OIDC scoping outputs
    (`oidc_issuer_uri`, `oidc_attribute_mapping`, `oidc_attribute_condition`,
    `wif_principal_subpaths`) depend exclusively on `var.github_scope_type`,
    `var.github_owner`, and `var.github_repositories` and never reference
    `var.gcp_workload_identity_provider` or `var.gcp_service_account`.
    Terraform's dependency graph operates on individual expressions rather than
    whole module blocks, ensuring zero cycles verified by `terraform validate`
    and `terraform test`.
- **Upgrading Existing Deployments Across WIF Resource Renames and
  Multi-Host Keying** -> Keying `module.wif` as `module.wif["github"]`, gating
  `module.github` as `module.github[0]`, and renaming `github_pool` /
  `github_provider` to `wif_pool` / `wif_provider` changes resource addresses in
  Terraform state.
  - *Mitigation:* Declarative `moved` blocks in `terraform/main.tf`
    (`module.wif` to `module.wif["github"]`, `module.github` to
    `module.github[0]`) and
    `terraform/modules/wif/iam.tf` migrate existing state addresses in-place
    during `terraform plan` / `terraform apply` without recreating live WIF
    pools, OIDC providers, or GitHub secrets/variables/labels.
- **Multi-Host Apply Coupling** -> Configuring multiple platforms in one state
  enables a single `terraform apply` over shared Cloud Run resources, but
  couples refreshes and provider auth across those hosts.

## Deployment & Rollback

- **Deployment:** Compose root `terraform/` (`main.tf`, `gcp.tf`,
  `gcp_override.tf`, `variables.tf`, `outputs.tf`, `provider.tf`,
  `terraform.tfvars.example`, `tests/root_test.tftest.hcl`,
  `tests/root_gcp_test.tftest.hcl`) with `terraform/modules/wif/`,
  `terraform/modules/github/`, `terraform/modules/gitlab/`, and
  `terraform/modules/gcp/`, update documentation and distribution references
  ([GitHub Component Specification](../github/spec.md)), and verify all five
  test suites via `terraform test`.
- **Verification:**
  - `terraform -chdir=terraform init -backend=false && terraform -chdir=terraform test`
  - `terraform -chdir=terraform/modules/wif init -backend=false && terraform -chdir=terraform/modules/wif test`
  - `terraform -chdir=terraform/modules/github init -backend=false && terraform -chdir=terraform/modules/github test`
  - `terraform -chdir=terraform/modules/gitlab init -backend=false && terraform -chdir=terraform/modules/gitlab test`
  - `terraform -chdir=terraform/modules/gcp init -backend=false && terraform -chdir=terraform/modules/gcp test`
- **Rollback:** Revert the commit.

## Open Questions

- None.
