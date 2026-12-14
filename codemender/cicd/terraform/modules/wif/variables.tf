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
# Governing: docs/openspec/specs/tech/components/terraform/spec.md#req-0005

# --- GCP Infrastructure Variables ---

variable "gcp_project_id" {
  type        = string
  description = "The GCP Project ID hosting Vertex AI or Cloud Run Jobs."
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

# --- Execution Mode & Cloud Run Composition (REQ-0002, REQ-0005) ---

variable "execution_mode" {
  type        = string
  default     = "local"
  description = "Execution mode for CI/CD workflows: 'local' (runs cm-runner on runner with Vertex AI access) or 'cloud_run' (stages repository to GCS transit bucket and invokes Cloud Run Job)."

  validation {
    condition     = contains(["local", "cloud_run"], var.execution_mode)
    error_message = "execution_mode must be either 'local' or 'cloud_run'."
  }
}

variable "gcs_transit_bucket_name" {
  type        = string
  default     = ""
  description = "Name of the GCS transit bucket (e.g. reports_bucket_name from terraform/modules/gcp) used for source snapshot staging and receipt retrieval when execution_mode is 'cloud_run'."

  validation {
    condition     = var.execution_mode != "cloud_run" || length(trimspace(var.gcs_transit_bucket_name)) > 0
    error_message = "gcs_transit_bucket_name is required when execution_mode is 'cloud_run'."
  }
}

variable "cloud_run_job_name" {
  type        = string
  default     = ""
  description = "Name of the Cloud Run v2 Job (e.g. runner_job_name from terraform/modules/gcp) that the WIF Coordinator SA is authorized to execute with overrides when execution_mode is 'cloud_run'."

  validation {
    condition     = var.execution_mode != "cloud_run" || length(trimspace(var.cloud_run_job_name)) > 0
    error_message = "cloud_run_job_name is required when execution_mode is 'cloud_run'."
  }
}

variable "cloud_run_job_location" {
  type        = string
  default     = ""
  description = "GCP location/region of the target Cloud Run v2 Job (e.g. 'us-central1') when execution_mode is 'cloud_run'."

  validation {
    condition     = var.execution_mode != "cloud_run" || length(trimspace(var.cloud_run_job_location)) > 0
    error_message = "cloud_run_job_location is required when execution_mode is 'cloud_run'."
  }
}

variable "cloud_run_runtime_sa_emails" {
  type        = list(string)
  default     = []
  description = "List of Cloud Run Job runtime Service Account email addresses (e.g. runner_service_account_email from terraform/modules/gcp) that the WIF Service Account is authorized to actAs (roles/iam.serviceAccountUser) when invoking jobs with container overrides in 'cloud_run' mode."
}

# --- Repo-Host-Agnostic Workload Identity Federation (WIF) Inputs ---

variable "oidc_issuer_uri" {
  type        = string
  description = "OIDC issuer URI for the Workload Identity Pool Provider (e.g. 'https://token.actions.githubusercontent.com' or 'https://gitlab.com')."
}

variable "oidc_attribute_mapping" {
  type        = map(string)
  description = "Attribute mapping from OIDC token claims to Google Cloud WIF attributes."
}

variable "oidc_attribute_condition" {
  type        = string
  description = "CEL expression restricting which OIDC assertions are accepted by the Workload Identity Pool Provider."

  validation {
    condition     = length(trimspace(var.oidc_attribute_condition)) > 0
    error_message = "oidc_attribute_condition must be a non-empty CEL expression."
  }
}

variable "wif_principal_subpaths" {
  type        = list(string)
  default     = []
  description = "List of principalSet attribute subpaths (e.g. 'attribute.repository_owner/my-org' or 'attribute.repository/my-org/my-repo') granted roles/iam.workloadIdentityUser on the WIF Service Account."

  validation {
    condition     = alltrue([for p in var.wif_principal_subpaths : can(regex("^attribute\\.[a-zA-Z0-9_]+/[^*\\s]+$", trimspace(p)))])
    error_message = "Each entry in wif_principal_subpaths must match 'attribute.<name>/<value>' without wildcards ('*')."
  }
}

