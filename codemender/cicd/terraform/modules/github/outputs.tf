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
# Governing: docs/openspec/specs/tech/components/terraform/spec.md#req-0006

output "oidc_issuer_uri" {
  description = "OIDC issuer URI for GitHub Actions."
  value       = local.oidc_issuer_uri
}

output "oidc_attribute_mapping" {
  description = "OIDC attribute mapping for GitHub Actions."
  value       = local.oidc_attribute_mapping
}

output "oidc_attribute_condition" {
  description = "CEL attribute condition restricting GitHub Actions OIDC assertions."
  value       = local.oidc_attribute_condition
}

output "wif_principal_subpaths" {
  description = "List of principalSet attribute subpaths for WIF Service Account IAM bindings."
  value       = local.wif_principal_subpaths
}

output "full_repo_names" {
  description = "Normalized list of 'owner/repo' repository names."
  value       = local.full_repo_names
}

output "short_repo_names" {
  description = "Normalized set of short 'repo' repository names."
  value       = local.short_repo_names
}

output "next_step_private_key_injection" {
  description = "One-line command to securely inject the GitHub App Private Key using GitHub CLI without exposing it in Terraform state."
  value       = <<-EOT
# Inject GitHub App Private Key into your target repository:
gh secret set GH_APP_PRIVATE_KEY --repo "<owner>/<repo>" < path/to/private-key.pem
EOT
}
