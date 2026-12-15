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
# Governing: docs/openspec/specs/tech/components/terraform/spec.md#req-0007
# Governing: docs/openspec/specs/tech/components/terraform-gitlab/spec.md#req-0001
# Governing: docs/openspec/specs/tech/components/terraform-gitlab/spec.md#req-0002

mock_provider "google" {}
mock_provider "google-beta" {}
mock_provider "github" {}
mock_provider "gitlab" {}

variables {
  gcp_project_id      = "test-codemender-project"
  gcp_region          = "us-central1"
  execution_mode      = "local"
  github_owner        = "test-org"
  github_repositories = ["repo-a", "test-org/repo-b"]
}

run "local_mode" {
  command = plan

  override_resource {
    target          = module.wif["github"].google_service_account.runner_sa
    override_during = plan
    values = {
      name  = "projects/test-codemender-project/serviceAccounts/codemender-wif-sa@test-codemender-project.iam.gserviceaccount.com"
      email = "codemender-wif-sa@test-codemender-project.iam.gserviceaccount.com"
    }
  }

  override_resource {
    target          = module.wif["github"].google_iam_workload_identity_pool_provider.wif_provider
    override_during = plan
    values = {
      name = "projects/123456789012/locations/global/workloadIdentityPools/codemender-wif-pool/providers/codemender-wif-provider"
    }
  }

  assert {
    condition     = output.execution_mode == "local"
    error_message = "Expected execution_mode output to be 'local'."
  }

  assert {
    condition     = local.use_github_app_auth == false
    error_message = "Expected local.use_github_app_auth to be false when GitHub App variables are not provided."
  }

  assert {
    condition     = length(module.github) == 1 && length(module.gitlab) == 0 && keys(module.wif) == ["github"]
    error_message = "Expected only GitHub and module.wif[\"github\"] to be provisioned when only GitHub inputs are set."
  }

  assert {
    condition     = module.github[0].oidc_attribute_condition == "assertion.repository_owner == 'test-org'"
    error_message = "Expected module.github[0] to compute org-scoped OIDC attribute condition."
  }

  assert {
    condition     = length(module.github[0].short_repo_names) == 2 && contains(module.github[0].short_repo_names, "repo-a") && contains(module.github[0].short_repo_names, "repo-b")
    error_message = "Expected module.github[0] to normalize short_repo_names across mixed repository entries."
  }

  assert {
    condition = (
      keys(output.wif_hosts) == ["github"] &&
      output.gcp_workload_identity_provider == "projects/123456789012/locations/global/workloadIdentityPools/codemender-wif-pool/providers/codemender-wif-provider" &&
      output.gcp_service_account == "codemender-wif-sa@test-codemender-project.iam.gserviceaccount.com" &&
      output.next_step_private_key_injection != null
    )
    error_message = "Expected GitHub outputs and wif_hosts[\"github\"] to be populated."
  }

  assert {
    condition     = output.gitlab_ci_variables == null && output.next_step_gitlab_manual_setup == null
    error_message = "Expected GitLab outputs to be null when GitLab is inactive."
  }
}

run "github_app_auth" {
  command = plan

  variables {
    github_app_id              = "123456"
    github_app_installation_id = "7891011"
    github_app_pem_file        = "-----BEGIN RSA PRIVATE KEY-----\nMIIEowIBAAKCAQEA0...\n-----END RSA PRIVATE KEY-----"
  }

  assert {
    condition     = local.use_github_app_auth == true
    error_message = "Expected local.use_github_app_auth to be true when GitHub App variables are provided."
  }
}

run "zero_hosts_rejected" {
  command = plan

  variables {
    github_owner        = ""
    github_repositories = []
    github_scope_type   = "org"
    gitlab              = null
  }

  expect_failures = [
    var.github_owner,
  ]
}

run "gitlab_only_rejects_local_mode" {
  command = plan

  variables {
    github_owner            = ""
    github_repositories     = []
    execution_mode          = "local"
    gcs_transit_bucket_name = "cm-transit-bucket"
    cloud_run_job_name      = "codemender-runner"
    gitlab = {
      allowed_group_ids = ["42"]
    }
  }

  expect_failures = [
    var.execution_mode,
  ]
}

run "multi_host_rejects_local_mode" {
  command = plan

  variables {
    execution_mode          = "local"
    gcs_transit_bucket_name = "cm-transit-bucket"
    cloud_run_job_name      = "codemender-runner"
    gitlab = {
      allowed_group_ids = ["42"]
    }
  }

  expect_failures = [
    var.execution_mode,
  ]
}

run "gitlab_rejects_global_region" {
  command = plan

  variables {
    github_owner                = ""
    github_repositories         = []
    execution_mode              = "cloud_run"
    gcp_region                  = "global"
    gcs_transit_bucket_name     = "cm-transit-bucket"
    cloud_run_job_name          = "codemender-runner"
    cloud_run_runtime_sa_emails = ["codemender-runner-sa@test-codemender-project.iam.gserviceaccount.com"]
    gitlab = {
      allowed_group_ids = ["42"]
    }
  }

  expect_failures = [
    var.gcp_region,
  ]
}

