<!--
sdd_spec_id: docs/openspec/specs/tech/components/terraform-gitlab/spec.md
sdd_level: COMPONENT
sdd_implements:
  - docs/openspec/specs/tech/systems/security-and-trust-zones/spec.md
sdd_extends: docs/openspec/specs/tech/components/terraform/spec.md
-->

# Design: Terraform for GitLab CI

## Context

This design backs the [Terraform (GitLab) Component Specification](spec.md).
Because GitLab CI runs CodeMender only on Cloud Run Jobs
([GitLab design](../gitlab/design.md#decision-1)), Terraform sets up keyless
sign-in from GitLab to Google Cloud plus the Cloud Run scanner and temporary
storage bucket.

```mermaid
flowchart TD
    A["1. GitLab MR pipeline"] -->|"Short-lived ID token"| B["2. Google Cloud identity check"]
    B -->|"Temporary access"| C["3. Coordinator identity"]
    C -->|"Uploads code snapshot"| D["4. Temporary storage bucket"]
    C -->|"Starts and watches"| E["5. Cloud Run scanner job"]
    E -->|"Runs as isolated worker"| F["6. Reads code, calls Gemini"]
    D -.->|"Input and results"| F
```

**Non-Goals:** Local runner mode, offline JWK keys for air-gapped GitLab,
non-Merge-Request pipelines, and per-project Cloud Run multi-tenancy in V1.

## Decisions

### Decision 1: GitLab Child Module Contract & Provider Wiring {#decision-1}

- **Implements:** [REQ-0001](spec.md#req-0001), [REQ-0002](spec.md#req-0002).
- **Choice:** Plug GitLab into the shared multi-host root architecture
  ([Terraform Decision 6](../terraform/design.md#decision-6)) by adding
  `terraform/modules/gitlab/` declaring only `gitlabhq/gitlab` in
  `required_providers` and exporting the shared 4-output OIDC contract
  (`oidc_issuer_uri`, `oidc_attribute_mapping`, `oidc_attribute_condition`,
  `wif_principal_subpaths`). Configure GitLab via the root's nullable `gitlab`
  object (`allowed_group_ids`, `allowed_project_ids`, and optional `url`
  defaulting to `https://gitlab.com`), using fixed `codemender-gitlab-wif-*`
  WIF defaults. Configure `provider "gitlab"` in root `terraform/provider.tf`
  with `base_url = "${local.gitlab_normalized_url}/api/v4/"` and `GITLAB_TOKEN`
  environment-variable authentication (`token = null`, never plaintext `tfvars`)
  when `var.gitlab != null`, an inert placeholder `token` when `var.gitlab == null`
  (since `gitlabhq/gitlab` requires a non-empty token string during provider
  initialization even with zero GitLab resources), and `early_auth_check = false`
  (so inactive runs make zero GitLab API calls and active runs work with
  least-privilege fine-grained PATs scoped only to CI/CD Variables without
  requiring `User: Read` or `Metadata: Read`).
- **Rationale:**
  - **Inherits shared root wiring:** GitLab reuses the root's var-driven
    `for_each` WIF composition and shared Cloud Run job and transit bucket
    ([Terraform Decision 6](../terraform/design.md#decision-6)) with zero
    duplicated root plumbing.
  - **Self-contained validation:** Keeping GitLab inputs inside `var.gitlab`
    isolates validation in one block on Terraform `>= 1.9.0`, while fixed
    `codemender-gitlab-wif-*` prefixes avoid collisions with other hosts.
  - **Safe provider wiring:** Setting `base_url` keeps self-managed tokens off
    `gitlab.com`, and `early_auth_check = false` alongside an inactive-only
    placeholder token keeps GitHub-only runs free of GitLab API calls while
    preserving least-privilege token scoping when GitLab is active.

### Decision 2: Single Shared Coordinator Service Account {#decision-2}

- **Implements:** [REQ-0001](spec.md#req-0001).
- **Choice:** All onboarded GitLab projects impersonate one shared coordinator
  service account (`codemender-gitlab-wif-sa`), reusing `terraform/modules/wif/`
  while remaining distinct from GitHub's `codemender-wif-sa` when both hosts are
  enabled in the same root.
- **Rationale:** Onboarded projects already share one Cloud Run job, worker
  identity, and storage bucket, so separate coordinator accounts add setup work
  without adding real isolation
  ([Security and Trust Zones](../../systems/security-and-trust-zones/design.md)).
  Sharing one coordinator account puts all allowlisted projects in a single
  trust domain for both feature-branch CI pipeline edits and Cloud Run scans. It
  also matches GitHub and lets teams set all six CI variables once at the
  GitLab Group level. Hard multi-tenant isolation requires separate Cloud Run
  jobs and buckets per project in a future tier.
- **Alternatives considered:**
  - *One coordinator account per project:* Blocks Group-level variable setup and
    creates a false sense of isolation over a shared job and bucket.

### Decision 3: Separate Numeric Group and Project Allowlists {#decision-3}

- **Implements:** [REQ-0001](spec.md#req-0001).
- **Choice:** Build `google.subject` from `<project_id>:<job_id>` (instead of
  GitLab's default `sub`), map `attribute.namespace_id` and
  `attribute.project_id`, require separate `allowed_group_ids` and
  `allowed_project_ids` lists (each entry matching `^[1-9][0-9]*$`, with at
  least one ID across both lists combined), compare them as strings, and
  enforce them across the two layers:
  - Set the provider `attribute_condition` with explicit parentheses:
    `assertion.pipeline_source == 'merge_request_event' && (<group_clause> || <project_clause>)`,
    emitting only the non-empty clause(s) and matching `assertion.namespace_id`
    strictly against `allowed_group_ids` and `assertion.project_id` strictly
    against `allowed_project_ids`.
  - Bind `roles/iam.workloadIdentityUser` strictly per list:
    `attribute.namespace_id/<id>` only for `allowed_group_ids` and
    `attribute.project_id/<id>` only for `allowed_project_ids` (never cross-binding
    group IDs to `project_id` or vice versa, and never binding `pipeline_source`).
- **Rationale:**
  - **Short login ID:** GitLab's default `sub` string includes nested group
    paths and branch names, which can cross Google's 127-character limit and
    fail sign-in. `<project_id>:<job_id>` stays short.
  - **Separate numeric counters and MR gating:** GitLab assigns group and
    project IDs from separate counters (so group `42` and project `42` belong to
    different organizations). Keeping the two lists separate prevents an
    unrelated project from matching a group ID, numbers survive group or
    project renames, and external fork projects carry different IDs. Layer 1
    enforces the Merge Request pipeline source plus ID check, while Layer 2
    enforces ID isolation cleanly without needing combined synthetic claims.
- **Alternatives considered:**
  - *GitLab's default login string and text project paths:* Fails on long branch
    names and breaks when teams rename groups or projects.

### Decision 4: Automatic GitLab CI Variable Setup and Manual Bot Token {#decision-4}

- **Implements:** [REQ-0002](spec.md#req-0002).
- **Choice:** Export a single grouped `gitlab_ci_variables` map alongside the
  root `wif_hosts` map, plus manual `CODEMENDER_GITLAB_TOKEN` and GitLab
  Container Registry job image setup instructions. Format `GCP_WIF_PROVIDER` as
  `projects/<project_number>/locations/global/workloadIdentityPools/<pool>/providers/<provider>`.
  Create `gitlab_group_variable` and `gitlab_project_variable` resources
  (`protected = false`, `raw = true`) directly on `allowed_group_ids` and
  `allowed_project_ids`, and keep `CODEMENDER_GITLAB_TOKEN` strictly outside
  Terraform.
- **Rationale:**
  - **Single-apply setup without extra target knobs:** Creating the six
    unprotected, raw variables directly on the allowlisted IDs avoids GitLab's
    `Protected = true` UI default and `GCP_WIF_PROVIDER` typos in one apply,
    while customers needing parent-group inheritance can edit Terraform directly.
  - **No bot token in Terraform state:** Keeping `CODEMENDER_GITLAB_TOKEN`
    manual ensures runtime credentials are never stored in Terraform state.
- **Alternatives considered:**
  - *Skip CI variable creation by default (opt-in only) with printed `glab` commands:*
    Adds a manual step on every fresh deployment and contradicts single-apply
    setup when the operator already owns GitLab permissions.

### Decision 5: Build and Host the GitLab CI Job Image in GitLab Container Registry {#decision-5}

- **Implements:** [REQ-0002](spec.md#req-0002).
- **Choice:** Keep building and hosting `docker/gitlab.Dockerfile` outside
  Terraform. Customers build and publish the slim wrapper image via GitLab CI
  (or manual push) into their own GitLab Container Registry and pass its
  `@sha256:...` digest to `templates/codemender.yml`; Terraform prints that
  prerequisite alongside manual `CODEMENDER_GITLAB_TOKEN` setup instructions.
- **Rationale:**
  - **Native pull auth with zero static keys:** GitLab runners pull from the
    customer's GitLab Container Registry natively using short-lived job
    credentials, requiring no `DOCKER_AUTH_CONFIG` secrets.
  - **Enterprise policy and security alignment:** Avoids public Google Cloud
    Artifact Registry repositories that enterprise Domain Restricted Sharing
    org policies (`constraints/iam.allowedPolicyMemberDomains`) block, lets
    enterprise security scanners vet immutable digest-pinned images, and cleanly
    separates cloud infrastructure provisioning (Terraform) from container image
    publishing (CI/CD).
- **Alternatives considered:**
  - *Day-0 Cloud Build to a separate public Artifact Registry repository:*
    Blocked by enterprise GCP organization policies and mixes ongoing container
    image publishing into Terraform.
  - *Install `cm-gitlab` on a stock Python image at every merge request job start:*
    Pulls packages from the public internet on every scan, failing in
    restricted networks and adding supply-chain risk and latency.
