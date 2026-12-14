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
# Governing: docs/openspec/specs/tech/components/terraform/spec.md#req-0003
# Governing: docs/openspec/specs/tech/components/terraform/spec.md#req-0004
# Governing: docs/openspec/specs/tech/systems/security-and-trust-zones/spec.md#req-0004
# Governing: docs/openspec/specs/tech/systems/security-and-trust-zones/spec.md#req-0005

# 1. Dedicated Service Account for CodeMender Runner via WIF
resource "google_service_account" "runner_sa" {
  project      = var.gcp_project_id
  account_id   = var.gcp_service_account_id
  display_name = "CodeMender WIF Runner SA"
  description  = "Assumed by CI/CD runners via Workload Identity Federation for CodeMender execution"
  depends_on   = [google_project_service.enabled_apis["iam.googleapis.com"]]
}

# 2a. Local Mode: Grant Vertex AI User role for Gemini model inference (REQ-0003)
resource "google_project_iam_member" "vertex_ai_user" {
  count   = var.execution_mode == "local" ? 1 : 0
  project = var.gcp_project_id
  role    = "roles/aiplatform.user"
  member  = "serviceAccount:${google_service_account.runner_sa.email}"
}

# 2b. Cloud Run Mode: Job-Scoped Executor, Project Viewer, Transit Bucket & Runtime SA actAs (REQ-0004)
# Needed so the CI/CD WIF Coordinator SA can trigger Cloud Run Job executions
# with per-run container argument/env overrides (--cache-uri, --task-id) and
# cancel timed-out or aborted executions, without granting job-definition
# mutation (roles/run.developer).
resource "google_cloud_run_v2_job_iam_member" "cloud_run_job_executor" {
  count      = var.execution_mode == "cloud_run" ? 1 : 0
  project    = var.gcp_project_id
  location   = var.cloud_run_job_location
  name       = var.cloud_run_job_name
  role       = "roles/run.jobsExecutorWithOverrides"
  member     = "serviceAccount:${google_service_account.runner_sa.email}"
  depends_on = [google_project_service.enabled_apis]
}

# Needed so the CI/CD WIF Coordinator SA can poll Cloud Run job execution and
# long-running operation status (run.operations.get is evaluated at project scope).
resource "google_project_iam_member" "cloud_run_viewer" {
  count      = var.execution_mode == "cloud_run" ? 1 : 0
  project    = var.gcp_project_id
  role       = "roles/run.viewer"
  member     = "serviceAccount:${google_service_account.runner_sa.email}"
  depends_on = [google_project_service.enabled_apis]
}

# Needed so the CI/CD runner can upload the repository snapshot/findings tarball
# to the GCS transit bucket before job execution and download the execution receipt,
# SARIF report, and patch artifacts afterward.
resource "google_storage_bucket_iam_member" "transit_bucket_access" {
  count  = var.execution_mode == "cloud_run" ? 1 : 0
  bucket = var.gcs_transit_bucket_name
  role   = "roles/storage.objectUser"
  member = "serviceAccount:${google_service_account.runner_sa.email}"
}

# Scoped strictly to the Cloud Run Job's attached runtime Service Account(s) so
# the WIF Coordinator SA remains authorized to pass per-run container argument
# and environment overrides (`run.jobs.runWithOverrides`).
resource "google_service_account_iam_member" "cloud_run_runtime_sa_act_as" {
  for_each           = var.execution_mode == "cloud_run" ? toset(var.cloud_run_runtime_sa_emails) : toset([])
  service_account_id = "projects/${var.gcp_project_id}/serviceAccounts/${each.value}"
  role               = "roles/iam.serviceAccountUser"
  member             = "serviceAccount:${google_service_account.runner_sa.email}"
}

# 3. Repo-Host-Agnostic Workload Identity Pool (REQ-0001)
resource "google_iam_workload_identity_pool" "wif_pool" {
  project                   = var.gcp_project_id
  workload_identity_pool_id = var.gcp_wif_pool_id
  display_name              = "CodeMender WIF Pool"
  description               = "OIDC Identity Pool for CodeMender CI/CD workflows"
  depends_on                = [google_project_service.enabled_apis["iam.googleapis.com"]]
}

# 4. Repo-Host-Agnostic Workload Identity Pool OIDC Provider (REQ-0001)
resource "google_iam_workload_identity_pool_provider" "wif_provider" {
  project                            = var.gcp_project_id
  workload_identity_pool_id          = google_iam_workload_identity_pool.wif_pool.workload_identity_pool_id
  workload_identity_pool_provider_id = var.gcp_wif_provider_id
  display_name                       = "CodeMender WIF Provider"
  description                        = "OIDC Provider for CodeMender CI/CD runners"

  attribute_mapping   = var.oidc_attribute_mapping
  attribute_condition = var.oidc_attribute_condition

  oidc {
    issuer_uri = var.oidc_issuer_uri
  }
}

# 5. Service Account WIF Principal Bindings (REQ-0001)
resource "google_service_account_iam_member" "wif_principal_binding" {
  for_each           = toset(var.wif_principal_subpaths)
  service_account_id = google_service_account.runner_sa.name
  role               = "roles/iam.workloadIdentityUser"
  member             = "principalSet://iam.googleapis.com/${google_iam_workload_identity_pool.wif_pool.name}/${each.value}"
}

moved {
  from = google_iam_workload_identity_pool.github_pool
  to   = google_iam_workload_identity_pool.wif_pool
}

moved {
  from = google_iam_workload_identity_pool_provider.github_provider
  to   = google_iam_workload_identity_pool_provider.wif_provider
}