# Governing: docs/openspec/specs/tech/components/terraform/spec.md#req-0002
run "cloud_run_github_rejects_global_region" {
  command = plan

  variables {
    execution_mode              = "cloud_run"
    gcp_region                  = "global"
    gcs_transit_bucket_name     = "cm-transit-bucket"
    cloud_run_job_name          = "codemender-runner"
    cloud_run_runtime_sa_emails = ["codemender-runner-sa@test-codemender-project.iam.gserviceaccount.com"]
  }

  expect_failures = [
    var.gcp_region,
  ]
}

# Governing: docs/openspec/specs/tech/components/terraform/spec.md#req-0002
run "cloud_run_github_rejects_empty_region" {
  command = plan

  variables {
    execution_mode              = "cloud_run"
    gcp_region                  = "   "
    gcs_transit_bucket_name     = "cm-transit-bucket"
    cloud_run_job_name          = "codemender-runner"
    cloud_run_runtime_sa_emails = ["codemender-runner-sa@test-codemender-project.iam.gserviceaccount.com"]
  }

  expect_failures = [
    var.gcp_region,
  ]
}

# Governing: docs/openspec/specs/tech/components/terraform/spec.md#req-0002
run "local_mode_github_allows_global_region" {
  command = plan

  variables {
    execution_mode = "local"
    gcp_region     = "global"
  }

  assert {
    condition     = output.execution_mode == "local"
    error_message = "Expected local mode to allow gcp_region = 'global'."
  }
}

run "gitlab_rejects_non_https_url" {
  command = plan

  variables {
    github_owner                = ""
    github_repositories         = []
    execution_mode              = "cloud_run"
    gcs_transit_bucket_name     = "cm-transit-bucket"
    cloud_run_job_name          = "codemender-runner"
    cloud_run_runtime_sa_emails = ["codemender-runner-sa@test-codemender-project.iam.gserviceaccount.com"]
    gitlab = {
      url               = "http://gitlab.example.com"
      allowed_group_ids = ["42"]
    }
  }

  expect_failures = [
    var.gitlab,
  ]
}

run "gitlab_rejects_empty_allowlists" {
  command = plan

  variables {
    github_owner                = ""
    github_repositories         = []
    execution_mode              = "cloud_run"
    gcs_transit_bucket_name     = "cm-transit-bucket"
    cloud_run_job_name          = "codemender-runner"
    cloud_run_runtime_sa_emails = ["codemender-runner-sa@test-codemender-project.iam.gserviceaccount.com"]
    gitlab                      = {}
  }

  expect_failures = [
    var.gitlab,
  ]
}

run "gitlab_rejects_non_numeric_id" {
  command = plan

  variables {
    github_owner                = ""
    github_repositories         = []
    execution_mode              = "cloud_run"
    gcs_transit_bucket_name     = "cm-transit-bucket"
    cloud_run_job_name          = "codemender-runner"
    cloud_run_runtime_sa_emails = ["codemender-runner-sa@test-codemender-project.iam.gserviceaccount.com"]
    gitlab = {
      allowed_project_ids = ["group/project"]
    }
  }

  expect_failures = [
    var.gitlab,
  ]
}

run "gitlab_only_cloud_run_mode" {
  command = plan

  variables {
    github_owner                = ""
    github_repositories         = []
    execution_mode              = "cloud_run"
    gcs_transit_bucket_name     = "cm-transit-bucket"
    cloud_run_job_name          = "codemender-runner"
    cloud_run_runtime_sa_emails = ["codemender-runner-sa@test-codemender-project.iam.gserviceaccount.com"]
    github_app_id               = "123"
    github_app_installation_id  = "456"
    github_app_pem_file         = "UNUSED_PEM"
    gitlab = {
      url                 = "https://gitlab.example.com/"
      allowed_group_ids   = ["42"]
      allowed_project_ids = ["108"]
    }
  }

  override_resource {
    target          = module.wif["gitlab"].google_service_account.runner_sa
    override_during = plan
    values = {
      name  = "projects/test-codemender-project/serviceAccounts/codemender-gitlab-wif-sa@test-codemender-project.iam.gserviceaccount.com"
      email = "codemender-gitlab-wif-sa@test-codemender-project.iam.gserviceaccount.com"
    }
  }

  override_resource {
    target          = module.wif["gitlab"].google_iam_workload_identity_pool_provider.wif_provider
    override_during = plan
    values = {
      name = "projects/123456789012/locations/global/workloadIdentityPools/codemender-gitlab-wif-pool/providers/codemender-gitlab-wif-provider"
    }
  }

  assert {
    condition     = length(module.github) == 0 && length(module.gitlab) == 1 && keys(module.wif) == ["gitlab"]
    error_message = "Expected only GitLab and module.wif[\"gitlab\"] to be provisioned in GitLab-only mode."
  }

  assert {
    condition     = local.use_github_app_auth == false && local.gitlab_normalized_url == "https://gitlab.example.com"
    error_message = "Expected GitHub App auth to stay inactive and GitLab URL trailing slash to be stripped."
  }

  assert {
    condition = (
      local.wif_host_names["gitlab"].service_account_id == "codemender-gitlab-wif-sa" &&
      local.wif_host_names["gitlab"].wif_pool_id == "codemender-gitlab-wif-pool" &&
      local.wif_host_names["gitlab"].wif_provider_id == "codemender-gitlab-wif-provider"
    )
    error_message = "Expected GitLab WIF resources to use the codemender-gitlab-wif-* naming prefix."
  }

  assert {
    condition     = output.gcp_workload_identity_provider == null && output.gcp_service_account == null && output.next_step_private_key_injection == null
    error_message = "Expected legacy GitHub outputs to be null when GitHub is inactive."
  }

  assert {
    condition = (
      keys(output.wif_hosts) == ["gitlab"] &&
      output.wif_hosts["gitlab"].gcp_service_account == "codemender-gitlab-wif-sa@test-codemender-project.iam.gserviceaccount.com" &&
      output.gitlab_ci_variables["GCP_WIF_PROVIDER"] == "projects/123456789012/locations/global/workloadIdentityPools/codemender-gitlab-wif-pool/providers/codemender-gitlab-wif-provider" &&
      output.next_step_gitlab_manual_setup != null
    )
    error_message = "Expected GitLab outputs and wif_hosts[\"gitlab\"] to be populated."
  }
}

