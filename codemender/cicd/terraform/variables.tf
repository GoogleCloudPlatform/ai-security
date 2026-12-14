# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

# Governing: docs/openspec/specs/tech/components/cloud-build/spec.md#req-0003
# Governing: docs/openspec/specs/tech/components/terraform/spec.md#req-0001
# Governing: docs/openspec/specs/tech/components/terraform/spec.md#req-0002
# Governing: docs/openspec/specs/tech/components/terraform/spec.md#req-0005

# --- GCP Project & Identity Naming ---

variable "gcp_project_id" {
  type        = string
  description = "The GCP Project ID where resources will be deployed and Vertex AI / Cloud Run Jobs reside."
}

variable "gcp_region" {
  type        = string
  default     = "us-central1"
  description = "The GCP region for resource deployment."

  # Governing: docs/openspec/specs/tech/components/terraform/spec.md#req-0002
  validation {
    condition     = var.execution_mode != "cloud_run" || (length(trimspace(var.gcp_region)) > 0 && lower(trimspace(var.gcp_region)) != "global")
    error_message = "gcp_region must be a regional Google Cloud location (for example, 'us-central1') when execution_mode is 'cloud_run'; 'global' and empty values are not valid."
  }
}

variable "gcp_service_account_id" {
  type        = string
  default     = "codemender-wif-sa"
  description = "ID of the dedicated Service Account to create for CodeMender WIF authentication in GCP."
}

variable "gcp_wif_pool_id" {
  type        = string
  default     = "codemender-wif-pool"
  description = "ID of the Workload Identity Pool to create in GCP."
}

variable "gcp_wif_provider_id" {
  type        = string
  default     = "codemender-wif-provider"
  description = "ID of the Workload Identity Provider to create in GCP."
}

# --- Execution Mode & Cloud Run Inputs ---

variable "execution_mode" {
  type        = string
  default     = "local"
  description = "Execution mode for CI/CD workflows: 'local' (runs cm-runner on runner with Vertex AI access) or 'cloud_run' (stages repository to GCS transit bucket and invokes Cloud Run Job)."

  validation {
    condition     = contains(["local", "cloud_run"], var.execution_mode)
    error_message = "execution_mode must be either 'local' or 'cloud_run'."
  }

  # Governing: docs/openspec/specs/tech/components/terraform-gitlab/spec.md#req-0001
  validation {
    condition     = var.gitlab == null || var.execution_mode == "cloud_run"
    error_message = "execution_mode must be 'cloud_run' when gitlab is configured; 'local' execution mode is not supported for GitLab CI."
  }
}

variable "gcs_transit_bucket_name" {
  type        = string
  default     = ""
  description = "Optional override for the GCS transit bucket name. In 'cloud_run' mode, automatically defaults to reports_bucket_name provisioned by module.gcp."
}

variable "cloud_run_job_name" {
  type        = string
  default     = ""
  description = "Optional override for the Cloud Run Job name. In 'cloud_run' mode, automatically defaults to runner_job_name provisioned by module.gcp."
}

variable "cloud_run_runtime_sa_emails" {
  type        = list(string)
  default     = []
  description = "Optional override for Cloud Run Job runtime Service Account email addresses authorized for actAs (roles/iam.serviceAccountUser) when executing jobs with container overrides. In 'cloud_run' mode, automatically defaults to runtime SAs provisioned by module.gcp."
}

# --- Cloud Run Module Pass-Through Variables ---

variable "resource_prefix" {
  type        = string
  default     = "codemender"
  description = "Prefix used for naming provisioned GCP resources to prevent multi-deployment collisions."
}

variable "reports_bucket_name" {
  type        = string
  default     = ""
  description = "Name of the GCS bucket for scan reports and source snapshot staging."
}

variable "reports_bucket_ttl_days" {
  type        = number
  default     = 7
  description = "Number of days to retain objects in the GCS reports and transit bucket before lifecycle deletion."

  validation {
    condition     = var.reports_bucket_ttl_days >= 1 && floor(var.reports_bucket_ttl_days) == var.reports_bucket_ttl_days
    error_message = "reports_bucket_ttl_days must be a whole number greater than or equal to 1."
  }
}

variable "runner_cpu" {
  type        = string
  default     = "2000m"
  description = "CPU limit for Cloud Run Job worker tasks (e.g. '2000m', '2', '4')."
}

