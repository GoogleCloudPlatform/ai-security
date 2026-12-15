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

# Governing: docs/openspec/specs/tech/components/cloud-build/spec.md#req-0002
# Governing: docs/openspec/specs/tech/components/cloud-build/spec.md#req-0003
# Governing: docs/openspec/specs/tech/components/terraform/spec.md#req-0007

mock_provider "google" {}
mock_provider "time" {}

override_resource {
  target = google_service_account.runner_sa
  values = {
    name  = "projects/test-project-123/serviceAccounts/test-cb-runner-sa@test-project-123.iam.gserviceaccount.com"
    email = "test-cb-runner-sa@test-project-123.iam.gserviceaccount.com"
  }
}

override_resource {
  target = google_service_account.cloudbuild_sa
  values = {
    id    = "projects/test-project-123/serviceAccounts/test-cb-cloudbuild-sa@test-project-123.iam.gserviceaccount.com"
    name  = "projects/test-project-123/serviceAccounts/test-cb-cloudbuild-sa@test-project-123.iam.gserviceaccount.com"
    email = "test-cb-cloudbuild-sa@test-project-123.iam.gserviceaccount.com"
  }
}

variables {
  project_id       = "test-project-123"
  region           = "us-central1"
  resource_prefix  = "test-cb"
  auto_build_image = false
}

run "cloudbuild_trigger_disabled_by_default" {
  command = apply

  assert {
    condition     = google_service_account.cloudbuild_sa.account_id == "test-cb-cloudbuild-sa"
    error_message = "Dedicated Cloud Build Service Account must follow '<resource_prefix>-cloudbuild-sa' naming."
  }

  assert {
    condition     = output.cloudbuild_service_account_email == "test-cb-cloudbuild-sa@test-project-123.iam.gserviceaccount.com"
    error_message = "cloudbuild_service_account_email output must match the dedicated Cloud Build SA email."
  }

  assert {
    condition     = length(google_cloudbuildv2_repository.runner_repo) == 0
    error_message = "google_cloudbuildv2_repository must have count 0 by default."
  }

  assert {
    condition     = length(google_cloudbuild_trigger.runner_image) == 0
    error_message = "google_cloudbuild_trigger must have count 0 by default."
  }

  assert {
    condition     = output.cloudbuild_trigger_id == null
    error_message = "cloudbuild_trigger_id output must be null when trigger is disabled."
  }
}

