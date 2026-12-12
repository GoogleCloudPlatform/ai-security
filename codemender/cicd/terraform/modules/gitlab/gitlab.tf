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

locals {
  normalized_gitlab_url = trim(trimspace(var.gitlab_url), "/")
  group_ids             = distinct(var.allowed_group_ids)
  project_ids           = distinct(var.allowed_project_ids)

  # GitLab OIDC trust configuration exported for consumption by terraform/modules/wif.
  # Use <project_id>:<job_id> for google.subject so deeply nested GitLab groups and long
  # branch names never exceed GCP's 127-character principal subject limit.
  oidc_issuer_uri = local.normalized_gitlab_url

  oidc_attribute_mapping = tomap({
    "google.subject"         = "assertion.project_id + ':' + assertion.job_id"
    "attribute.namespace_id" = "assertion.namespace_id"
    "attribute.project_id"   = "assertion.project_id"
  })

  group_condition_clauses = (
    length(local.group_ids) > 0
    ? ["assertion.namespace_id in ${jsonencode(local.group_ids)}"]
    : []
  )

  project_condition_clauses = (
    length(local.project_ids) > 0
    ? ["assertion.project_id in ${jsonencode(local.project_ids)}"]
    : []
  )

  allowlist_clauses = concat(
    local.group_condition_clauses,
    local.project_condition_clauses,
  )

  # Parenthesize the allowlist OR clause so pipeline_source gating applies to every entry.
  oidc_attribute_condition = (
    "assertion.pipeline_source == 'merge_request_event' && (${join(" || ", local.allowlist_clauses)})"
  )

  # Bind group IDs strictly to namespace_id and project IDs strictly to project_id so
  # GitLab's separate numeric ID counters cannot cross-authorize unrelated targets.
  wif_principal_subpaths = tolist(concat(
    [for group_id in local.group_ids : "attribute.namespace_id/${group_id}"],
    [for project_id in local.project_ids : "attribute.project_id/${project_id}"],
  ))

  ci_variables = {
    GCP_PROJECT_ID                = var.gcp_project_id
    GCP_WIF_PROVIDER              = var.gcp_workload_identity_provider
    GCP_SERVICE_ACCOUNT           = var.gcp_service_account
    CODEMENDER_GCS_TRANSIT_BUCKET = var.gcs_transit_bucket_name
    CODEMENDER_CLOUD_RUN_JOB_NAME = var.cloud_run_job_name
    CODEMENDER_GCP_REGION         = var.gcp_region
  }

  group_variable_pairs = {
    for pair in setproduct(local.group_ids, keys(local.ci_variables)) :
    "${pair[0]}:${pair[1]}" => {
      group_id     = pair[0]
      variable_key = pair[1]
    }
  }

  project_variable_pairs = {
    for pair in setproduct(local.project_ids, keys(local.ci_variables)) :
    "${pair[0]}:${pair[1]}" => {
      project_id   = pair[0]
      variable_key = pair[1]
    }
  }
}

# Create all six non-secret CI/CD variables as unprotected and raw on allowlisted groups
# so Merge Request pipelines can read them without protected-branch gating.
resource "gitlab_group_variable" "ci_variables" {
  for_each  = local.group_variable_pairs
  group     = each.value.group_id
  key       = each.value.variable_key
  value     = local.ci_variables[each.value.variable_key]
  protected = false
  raw       = true
}

resource "gitlab_project_variable" "ci_variables" {
  for_each  = local.project_variable_pairs
  project   = each.value.project_id
  key       = each.value.variable_key
  value     = local.ci_variables[each.value.variable_key]
  protected = false
  raw       = true
}
