// Copyright 2026 Google LLC
//
// Licensed under the Apache License, Version 2.0 (the "License");
// you may not use this file except in compliance with the License.
// You may obtain a copy of the License at
//
//     http://www.apache.org/licenses/LICENSE-2.0
//
// Unless required by applicable law or agreed to in writing, software
// distributed under the License is distributed on an "AS IS" BASIS,
// WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
// See the License for the specific language governing permissions and
// limitations under the License.

# Governing: docs/openspec/specs/tech/components/artifact-cache/spec.md#req-0005
# Governing: docs/openspec/specs/tech/components/cloud-build/spec.md#req-0002
# Governing: docs/openspec/specs/tech/components/terraform/spec.md#req-0004
# Governing: docs/openspec/specs/tech/components/terraform/spec.md#req-0005
# Governing: docs/openspec/specs/tech/components/terraform/spec.md#req-0007
# Unit tests for GCP IAM and Service Accounts
mock_provider "google" {}
mock_provider "time" {}

override_resource {
  target = google_service_account.runner_sa
  values = {
    name  = "projects/test-project-123/serviceAccounts/test-iam-runner-sa@test-project-123.iam.gserviceaccount.com"
    email = "test-iam-runner-sa@test-project-123.iam.gserviceaccount.com"
  }
}

override_resource {
  target = google_service_account.cloudbuild_sa
  values = {
    id    = "projects/test-project-123/serviceAccounts/test-iam-cloudbuild-sa@test-project-123.iam.gserviceaccount.com"
    name  = "projects/test-project-123/serviceAccounts/test-iam-cloudbuild-sa@test-project-123.iam.gserviceaccount.com"
    email = "test-iam-cloudbuild-sa@test-project-123.iam.gserviceaccount.com"
  }
}

variables {
  project_id       = "test-project-123"
  region           = "us-central1"
  resource_prefix  = "test-iam"
  auto_build_image = false
}

run "iam_resources_created_correctly" {
  command = apply

  # Governing: docs/openspec/specs/tech/components/terraform/spec.md#req-0005
  assert {
    condition     = google_service_account.runner_sa.account_id == "test-iam-runner-sa"
    error_message = "Runner Service Account ID does not match expected prefix."
  }

  assert {
    condition     = output.runner_service_account_email == "test-iam-runner-sa@test-project-123.iam.gserviceaccount.com"
    error_message = "runner_service_account_email output does not match expected runner SA email."
  }

  assert {
    condition     = google_storage_bucket_iam_member.runner_reports_creator.role == "roles/storage.objectCreator" && google_storage_bucket_iam_member.runner_reports_creator.member == "serviceAccount:test-iam-runner-sa@test-project-123.iam.gserviceaccount.com"
    error_message = "Runner SA must be granted roles/storage.objectCreator on the transit/reports bucket."
  }

  assert {
    condition     = google_storage_bucket_iam_member.runner_reports_viewer.role == "roles/storage.objectViewer" && google_storage_bucket_iam_member.runner_reports_viewer.member == "serviceAccount:test-iam-runner-sa@test-project-123.iam.gserviceaccount.com"
    error_message = "Runner SA must be granted roles/storage.objectViewer on the transit/reports bucket."
  }

  assert {
    condition     = google_project_iam_member.runner_aiplatform_user.role == "roles/aiplatform.user" && google_project_iam_member.runner_aiplatform_user.member == "serviceAccount:test-iam-runner-sa@test-project-123.iam.gserviceaccount.com"
    error_message = "Runner SA must be granted roles/aiplatform.user for Vertex AI interactions."
  }

  # Governing: docs/openspec/specs/tech/components/cloud-build/spec.md#req-0002
  assert {
    condition     = google_cloud_run_v2_job_iam_member.cloudbuild_sa_job_developer.role == "roles/run.developer" && google_cloud_run_v2_job_iam_member.cloudbuild_sa_job_developer.member == "serviceAccount:test-iam-cloudbuild-sa@test-project-123.iam.gserviceaccount.com"
    error_message = "Dedicated Cloud Build SA must be granted job-scoped roles/run.developer on the runner Cloud Run Job."
  }

  assert {
    condition     = google_project_iam_member.cloudbuild_sa_run_viewer.role == "roles/run.viewer" && google_project_iam_member.cloudbuild_sa_run_viewer.member == "serviceAccount:test-iam-cloudbuild-sa@test-project-123.iam.gserviceaccount.com"
    error_message = "Dedicated Cloud Build SA must be granted roles/run.viewer for LRO update polling."
  }

  assert {
    condition     = google_service_account_iam_member.cloudbuild_runner_sa_user.role == "roles/iam.serviceAccountUser" && google_service_account_iam_member.cloudbuild_runner_sa_user.member == "serviceAccount:test-iam-cloudbuild-sa@test-project-123.iam.gserviceaccount.com"
    error_message = "Dedicated Cloud Build SA must be granted roles/iam.serviceAccountUser on the runner SA."
  }
}

