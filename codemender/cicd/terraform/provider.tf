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

terraform {
  required_version = ">= 1.9.0"
  required_providers {
    google = {
      source  = "hashicorp/google"
      version = ">= 5.0.0"
    }
    google-beta = {
      source  = "hashicorp/google-beta"
      version = ">= 5.0.0"
    }
    github = {
      source  = "integrations/github"
      version = ">= 6.0.0"
    }
    gitlab = {
      source  = "gitlabhq/gitlab"
      version = ">= 17.0.0"
    }
  }
}

locals {
  use_github_app_auth = (
    local.github_enabled &&
    var.github_app_id != "" &&
    var.github_app_installation_id != "" &&
    var.github_app_pem_file != ""
  )
  normalized_github_owner = trimsuffix(
    replace(replace(trimspace(var.github_owner), "https://github.com/", ""), "http://github.com/", ""),
    "/"
  )
}

provider "google" {
  project = var.gcp_project_id
  region  = var.gcp_region
}

provider "google-beta" {
  project = var.gcp_project_id
  region  = var.gcp_region
}

# Gate GitHub provider inputs on GitHub activation so non-GitHub runs ignore unused
# GitHub variables (including app_auth) and suppress direct GITHUB_TOKEN env fallback.
# Note: integrations/github v6 still probes `gh auth token` when `gh` is on PATH (which
# reads GITHUB_TOKEN or a saved login) and checks ambient GITHUB_OWNER/GITHUB_APP_* env
# vars during provider startup; revisit once `auth_mode = "none"` ships.
provider "github" {
  owner = local.github_enabled && local.normalized_github_owner != "" ? local.normalized_github_owner : null
  token = (
    !local.github_enabled
    ? ""
    : (!local.use_github_app_auth && var.github_mgmt_token != null && var.github_mgmt_token != "" ? var.github_mgmt_token : null)
  )

  dynamic "app_auth" {
    for_each = local.use_github_app_auth ? [1] : []
    content {
      id              = var.github_app_id
      installation_id = var.github_app_installation_id
      pem_file        = fileexists(pathexpand(trimspace(var.github_app_pem_file))) ? file(pathexpand(trimspace(var.github_app_pem_file))) : var.github_app_pem_file
    }
  }
}

# Point the GitLab provider API endpoint at the configured HTTPS URL.
# gitlabhq/gitlab rejects an empty token during Configure() even when zero GitLab
# resources exist, so pass an inert sentinel when GitLab is inactive. Keep
# early_auth_check = false so inactive runs make zero API calls and active runs
# support least-privilege fine-grained PATs scoped strictly to CI/CD variables
# (without requiring User: Read or Metadata: Read).
# Governing: docs/openspec/specs/tech/components/terraform-gitlab/spec.md#req-0001
# Governing: docs/openspec/specs/tech/components/terraform-gitlab/spec.md#req-0002
provider "gitlab" {
  base_url         = local.gitlab_enabled ? "${local.gitlab_normalized_url}/api/v4/" : null
  token            = local.gitlab_enabled ? null : "unused-when-gitlab-inactive"
  early_auth_check = false
}
