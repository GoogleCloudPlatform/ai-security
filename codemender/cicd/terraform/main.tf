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

  # Activate GitHub strictly from non-sensitive identity/repository inputs so
  # sensitive auth variables never taint local.enabled_hosts for_each keys.
  github_enabled = (
    trimspace(var.github_owner) != "" ||
    length(var.github_repositories) > 0 ||
    var.github_scope_type != "org"
  )

  gitlab_enabled = var.gitlab != null

  gitlab_normalized_url = (
    var.gitlab != null
    ? trim(trimspace(var.gitlab.url), "/")
    : ""
  )

  # Keep module.wif for_each keyed strictly from variable inputs so the Terraform DAG stays acyclic.
  enabled_hosts = toset(concat(
    local.github_enabled ? ["github"] : [],
    local.gitlab_enabled ? ["gitlab"] : [],
  ))

  effective_gcs_transit_bucket_name = (
    var.gcs_transit_bucket_name != ""
    ? var.gcs_transit_bucket_name
    : local.gcp_module_bucket_name
  )

  effective_cloud_run_job_name = (
    var.cloud_run_job_name != ""
    ? var.cloud_run_job_name
    : local.gcp_module_job_name
  )

  effective_cloud_run_runtime_sa_emails = (
    length(var.cloud_run_runtime_sa_emails) > 0
    ? var.cloud_run_runtime_sa_emails
    : local.gcp_module_runtime_sa_emails
  )

  # Keep GitHub's configurable WIF IDs for backward compatibility while isolating GitLab
  # onto distinct prefixed IDs so both hosts can share one Terraform state without collisions.
  wif_host_names = {
    github = {
      service_account_id = var.gcp_service_account_id
      wif_pool_id        = var.gcp_wif_pool_id
      wif_provider_id    = var.gcp_wif_provider_id
    }
    # Governing: docs/openspec/specs/tech/components/terraform-gitlab/spec.md#req-0001
    gitlab = {
      service_account_id = "codemender-gitlab-wif-sa"
      wif_pool_id        = "codemender-gitlab-wif-pool"
      wif_provider_id    = "codemender-gitlab-wif-provider"
    }
  }

  # Normalize map and list types across hosts so merge() has uniform object types.
  host_oidc = merge(
    local.github_enabled ? {
      github = {
        oidc_issuer_uri          = module.github[0].oidc_issuer_uri
        oidc_attribute_mapping   = tomap(module.github[0].oidc_attribute_mapping)
        oidc_attribute_condition = module.github[0].oidc_attribute_condition
        wif_principal_subpaths   = tolist(module.github[0].wif_principal_subpaths)
      }
    } : {},
    local.gitlab_enabled ? {
      gitlab = {
        oidc_issuer_uri          = module.gitlab[0].oidc_issuer_uri
        oidc_attribute_mapping   = tomap(module.gitlab[0].oidc_attribute_mapping)
        oidc_attribute_condition = module.gitlab[0].oidc_attribute_condition
        wif_principal_subpaths   = tolist(module.gitlab[0].wif_principal_subpaths)
      }
    } : {},
  )
}

module "wif" {
  source   = "./modules/wif"
  for_each = local.enabled_hosts

  gcp_project_id              = var.gcp_project_id
  gcp_service_account_id      = local.wif_host_names[each.key].service_account_id
  gcp_wif_pool_id             = local.wif_host_names[each.key].wif_pool_id
  gcp_wif_provider_id         = local.wif_host_names[each.key].wif_provider_id
  execution_mode              = var.execution_mode
  gcs_transit_bucket_name     = local.effective_gcs_transit_bucket_name
  cloud_run_job_name          = local.effective_cloud_run_job_name
  cloud_run_job_location      = var.gcp_region
  cloud_run_runtime_sa_emails = local.effective_cloud_run_runtime_sa_emails
  oidc_issuer_uri             = local.host_oidc[each.key].oidc_issuer_uri
  oidc_attribute_mapping      = local.host_oidc[each.key].oidc_attribute_mapping
  oidc_attribute_condition    = local.host_oidc[each.key].oidc_attribute_condition
  wif_principal_subpaths      = local.host_oidc[each.key].wif_principal_subpaths
}

module "github" {
  source = "./modules/github"
  count  = local.github_enabled ? 1 : 0

  github_scope_type              = var.github_scope_type
  github_owner                   = var.github_owner
  github_repositories            = var.github_repositories
  github_app_id                  = var.github_app_id
  gcp_project_id                 = var.gcp_project_id
  gcp_region                     = var.gcp_region
  gcp_workload_identity_provider = module.wif["github"].gcp_workload_identity_provider
  gcp_service_account            = module.wif["github"].gcp_service_account
  execution_mode                 = var.execution_mode
  gcs_transit_bucket_name        = local.effective_gcs_transit_bucket_name
  cloud_run_job_name             = local.effective_cloud_run_job_name
}

# Governing: docs/openspec/specs/tech/components/terraform-gitlab/spec.md#req-0001
# Governing: docs/openspec/specs/tech/components/terraform-gitlab/spec.md#req-0002
module "gitlab" {
  source = "./modules/gitlab"
  count  = local.gitlab_enabled ? 1 : 0

  gitlab_url                     = var.gitlab.url
  allowed_group_ids              = var.gitlab.allowed_group_ids
  allowed_project_ids            = var.gitlab.allowed_project_ids
  gcp_project_id                 = var.gcp_project_id
  gcp_region                     = var.gcp_region
  gcp_workload_identity_provider = module.wif["gitlab"].gcp_workload_identity_provider
  gcp_service_account            = module.wif["gitlab"].gcp_service_account
  gcs_transit_bucket_name        = local.effective_gcs_transit_bucket_name
  cloud_run_job_name             = local.effective_cloud_run_job_name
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

# Preserve existing single-host GitHub deployments in place across multi-host keying.
moved {
  from = module.wif
  to   = module.wif["github"]
}

moved {
  from = module.github
  to   = module.github[0]
}
