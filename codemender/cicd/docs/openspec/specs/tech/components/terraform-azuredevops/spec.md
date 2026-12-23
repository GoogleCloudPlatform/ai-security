<!--
sdd_spec_id: docs/openspec/specs/tech/components/terraform-azuredevops/spec.md
sdd_level: COMPONENT
sdd_implements:
  - docs/openspec/specs/tech/systems/security-and-trust-zones/spec.md
sdd_extends: docs/openspec/specs/tech/components/terraform/spec.md
-->

# Terraform (Azure DevOps) Component Specification

**Implements Spec:** [Security and Trust Zones](../../systems/security-and-trust-zones/spec.md)

**Extends Spec:** [Terraform Component Specification](../terraform/spec.md)

**Governing Journeys:**

- **CI / Security Operator (`ci-operator`)**: As an operator setting up CodeMender for Azure DevOps ([User Journeys](../../../index.md#user-journeys)), I want Terraform to configure keyless Google Cloud WIF sign-in and Cloud Run scanning without static cloud keys or interference with GitHub or GitLab Terraform runs.

## Overview

This specification defines the Terraform requirements unique to Azure DevOps: Entra-issuer Workload Identity Federation trust rules, provider isolation via a standalone example root, pipeline variable output, and secret, branch-policy, and container-image boundaries. Shared WIF inputs, ID length limits, and Cloud Run / GCS transit IAM rules are inherited from [Terraform REQ-0001](../terraform/spec.md#req-0001) and [REQ-0004](../terraform/spec.md#req-0004).

## Requirements

### REQ-0001: Azure DevOps WIF Trust Rules {#req-0001}

Extending [Terraform REQ-0001](../terraform/spec.md#req-0001) (shared `oidc_allowed_audiences` and WIF pool, provider, and service-account ID length limits) and [Terraform REQ-0004](../terraform/spec.md#req-0004) for [Azure DevOps's Cloud Run-only runner](../azuredevops/spec.md#req-0002):

1. **Cloud Run-only and prefixed IDs:** Azure DevOps deployments MUST require `execution_mode = "cloud_run"` and a non-empty regional `gcp_region` (rejecting `'local'` and `'global'` at plan time). Default IDs derived in `terraform/examples/azuredevops/` and passed to `terraform/modules/wif/` MUST use `<prefix>-ado-wif-{pool,provider,sa}` (with optional overrides) and scope `actAs` to the Cloud Run runtime service account(s).
1. **Entra-issuer OIDC trust (`direct_entra_issuer`):** IAM principal bindings MUST contain zero wildcards, and mapped caller subjects MUST stay within Google Cloud's 127-byte `google.subject` limit. Trust MUST use issuer `https://login.microsoftonline.com/<tenant_id>/v2.0` and allowed audience `fb60f99c-7a34-4190-8149-302f77469936` (Entra v2 GUID for `api://AzureADTokenExchange`), require a valid tenant UUID and a non-empty allowlist of full Entra-format service connection subject identifiers (`/eid1/c/pub/t/.../sc/<org_id>/<sc_id>`), extract the `/sc/` suffix into `google.subject` and the mapped IAM attribute to fit the 127-byte `google.subject` limit, and enforce exact full-subject and tenant matching in the provider condition. Planning MUST fail on invalid UUIDs, empty allowlists, malformed subjects, wildcards, or oversized IDs.

#### Scenario: Validating Entra-issuer WIF trust and failing invalid configurations at plan time

- **GIVEN** an operator configures `terraform/examples/azuredevops/` with `execution_mode = "cloud_run"`, a valid regional `gcp_region`, a valid `azure_tenant_id`, and valid Entra-format service connection subject identifiers
- **WHEN** `terraform plan` runs
- **THEN** it MUST emit two-layer provider conditions, mapped `google.subject` values within 127 bytes, and wildcard-free `principalSet://` bindings, while an empty `oidc_allowed_audiences` list in `terraform/modules/wif/` MUST preserve existing GitHub and GitLab WIF behavior
- **AND** selecting `local` mode, `'global'` region, an invalid UUID, an empty or malformed allowlist, oversized IDs, or any wildcard MUST fail at plan time.

### REQ-0002: Decoupled Example Composition & Provider Isolation {#req-0002}

1. **Child module contract:** `terraform/modules/azuredevops/` MUST declare zero external Terraform provider dependencies (no `provider` blocks) and export the four-output OIDC contract (`oidc_issuer_uri`, `oidc_attribute_mapping`, `oidc_attribute_condition`, `wif_principal_subpaths`) plus `oidc_allowed_audiences`.
1. **Single standalone example root:** Azure DevOps deployments MUST compose `terraform/modules/gcp/`, `terraform/modules/wif/`, and `terraform/modules/azuredevops/` in a single standalone root `terraform/examples/azuredevops/` (declaring only `hashicorp/google` and `hashicorp/google-beta`, passing `execution_mode = "cloud_run"` explicitly, and wiring `modules/gcp` outputs directly into `modules/wif` and `modules/azuredevops`) rather than modifying root `terraform/main.tf` or `terraform/provider.tf` (per [Terraform REQ-0001](../terraform/spec.md#req-0001) and [REQ-0002](../terraform/spec.md#req-0002)). Azure DevOps applies MUST NOT invoke `integrations/github`, `gitlabhq/gitlab`, or `microsoft/azuredevops` and MUST NOT require GitHub, GitLab, or Azure DevOps credentials.

#### Scenario: Validating Azure DevOps composition without VCS provider credentials

- **GIVEN** an environment with no GitHub CLI session, GitHub token, GitLab token, or Azure DevOps credentials
- **WHEN** `terraform validate` or offline `terraform test` runs on `terraform/examples/azuredevops/`
- **THEN** validation and tests MUST succeed without invoking `integrations/github`, `gitlabhq/gitlab`, or `microsoft/azuredevops`.

### REQ-0003: Pipeline Variables, Branch Policies, Secret & Job Image Boundaries {#req-0003}

Supporting [Azure DevOps REQ-0001](../azuredevops/spec.md#req-0001), [REQ-0007](../azuredevops/spec.md#req-0007), and [REQ-0008](../azuredevops/spec.md#req-0008):

1. **Grouped settings output:** Every apply MUST export a single `azuredevops_pipeline_variables` map containing the seven non-secret runtime settings (`GCP_PROJECT_ID`, `GCP_WIF_PROVIDER` in numeric project-number format, `GCP_SERVICE_ACCOUNT`, `CODEMENDER_GCS_TRANSIT_BUCKET`, `CODEMENDER_CLOUD_RUN_JOB_NAME`, `CODEMENDER_GCP_REGION`, and `ADO_SERVICE_CONNECTION_ID`) so operators can populate an Azure Pipelines Variable Group (`codemender-config`) manually without Terraform contacting Azure DevOps APIs.
1. **Secret, policy, and image boundaries:** Terraform MUST NOT accept, create, or store `CODEMENDER_ADO_TOKEN` or Azure DevOps PATs in inputs or state, MUST NOT build the Azure Pipelines job image or provision a public Artifact Registry repository, and MUST output manual setup steps covering:
   - Creating the `codemender-config` Azure Pipelines Variable Group from `azuredevops_pipeline_variables`.
   - Granting **Contribute to pull requests** to the Build Service (or configuring optional `CODEMENDER_ADO_TOKEN` outside Terraform).
   - Configuring both an Azure Repos **Build Validation** policy (to trigger PR scans automatically) and a **Required Status Policy** for `codemender/security-gate` with **"Reset status whenever there are new changes"** enabled (matching default iteration-scoped `pr_status` gating).
   - Building and pushing the digest-pinned `@sha256:...` job image (plus configuring a Docker Registry service connection for private registries).
   - Creating the WIF service connection, passing its compile-time name to the `extends:` template, and attaching the Required Template Check.
   - Deploying the Cloud Run scanner image via `make deploy-cloudrun TFVARS_FILE=terraform/examples/azuredevops/terraform.tfvars`.

#### Scenario: Exporting pipeline variables and manual setup steps with zero Azure DevOps API calls

- **GIVEN** an operator runs `terraform apply` (or offline `terraform test`) on `terraform/examples/azuredevops/` with no Azure DevOps credentials configured
- **WHEN** Terraform completes
- **THEN** Terraform MUST make zero Azure DevOps API or CLI calls, accept no `CODEMENDER_ADO_TOKEN` input, export the seven-key `azuredevops_pipeline_variables` map, and include manual setup steps for the Variable Group, Build Validation policy, and Required Status Policy (`codemender/security-gate` with reset on new changes).
