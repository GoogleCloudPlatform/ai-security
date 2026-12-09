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

# Governing: docs/openspec/specs/tech/components/artifact-cache/spec.md#req-0005
# Governing: docs/openspec/specs/tech/components/cloud-build/spec.md#req-0002
# Governing: docs/openspec/specs/tech/components/terraform/spec.md#req-0004
# Governing: docs/openspec/specs/tech/components/terraform/spec.md#req-0005
# Governing: docs/openspec/specs/tech/systems/security-and-trust-zones/spec.md#req-0005

resource "google_service_account" "runner_sa" {
  account_id   = "${var.resource_prefix}-runner-sa"
  display_name = "CodeMender Orchestrator Service Account (${var.resource_prefix})"
  project      = var.project_id
  depends_on   = [google_project_service.enabled_services["iam.googleapis.com"]]
}

# Governing: docs/openspec/specs/tech/components/cloud-build/spec.md#req-0002
resource "google_service_account" "cloudbuild_sa" {
  account_id   = "${var.resource_prefix}-cloudbuild-sa"
  display_name = "CodeMender Cloud Build Service Account (${var.resource_prefix})"
  project      = var.project_id
  depends_on   = [google_project_service.enabled_services["iam.googleapis.com"]]
}

# Governing: docs/openspec/specs/tech/components/artifact-cache/spec.md#req-0005
# Governing: docs/openspec/specs/tech/components/terraform/spec.md#req-0004
# Governing: docs/openspec/specs/tech/systems/security-and-trust-zones/spec.md#req-0005
# Bucket-level IAM for Runner SA
resource "google_storage_bucket_iam_member" "runner_reports_admin" {
  bucket = google_storage_bucket.reports.name
  role   = "roles/storage.objectUser"
  member = "serviceAccount:${google_service_account.runner_sa.email}"
}

locals {
  log_writer_service_accounts = {
    "runner" = "serviceAccount:${google_service_account.runner_sa.email}"
  }
}

# Logging Writer IAM for Runner Service Account
resource "google_project_iam_member" "service_accounts_log_writer" {
  for_each = local.log_writer_service_accounts
  project  = var.project_id
  role     = "roles/logging.logWriter"
  member   = each.value
}

# Agent Platform / Vertex AI IAM for Runner SA (required for CodeMender LLM interactions)
resource "google_project_iam_member" "runner_aiplatform_user" {
  project = var.project_id
  role    = "roles/aiplatform.user"
  member  = "serviceAccount:${google_service_account.runner_sa.email}"
}

# Grant Cloud Run Developer to default Cloud Build SAs so manual gcloud builds submit runs can update the Cloud Run Job image
resource "google_project_iam_member" "cloudbuild_run_developer" {
  for_each = local.default_cloudbuild_service_accounts
  project  = var.project_id
  role     = "roles/run.developer"
  member   = each.value
  depends_on = [
    google_project_service.enabled_services["iam.googleapis.com"],
    google_project_service.enabled_services["cloudbuild.googleapis.com"],
  ]
}

# Governing: docs/openspec/specs/tech/components/cloud-build/spec.md#req-0002
# Grant job-scoped Cloud Run Developer + project Cloud Run Viewer (for LRO polling) to the dedicated Cloud Build SA
resource "google_cloud_run_v2_job_iam_member" "cloudbuild_sa_job_developer" {
  project  = google_cloud_run_v2_job.runner.project
  location = google_cloud_run_v2_job.runner.location
  name     = google_cloud_run_v2_job.runner.name
  role     = "roles/run.developer"
  member   = "serviceAccount:${google_service_account.cloudbuild_sa.email}"
}

resource "google_project_iam_member" "cloudbuild_sa_run_viewer" {
  project = var.project_id
  role    = "roles/run.viewer"
  member  = "serviceAccount:${google_service_account.cloudbuild_sa.email}"
  depends_on = [
    google_project_service.enabled_services["iam.googleapis.com"],
    google_project_service.enabled_services["run.googleapis.com"],
  ]
}

# Grant Service Account User to Cloud Build SAs on the Runner SA
resource "google_service_account_iam_member" "cloudbuild_runner_sa_user" {
  for_each           = local.cloudbuild_service_accounts
  service_account_id = google_service_account.runner_sa.name
  role               = "roles/iam.serviceAccountUser"
  member             = each.value
}