variable "runner_memory" {
  type        = string
  default     = "8Gi"
  description = "Memory limit for Cloud Run Job worker tasks (e.g. '2Gi', '4Gi', '8Gi')."
}

# Governing: docs/openspec/specs/tech/components/timeouts/spec.md#req-0003
variable "runner_timeout" {
  type        = string
  default     = "3600s"
  description = "Task timeout for Cloud Run Job worker tasks (e.g. '600s', '1800s', '3600s')."
}

variable "create_vpc_and_nat" {
  type        = bool
  default     = false
  description = "Whether to create a dedicated VPC network, subnet, connector, and Cloud NAT for private egress."
}

variable "existing_vpc_connector_id" {
  type        = string
  default     = null
  description = "ID of an existing Serverless VPC Access Connector if create_vpc_and_nat is false."
}

variable "vpc_connector_cidr" {
  type        = string
  default     = "10.8.0.0/28"
  description = "CIDR range (/28) for the Serverless VPC Access Connector."

  validation {
    condition     = can(regex("^([0-9]{1,3}\\.){3}[0-9]{1,3}/([0-9]|[1-2][0-9]|3[0-2])$", var.vpc_connector_cidr))
    error_message = "vpc_connector_cidr must be a valid IPv4 CIDR string (e.g., 10.8.0.0/28)."
  }
}

variable "vpc_connector_min_instances" {
  type        = number
  default     = 2
  description = "Minimum number of instances for the Serverless VPC Access Connector."
}

variable "vpc_connector_max_instances" {
  type        = number
  default     = 3
  description = "Maximum number of instances for the Serverless VPC Access Connector."
}

variable "vpc_connector_machine_type" {
  type        = string
  default     = "e2-micro"
  description = "Machine type for the Serverless VPC Access Connector."
}

variable "auto_build_image" {
  type        = bool
  default     = true
  description = "Whether Terraform should perform a one-time Day-0 Cloud Build (cloudbuild.yaml) to push :initial and :latest when :latest does not yet exist in Artifact Registry."
}

# Governing: docs/openspec/specs/tech/components/cloud-build/spec.md#req-0003
variable "cloudbuild_connection" {
  type        = string
  default     = ""
  description = "Optional Cloud Build 2nd-generation host connection name or full resource ID ('projects/<project>/locations/<region>/connections/<name>'). When set in 'cloud_run' mode, provisions a regional google_cloudbuildv2_repository and google_cloudbuild_trigger to rebuild and update the Cloud Run Job on branch pushes."
}

variable "cloudbuild_repo_uri" {
  type        = string
  default     = ""
  description = "Optional HTTPS Git clone URI (e.g. 'https://github.com/my-org/codemender-runner.git' or 'https://gitlab.com/my-group/codemender-runner.git') for Cloud Build v2 repository linking. Defaults to 'https://github.com/<github_owner>/codemender-runner.git' when github_owner is non-empty."

  validation {
    condition     = trimspace(var.cloudbuild_repo_uri) == "" || startswith(trimspace(var.cloudbuild_repo_uri), "https://")
    error_message = "cloudbuild_repo_uri must be empty or start with 'https://'."
  }
}

variable "cloudbuild_repository_name" {
  type        = string
  default     = ""
  description = "Optional custom name for the google_cloudbuildv2_repository resource created under cloudbuild_connection. Defaults to '<resource_prefix>-runner-repo'."
}

variable "cloudbuild_repository_id" {
  type        = string
  default     = ""
  description = "Optional full resource ID of a pre-linked Cloud Build 2nd-generation repository ('projects/<project>/locations/<region>/connections/<conn>/repositories/<repo>'). Mutually exclusive with cloudbuild_connection."

  validation {
    condition     = trimspace(var.cloudbuild_repository_id) == "" || can(regex("^projects/[^/]+/locations/[^/]+/connections/[^/]+/repositories/[^/]+$", trimspace(var.cloudbuild_repository_id)))
    error_message = "cloudbuild_repository_id must be empty or match 'projects/<project>/locations/<region>/connections/<connection>/repositories/<repo>'."
  }
}

variable "cloudbuild_trigger_branch_regex" {
  type        = string
  default     = "^main$"
  description = "Regular expression matching branch push events that trigger Cloud Build container rebuilds."

  validation {
    condition     = length(trimspace(var.cloudbuild_trigger_branch_regex)) > 0
    error_message = "cloudbuild_trigger_branch_regex must not be empty."
  }
}

