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

**Non-Goals:** Local runner mode, legacy `vstoken.dev.azure.com` (`direct_legacy_ado`) and 2-hop Entra App Registration (`entra_app_exchange`) OIDC modes (deferred until a concrete requirement arises; see [Decision 3](#decision-3)), Terraform-managed Azure Pipelines Variable Group provisioning ([Decision 5](#decision-5)), offline JWKS (`oidc_jwks_json` remains compatible with `terraform/modules/wif/` as a future addition), automatic WIF service connection creation, and per-project multi-tenancy inside one stack (handled via separate `resource_prefix` stacks).

## Decisions

### Decision 1: Single Standalone Example Root Instead of Unified Root Wiring {#decision-1}

- **Implements:** [REQ-0002](spec.md#req-0002).
- **Choice:** Compose `terraform/modules/gcp/`, `terraform/modules/wif/`, and pure-HCL `terraform/modules/azuredevops/` in one standalone root (`terraform/examples/azuredevops/`, declaring only `hashicorp/google` and `hashicorp/google-beta`) per [Terraform REQ-0001](../terraform/spec.md#req-0001), [REQ-0002](../terraform/spec.md#req-0002), and [Decision 6](../terraform/design.md#decision-6). The root wires `module.gcp` outputs directly into `module.wif` and `module.azuredevops` in a single apply, and operators deploy the runner with `make deploy-cloudrun TFVARS_FILE=terraform/examples/azuredevops/terraform.tfvars`.
- **Rationale:** `integrations/github` v6 probes `gh auth token` on non-GitHub runs when `gh` is on `PATH`, so isolating Azure DevOps in a standalone root avoids ambient GitHub CLI probes and GitHub/GitLab provider downloads. Combining GCP, WIF, and Azure DevOps OIDC into one root eliminates manual two-stage output handoffs while keeping `terraform/modules/azuredevops/` compatible with future root `terraform/` integration via the shared four-output OIDC contract plus `oidc_allowed_audiences`.
- **Alternatives Considered:**
  - *Split `core-gcp/` and `vcs-azuredevops/` roots:* Adds a second state file and manual tfvars/remote-state wiring without a separate VCS provider to isolate once Variable Group provisioning is deferred.
  - *Wire Azure DevOps into root `terraform/`:* Exposes Azure DevOps runs to ambient `gh` CLI probes from `integrations/github` v6 and adds extra provider downloads.

### Decision 2: Minimal `oidc_allowed_audiences` Extension on `terraform/modules/wif/` {#decision-2}

- **Implements:** [REQ-0001](spec.md#req-0001).
- **Choice:** Add one optional `var.oidc_allowed_audiences` (`list(string)`, default `[]`) input to `terraform/modules/wif/`, passing `length(var.oidc_allowed_audiences) > 0 ? var.oidc_allowed_audiences : null` to the OIDC provider's `allowed_audiences`.
- **Rationale:** Empty lists preserve Google Cloud's default audience for GitHub and GitLab callers unchanged while allowing Azure DevOps to supply Entra audiences and staying compatible with future `oidc_jwks_json` additions.
- **Alternatives Considered:**
  - *Provision a separate WIF pool and provider inside `terraform/modules/azuredevops/`:* Duplicates IAM bindings and breaks `terraform/modules/wif/`'s ownership of Google Cloud WIF resources.

### Decision 3: Entra-Issuer OIDC Trust & 127-Byte Subject Extraction {#decision-3}

- **Implements:** [REQ-0001](spec.md#req-0001).
- **Choice:** Scope V1 to `direct_entra_issuer` only (`iss = https://login.microsoftonline.com/<tenant_id>/v2.0`, `aud = fb60f99c-7a34-4190-8149-302f77469936`), matching Microsoft's November 2025 transition of Azure DevOps WIF connections to the Microsoft Entra issuer (with `vstoken.dev.azure.com` deprecated July 1, 2026 and retiring July 1, 2027 for single-tenant public-cloud connections).
  - Entra subjects (`/eid1/c/pub/t/<tenant_b64>/a/<app_b64>/sc/<org_id>/<sc_id>`, ~138 bytes) exceed Google Cloud's 127-byte `google.subject` cap. Map `google.subject` and `attribute.ado_sc` via `assertion.sub.contains('/sc/') ? assertion.sub.extract('/sc/{sc_id}') : assertion.sub`, and pin both `assertion.tid` and full un-truncated `assertion.sub` values in `attribute_condition`.
  - Restrict to `service_connection` scope because subscription-less manual connections share the tenant's first-party Azure DevOps `oid` and omit project names from `sub`.
- **Alternatives Considered & Deferred Extensions:**
  - *Ship `direct_legacy_ado` (`vstoken.dev.azure.com`) and 2-hop `entra_app_exchange` in V1:* Multiplies configuration variables, runtime OIDC code paths, and test matrices before a concrete customer need exists. Both remain clean future extensions to `terraform/modules/azuredevops/` (for a future `entra_app_exchange` mode, `allowed_audiences` would match the issued JWT's `aud` claim rather than a requested `/.default` scope).
  - *Trusting `assertion.oid` alone in `direct_entra_issuer`:* Unsafe for subscription-less connections because `oid` identifies the shared tenant-wide Azure DevOps first-party service principal.

### Decision 4: Prefixed Shared Coordinator Service Account {#decision-4}

- **Implements:** [REQ-0001](spec.md#req-0001).
- **Choice:** Derive default `<prefix>-ado-wif-{pool,provider,sa}` IDs in `terraform/examples/azuredevops/` from `var.resource_prefix` (with optional overrides) and enforce `<= 32` chars (pool/provider) and `<= 30` chars (service account) in `terraform/modules/wif/variables.tf`.
- **Rationale:** Prefixing avoids `409 AlreadyExists` collisions when multiple stacks share a GCP project. Using `ado` instead of `azuredevops` stays within Google Cloud's hard limits (`codemender-ado-wif-provider` is 27 chars vs. 35 chars for `codemender-azuredevops-wif-provider`), while keeping existing `codemender-gitlab-wif-provider` (30 chars) and `codemender-gitlab-wif-sa` (24 chars) valid.

### Decision 5: Manual Variable Group Setup, Branch Policies & Out-of-Band Bot Token / Job Image {#decision-5}

- **Implements:** [REQ-0003](spec.md#req-0003).
- **Choice:** Export the seven non-secret pipeline settings as `azuredevops_pipeline_variables` without adding `microsoft/azuredevops` or provisioning Variable Groups in V1, omit `CODEMENDER_ADO_TOKEN` from Terraform inputs and state, keep `docker/azuredevops.Dockerfile` builds outside Terraform, and print the full manual setup checklist (Variable Group creation, Build Service permissions, Azure Repos Build Validation + Required Status Policy for `codemender/security-gate` with **"Reset status whenever there are new changes"** enabled, digest-pinned job image, WIF service connection + Required Template Check, and `make deploy-cloudrun`).
- **Rationale:** Operators already perform manual Azure DevOps setup (WIF service connection, Required Template Check, Build Service permissions, branch policies), and `microsoft/azuredevops` requires `org_service_url` and executes HTTP `OPTIONS _apis` during provider configuration even when all resources have `count = 0`. Omitting `microsoft/azuredevops` keeps `terraform/modules/azuredevops/` pure HCL and lets `terraform/examples/azuredevops/` run with zero Azure DevOps credentials. Documenting both Build Validation (to trigger PR scans) and a Required Status Policy for `codemender/security-gate` with status reset on new changes ensures merges actually block on findings under default `pr_status` mode (where scans exit `0` on findings). Keeping the job image outside Terraform avoids public Artifact Registry repositories blocked by Domain Restricted Sharing org policies (`constraints/iam.allowedPolicyMemberDomains`), and keeping `CODEMENDER_ADO_TOKEN` manual prevents runtime PATs from entering state.
- **Alternatives Considered:**
  - *Optional `microsoft/azuredevops` Variable Group bootstrap:* Forces operators to supply Azure DevOps endpoints/credentials or split Variable Groups into a separate root module, adding provider and state complexity for a one-time 7-variable copy.
