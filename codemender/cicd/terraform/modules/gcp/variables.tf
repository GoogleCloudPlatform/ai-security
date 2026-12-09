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

# Governing: docs/openspec/specs/tech/components/artifact-cache/spec.md#req-0005
# Governing: docs/openspec/specs/tech/components/cloud-build/spec.md#req-0003
# Governing: docs/openspec/specs/tech/components/terraform/spec.md#req-0005

variable "project_id" {
  type        = string
  description = "The GCP Project ID where resources will be deployed."
}

variable "region" {
  type        = string
  description = "The GCP region for resource deployment."
  default     = "us-central1"
}

variable "resource_prefix" {
  type        = string
  description = "Prefix used for naming provisioned GCP resources to prevent multi-deployment collisions."
  default     = "codemender"
}

variable "reports_bucket_name" {
  type        = string
  description = "Name of the GCS bucket for scan reports."
  default     = ""
}

variable "reports_bucket_ttl_days" {
  type        = number
  description = "Number of days to retain objects in the GCS reports and transit bucket before lifecycle deletion."
  default     = 7

  validation {
    condition     = var.reports_bucket_ttl_days >= 1 && floor(var.reports_bucket_ttl_days) == var.reports_bucket_ttl_days
    error_message = "reports_bucket_ttl_days must be a whole number greater than or equal to 1."
  }
}


variable "runner_cpu" {
  type        = string
  description = "CPU limit for Cloud Run Job worker tasks (e.g. '1', '2', '4', '8')."
  default     = "2"
}

variable "runner_memory" {
  type        = string
  description = "Memory limit for Cloud Run Job worker tasks (e.g. '2Gi', '4Gi', '8Gi', '16Gi')."
  default     = "8Gi"
}

# Governing: docs/openspec/specs/tech/components/timeouts/spec.md#req-0003
variable "runner_timeout" {
  type        = string
  description = "Task timeout for Cloud Run Job worker tasks (e.g. '600s', '1800s', '3600s')."
  default     = "3600s"
}

variable "create_vpc_and_nat" {
  type        = bool
  description = "Whether to create a dedicated VPC network, subnet, connector, and Cloud NAT for private egress."
  default     = false
}

variable "existing_vpc_connector_id" {
  type        = string
  description = "ID of an existing Serverless VPC Access Connector if create_vpc_and_nat is false."
  default     = null
}

variable "vpc_connector_cidr" {
  type        = string
  description = "CIDR range (/28 or /26) for the Serverless VPC Access Connector."
  default     = "10.0.0.0/26"

  validation {
    condition     = can(regex("^([0-9]{1,3}\\.){3}[0-9]{1,3}/([0-9]|[1-2][0-9]|3[0-2])$", var.vpc_connector_cidr))
    error_message = "vpc_connector_cidr must be a valid IPv4 CIDR string (e.g., 10.0.0.0/26)."
  }
}

variable "vpc_connector_min_instances" {
  type        = number
  description = "Minimum number of instances for the Serverless VPC Access Connector."
  default     = 2
}

variable "vpc_connector_max_instances" {
  type        = number
  description = "Maximum number of instances for the Serverless VPC Access Connector."
  default     = 3
}

variable "vpc_connector_machine_type" {
  type        = string
  description = "Machine type for the Serverless VPC Access Connector."
  default     = "e2-micro"
}

variable "auto_build_image" {
  type        = bool
  description = "Whether Terraform should perform a one-time Day-0 Cloud Build (cloudbuild.yaml) to push :initial and :latest when :latest does not yet exist in Artifact Registry."
  default     = true
}

# Governing: docs/openspec/specs/tech/components/cloud-build/spec.md#req-0003
variable "cloudbuild_connection" {
  type        = string
  description = "Optional Cloud Build 2nd-generation host connection name or full resource ID ('projects/<project>/locations/<region>/connections/<name>'). When set, provisions a regional google_cloudbuildv2_repository and google_cloudbuild_trigger for continuous container image rebuilds."
  default     = ""
}

variable "cloudbuild_repo_uri" {
  type        = string
  description = "HTTPS Git clone URI (e.g. 'https://github.com/my-org/codemender-runner.git') linked to Cloud Build when cloudbuild_connection is set."
  default     = ""

  validation {
    condition     = trimspace(var.cloudbuild_repo_uri) == "" || startswith(trimspace(var.cloudbuild_repo_uri), "https://")
    error_message = "cloudbuild_repo_uri must be empty or start with 'https://'."
  }
}

variable "cloudbuild_repository_name" {
  type        = string
  description = "Optional custom name for the google_cloudbuildv2_repository resource created under cloudbuild_connection. Defaults to '<resource_prefix>-runner-repo'."
  default     = ""
}

variable "cloudbuild_repository_id" {
  type        = string
  description = "Optional full resource ID of a pre-linked Cloud Build 2nd-generation repository ('projects/<project>/locations/<region>/connections/<conn>/repositories/<repo>'). Mutually exclusive with cloudbuild_connection."
  default     = ""

  validation {
    condition     = trimspace(var.cloudbuild_repository_id) == "" || can(regex("^projects/[^/]+/locations/[^/]+/connections/[^/]+/repositories/[^/]+$", trimspace(var.cloudbuild_repository_id)))
    error_message = "cloudbuild_repository_id must be empty or match 'projects/<project>/locations/<region>/connections/<connection>/repositories/<repo>'."
  }
}

variable "cloudbuild_trigger_branch_regex" {
  type        = string
  description = "Regular expression matching branch push events that trigger Cloud Build container rebuilds."
  default     = "^main$"

  validation {
    condition     = length(trimspace(var.cloudbuild_trigger_branch_regex)) > 0
    error_message = "cloudbuild_trigger_branch_regex must not be empty."
  }
}