# --- WIF Scoping & Target Repositories ---

variable "github_owner" {
  type        = string
  default     = ""
  description = "GitHub organization name (e.g. 'my-org') or username (e.g. 'octocat'). Required if github_scope_type is 'org' or 'user'."

  # Check only non-sensitive host activation inputs so sensitive auth vars never taint
  # module.wif for_each keys while rejecting configs with zero configured platforms.
  validation {
    condition = (
      var.gitlab != null ||
      trimspace(var.github_owner) != "" ||
      length(var.github_repositories) > 0 ||
      var.github_scope_type != "org"
    )
    error_message = "At least one repository host must be configured: set GitHub inputs (github_owner, github_repositories, or github_scope_type) or configure the gitlab object."
  }
}

variable "github_scope_type" {
  type        = string
  default     = "org"
  description = "Scoping type for WIF authentication: 'org' (all repos in org), 'user' (all repos under user), or 'repositories' (specific repo allowlist)."

  validation {
    condition     = contains(["org", "user", "repositories"], var.github_scope_type)
    error_message = "github_scope_type must be one of: 'org', 'user', 'repositories'."
  }
}

variable "github_repositories" {
  type        = list(string)
  default     = []
  description = "List of target GitHub repositories in 'repo', 'owner/repo', or 'https://github.com/owner/repo' format."

  validation {
    condition     = var.github_scope_type != "repositories" || length(var.github_repositories) > 0
    error_message = "github_repositories must contain at least one repository when github_scope_type is 'repositories'."
  }
}

# --- GitHub Platform & Authentication ---

variable "github_app_id" {
  type        = string
  default     = ""
  description = "Numeric GitHub App ID for GitHub provider app_auth and GH_APP_ID repository secret bootstrap."
}

variable "github_app_installation_id" {
  type        = string
  default     = ""
  description = "GitHub App Installation ID for GitHub provider app_auth."
}

variable "github_app_pem_file" {
  type        = string
  default     = ""
  sensitive   = true
  description = "Path to GitHub App private key PEM file or raw PEM content for GitHub provider app_auth."
}

variable "github_mgmt_token" {
  type        = string
  default     = null
  sensitive   = true
  description = "Personal access token (classic or fine-grained) for GitHub provider authentication when not using GitHub App or ambient auth."
}

# --- GitLab Platform Configuration ---

# modules/gitlab/variables.tf repeats these HTTPS URL and positive numeric ID
# validations so standalone child-module callers enforce the same rules; keep both in sync.
# Governing: docs/openspec/specs/tech/components/terraform-gitlab/spec.md#req-0001
variable "gitlab" {
  type = object({
    url                 = optional(string, "https://gitlab.com")
    allowed_group_ids   = optional(list(string), [])
    allowed_project_ids = optional(list(string), [])
  })
  default     = null
  description = "Optional GitLab CI WIF and CI/CD variable configuration. Set to activate GitLab (requires execution_mode = 'cloud_run' and a regional gcp_region)."

  validation {
    condition = (
      var.gitlab == null ? true :
      can(regex("^https://[^/\\s?#]+(/[^\\s?#]*)?$", trimspace(var.gitlab.url)))
    )
    error_message = "gitlab.url must be a valid HTTPS URL (for example, 'https://gitlab.com' or 'https://gitlab.example.com')."
  }

  validation {
    condition = (
      var.gitlab == null ? true :
      length(var.gitlab.allowed_group_ids) + length(var.gitlab.allowed_project_ids) > 0
    )
    error_message = "gitlab.allowed_group_ids or gitlab.allowed_project_ids must contain at least one positive numeric GitLab ID."
  }

  validation {
    condition = (
      var.gitlab == null ? true :
      alltrue([for group_id in var.gitlab.allowed_group_ids : group_id != null && can(regex("^[1-9][0-9]*$", group_id))])
    )
    error_message = "Each entry in gitlab.allowed_group_ids must be a positive numeric GitLab group ID (digits only, no names, paths, or wildcards)."
  }

  validation {
    condition = (
      var.gitlab == null ? true :
      alltrue([for project_id in var.gitlab.allowed_project_ids : project_id != null && can(regex("^[1-9][0-9]*$", project_id))])
    )
    error_message = "Each entry in gitlab.allowed_project_ids must be a positive numeric GitLab project ID (digits only, no names, paths, or wildcards)."
  }
}
