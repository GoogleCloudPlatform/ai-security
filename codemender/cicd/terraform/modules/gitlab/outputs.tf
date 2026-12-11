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
# Governing: docs/openspec/specs/tech/components/terraform-gitlab/spec.md#req-0001
# Governing: docs/openspec/specs/tech/components/terraform-gitlab/spec.md#req-0002

output "oidc_issuer_uri" {
  description = "Normalized HTTPS OIDC issuer URI for GitLab CI."
  value       = local.oidc_issuer_uri
}

output "oidc_attribute_mapping" {
  description = "OIDC attribute mapping for GitLab CI ID tokens."
  value       = local.oidc_attribute_mapping
}

output "oidc_attribute_condition" {
  description = "CEL attribute condition restricting GitLab CI OIDC assertions to allowlisted Merge Request pipelines."
  value       = local.oidc_attribute_condition
}

output "wif_principal_subpaths" {
  description = "List of principalSet attribute subpaths for WIF Service Account IAM bindings."
  value       = local.wif_principal_subpaths
}

output "gitlab_ci_variables" {
  description = "Grouped map of the six non-secret GitLab CI/CD variables expected by cm-gitlab."
  value       = local.ci_variables
}

output "next_step_gitlab_manual_setup" {
  description = "Manual setup steps for CODEMENDER_GITLAB_TOKEN and pushing the digest-pinned docker/gitlab.Dockerfile image to GitLab Container Registry."
  value       = <<-EOT
1. Add CODEMENDER_GITLAB_TOKEN manually in GitLab (Settings -> CI/CD -> Variables at the target group or project level):
   - Role & Scope: Reporter-role token (Project or Group Access Token, or bot account PAT) with `api` scope.
   - Flags: masked, hidden, unprotected, and raw (`protected = false`, `raw = true`).
   - Do not pass CODEMENDER_GITLAB_TOKEN to Terraform so runtime credentials stay out of Terraform state.

2. Build and push the GitLab CI wrapper image (`docker/gitlab.Dockerfile`) to your GitLab Container Registry:
   docker build -f docker/gitlab.Dockerfile -t <gitlab-registry>/<group>/<project>/codemender-gitlab:latest .
   docker push <gitlab-registry>/<group>/<project>/codemender-gitlab:latest
   # Copy the immutable @sha256:... image digest and pass it as the `image` input in `templates/codemender.yml`.
EOT
}
