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
# Governing: docs/openspec/specs/tech/components/terraform/spec.md#req-0005

locals {
  gcp_module_bucket_name       = ""
  gcp_module_job_name          = ""
  gcp_module_runtime_sa_emails = []
}

module "wif" {
  source = "./modules/wif"

  gcp_project_id              = var.gcp_project_id
  gcp_service_account_id      = var.gcp_service_account_id
  gcp_wif_pool_id             = var.gcp_wif_pool_id
  gcp_wif_provider_id         = var.gcp_wif_provider_id
  execution_mode              = var.execution_mode
  gcs_transit_bucket_name     = var.gcs_transit_bucket_name != "" ? var.gcs_transit_bucket_name : local.gcp_module_bucket_name
  cloud_run_runtime_sa_emails = length(var.cloud_run_runtime_sa_emails) > 0 ? var.cloud_run_runtime_sa_emails : local.gcp_module_runtime_sa_emails
  oidc_issuer_uri             = module.github.oidc_issuer_uri
  oidc_attribute_mapping      = module.github.oidc_attribute_mapping
  oidc_attribute_condition    = module.github.oidc_attribute_condition
  wif_principal_subpaths      = module.github.wif_principal_subpaths
}

module "github" {
  source = "./modules/github"

  github_scope_type              = var.github_scope_type
  github_owner                   = var.github_owner
  github_repositories            = var.github_repositories
  github_app_id                  = var.github_app_id
  gcp_project_id                 = var.gcp_project_id
  gcp_region                     = var.gcp_region
  gcp_workload_identity_provider = module.wif.gcp_workload_identity_provider
  gcp_service_account            = module.wif.gcp_service_account
  execution_mode                 = var.execution_mode
  gcs_transit_bucket_name        = var.gcs_transit_bucket_name != "" ? var.gcs_transit_bucket_name : local.gcp_module_bucket_name
  cloud_run_job_name             = var.cloud_run_job_name != "" ? var.cloud_run_job_name : local.gcp_module_job_name
}

moved {
  from = module.wif.github_issue_label.codemender_scan
  to   = module.github.github_issue_label.codemender_scan
}

moved {
  from = module.wif.github_actions_secret.wif_provider
  to   = module.github.github_actions_secret.wif_provider
}

moved {
  from = module.wif.github_actions_secret.runner_sa
  to   = module.github.github_actions_secret.runner_sa
}

moved {
  from = module.wif.github_actions_variable.gcp_project_id
  to   = module.github.github_actions_variable.gcp_project_id
}

moved {
  from = module.wif.github_actions_secret.app_id
  to   = module.github.github_actions_secret.app_id
}

moved {
  from = module.wif.github_actions_variable.gcs_transit_bucket
  to   = module.github.github_actions_variable.gcs_transit_bucket
}

moved {
  from = module.wif.github_actions_variable.cloud_run_job_name
  to   = module.github.github_actions_variable.cloud_run_job_name
}

moved {
  from = module.wif.github_actions_variable.gcp_region
  to   = module.github.github_actions_variable.gcp_region
}

