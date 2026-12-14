# Infrastructure Provisioning (`terraform/`)

## Overview

This Terraform setup connects your CI/CD pipelines to Google Cloud without
long-lived service account keys (using Workload Identity Federation). It creates
scoped Google Cloud service accounts, optionally sets up the Cloud Run scanner
and temporary storage bucket, and configures GitHub or GitLab CI settings.

- **Specifications:**
  [Terraform Component Specification](../docs/openspec/specs/tech/components/terraform/spec.md) and
  [Security and Trust Zones](../docs/openspec/specs/tech/systems/security-and-trust-zones/design.md).
- **Execution Environment Guides:**
  - [Google Cloud Run Jobs + GCS Cache (`gs://`)](../docs/user-guides/cloud-run.md)
  - [Local Docker + gVisor (`runsc`)](../docs/user-guides/local-gvisor.md)

## QuickStart

Copy [`terraform.tfvars.example`](terraform.tfvars.example) to
`terraform.tfvars`, populate the required variables for your environment, and
apply the root module:

- **`gcp_project_id`:** Target Google Cloud Project ID where WIF and/or Cloud
  Run resources reside.
- **`execution_mode`:** `"cloud_run"` (recommended in
  [`terraform.tfvars.example`](terraform.tfvars.example); provisions WIF plus
  Cloud Run Jobs and a GCS transit bucket) or `"local"` (default in
  [`variables.tf`](variables.tf); provisions WIF only for containers running on
  the CI runner host).
- **`github_scope_type`:** OIDC trust scope (`"org"`, `"user"`, or
  `"repositories"`).
- **`github_owner`:** GitHub organization or username (or `""` when
  `github_scope_type = "repositories"`).
- **`github_repositories`:** Repositories (`"repo"` or `"owner/repo"`) to
  authorize and/or bootstrap with GitHub Actions secrets, variables, and the
  `codemender-scan` label.

## Details

### Module Architecture

The root config ([`main.tf`](main.tf), [`gcp.tf`](gcp.tf),
[`gcp_override.tf`](gcp_override.tf), and [`provider.tf`](provider.tf)) turns on
GitHub, GitLab, or both based on the inputs you provide and wires up four child
modules:

1. **Google Cloud sign-in per host (`./modules/wif`):**
   Creates a separate Workload Identity Pool, OIDC provider, and service
   account for each enabled host (`codemender-wif-sa` for GitHub,
   `codemender-gitlab-wif-sa` for GitLab) with permissions matched to your
   execution mode.
2. **GitHub setup (`./modules/github`, enabled when GitHub inputs are set):**
   Formats your GitHub owner and repo names, passes GitHub's trust rules into
   the WIF module, and optionally adds Actions secrets, variables, and the
   `codemender-scan` label to your repos ([`modules/github/github.tf`](modules/github/github.tf)).
3. **GitLab setup (`./modules/gitlab`, enabled when `gitlab` is set):**
   Requires Cloud Run mode and a real GCP region (not `"global"`). Restricts
   sign-in to Merge Request pipelines from your allowlisted numeric group or
   project IDs, and adds the six non-secret CI/CD variables to those groups and
   projects ([`modules/gitlab/gitlab.tf`](modules/gitlab/gitlab.tf)).
4. **Cloud Run scanner (`./modules/gcp`, enabled in `"cloud_run"` mode):**
   Enables required Google Cloud APIs, creates the GCS reports/transit bucket
   with lifecycle TTL deletion (`reports_bucket_ttl_days`), provisions the
   Artifact Registry repository (`<resource_prefix>-runner`), builds and pushes
   the unified Cloud Run worker image via Google Cloud Build
   ([`../cloudbuild.yaml`](../cloudbuild.yaml)) when `auto_build_image = true`,
   and deploys the `codemender-runner` Cloud Run Job with a dedicated runtime
   service account (`codemender-runner-sa`).
   - **Automatic wiring ([`gcp_override.tf`](gcp_override.tf)):**
     In `"cloud_run"` mode, Terraform automatically passes the transit bucket,
     Cloud Run job name, and runtime service account into each active host's WIF
     and platform modules unless you override `gcs_transit_bucket_name`,
     `cloud_run_job_name`, or `cloud_run_runtime_sa_emails`.

### Execution Modes

The `execution_mode` variable controls which infrastructure and IAM boundaries
are provisioned:

| Feature / Resource | `execution_mode = "cloud_run"` (Recommended in `terraform.tfvars.example`) | `execution_mode = "local"` (Default in `variables.tf`) |
| :--- | :--- | :--- |
| **Child Modules Provisioned** | WIF + GitHub and/or GitLab + Cloud Run (`gcp`) | WIF + GitHub only |
| **Service Account Model** | **Dual-SA Least-Privilege Split ([Security and Trust Zones Decision 3](../docs/openspec/specs/tech/systems/security-and-trust-zones/design.md#decision-3-mode-switched-least-privilege-gcp-wif-local-single-sa-vs-cloud_run-coordinatorworker-dual-sa-split)):**<br>1. **WIF Caller SA (`codemender-wif-sa`):** Impersonated by CI OIDC; granted job-scoped `roles/run.jobsExecutorWithOverrides` on the target Cloud Run Job, project-level `roles/run.viewer` (for Cloud Run operation polling), `roles/storage.objectUser` on the transit bucket, and `roles/iam.serviceAccountUser` (`actAs`) scoped strictly to the Cloud Run runtime SA (`codemender-runner-sa`) for container overrides (zero `roles/run.developer`).<br>2. **Cloud Run Runtime SA (`codemender-runner-sa`):** Attached to the `codemender-runner` Cloud Run Job container; granted `roles/aiplatform.user`, `roles/logging.logWriter`, and object access on the transit bucket. Holds zero repository host tokens. | **Single-SA Direct Model:**<br>1. **WIF Caller SA (`codemender-wif-sa`):** Impersonated by CI OIDC on the runner VM; granted `roles/aiplatform.user` directly to call Vertex AI from the local `cm-runner` container. |
| **Artifact & Source Staging** | GCS transit bucket (`gs://<prefix>-reports-<suffix>`) with automatic object deletion after `reports_bucket_ttl_days` (default `7` days). | Local filesystem cache (`file://`) on the CI runner host. |
| **Container Build & Registry** | Artifact Registry (`<prefix>-runner`) + automatic Cloud Build submission ([`../cloudbuild.yaml`](../cloudbuild.yaml)) during apply when `auto_build_image = true`, plus optional Cloud Build v2 push trigger (`cloudbuild_connection` / `cloudbuild_repository_id`) running as `<prefix>-cloudbuild-sa` to automatically rebuild and update the Cloud Run Job on `main` pushes. | Uses an operator-built image pushed to your own registry (configured via `runner_image` / `CODEMENDER_RUNNER_IMAGE`; see [`../docker/README.md`](../docker/README.md)) or a locally built `codemender-runner:local` image. |

### GitHub Authentication

#### 1. GCP WIF OIDC Trust Perimeter (`github_scope_type`)

The Workload Identity Pool Provider validates incoming GitHub Actions OIDC JWTs
against `https://token.actions.githubusercontent.com` using the trust condition
selected by `github_scope_type`:

- **`github_scope_type = "org"` (default):**
  - **GCP WIF Trust Condition:** `assertion.repository_owner == "<github_owner>"`
    (trusts any repository inside the GitHub organization).
  - **`github_repositories` Behavior:** Lists the specific repositories where
    Terraform should automatically create GitHub Actions secrets, variables, and
    the `codemender-scan` label. Set `github_repositories = []` to provision
    org-wide GCP WIF without making any GitHub API calls.
- **`github_scope_type = "user"`:**
  - **GCP WIF Trust Condition:** `assertion.repository_owner == "<github_owner>"`
    (trusts any repository owned by the personal GitHub user account).
  - **`github_repositories` Behavior:** Lists repositories to bootstrap with
    secrets, variables, and labels (or `[]` to skip GitHub API calls).
- **`github_scope_type = "repositories"`:**
  - **GCP WIF Trust Condition:**
    `assertion.repository in ['owner/repo-a', 'owner/repo-b', ...]` (strictly
    restricts GCP WIF token exchange to the explicitly listed repositories).
  - **`github_repositories` Behavior:** At least one repository is required.
    Defines both the GCP WIF OIDC allowlist and the repositories to bootstrap on
    GitHub.

#### 2. GitHub Provider Authentication (`provider "github"`)

When `github_repositories` is non-empty, [`provider.tf`](provider.tf) supports
two authentication methods for the `integrations/github` provider:

1. **Ambient CLI / Environment Credentials (Default):**
   When `github_mgmt_token` is omitted (`null`), the GitHub provider
   automatically uses `GITHUB_TOKEN` from the environment or your active
   `gh auth login` session.
2. **Explicit Personal Access Token (`github_mgmt_token`):**
   Set `github_mgmt_token` to a classic PAT (`repo` scope) or fine-grained PAT
   (Actions, Administration/Issues, Variables, and Secrets read/write
   permissions on target repositories) to override ambient CLI credentials.

### GitLab CI Integration

GitLab CI runs CodeMender on Cloud Run Jobs only, so setting `gitlab` requires
`execution_mode = "cloud_run"` and a `gcp_region` (not `"global"`).

1. **Before running Terraform:** Export `GITLAB_TOKEN` in your shell with
   Owner access on allowlisted groups and Maintainer or Owner access on
   allowlisted projects. Terraform uses that token against `<url>/api/v4/`
   (`https://gitlab.com` by default).
2. **What Terraform sets up:** Google Cloud WIF trust restricted to Merge
   Request pipelines from your numeric `allowed_group_ids` or
   `allowed_project_ids`, plus six unprotected raw CI/CD variables on those
   groups and projects (`GCP_PROJECT_ID`, `GCP_WIF_PROVIDER`,
   `GCP_SERVICE_ACCOUNT`, `CODEMENDER_GCS_TRANSIT_BUCKET`,
   `CODEMENDER_CLOUD_RUN_JOB_NAME`, and `CODEMENDER_GCP_REGION`).
3. **After `terraform apply`:** Follow the printed `next_step_gitlab_manual_setup`
   output to add `CODEMENDER_GITLAB_TOKEN` (a masked, hidden, unprotected, raw
   Reporter `api` token) and push a digest-pinned `docker/gitlab.Dockerfile`
   image to your GitLab Container Registry.

### Cloud Build Push Trigger (Optional)

When `execution_mode = "cloud_run"`, `module.gcp` always provisions a dedicated
least-privilege build service account (`<resource_prefix>-cloudbuild-sa`) and
optionally provisions a regional Cloud Build 2nd-generation repository link and
push trigger to automatically rebuild [`../cloudbuild.yaml`](../cloudbuild.yaml)
and update the Cloud Run Job on branch pushes.

- **Manual Prerequisite (One-Time Console Setup):** Before setting
  `cloudbuild_connection` or `cloudbuild_repository_id`, you must manually
  create a **Cloud Build 2nd-generation host connection** in `gcp_region` via
  the Google Cloud Console (**Cloud Build -> Repositories (2nd gen)**) and
  complete the browser OAuth flow to authorize the **Google Cloud Build** app on
  your repository host. See
  [Optional: Continuous Container Updates (Cloud Build Trigger)](../docs/user-guides/cloud-run.md#optional-continuous-container-updates-cloud-build-trigger)
  for step-by-step instructions.

### Inputs and Outputs

#### Inputs (`terraform/variables.tf`)

| Name | Type | Default | Required | Description |
| :--- | :--- | :--- | :--- | :--- |
| `gcp_project_id` | `string` | (none) | Yes | The GCP Project ID where resources will be deployed and Vertex AI / Cloud Run Jobs reside. |
| `gcp_region` | `string` | `"us-central1"` | No | The GCP region for resource deployment (must be a non-empty regional location, not `"global"`, when `execution_mode` is `"cloud_run"`). |
| `gcp_service_account_id` | `string` | `"codemender-wif-sa"` | No | ID of the dedicated Service Account to create for CodeMender WIF authentication in GCP. |
| `gcp_wif_pool_id` | `string` | `"codemender-wif-pool"` | No | ID of the Workload Identity Pool to create in GCP. |
| `gcp_wif_provider_id` | `string` | `"codemender-wif-provider"` | No | ID of the Workload Identity Provider to create in GCP. |
| `execution_mode` | `string` | `"local"` | No | Execution mode for GitHub Actions workflows: `"local"` (runs `cm-runner` on runner with Vertex AI access) or `"cloud_run"` (stages repository to GCS transit bucket and invokes Cloud Run Job). Note: `terraform.tfvars.example` sets `"cloud_run"`. |
| `gcs_transit_bucket_name` | `string` | `""` | No | Optional override for the GCS transit bucket name. In `"cloud_run"` mode, automatically defaults to `reports_bucket_name` provisioned by `module.gcp`. |
| `cloud_run_job_name` | `string` | `""` | No | Optional override for the Cloud Run Job name. In `"cloud_run"` mode, automatically defaults to `runner_job_name` provisioned by `module.gcp`. |
| `cloud_run_runtime_sa_emails` | `list(string)` | `[]` | No | Optional override for Cloud Run Job runtime Service Account email addresses authorized for `actAs` (`roles/iam.serviceAccountUser`) when invoking jobs with container overrides. In `"cloud_run"` mode, automatically defaults to runtime SAs provisioned by `module.gcp`. |
| `resource_prefix` | `string` | `"codemender"` | No | Prefix used for naming provisioned GCP resources to prevent multi-deployment collisions. |
| `reports_bucket_name` | `string` | `""` | No | Name of the GCS bucket for scan reports and source snapshot staging (auto-generated with a random suffix when empty). |
| `reports_bucket_ttl_days` | `number` | `7` | No | Number of days (`>= 1`) to retain objects in the GCS reports and transit bucket before lifecycle deletion. |
| `runner_cpu` | `string` | `"2000m"` | No | CPU limit for Cloud Run Job worker tasks (e.g. `"2000m"`, `"2"`, `"4"`). |
| `runner_memory` | `string` | `"8Gi"` | No | Memory limit for Cloud Run Job worker tasks (e.g. `"2Gi"`, `"4Gi"`, `"8Gi"`). |
| `runner_timeout` | `string` | `"3600s"` | No | Task timeout for Cloud Run Job worker tasks (e.g. `"600s"`, `"1800s"`, `"3600s"`). |
| `create_vpc_and_nat` | `bool` | `false` | No | Whether to create a dedicated VPC network, subnet, connector, and Cloud NAT for private egress. |
| `existing_vpc_connector_id` | `string` | `null` | No | ID of an existing Serverless VPC Access Connector if `create_vpc_and_nat` is `false`. |
| `vpc_connector_cidr` | `string` | `"10.8.0.0/28"` | No | IPv4 CIDR range (`/28`) for the Serverless VPC Access Connector. |
| `vpc_connector_min_instances` | `number` | `2` | No | Minimum number of instances for the Serverless VPC Access Connector. |
| `vpc_connector_max_instances` | `number` | `3` | No | Maximum number of instances for the Serverless VPC Access Connector. |
| `vpc_connector_machine_type` | `string` | `"e2-micro"` | No | Machine type for the Serverless VPC Access Connector. |
| `auto_build_image` | `bool` | `true` | No | Whether Terraform should perform a one-time Day-0 Cloud Build (`cloudbuild.yaml`) to push `:initial` and `:latest` when `:latest` does not yet exist in Artifact Registry. |
| `cloudbuild_connection` | `string` | `""` | No | Optional Cloud Build 2nd-generation host connection name or full resource ID (`projects/.../locations/.../connections/...`). When set in `"cloud_run"` mode, provisions `google_cloudbuildv2_repository` and `google_cloudbuild_trigger` for continuous container rebuilds. |
| `cloudbuild_repo_uri` | `string` | `""` | Conditional | Optional HTTPS Git clone URI (`https://...`) for Cloud Build v2 repository linking. Defaults to `https://github.com/<github_owner>/codemender-runner.git` when `github_owner` is non-empty. |
| `cloudbuild_repository_name` | `string` | `""` | No | Optional custom name for the `google_cloudbuildv2_repository` resource (`<resource_prefix>-runner-repo` by default). |
| `cloudbuild_repository_id` | `string` | `""` | No | Optional full resource ID of a pre-linked Cloud Build 2nd-gen repository (`projects/.../locations/.../connections/.../repositories/...`), mutually exclusive with `cloudbuild_connection`. |
| `cloudbuild_trigger_branch_regex` | `string` | `"^main$"` | No | Regular expression matching branch push events that trigger Cloud Build container rebuilds. |
| `github_owner` | `string` | `""` | Conditional | GitHub organization name (e.g. `"my-org"`) or username (e.g. `"octocat"`). Required if `github_scope_type` is `"org"` or `"user"`. |
| `github_scope_type` | `string` | `"org"` | No | Scoping type for WIF authentication: `"org"` (all repos in org), `"user"` (all repos under user), or `"repositories"` (specific repo allowlist). |
| `github_repositories` | `list(string)` | `[]` | Conditional | List of target GitHub repositories in `"repo"`, `"owner/repo"`, or `"https://github.com/owner/repo"` format. At least one required when `github_scope_type = "repositories"`. |
| `github_mgmt_token` | `string` (sensitive) | `null` | No | Personal access token (classic or fine-grained) for GitHub provider authentication when overriding ambient CLI/environment auth. |
| `gitlab` | `object({ url, allowed_group_ids, allowed_project_ids })` | `null` | No | GitLab WIF and CI variable setup (Cloud Run mode, regional GCP location, numeric IDs). |

#### Outputs (`terraform/outputs.tf` & `terraform/gcp.tf`)

| Output Name | Defined In | Description |
| :--- | :--- | :--- |
| `execution_mode` | [`outputs.tf`](outputs.tf) | Configured execution mode (`"local"` or `"cloud_run"`). |
| `wif_hosts` | [`outputs.tf`](outputs.tf) | WIF provider and service account email per enabled host (`"github"`, `"gitlab"`). |
| `gcp_workload_identity_provider` | [`outputs.tf`](outputs.tf) | GitHub Workload Identity Provider resource name (`null` when GitHub is off). |
| `gcp_service_account` | [`outputs.tf`](outputs.tf) | GitHub WIF service account email (`null` when GitHub is off). |
| `next_step_private_key_injection` | [`outputs.tf`](outputs.tf) | Command to set `GH_APP_PRIVATE_KEY` (`null` when GitHub is off). |
| `gitlab_ci_variables` | [`outputs.tf`](outputs.tf) | Map of the six non-secret GitLab CI/CD variables (`null` when GitLab is off). |
| `next_step_gitlab_manual_setup` | [`outputs.tf`](outputs.tf) | Post-apply steps for `CODEMENDER_GITLAB_TOKEN` and the GitLab runner image (`null` when GitLab is off). |
| `cloud_run_reports_bucket_name` | [`gcp.tf`](gcp.tf) | GCS bucket name for scan reports and transit archives when `execution_mode` is `"cloud_run"` (`null` in `"local"` mode). |
| `cloud_run_job_name` | [`gcp.tf`](gcp.tf) | Cloud Run Job name (`<resource_prefix>-runner`) when `execution_mode` is `"cloud_run"` (`null` in `"local"` mode). |
| `cloud_run_artifact_registry_repository` | [`gcp.tf`](gcp.tf) | Artifact Registry Docker repository path when `execution_mode` is `"cloud_run"` (`null` in `"local"` mode). |
| `cloud_run_image_uri` | [`gcp.tf`](gcp.tf) | Initial Day-0 Artifact Registry image URI (`:latest`) used when bootstrapping the Cloud Run Job when `execution_mode` is `"cloud_run"` (`null` in `"local"` mode). |
| `next_step_cloud_build_command` | [`gcp.tf`](gcp.tf) | Standalone `gcloud builds submit` command to manually rebuild, push, and update the Cloud Run Job container image when `execution_mode` is `"cloud_run"` (`null` in `"local"` mode). |
| `cloud_run_cloudbuild_service_account` | [`gcp.tf`](gcp.tf) | Email address of the dedicated Cloud Build Service Account (`<resource_prefix>-cloudbuild-sa`) when `execution_mode` is `"cloud_run"` (`null` in `"local"` mode). |
| `cloud_run_cloudbuild_trigger_id` | [`gcp.tf`](gcp.tf) | Full resource ID of the Cloud Build v2 push trigger when configured in `"cloud_run"` mode (`null` when disabled or in `"local"` mode). |

#### Bootstrapped GitHub Repository Resources (`terraform/modules/github/github.tf`)

When `github_repositories` is non-empty, `module.github` automatically
provisions the following resources on each target repository:

| Resource Name | Type | Provisioned When | Value / Purpose |
| :--- | :--- | :--- | :--- |
| `CODEMENDER_WORKLOAD_IDENTITY_PROVIDER` | GitHub Actions Secret | Always (`for_each` repo) | Full resource name of the GCP Workload Identity Pool Provider (`var.gcp_workload_identity_provider`). |
| `CODEMENDER_SERVICE_ACCOUNT` | GitHub Actions Secret | Always (`for_each` repo) | Email of the WIF caller service account (`var.gcp_service_account`). |
| `CODEMENDER_GCP_PROJECT_ID` | GitHub Actions Variable | Always (`for_each` repo) | Target Google Cloud Project ID (`var.gcp_project_id`). |
| `CODEMENDER_GCS_TRANSIT_BUCKET` | GitHub Actions Variable | `execution_mode == "cloud_run"` | GCS transit and reports bucket name (`var.gcs_transit_bucket_name`). |
| `CODEMENDER_CLOUD_RUN_JOB_NAME` | GitHub Actions Variable | `execution_mode == "cloud_run"` and `cloud_run_job_name != ""` | Cloud Run Job name (`var.cloud_run_job_name`, default `codemender-runner`). |
| `CODEMENDER_GCP_REGION` | GitHub Actions Variable | `execution_mode == "cloud_run"` and `gcp_region` is non-empty / non-`"global"` | Regional deployment location (`var.gcp_region`, default `us-central1`). |
| `codemender-scan` | GitHub Issue Label | Always (`for_each` repo) | Issue/PR trigger label (`#0E8A16`) for CodeMender automated security scan and remediation. |
