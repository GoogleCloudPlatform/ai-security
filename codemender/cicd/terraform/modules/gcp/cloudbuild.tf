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

locals {
  cloudbuild_connection_trimmed    = trimspace(var.cloudbuild_connection)
  cloudbuild_repository_id_trimmed = trimspace(var.cloudbuild_repository_id)
  cloudbuild_repo_uri_trimmed      = trimspace(var.cloudbuild_repo_uri)

  cloudbuild_connection_id = (
    local.cloudbuild_connection_trimmed == "" ? "" :
    strcontains(local.cloudbuild_connection_trimmed, "/") ? local.cloudbuild_connection_trimmed :
    "projects/${var.project_id}/locations/${var.region}/connections/${local.cloudbuild_connection_trimmed}"
  )

  normalized_cloudbuild_repo_uri = (
    local.cloudbuild_repo_uri_trimmed == "" ? "" :
    endswith(local.cloudbuild_repo_uri_trimmed, ".git") ? local.cloudbuild_repo_uri_trimmed :
    "${local.cloudbuild_repo_uri_trimmed}.git"
  )

  create_cloudbuild_repository = local.cloudbuild_connection_id != "" && local.cloudbuild_repository_id_trimmed == ""
  enable_cloudbuild_trigger    = local.cloudbuild_connection_id != "" || local.cloudbuild_repository_id_trimmed != ""
}

resource "google_cloudbuildv2_repository" "runner_repo" {
  count             = local.create_cloudbuild_repository ? 1 : 0
  project           = var.project_id
  location          = var.region
  name              = trimspace(var.cloudbuild_repository_name) != "" ? trimspace(var.cloudbuild_repository_name) : "${var.resource_prefix}-runner-repo"
  parent_connection = local.cloudbuild_connection_id
  remote_uri        = local.normalized_cloudbuild_repo_uri

  lifecycle {
    precondition {
      condition     = local.normalized_cloudbuild_repo_uri != ""
      error_message = "cloudbuild_repo_uri must be set (for example, 'https://github.com/<owner>/ai-security.git') when cloudbuild_connection is configured."
    }
  }

  depends_on = [
    google_project_service.enabled_services["cloudbuild.googleapis.com"],
  ]
}

resource "google_cloudbuild_trigger" "runner_image" {
  count           = local.enable_cloudbuild_trigger ? 1 : 0
  project         = var.project_id
  location        = var.region
  name            = "${var.resource_prefix}-runner-image"
  description     = "Rebuilds and updates the ${google_cloud_run_v2_job.runner.name} Cloud Run Job container image on branch pushes."
  service_account = google_service_account.cloudbuild_sa.id
  filename        = "codemender/cicd/cloudbuild.yaml"

  included_files = [
    "codemender/cicd/docker/runner.Dockerfile",
    "codemender/cicd/.dockerignore",
    "codemender/cicd/cloudbuild.yaml",
    "codemender/cicd/packages/codemender/**",
    "codemender/cicd/packages/launcher/**",
  ]

  ignored_files = [
    "codemender/cicd/packages/codemender/**/*_test.py",
    "codemender/cicd/packages/codemender/**/test_*.py",
    "codemender/cicd/packages/codemender/**/testdata/**",
    "codemender/cicd/packages/launcher/**/*_test.py",
    "codemender/cicd/packages/launcher/**/test_*.py",
    "codemender/cicd/packages/launcher/**/testdata/**",
  ]

  repository_event_config {
    repository = local.cloudbuild_repository_id_trimmed != "" ? local.cloudbuild_repository_id_trimmed : google_cloudbuildv2_repository.runner_repo[0].id

    push {
      branch = var.cloudbuild_trigger_branch_regex
    }
  }

  substitutions = {
    _REGION    = var.region
    _REPO_NAME = google_artifact_registry_repository.docker_repo.repository_id
    _JOB_NAME  = google_cloud_run_v2_job.runner.name
  }

  lifecycle {
    precondition {
      condition     = !(local.cloudbuild_connection_trimmed != "" && local.cloudbuild_repository_id_trimmed != "")
      error_message = "Set either cloudbuild_connection (to provision google_cloudbuildv2_repository) or cloudbuild_repository_id (for a pre-linked 2nd-gen repository), not both."
    }
  }

  depends_on = [
    google_project_service.enabled_services["cloudbuild.googleapis.com"],
    google_artifact_registry_repository_iam_member.cloudbuild_ar_writer,
    google_project_iam_member.cloudbuild_storage_viewer,
    google_project_iam_member.cloudbuild_log_writer,
    google_cloud_run_v2_job_iam_member.cloudbuild_sa_job_developer,
    google_project_iam_member.cloudbuild_sa_run_viewer,
    google_service_account_iam_member.cloudbuild_runner_sa_user,
  ]
}