run "multi_host_github_and_gitlab_cloud_run_mode" {
  command = plan

  variables {
    github_owner                = "test-org"
    github_repositories         = ["repo-a"]
    execution_mode              = "cloud_run"
    gcs_transit_bucket_name     = "cm-transit-bucket"
    cloud_run_job_name          = "codemender-runner"
    cloud_run_runtime_sa_emails = ["codemender-runner-sa@test-codemender-project.iam.gserviceaccount.com"]
    gitlab = {
      allowed_group_ids   = ["42"]
      allowed_project_ids = ["108"]
    }
  }

  override_resource {
    target          = module.wif["github"].google_service_account.runner_sa
    override_during = plan
    values = {
      name  = "projects/test-codemender-project/serviceAccounts/codemender-wif-sa@test-codemender-project.iam.gserviceaccount.com"
      email = "codemender-wif-sa@test-codemender-project.iam.gserviceaccount.com"
    }
  }

  override_resource {
    target          = module.wif["github"].google_iam_workload_identity_pool_provider.wif_provider
    override_during = plan
    values = {
      name = "projects/123456789012/locations/global/workloadIdentityPools/codemender-wif-pool/providers/codemender-wif-provider"
    }
  }

  override_resource {
    target          = module.wif["gitlab"].google_service_account.runner_sa
    override_during = plan
    values = {
      name  = "projects/test-codemender-project/serviceAccounts/codemender-gitlab-wif-sa@test-codemender-project.iam.gserviceaccount.com"
      email = "codemender-gitlab-wif-sa@test-codemender-project.iam.gserviceaccount.com"
    }
  }

  override_resource {
    target          = module.wif["gitlab"].google_iam_workload_identity_pool_provider.wif_provider
    override_during = plan
    values = {
      name = "projects/123456789012/locations/global/workloadIdentityPools/codemender-gitlab-wif-pool/providers/codemender-gitlab-wif-provider"
    }
  }

  assert {
    condition     = length(module.github) == 1 && length(module.gitlab) == 1 && length(module.wif) == 2 && contains(keys(module.wif), "github") && contains(keys(module.wif), "gitlab")
    error_message = "Expected both GitHub and GitLab modules plus separate module.wif entries in multi-host mode."
  }

  assert {
    condition = (
      local.wif_host_names["github"].service_account_id == "codemender-wif-sa" &&
      local.wif_host_names["gitlab"].service_account_id == "codemender-gitlab-wif-sa" &&
      local.wif_host_names["github"].wif_pool_id == "codemender-wif-pool" &&
      local.wif_host_names["gitlab"].wif_pool_id == "codemender-gitlab-wif-pool"
    )
    error_message = "Expected distinct WIF pools and coordinator service accounts for GitHub and GitLab."
  }

  assert {
    condition = (
      contains(keys(output.wif_hosts), "github") &&
      contains(keys(output.wif_hosts), "gitlab") &&
      output.gcp_workload_identity_provider == "projects/123456789012/locations/global/workloadIdentityPools/codemender-wif-pool/providers/codemender-wif-provider" &&
      output.gcp_service_account == "codemender-wif-sa@test-codemender-project.iam.gserviceaccount.com" &&
      output.gitlab_ci_variables["GCP_SERVICE_ACCOUNT"] == "codemender-gitlab-wif-sa@test-codemender-project.iam.gserviceaccount.com"
    )
    error_message = "Expected both GitHub and GitLab outputs to be populated in multi-host mode."
  }
}
