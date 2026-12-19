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

This specification defines the Terraform requirements unique to Azure DevOps: Workload Identity Federation trust modes, provider isolation via standalone example roots, pipeline variable output, and secret and container-image boundaries. Shared Cloud Run and GCS transit IAM rules are inherited from [Terraform REQ-0004](../terraform/spec.md#req-0004).

## Requirements

### REQ-0001: Azure DevOps WIF Trust Rules & Shared Audience Extension {#req-0001}

Extending [Terraform Cloud Run mode](../terraform/spec.md#req-0004) for [Azure DevOps's Cloud Run-only runner](../azuredevops/spec.md#req-0002):

1. **Shared WIF audience and ID-length constraints:** `terraform/modules/wif/` MUST accept optional `oidc_allowed_audiences` (`list(string)`, default `[]`, resolving to `null` when empty to preserve Google Cloud's default audience for existing callers) and enforce plan-time length limits on WIF pool and provider IDs (`<= 32` characters) and service account IDs (`<= 30` characters).
1. **Cloud Run-only and prefixed IDs:** Azure DevOps deployments MUST require `execution_mode = "cloud_run"` and a non-empty regional `gcp_region` (rejecting `'local'` and `'global'` at plan time). Default IDs derived in `terraform/examples/azuredevops/vcs-azuredevops/` and passed to `terraform/modules/wif/` MUST use `<prefix>-ado-wif-{pool,provider,sa}` (with optional overrides) and scope `actAs` to the Cloud Run runtime service account(s).
1. **Three explicit OIDC trust modes:** IAM principal bindings MUST contain zero wildcards, and mapped caller subjects MUST stay within Google Cloud's 127-byte `google.subject` limit. Planning MUST fail on invalid UUIDs, empty allowlists, wildcards, missing mode-specific inputs, or any limit or scope violation below:
   - **`direct_entra_issuer` (default):** Issuer `https://login.microsoftonline.com/<tenant_id>/v2.0`; allowed audience `fb60f99c-7a34-4190-8149-302f77469936` (Entra v2 GUID for `api://AzureADTokenExchange`). Requires a non-empty allowlist of full Entra-format service connection subject identifiers (`/eid1/c/pub/t/.../sc/<org_id>/<sc_id>`), extracts the `/sc/` suffix to fit the 127-byte limit, and enforces exact full-subject matching in the provider condition (`service_connection` scope only; `project` scope MUST fail at plan time).
   - **`direct_legacy_ado`:** Issuer `https://vstoken.dev.azure.com/<org_guid>`; allowed audience `api://AzureADTokenExchange`; `sc://<org>/<project>/<conn>` subjects validated `<= 127` bytes at plan time (deprecated July 2026 and retiring July 2027 for single-tenant public-cloud connections; retained for non-public clouds and multi-tenant connections). Normalizes spaces safely in IAM attribute bindings while enforcing exact un-normalized subject matching (or trailing-slash project prefix matching) in the provider condition to prevent space-vs-underscore and prefix collisions; supports `service_connection` and `project` scopes.
   - **`entra_app_exchange`:** Issuer `https://login.microsoftonline.com/<tenant_id>/v2.0` for 2-hop Entra App Registration exchange. Requires non-empty `azure_entra_service_principal_object_ids` (Enterprise application / Service Principal Object IDs, not App Registration Object IDs), tenant binding, and non-empty configured `allowed_audiences` matching the custom Entra token scope.

#### Scenario: Validating all three OIDC modes and failing invalid configurations at plan time

- **GIVEN** an operator configures `direct_entra_issuer`, `direct_legacy_ado` (with space-containing org/project/connection names), or `entra_app_exchange` in `cloud_run` mode with a valid region
- **WHEN** `terraform plan` runs
- **THEN** each mode MUST emit two-layer provider conditions and wildcard-free `principalSet://` bindings under 127 bytes, and an empty `oidc_allowed_audiences` list MUST preserve existing GitHub and GitLab WIF behavior
- **AND** selecting `local` mode, `'global'` region, an empty allowlist, a >127-byte legacy subject, `project` scope under `direct_entra_issuer`, oversized IDs, or any wildcard MUST fail at plan time.

### REQ-0002: Decoupled Example Composition & Provider Isolation {#req-0002}

1. **Child module contract:** `terraform/modules/azuredevops/` MUST declare only `microsoft/azuredevops` in `required_providers` (no concrete `provider` block) and export the four-output OIDC contract (`oidc_issuer_uri`, `oidc_attribute_mapping`, `oidc_attribute_condition`, `wif_principal_subpaths`) plus `oidc_allowed_audiences`.
1. **Standalone example roots:** Azure DevOps deployments MUST compose via `terraform/examples/azuredevops/{core-gcp,vcs-azuredevops}/` (passing `execution_mode = "cloud_run"` explicitly and wiring `core-gcp` outputs into `vcs-azuredevops` via `terraform.tfvars` or remote state) rather than modifying root `terraform/main.tf` or `terraform/provider.tf` (per [Terraform REQ-0001](../terraform/spec.md#req-0001) and [REQ-0002](../terraform/spec.md#req-0002)). Azure DevOps applies MUST NOT invoke `integrations/github` or require GitHub or GitLab credentials, and root GitHub/GitLab applies MUST NOT require `microsoft/azuredevops`.

#### Scenario: Validating Azure DevOps composition without GitHub or GitLab credentials

- **GIVEN** an environment with no GitHub CLI session, GitHub token, or GitLab token
- **WHEN** `terraform validate` or offline `terraform test` runs on `terraform/examples/azuredevops/vcs-azuredevops/`
- **THEN** validation and tests MUST succeed without invoking `integrations/github` or `gitlabhq/gitlab`.

### REQ-0003: Pipeline Variables, Secret & Job Image Boundaries {#req-0003}

Supporting [Azure DevOps REQ-0001](../azuredevops/spec.md#req-0001) and [REQ-0008](../azuredevops/spec.md#req-0008):

1. **Grouped settings output:** Every apply MUST export a single `azuredevops_pipeline_variables` map containing the seven non-secret runtime settings (`GCP_PROJECT_ID`, `GCP_WIF_PROVIDER` in numeric project-number format, `GCP_SERVICE_ACCOUNT`, `CODEMENDER_GCS_TRANSIT_BUCKET`, `CODEMENDER_CLOUD_RUN_JOB_NAME`, `CODEMENDER_GCP_REGION`, and `ADO_SERVICE_CONNECTION_ID`).
1. **Optional Variable Group bootstrap:** Creating the Azure Pipelines Variable Group (`codemender-config`) MUST be gated by a boolean flag. When disabled, Terraform MUST make zero Azure DevOps API calls and invoke no local CLI probes, succeeding without Azure DevOps credentials or `AZDO_ORG_SERVICE_URL`.
1. **Secret and image boundaries:** Terraform MUST NOT accept, create, or store `CODEMENDER_ADO_TOKEN` or Azure DevOps management PATs in inputs or state (provider authentication uses environment variables only). Terraform MUST NOT build the Azure Pipelines job image or provision a public Artifact Registry repository. It MUST output manual setup steps covering: granting **Contribute to pull requests** to the Build Service (or configuring optional `CODEMENDER_ADO_TOKEN`), building and pushing the digest-pinned `@sha256:...` job image (plus configuring a Docker Registry service connection for private registries), creating the WIF service connection and passing its compile-time name to the `extends:` template, attaching the Required Template Check, and running `make deploy-cloudrun TFVARS_FILE=terraform/examples/azuredevops/core-gcp/terraform.tfvars`.

#### Scenario: Skipping Azure DevOps API calls when Variable Group creation is disabled

- **GIVEN** Variable Group creation is disabled with `AZDO_ORG_SERVICE_URL` and Azure DevOps credentials unset
- **WHEN** `terraform apply` (or offline `terraform test`) runs
- **THEN** Terraform MUST make zero Azure DevOps API or CLI calls, export `azuredevops_pipeline_variables` and manual setup steps, and accept no `CODEMENDER_ADO_TOKEN` input
- **AND** when Variable Group creation is enabled, Terraform MUST create only the seven non-secret variables.
