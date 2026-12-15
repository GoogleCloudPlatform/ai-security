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

output "execution_mode" {
  description = "Configured CodeMender execution mode ('local' or 'cloud_run')."
  value       = var.execution_mode
}

output "wif_hosts" {
  description = "Per-host Workload Identity Federation provider and coordinator service account outputs keyed by active repository host."
  value = {
    for host, wif in module.wif : host => {
      gcp_workload_identity_provider = wif.gcp_workload_identity_provider
      gcp_service_account            = wif.gcp_service_account
    }
  }
}

output "gcp_workload_identity_provider" {
  description = "Full resource name of the GitHub Workload Identity Provider for CODEMENDER_WORKLOAD_IDENTITY_PROVIDER (null when GitHub is inactive)."
  value       = local.github_enabled ? module.wif["github"].gcp_workload_identity_provider : null
}

output "gcp_service_account" {
  description = "GitHub coordinator Service Account email for CODEMENDER_SERVICE_ACCOUNT (null when GitHub is inactive)."
  value       = local.github_enabled ? module.wif["github"].gcp_service_account : null
}

output "next_step_private_key_injection" {
  description = "One-line command to securely inject the GitHub App Private Key using GitHub CLI without exposing it in Terraform state (null when GitHub is inactive)."
  value       = local.github_enabled ? module.github[0].next_step_private_key_injection : null
}

# Governing: docs/openspec/specs/tech/components/terraform-gitlab/spec.md#req-0002
output "gitlab_ci_variables" {
  description = "Grouped map of the six non-secret GitLab CI/CD variables expected by cm-gitlab (null when GitLab is inactive)."
  value       = local.gitlab_enabled ? module.gitlab[0].gitlab_ci_variables : null
}

output "next_step_gitlab_manual_setup" {
  description = "Manual setup instructions for CODEMENDER_GITLAB_TOKEN and GitLab Container Registry job image digest pinning (null when GitLab is inactive)."
  value       = local.gitlab_enabled ? module.gitlab[0].next_step_gitlab_manual_setup : null
}