run "cloudbuild_connection_provisions_repo_and_trigger" {
  command = apply

  variables {
    cloudbuild_connection = "my-github-conn"
    cloudbuild_repo_uri   = "https://github.com/acme-org/ai-security"
  }

  override_resource {
    target = google_cloudbuildv2_repository.runner_repo[0]
    values = {
      id = "projects/test-project-123/locations/us-central1/connections/my-github-conn/repositories/test-cb-runner-repo"
    }
  }

  override_resource {
    target = google_cloudbuild_trigger.runner_image[0]
    values = {
      id = "projects/test-project-123/locations/us-central1/triggers/test-cb-runner-image"
    }
  }

  assert {
    condition     = length(google_cloudbuildv2_repository.runner_repo) == 1
    error_message = "google_cloudbuildv2_repository must be planned when cloudbuild_connection is set."
  }

  assert {
    condition     = google_cloudbuildv2_repository.runner_repo[0].parent_connection == "projects/test-project-123/locations/us-central1/connections/my-github-conn"
    error_message = "Short cloudbuild_connection name must expand to the regional connection resource path."
  }

  assert {
    condition     = google_cloudbuildv2_repository.runner_repo[0].remote_uri == "https://github.com/acme-org/ai-security.git"
    error_message = "cloudbuild_repo_uri must normalize to end with '.git'."
  }

  assert {
    condition     = length(google_cloudbuild_trigger.runner_image) == 1
    error_message = "google_cloudbuild_trigger must be planned when cloudbuild_connection is set."
  }

  assert {
    condition     = google_cloudbuild_trigger.runner_image[0].location == "us-central1" && google_cloudbuild_trigger.runner_image[0].filename == "codemender/cicd/cloudbuild.yaml"
    error_message = "Cloud Build trigger must be regional and target codemender/cicd/cloudbuild.yaml."
  }

  assert {
    condition     = google_cloudbuild_trigger.runner_image[0].service_account == "projects/test-project-123/serviceAccounts/test-cb-cloudbuild-sa@test-project-123.iam.gserviceaccount.com"
    error_message = "Cloud Build trigger must bind to the dedicated cloudbuild_sa."
  }

  assert {
    condition     = google_cloudbuild_trigger.runner_image[0].repository_event_config[0].repository == "projects/test-project-123/locations/us-central1/connections/my-github-conn/repositories/test-cb-runner-repo"
    error_message = "Cloud Build trigger must link to google_cloudbuildv2_repository.runner_repo[0].id."
  }

  assert {
    condition     = google_cloudbuild_trigger.runner_image[0].repository_event_config[0].push[0].branch == "^main$"
    error_message = "Cloud Build trigger must default to watching '^main$' branch pushes."
  }

  assert {
    condition     = google_cloudbuild_trigger.runner_image[0].substitutions["_REGION"] == "us-central1" && google_cloudbuild_trigger.runner_image[0].substitutions["_REPO_NAME"] == "test-cb-runner" && google_cloudbuild_trigger.runner_image[0].substitutions["_JOB_NAME"] == "test-cb-runner"
    error_message = "Cloud Build trigger must pass _REGION, _REPO_NAME, and _JOB_NAME substitutions."
  }

  assert {
    condition     = contains(google_cloudbuild_trigger.runner_image[0].included_files, "codemender/cicd/packages/codemender/**") && contains(google_cloudbuild_trigger.runner_image[0].included_files, "codemender/cicd/packages/launcher/**") && contains(google_cloudbuild_trigger.runner_image[0].included_files, "codemender/cicd/docker/runner.Dockerfile") && contains(google_cloudbuild_trigger.runner_image[0].included_files, "codemender/cicd/.dockerignore") && contains(google_cloudbuild_trigger.runner_image[0].included_files, "codemender/cicd/cloudbuild.yaml")
    error_message = "Cloud Build trigger included_files must cover codemender/cicd container build inputs."
  }

  assert {
    condition     = contains(google_cloudbuild_trigger.runner_image[0].ignored_files, "codemender/cicd/packages/codemender/**/test_*.py") && contains(google_cloudbuild_trigger.runner_image[0].ignored_files, "codemender/cicd/packages/launcher/**/test_*.py")
    error_message = "Cloud Build trigger ignored_files must exclude codemender/cicd unit tests."
  }

  assert {
    condition     = output.cloudbuild_trigger_id == "projects/test-project-123/locations/us-central1/triggers/test-cb-runner-image"
    error_message = "cloudbuild_trigger_id output must expose the trigger resource ID."
  }
}

run "prelinked_repository_id_provisions_trigger_without_duplicate_repo" {
  command = apply

  variables {
    cloudbuild_repository_id        = "projects/test-project-123/locations/us-central1/connections/existing-conn/repositories/existing-repo"
    cloudbuild_trigger_branch_regex = "^(main|release/.*)$"
  }

  assert {
    condition     = length(google_cloudbuildv2_repository.runner_repo) == 0
    error_message = "google_cloudbuildv2_repository must not be created when cloudbuild_repository_id is provided."
  }

  assert {
    condition     = length(google_cloudbuild_trigger.runner_image) == 1
    error_message = "google_cloudbuild_trigger must be created when cloudbuild_repository_id is provided."
  }

  assert {
    condition     = google_cloudbuild_trigger.runner_image[0].repository_event_config[0].repository == "projects/test-project-123/locations/us-central1/connections/existing-conn/repositories/existing-repo"
    error_message = "Cloud Build trigger must point directly to cloudbuild_repository_id."
  }

  assert {
    condition     = google_cloudbuild_trigger.runner_image[0].repository_event_config[0].push[0].branch == "^(main|release/.*)$"
    error_message = "Cloud Build trigger must honor custom cloudbuild_trigger_branch_regex."
  }
}

run "reject_cloudbuild_connection_without_repo_uri" {
  command = plan

  variables {
    cloudbuild_connection = "my-gitlab-conn"
    cloudbuild_repo_uri   = ""
  }

  expect_failures = [
    google_cloudbuildv2_repository.runner_repo,
  ]
}

run "reject_mutually_exclusive_connection_and_repository_id" {
  command = plan

  variables {
    cloudbuild_connection    = "my-github-conn"
    cloudbuild_repo_uri      = "https://github.com/acme-org/ai-security.git"
    cloudbuild_repository_id = "projects/test-project-123/locations/us-central1/connections/my-github-conn/repositories/existing-repo"
  }

  expect_failures = [
    google_cloudbuild_trigger.runner_image,
  ]
}
