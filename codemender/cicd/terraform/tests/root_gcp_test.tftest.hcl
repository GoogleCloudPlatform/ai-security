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

# Governing: docs/openspec/specs/tech/components/cloud-build/spec.md#req-0002
# Governing: docs/openspec/specs/tech/components/cloud-build/spec.md#req-0003
# Governing: docs/openspec/specs/tech/components/terraform/spec.md#req-0001
# Governing: docs/openspec/specs/tech/components/terraform/spec.md#req-0005
# Governing: docs/openspec/specs/tech/components/terraform/spec.md#req-0007

mock_provider "google" {}
mock_provider "google-beta" {}
mock_provider "github" {}

variables {
  gcp_project_id = "test-codemender-project"
  gcp_region     = "us-central1"
  github_owner   = "test-org"
  execution_mode = "cloud_run"
}

run "cloud_run_mode_composition" {
  command = plan

  override_resource {
    target          = module.gcp[0].google_service_account.runner_sa
    override_during = plan
    values = {
      name  = "projects/test-codemender-project/serviceAccounts/codemender-runner-sa@test-codemender-project.iam.gserviceaccount.com"
      email = "codemender-runner-sa@test-codemender-project.iam.gserviceaccount.com"
    }
  }

  override_resource {
    target          = module.gcp[0].google_service_account.cloudbuild_sa
    override_during = plan
    values = {
      id    = "projects/test-codemender-project/serviceAccounts/codemender-cloudbuild-sa@test-codemender-project.iam.gserviceaccount.com"
      name  = "projects/test-codemender-project/serviceAccounts/codemender-cloudbuild-sa@test-codemender-project.iam.gserviceaccount.com"
      email = "codemender-cloudbuild-sa@test-codemender-project.iam.gserviceaccount.com"
    }
  }

  override_resource {
    target          = module.wif.google_service_account.runner_sa
    override_during = plan
    values = {
      name  = "projects/test-codemender-project/serviceAccounts/codemender-wif-sa@test-codemender-project.iam.gserviceaccount.com"
      email = "codemender-wif-sa@test-codemender-project.iam.gserviceaccount.com"
    }
  }

  assert {
    condition     = length(module.gcp) == 1
    error_message = "Expected module.gcp to have count 1 in cloud_run execution mode."
  }

  assert {
    condition     = output.execution_mode == "cloud_run"
    error_message = "Expected output.execution_mode to be 'cloud_run'."
  }

  assert {
    condition     = output.cloud_run_reports_bucket_name != null
    error_message = "Expected cloud_run_reports_bucket_name output to be non-null in cloud_run mode."
  }

  assert {
    condition     = output.cloud_run_job_name != null
    error_message = "Expected cloud_run_job_name output to be non-null in cloud_run mode."
  }

  assert {
    condition     = var.runner_memory == "8Gi"
    error_message = "Expected default runner_memory in root module to be '8Gi'."
  }

  # Governing: docs/openspec/specs/tech/components/timeouts/spec.md#req-0003
  assert {
    condition     = var.runner_timeout == "3600s"
    error_message = "Expected default runner_timeout in root module to be '3600s'."
  }

  assert {
    condition     = output.cloud_run_artifact_registry_repository == "us-central1-docker.pkg.dev/test-codemender-project/codemender-runner"
    error_message = "Expected cloud_run_artifact_registry_repository output to match the Artifact Registry repository path."
  }

  assert {
    condition     = output.cloud_run_image_uri != null && startswith(output.cloud_run_image_uri, "us-central1-docker.pkg.dev/test-codemender-project/codemender-runner/codemender-runner:")
    error_message = "Expected cloud_run_image_uri output to start with the Artifact Registry image path."
  }

  assert {
    condition     = output.cloud_run_image_uri != "us-docker.pkg.dev/cloudrun/container/job:latest"
    error_message = "Expected cloud_run_image_uri not to use the placeholder container image."
  }

  assert {
    condition     = output.next_step_cloud_build_command != null && strcontains(output.next_step_cloud_build_command, "gcloud builds submit --config=cloudbuild.yaml --project=test-codemender-project --service-account=projects/test-codemender-project/serviceAccounts/codemender-cloudbuild-sa@test-codemender-project.iam.gserviceaccount.com")
    error_message = "Expected next_step_cloud_build_command output to contain the gcloud builds submit command targeting the dedicated cloudbuild_sa."
  }

  assert {
    condition     = output.cloud_run_cloudbuild_trigger_id == null
    error_message = "Expected cloud_run_cloudbuild_trigger_id to be null when cloudbuild_connection is unset."
  }

  assert {
    condition     = length(module.wif.google_cloud_run_v2_job_iam_member.cloud_run_job_executor) == 1 && module.wif.google_cloud_run_v2_job_iam_member.cloud_run_job_executor[0].role == "roles/run.jobsExecutorWithOverrides" && module.wif.google_cloud_run_v2_job_iam_member.cloud_run_job_executor[0].location == "us-central1"
    error_message = "Expected module.wif to bind job-scoped roles/run.jobsExecutorWithOverrides on the provisioned Cloud Run Job."
  }

  assert {
    condition     = length(module.wif.google_project_iam_member.cloud_run_viewer) == 1 && module.wif.google_project_iam_member.cloud_run_viewer[0].role == "roles/run.viewer"
    error_message = "Expected module.wif to bind project-level roles/run.viewer for Cloud Run operation polling."
  }
}

