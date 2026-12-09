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

# Governing: docs/openspec/specs/tech/components/terraform/spec.md#req-0001
# Governing: docs/openspec/specs/tech/components/terraform/spec.md#req-0002
# Governing: docs/openspec/specs/tech/components/terraform/spec.md#req-0006

# --- GitHub OIDC Scoping & Target Repositories ---

variable "github_scope_type" {
  type        = string
  default     = "org"
  description = "Scoping type for WIF authentication: 'org' (all repos in org), 'user' (all repos under user), or 'repositories' (specific repo allowlist)."

  validation {
    condition     = contains(["org", "user", "repositories"], var.github_scope_type)
    error_message = "github_scope_type must be one of: 'org', 'user', 'repositories'."
  }
}

variable "github_owner" {
  type        = string
  default     = ""
  description = "GitHub organization name (e.g. 'my-org') or username (e.g. 'octocat'). Required if github_scope_type is 'org' or 'user'."

  validation {
    condition = (
      length(trimspace(var.github_owner)) > 0 || (
        var.github_scope_type == "repositories" &&
        alltrue([
          for r in var.github_repositories :
          strcontains(trimsuffix(replace(replace(trimspace(r), "https://github.com/", ""), "http://github.com/", ""), "/"), "/")
        ])
      )
    )
    error_message = "github_owner is required when github_scope_type is 'org' or 'user', or when github_repositories contains short repository names without an 'owner/' prefix."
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

variable "github_app_id" {
  type        = string
  default     = ""
  description = "Numeric GitHub App ID to automatically populate as GH_APP_ID secret in target repositories."
}

# --- GCP Identity & Project Inputs ---

variable "gcp_project_id" {
  type        = string
  description = "The GCP Project ID to configure as CODEMENDER_GCP_PROJECT_ID repository variable."
}

variable "gcp_region" {
  type        = string
  default     = "global"
  description = "The GCP region to configure as CODEMENDER_GCP_REGION repository variable in cloud_run mode."
}

variable "gcp_workload_identity_provider" {
  type        = string
  description = "Full resource name of the Workload Identity Provider for GitHub Actions secret CODEMENDER_WORKLOAD_IDENTITY_PROVIDER."
}

variable "gcp_service_account" {
  type        = string
  description = "Service Account email for GitHub Actions secret CODEMENDER_SERVICE_ACCOUNT."
}

# --- Execution Mode & Cloud Run Repository Variables ---

variable "execution_mode" {
  type        = string
  default     = "local"
  description = "Execution mode for GitHub Actions workflows: 'local' or 'cloud_run'."

  validation {
    condition     = contains(["local", "cloud_run"], var.execution_mode)
    error_message = "execution_mode must be either 'local' or 'cloud_run'."
  }
}

variable "gcs_transit_bucket_name" {
  type        = string
  default     = ""
  description = "Name of the GCS transit bucket to configure as CODEMENDER_GCS_TRANSIT_BUCKET repository variable when execution_mode is 'cloud_run'."

  validation {
    condition     = var.execution_mode != "cloud_run" || length(trimspace(var.gcs_transit_bucket_name)) > 0
    error_message = "gcs_transit_bucket_name is required when execution_mode is 'cloud_run'."
  }
}

variable "cloud_run_job_name" {
  type        = string
  default     = ""
  description = "Optional Cloud Run Job name to configure as CODEMENDER_CLOUD_RUN_JOB_NAME repository variable when execution_mode is 'cloud_run'."
}
