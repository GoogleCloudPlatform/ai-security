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
# Hermetic unit tests for GitLab OIDC scoping and CI/CD variable bootstrap module

mock_provider "gitlab" {}

variables {
  gitlab_url                     = "https://gitlab.com/"
  allowed_group_ids              = ["42"]
  allowed_project_ids            = ["108"]
  gcp_project_id                 = "test-codemender-project"
  gcp_region                     = "us-central1"
  gcp_workload_identity_provider = "projects/123456789/locations/global/workloadIdentityPools/codemender-gitlab-wif-pool/providers/codemender-gitlab-wif-provider"
  gcp_service_account            = "codemender-gitlab-wif-sa@test-codemender-project.iam.gserviceaccount.com"
  gcs_transit_bucket_name        = "cm-transit-bucket"
  cloud_run_job_name             = "codemender-runner"
}

run "both_group_and_project_allowlists" {
  command = plan

  assert {
    condition     = output.oidc_issuer_uri == "https://gitlab.com"
    error_message = "Trailing slash must be stripped from gitlab_url."
  }

  assert {
    condition = output.oidc_attribute_mapping == tomap({
      "google.subject"         = "assertion.project_id + ':' + assertion.job_id"
      "attribute.namespace_id" = "assertion.namespace_id"
      "attribute.project_id"   = "assertion.project_id"
    })
    error_message = "Expected GitLab OIDC attribute mapping with short <project_id>:<job_id> subject and numeric namespace/project IDs."
  }

  assert {
    condition     = output.oidc_attribute_condition == "assertion.pipeline_source == 'merge_request_event' && (assertion.namespace_id in [\"42\"] || assertion.project_id in [\"108\"])"
    error_message = "Expected parenthesized Merge Request source condition matching both namespace_id and project_id allowlists."
  }

  assert {
    condition     = output.wif_principal_subpaths == tolist(["attribute.namespace_id/42", "attribute.project_id/108"])
    error_message = "Expected group IDs bound to namespace_id and project IDs bound to project_id without cross-binding."
  }

  assert {
    condition     = length(gitlab_group_variable.ci_variables) == 6 && alltrue([for v in gitlab_group_variable.ci_variables : v.group == "42" && v.protected == false && v.raw == true])
    error_message = "Expected 6 unprotected raw group CI/CD variables on group 42."
  }

  assert {
    condition     = length(gitlab_project_variable.ci_variables) == 6 && alltrue([for v in gitlab_project_variable.ci_variables : v.project == "108" && v.protected == false && v.raw == true])
    error_message = "Expected 6 unprotected raw project CI/CD variables on project 108."
  }

  assert {
    condition = (
      gitlab_group_variable.ci_variables["42:GCP_PROJECT_ID"].value == "test-codemender-project" &&
      gitlab_group_variable.ci_variables["42:GCP_WIF_PROVIDER"].value == "projects/123456789/locations/global/workloadIdentityPools/codemender-gitlab-wif-pool/providers/codemender-gitlab-wif-provider" &&
      gitlab_group_variable.ci_variables["42:GCP_SERVICE_ACCOUNT"].value == "codemender-gitlab-wif-sa@test-codemender-project.iam.gserviceaccount.com" &&
      gitlab_group_variable.ci_variables["42:CODEMENDER_GCS_TRANSIT_BUCKET"].value == "cm-transit-bucket" &&
      gitlab_group_variable.ci_variables["42:CODEMENDER_CLOUD_RUN_JOB_NAME"].value == "codemender-runner" &&
      gitlab_group_variable.ci_variables["42:CODEMENDER_GCP_REGION"].value == "us-central1"
    )
    error_message = "Expected all six GitLab group CI/CD variables to match the configured GCP and Cloud Run values."
  }

  assert {
    condition = output.gitlab_ci_variables == {
      GCP_PROJECT_ID                = "test-codemender-project"
      GCP_WIF_PROVIDER              = "projects/123456789/locations/global/workloadIdentityPools/codemender-gitlab-wif-pool/providers/codemender-gitlab-wif-provider"
      GCP_SERVICE_ACCOUNT           = "codemender-gitlab-wif-sa@test-codemender-project.iam.gserviceaccount.com"
      CODEMENDER_GCS_TRANSIT_BUCKET = "cm-transit-bucket"
      CODEMENDER_CLOUD_RUN_JOB_NAME = "codemender-runner"
      CODEMENDER_GCP_REGION         = "us-central1"
    }
    error_message = "Expected grouped gitlab_ci_variables output to contain all six expected settings."
  }

  assert {
    condition = (
      strcontains(output.next_step_gitlab_manual_setup, "CODEMENDER_GITLAB_TOKEN") &&
      strcontains(output.next_step_gitlab_manual_setup, "masked") &&
      strcontains(output.next_step_gitlab_manual_setup, "hidden") &&
      strcontains(output.next_step_gitlab_manual_setup, "unprotected") &&
      strcontains(output.next_step_gitlab_manual_setup, "raw") &&
      strcontains(output.next_step_gitlab_manual_setup, "Reporter") &&
      strcontains(output.next_step_gitlab_manual_setup, "api") &&
      strcontains(output.next_step_gitlab_manual_setup, "docker/gitlab.Dockerfile") &&
      strcontains(output.next_step_gitlab_manual_setup, "GitLab Container Registry") &&
      strcontains(output.next_step_gitlab_manual_setup, "@sha256:") &&
      strcontains(output.next_step_gitlab_manual_setup, "templates/codemender.yml")
    )
    error_message = "Expected next_step_gitlab_manual_setup to document CODEMENDER_GITLAB_TOKEN flags/scope and GitLab Container Registry digest-pinned image setup."
  }
}

