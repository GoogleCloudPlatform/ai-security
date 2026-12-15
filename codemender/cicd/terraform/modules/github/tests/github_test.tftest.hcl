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
# Governing: docs/openspec/specs/tech/components/terraform/spec.md#req-0007
# Hermetic unit tests for GitHub OIDC scoping and repository bootstrap module

mock_provider "github" {}

variables {
  github_owner                   = "test-org"
  github_app_id                  = "123456"
  github_repositories            = ["repo-a", "test-org/repo-b"]
  gcp_project_id                 = "test-codemender-project"
  gcp_region                     = "global"
  execution_mode                 = "local"
  gcp_workload_identity_provider = "projects/123456789/locations/global/workloadIdentityPools/codemender-wif-pool/providers/codemender-wif-provider"
  gcp_service_account            = "codemender-wif-sa@test-codemender-project.iam.gserviceaccount.com"
}

run "local_mode_github_resources_and_oidc_outputs" {
  command = plan

  assert {
    condition     = output.oidc_issuer_uri == "https://token.actions.githubusercontent.com"
    error_message = "Expected oidc_issuer_uri to match GitHub Actions OIDC issuer."
  }

  assert {
    condition     = output.oidc_attribute_condition == "assertion.repository_owner == 'test-org'"
    error_message = "Expected oidc_attribute_condition to match org scoping."
  }

  assert {
    condition     = output.wif_principal_subpaths == tolist(["attribute.repository_owner/test-org"])
    error_message = "Expected wif_principal_subpaths to contain org repository_owner subpath."
  }

  assert {
    condition     = length(github_issue_label.codemender_scan) == 2
    error_message = "Label 'codemender-scan' must be created for both target repositories."
  }

  assert {
    condition     = length(github_actions_secret.wif_provider) == 2 && github_actions_secret.wif_provider["repo-a"].secret_name == "CODEMENDER_WORKLOAD_IDENTITY_PROVIDER"
    error_message = "CODEMENDER_WORKLOAD_IDENTITY_PROVIDER secret must be created for both target repositories."
  }

  assert {
    condition     = length(github_actions_secret.runner_sa) == 2 && github_actions_secret.runner_sa["repo-a"].secret_name == "CODEMENDER_SERVICE_ACCOUNT"
    error_message = "CODEMENDER_SERVICE_ACCOUNT secret must be created for both target repositories."
  }

  assert {
    condition     = length(github_actions_variable.gcp_project_id) == 2 && github_actions_variable.gcp_project_id["repo-a"].variable_name == "CODEMENDER_GCP_PROJECT_ID"
    error_message = "CODEMENDER_GCP_PROJECT_ID variable must be created for both target repositories."
  }

  assert {
    condition     = length(github_actions_secret.app_id) == 2
    error_message = "GH_APP_ID secret must be created for both target repositories."
  }

  assert {
    condition     = length(github_actions_variable.gcs_transit_bucket) == 0 && length(github_actions_variable.cloud_run_job_name) == 0 && length(github_actions_variable.gcp_region) == 0
    error_message = "Cloud Run GitHub repository variables must not be created in local mode."
  }
}

run "cloud_run_execution_mode_github_variables" {
  command = plan

  variables {
    execution_mode          = "cloud_run"
    gcp_region              = "us-central1"
    gcs_transit_bucket_name = "cm-transit-bucket"
    cloud_run_job_name      = "codemender-runner"
  }

  assert {
    condition     = length(github_actions_variable.gcs_transit_bucket) == 2 && github_actions_variable.gcs_transit_bucket["repo-a"].variable_name == "CODEMENDER_GCS_TRANSIT_BUCKET" && github_actions_variable.gcs_transit_bucket["repo-a"].value == "cm-transit-bucket"
    error_message = "CODEMENDER_GCS_TRANSIT_BUCKET repository variable must be configured on both target repositories."
  }

  assert {
    condition     = length(github_actions_variable.cloud_run_job_name) == 2 && github_actions_variable.cloud_run_job_name["repo-a"].variable_name == "CODEMENDER_CLOUD_RUN_JOB_NAME" && github_actions_variable.cloud_run_job_name["repo-a"].value == "codemender-runner"
    error_message = "CODEMENDER_CLOUD_RUN_JOB_NAME repository variable must be configured on both target repositories."
  }

  assert {
    condition     = length(github_actions_variable.gcp_region) == 2 && github_actions_variable.gcp_region["repo-a"].variable_name == "CODEMENDER_GCP_REGION" && github_actions_variable.gcp_region["repo-a"].value == "us-central1"
    error_message = "CODEMENDER_GCP_REGION repository variable must be configured on both target repositories."
  }
}

run "repository_list_scoping_and_normalization" {
  command = plan

  variables {
    github_scope_type = "repositories"
    github_repositories = [
      "repo-a",
      "test-org/repo-b",
      "https://github.com/test-org/repo-c",
      "http://github.com/test-org/repo-d.git",
      "https://github.com/test-org/repo-e/",
    ]
  }

  assert {
    condition     = output.oidc_attribute_condition == "assertion.repository in [\"test-org/repo-a\",\"test-org/repo-b\",\"test-org/repo-c\",\"test-org/repo-d\",\"test-org/repo-e\"]"
    error_message = "oidc_attribute_condition does not match expected repository list scoping."
  }

  assert {
    condition     = length(output.wif_principal_subpaths) == 5 && contains(output.wif_principal_subpaths, "attribute.repository/test-org/repo-a") && contains(output.wif_principal_subpaths, "attribute.repository/test-org/repo-e")
    error_message = "wif_principal_subpaths must contain each normalized full repository name."
  }

  assert {
    condition     = length(github_issue_label.codemender_scan) == 5 && contains(keys(github_issue_label.codemender_scan), "repo-a") && contains(keys(github_issue_label.codemender_scan), "repo-b") && contains(keys(github_issue_label.codemender_scan), "repo-c") && contains(keys(github_issue_label.codemender_scan), "repo-d") && contains(keys(github_issue_label.codemender_scan), "repo-e")
    error_message = "Labels must be created based on short_repo_names."
  }
}

run "repositories_scope_requires_non_empty_github_repositories" {
  command = plan

  variables {
    github_scope_type   = "repositories"
    github_repositories = []
  }

  expect_failures = [
    var.github_repositories,
  ]
}

run "cloud_run_mode_requires_gcs_transit_bucket_name" {
  command = plan

  variables {
    execution_mode          = "cloud_run"
    gcs_transit_bucket_name = ""
  }

  expect_failures = [
    var.gcs_transit_bucket_name,
  ]
}

run "empty_github_owner_rejected_in_org_scope" {
  command = plan

  variables {
    github_scope_type = "org"
    github_owner      = "   "
  }

  expect_failures = [
    var.github_owner,
  ]
}

