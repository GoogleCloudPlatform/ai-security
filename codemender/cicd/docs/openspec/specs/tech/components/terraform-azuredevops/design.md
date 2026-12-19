<!--
sdd_spec_id: docs/openspec/specs/tech/components/terraform-azuredevops/spec.md
sdd_level: COMPONENT
sdd_implements:
  - docs/openspec/specs/tech/systems/security-and-trust-zones/spec.md
sdd_extends: docs/openspec/specs/tech/components/terraform/spec.md
-->

# Design: Terraform for Azure DevOps

## Context

This design backs the [Terraform (Azure DevOps) Component Specification](spec.md). Because Azure Pipelines executes CodeMender only on Cloud Run Jobs ([Azure DevOps Design](../azuredevops/design.md#decision-1)), Terraform provisions keyless WIF sign-in from Azure Pipelines to Google Cloud alongside the Cloud Run scanner job and GCS transit bucket.

```mermaid
flowchart TD
    A["1. Azure Pipelines PR job"] -->|"On-demand OIDC token"| B["2. Google Cloud WIF provider"]
    B -->|"Short-lived impersonation"| C["3. Coordinator service account"]
    C -->|"Uploads code snapshot"| D["4. GCS transit bucket"]
    C -->|"Dispatches and polls"| E["5. Cloud Run scanner job"]
    E -->|"Runs as isolated worker"| F["6. Reads snapshot, calls Gemini"]
    D -.->|"Inputs and outputs"| F
```

**Non-Goals:** Local runner mode, offline JWKS (`oidc_jwks_json` remains compatible with `terraform/modules/wif/` as a future addition), automatic WIF service connection creation, and per-project multi-tenancy inside one stack (handled via separate `resource_prefix` stacks).

## Decisions

### Decision 1: Split Example Composition Instead of Unified Root Wiring {#decision-1}

- **Implements:** [REQ-0002](spec.md#req-0002).
- **Choice:** Compose `terraform/modules/gcp/`, `terraform/modules/wif/`, and `terraform/modules/azuredevops/` from standalone roots (`terraform/examples/azuredevops/core-gcp/` and `terraform/examples/azuredevops/vcs-azuredevops/`) per [Terraform REQ-0001](../terraform/spec.md#req-0001), [REQ-0002](../terraform/spec.md#req-0002), and [Decision 6](../terraform/design.md#decision-6). `core-gcp` exports `reports_bucket_name`, `runner_job_name`, `runner_service_account_email`, and `region` consumed by `vcs-azuredevops` via `terraform.tfvars` or remote state, and operators deploy the runner with `make deploy-cloudrun TFVARS_FILE=terraform/examples/azuredevops/core-gcp/terraform.tfvars`.
- **Rationale:** `integrations/github` v6 probes `gh auth token` on non-GitHub runs when `gh` is on `PATH`, and wiring `microsoft/azuredevops` into root `terraform/provider.tf` would add a fifth provider and sentinel auth logic for unrelated GitHub/GitLab operators. Because `terraform/modules/azuredevops/` exports the same four-output OIDC contract as `terraform/modules/gitlab/` plus `oidc_allowed_audiences`, integrating it into root `terraform/` later remains reversible.
- **Alternatives Considered:**
  - *Wire `microsoft/azuredevops` into root `terraform/`:* Couples GitHub and GitLab operators to a fifth provider download and exposes Azure DevOps runs to ambient `gh` CLI probes.

### Decision 2: Minimal `oidc_allowed_audiences` Extension on `terraform/modules/wif/` {#decision-2}

- **Implements:** [REQ-0001](spec.md#req-0001).
- **Choice:** Add one optional `var.oidc_allowed_audiences` (`list(string)`, default `[]`) input to `terraform/modules/wif/`, passing `length(var.oidc_allowed_audiences) > 0 ? var.oidc_allowed_audiences : null` to the OIDC provider's `allowed_audiences`.
- **Rationale:** Empty lists preserve Google Cloud's default audience for GitHub and GitLab callers unchanged while allowing Azure DevOps to supply Entra or custom audiences and staying compatible with future `oidc_jwks_json` additions.
- **Alternatives Considered:**
  - *Provision a separate WIF pool and provider inside `terraform/modules/azuredevops/`:* Duplicates IAM bindings and breaks `terraform/modules/azuredevops/`'s single-provider boundary.

### Decision 3: Three Explicit OIDC Trust Modes, 127-Byte Subject Extraction & Space-Safe Mapping {#decision-3}

- **Implements:** [REQ-0001](spec.md#req-0001).
- **Choice:** Separate Azure DevOps OIDC trust into three explicit modes in `terraform/modules/azuredevops/` because one `google_iam_workload_identity_pool_provider` accepts only a single `issuer_uri` and Microsoft moved new Azure DevOps WIF connections to the Entra issuer in November 2025 (deprecating `vstoken.dev.azure.com` July 1, 2026; retiring July 1, 2027 for single-tenant public-cloud connections):
  - **`direct_entra_issuer`:** Entra subjects (`~138` bytes) exceed Google Cloud's 127-byte `google.subject` cap. Map `google.subject` and `attribute.ado_sc` via `assertion.sub.contains('/sc/') ? assertion.sub.extract('/sc/{sc_id}') : assertion.sub`, and pin full un-truncated `assertion.sub` values in `attribute_condition`. Restrict to `service_connection` scope because subscription-less connections share the tenant's first-party Azure DevOps `oid` and omit project names from `sub`.
  - **`direct_legacy_ado`:** Strip `sc://` and normalize spaces via `split(' ').join('_')` for custom attributes satisfying `modules/wif`'s no-whitespace `principalSet://` regex. For `project` scope, guard `size(assertion.sub.split('/')) >= 4` and index `split('/')[2]` and `[3]` deterministically (avoiding ambiguous template extraction when `<conn>` contains `/`). Enforce exact un-normalized `assertion.sub` matching (or trailing-slash `sc://<org>/<project>/` prefix matching) in `attribute_condition` so `"My Project"` cannot collide with `"My_Project"` and `"App"` cannot match `"App 2"`.
  - **`entra_app_exchange`:** Pin `assertion.tid`, custom `allowed_audiences` (GCP STS rejects default Microsoft Graph tokens), and `assertion.oid` against `azure_entra_service_principal_object_ids` (**Enterprise application / Service Principal Object ID**, not App Registration Object ID).
- **Alternatives Considered:**
  - *Single `direct` mode accepting both issuers:* Unsupported by Google Cloud's singular `issuer_uri` provider field.
  - *Trusting `assertion.oid` alone in `direct_entra_issuer`:* Unsafe for subscription-less connections because `oid` identifies the shared tenant-wide Azure DevOps first-party service principal.

### Decision 4: Prefixed Shared Coordinator Service Account {#decision-4}

- **Implements:** [REQ-0001](spec.md#req-0001).
- **Choice:** Derive default `<prefix>-ado-wif-{pool,provider,sa}` IDs in `terraform/examples/azuredevops/vcs-azuredevops/` from `var.resource_prefix` (with optional overrides) and enforce `<= 32` chars (pool/provider) and `<= 30` chars (service account) in `terraform/modules/wif/variables.tf`.
- **Rationale:** Prefixing avoids `409 AlreadyExists` collisions when multiple stacks share a GCP project. Using `ado` instead of `azuredevops` stays within Google Cloud's hard limits (`codemender-ado-wif-provider` is 27 chars vs. 35 chars for `codemender-azuredevops-wif-provider`), while keeping existing `codemender-gitlab-wif-provider` (30 chars) and `codemender-gitlab-wif-sa` (24 chars) valid.

### Decision 5: Optional Variable Group Bootstrap, Count-Zero Provider Gating & Out-of-Band Bot Token / Job Image {#decision-5}

- **Implements:** [REQ-0003](spec.md#req-0003).
- **Choice:** Gate every `azuredevops_*` resource and data source in `terraform/modules/azuredevops/` with `count = var.create_variable_group ? 1 : 0`, omit `CODEMENDER_ADO_TOKEN` from Terraform inputs and state, and keep `docker/azuredevops.Dockerfile` builds outside Terraform.
- **Rationale:** `microsoft/azuredevops` defaults `use_cli = true` and requires `org_service_url` during provider configuration. Count-zero gating causes Terraform to skip provider configuration when Variable Group creation is disabled, enabling GCP-only applies and offline `terraform test` runs with `AZDO_ORG_SERVICE_URL` unset. Keeping the job image outside Terraform avoids public Artifact Registry repositories blocked by Domain Restricted Sharing org policies (`constraints/iam.allowedPolicyMemberDomains`), and keeping `CODEMENDER_ADO_TOKEN` manual prevents runtime PATs from entering state.
- **Alternatives Considered:**
  - *Always create the Variable Group:* Requires Azure DevOps management credentials on every GCP-only apply and conflicts with teams managing Variable Groups outside Terraform.