run "group_only_allowlist" {
  command = plan

  variables {
    allowed_group_ids   = ["42", "99"]
    allowed_project_ids = []
  }

  assert {
    condition     = output.oidc_attribute_condition == "assertion.pipeline_source == 'merge_request_event' && (assertion.namespace_id in [\"42\",\"99\"])"
    error_message = "Group-only allowlist must emit only the namespace_id clause."
  }

  assert {
    condition     = output.wif_principal_subpaths == tolist(["attribute.namespace_id/42", "attribute.namespace_id/99"])
    error_message = "Group-only allowlist must bind only attribute.namespace_id subpaths."
  }

  assert {
    condition     = length(gitlab_group_variable.ci_variables) == 12 && length(gitlab_project_variable.ci_variables) == 0
    error_message = "Group-only allowlist must create 12 group variables and 0 project variables."
  }
}

run "project_only_allowlist" {
  command = plan

  variables {
    allowed_group_ids   = []
    allowed_project_ids = ["108"]
  }

  assert {
    condition     = output.oidc_attribute_condition == "assertion.pipeline_source == 'merge_request_event' && (assertion.project_id in [\"108\"])"
    error_message = "Project-only allowlist must emit only the project_id clause."
  }

  assert {
    condition     = output.wif_principal_subpaths == tolist(["attribute.project_id/108"])
    error_message = "Project-only allowlist must bind only attribute.project_id subpaths."
  }

  assert {
    condition     = length(gitlab_group_variable.ci_variables) == 0 && length(gitlab_project_variable.ci_variables) == 6
    error_message = "Project-only allowlist must create 0 group variables and 6 project variables."
  }
}

run "self_managed_https_url_strips_trailing_slashes" {
  command = plan

  variables {
    gitlab_url = "https://gitlab.example.com//"
  }

  assert {
    condition     = output.oidc_issuer_uri == "https://gitlab.example.com"
    error_message = "Self-managed HTTPS URL must strip trailing slashes."
  }
}

run "rejects_empty_allowlists" {
  command = plan

  variables {
    allowed_group_ids   = []
    allowed_project_ids = []
  }

  expect_failures = [
    var.allowed_project_ids,
  ]
}

run "rejects_non_https_url" {
  command = plan

  variables {
    gitlab_url = "http://gitlab.example.com"
  }

  expect_failures = [
    var.gitlab_url,
  ]
}

run "rejects_non_numeric_group_id" {
  command = plan

  variables {
    allowed_group_ids = ["my-group"]
  }

  expect_failures = [
    var.allowed_group_ids,
  ]
}

run "rejects_wildcard_group_id" {
  command = plan

  variables {
    allowed_group_ids = ["*"]
  }

  expect_failures = [
    var.allowed_group_ids,
  ]
}

run "rejects_zero_group_id" {
  command = plan

  variables {
    allowed_group_ids = ["0"]
  }

  expect_failures = [
    var.allowed_group_ids,
  ]
}

run "rejects_path_project_id" {
  command = plan

  variables {
    allowed_project_ids = ["group/project"]
  }

  expect_failures = [
    var.allowed_project_ids,
  ]
}

run "rejects_global_region" {
  command = plan

  variables {
    gcp_region = "global"
  }

  expect_failures = [
    var.gcp_region,
  ]
}

run "rejects_empty_transit_bucket" {
  command = plan

  variables {
    gcs_transit_bucket_name = ""
  }

  expect_failures = [
    var.gcs_transit_bucket_name,
  ]
}

run "rejects_empty_cloud_run_job_name" {
  command = plan

  variables {
    cloud_run_job_name = ""
  }

  expect_failures = [
    var.cloud_run_job_name,
  ]
}
