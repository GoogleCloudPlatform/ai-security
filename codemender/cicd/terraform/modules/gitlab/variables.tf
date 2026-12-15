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

# Governing: docs/openspec/specs/tech/components/terraform-gitlab/spec.md#req-0001
# Governing: docs/openspec/specs/tech/components/terraform-gitlab/spec.md#req-0002

# --- GitLab OIDC Scoping & Allowlists ---

variable "gitlab_url" {
  type        = string
  default     = "https://gitlab.com"
  nullable    = false
  description = "HTTPS base URL of the GitLab instance used for WIF OIDC trust and GitLab API calls."

  validation {
    condition     = can(regex("^https://[^/\\s?#]+(/[^\\s?#]*)?$", trimspace(var.gitlab_url)))
    error_message = "gitlab_url must be a valid HTTPS URL (for example, 'https://gitlab.com' or 'https://gitlab.example.com')."
  }
}

variable "allowed_group_ids" {
  type        = list(string)
  default     = []
  nullable    = false
  description = "Positive numeric GitLab group IDs authorized via WIF (matched against assertion.namespace_id) and configured with group CI/CD variables."

  validation {
    condition     = alltrue([for group_id in var.allowed_group_ids : group_id != null && can(regex("^[1-9][0-9]*$", group_id))])
    error_message = "Each entry in allowed_group_ids must be a positive numeric GitLab group ID (digits only, no names, paths, or wildcards)."
  }
}

variable "allowed_project_ids" {
  type        = list(string)
  default     = []
  nullable    = false
  description = "Positive numeric GitLab project IDs authorized via WIF (matched against assertion.project_id) and configured with project CI/CD variables."

  validation {
    condition     = alltrue([for project_id in var.allowed_project_ids : project_id != null && can(regex("^[1-9][0-9]*$", project_id))])
    error_message = "Each entry in allowed_project_ids must be a positive numeric GitLab project ID (digits only, no names, paths, or wildcards)."
  }

  validation {
    condition     = length(var.allowed_group_ids) + length(var.allowed_project_ids) > 0
    error_message = "At least one positive numeric ID must be provided in allowed_group_ids or allowed_project_ids."
  }
}

# --- GCP & Cloud Run Inputs for GitLab CI Variables ---

variable "gcp_project_id" {
  type        = string
  nullable    = false
  description = "Google Cloud Project ID configured as GitLab CI/CD variable GCP_PROJECT_ID."

  validation {
    condition     = length(trimspace(var.gcp_project_id)) > 0
    error_message = "gcp_project_id must not be empty."
  }
}

variable "gcp_region" {
  type        = string
  nullable    = false
  description = "Regional Google Cloud location configured as GitLab CI/CD variable CODEMENDER_GCP_REGION."

  validation {
    condition     = length(trimspace(var.gcp_region)) > 0 && lower(trimspace(var.gcp_region)) != "global"
    error_message = "gcp_region must be a valid Google Cloud region (for example, 'us-central1'); 'global' and empty values are not supported for GitLab CI."
  }
}

variable "gcp_workload_identity_provider" {
  type        = string
  nullable    = false
  description = "Numeric project-number Workload Identity Provider resource name ('projects/<project_number>/locations/global/workloadIdentityPools/<pool>/providers/<provider>') for GCP_WIF_PROVIDER."
}

variable "gcp_service_account" {
  type        = string
  nullable    = false
  description = "Shared coordinator Service Account email configured as GitLab CI/CD variable GCP_SERVICE_ACCOUNT."
}

variable "gcs_transit_bucket_name" {
  type        = string
  nullable    = false
  description = "Name of the GCS transit bucket configured as GitLab CI/CD variable CODEMENDER_GCS_TRANSIT_BUCKET."

  validation {
    condition     = length(trimspace(var.gcs_transit_bucket_name)) > 0
    error_message = "gcs_transit_bucket_name is required for GitLab CI Cloud Run execution."
  }
}

variable "cloud_run_job_name" {
  type        = string
  nullable    = false
  description = "Name of the Cloud Run Job configured as GitLab CI/CD variable CODEMENDER_CLOUD_RUN_JOB_NAME."

  validation {
    condition     = length(trimspace(var.cloud_run_job_name)) > 0
    error_message = "cloud_run_job_name is required for GitLab CI Cloud Run execution."
  }
}