run "cloud_run_mode_cloudbuild_trigger_auto_derives_github_repo_uri" {
  command = plan

  variables {
    cloudbuild_connection = "github-conn"
  }

  override_resource {
    target          = module.gcp[0].google_service_account.runner_sa
    override_during = plan
    values = {
      name  = "projects/test-codemender-project/serviceAccounts/codemender-runner-sa@test-codemender-project.iam.gserviceaccount.com"
      email = "codemender-runner-sa@test-codemender-project.iam.gserviceaccount.com"
    }
  }

  override_resource {
    target          = module.gcp[0].google_service_account.cloudbuild_sa
    override_during = plan
    values = {
      id    = "projects/test-codemender-project/serviceAccounts/codemender-cloudbuild-sa@test-codemender-project.iam.gserviceaccount.com"
      name  = "projects/test-codemender-project/serviceAccounts/codemender-cloudbuild-sa@test-codemender-project.iam.gserviceaccount.com"
      email = "codemender-cloudbuild-sa@test-codemender-project.iam.gserviceaccount.com"
    }
  }

  override_resource {
    target          = module.gcp[0].google_cloudbuildv2_repository.runner_repo[0]
    override_during = plan
    values = {
      id = "projects/test-codemender-project/locations/us-central1/connections/github-conn/repositories/codemender-runner-repo"
    }
  }

  override_resource {
    target          = module.gcp[0].google_cloudbuild_trigger.runner_image[0]
    override_during = plan
    values = {
      id = "projects/test-codemender-project/locations/us-central1/triggers/codemender-runner-image"
    }
  }

  override_resource {
    target          = module.wif.google_service_account.runner_sa
    override_during = plan
    values = {
      name  = "projects/test-codemender-project/serviceAccounts/codemender-wif-sa@test-codemender-project.iam.gserviceaccount.com"
      email = "codemender-wif-sa@test-codemender-project.iam.gserviceaccount.com"
    }
  }

  assert {
    condition     = module.gcp[0].google_cloudbuildv2_repository.runner_repo[0].remote_uri == "https://github.com/test-org/codemender-runner.git"
    error_message = "Expected root module to auto-derive remote_uri from github_owner when cloudbuild_repo_uri is empty."
  }

  assert {
    condition     = output.cloud_run_cloudbuild_service_account == "codemender-cloudbuild-sa@test-codemender-project.iam.gserviceaccount.com"
    error_message = "Expected cloud_run_cloudbuild_service_account output to expose the Cloud Build SA email."
  }

  assert {
    condition     = output.cloud_run_cloudbuild_trigger_id == "projects/test-codemender-project/locations/us-central1/triggers/codemender-runner-image"
    error_message = "Expected cloud_run_cloudbuild_trigger_id output to expose the created trigger ID."
  }
}

