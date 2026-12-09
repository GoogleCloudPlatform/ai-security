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

output "gcp_workload_identity_provider" {
  description = "Full resource name of the Workload Identity Provider."
  value       = google_iam_workload_identity_pool_provider.wif_provider.name
}

output "gcp_service_account" {
  description = "Service Account email for WIF caller impersonation."
  value       = google_service_account.runner_sa.email
}

output "execution_mode" {
  description = "Configured CodeMender execution mode ('local' or 'cloud_run')."
  value       = var.execution_mode
}
