<!--
sdd_spec_id: docs/openspec/specs/tech/components/terraform-gitlab/spec.md
sdd_level: COMPONENT
sdd_implements:
  - docs/openspec/specs/tech/systems/security-and-trust-zones/spec.md
sdd_extends: docs/openspec/specs/tech/components/terraform/spec.md
-->

# Terraform (GitLab) Component Specification

**Implements Spec:**
[Security and Trust Zones](../../systems/security-and-trust-zones/spec.md)

**Extends Spec:** [Terraform Component Specification](../terraform/spec.md)

**Governing Journeys:**

- **CI / Security Operator (`ci-operator`)**: As an operator setting up
  CodeMender for GitLab ([User Journeys](../../../index.md#user-journeys)), I
  want Terraform to set up keyless Google Cloud sign-in and Cloud Run scanning
  without static keys.

## Overview

This setup lets a GitLab Merge Request pipeline sign in to Google Cloud using a
short-lived ID token instead of static cloud keys. It extends the shared
[Terraform Component Specification](../terraform/spec.md) root (inheriting
var-driven multi-host activation and
[least-privilege Cloud Run permissions](../terraform/spec.md#req-0004)). This
spec defines only the rules unique to GitLab.

## Requirements

### REQ-0001: GitLab Sign-In Rules and Cloud Run Wiring {#req-0001}

Extending [Terraform Cloud Run mode](../terraform/spec.md#req-0004) for
[GitLab's Cloud Run-only runner](../gitlab/spec.md#req-0002):

1. **GitLab input activation and Cloud Run-only rules:** Operators MUST
   configure GitLab through the root's nullable `gitlab` object input (per
   [Terraform REQ-0001](../terraform/spec.md#req-0001) and
   [REQ-0002](../terraform/spec.md#req-0002)). Whenever `gitlab` is
   configured (standalone or alongside another host), `local` execution mode
   MUST be rejected at plan time, GitLab input validation MUST run, and the
   regional `gcp_region` check from
   [Terraform REQ-0002](../terraform/spec.md#req-0002) applies (rejecting
   empty values and `'global'`).
1. **GitLab-specific default names:** Default names for GitLab's sign-in
   pool, provider, and coordinator account MUST use a GitLab-specific prefix
   (`codemender-gitlab-wif-*`) so they never collide with other enabled hosts.
1. **Trusted server URL and provider endpoint:** The sign-in provider MUST accept
   an optional HTTPS GitLab server URL (default `https://gitlab.com`), reject
   non-HTTPS URLs at plan time, and strip any trailing slash. Terraform MUST
   configure the GitLab provider API endpoint from that URL (`<url>/api/v4/`)
   so self-managed tokens are never sent to `gitlab.com`.
1. **Long group and branch names:** Sign-in MUST succeed even for deeply nested
   GitLab groups and long branch names without exceeding Google Cloud's
   127-character caller identity limit.
1. **Separate numeric Merge Request allowlists and two-layer trust checks:**
   Operators MUST pass separate lists of positive numeric GitLab group IDs and
   positive numeric GitLab project IDs, with at least one ID provided across the
   two lists combined. Planning MUST fail when both lists are empty or when any
   entry is a name, path, wildcard, or non-numeric value. Because GitLab uses
   separate numeric counters for groups and projects (and GitLab tokens report
   only a project's immediate parent group ID), group IDs MUST match only
   GitLab's immediate parent group attribute (`namespace_id`) and project IDs
   MUST match only GitLab's project attribute (`project_id`). Google Cloud's
   token-exchange layer MUST accept only Merge Request pipelines whose
   immediate parent group ID is in the group allowlist or whose project ID is
   in the project allowlist, and MUST reject non-Merge-Request events and other
   groups or projects. The coordinator service account impersonation layer MUST
   bind strictly to the allowlisted group IDs (matching `namespace_id`) and
   allowlisted project IDs (matching `project_id`), never using wildcards.

#### Scenario: Allowlisted numeric IDs wire both trust layers while invalid GitLab inputs fail at plan time

- **GIVEN** an operator configures `gitlab` in `cloud_run` mode with a valid
  region, `https://gitlab.com`, allowlisted group ID `42`, and project ID `108`
- **WHEN** `terraform plan` runs
- **THEN** token exchange restricts access strictly to Merge Request pipelines
  matching group ID `42` (as a group ID) or project ID `108` (as a project ID)
  and coordinator service account impersonation binds strictly to group ID `42`
  (group attribute only) and project ID `108` (project attribute only)
- **AND** selecting `local` execution mode or `'global'` region, leaving both
  allowlists empty, or passing a text path, wildcard, or non-HTTPS URL fails at
  plan time.

### REQ-0002: GitLab CI Variables, Job Image Prerequisite & Secret Boundary {#req-0002}

Supporting the [GitLab CI runner variable contract](../gitlab/spec.md#req-0001)
and [job image contract](../gitlab/spec.md#req-0008):

1. **Grouped settings output:** Every apply where `gitlab` is configured MUST
   export a single grouped `gitlab_ci_variables` map containing the six
   non-secret settings expected by `cm-gitlab` (formatted per
   [GitLab CI variables](../gitlab/spec.md#req-0001), with `GCP_WIF_PROVIDER`
   using Google Cloud's numeric project-number provider format):
   - `GCP_PROJECT_ID`
   - `GCP_WIF_PROVIDER`
   - `GCP_SERVICE_ACCOUNT`
   - `CODEMENDER_GCS_TRANSIT_BUCKET`
   - `CODEMENDER_CLOUD_RUN_JOB_NAME`
   - `CODEMENDER_GCP_REGION`
1. **Automatic GitLab CI variable setup:** When `gitlab` is configured, Terraform
   MUST create all six non-secret variables as unprotected and raw directly on
   the allowlisted group IDs (creating group variables) and project IDs
   (creating project variables) in the same apply. When `gitlab` is not
   configured (`null`), Terraform MUST make zero GitLab API calls and succeed
   without a GitLab token or network access to GitLab.
1. **Bot token and job image boundaries:** Terraform MUST NOT accept, create, or
   store `CODEMENDER_GITLAB_TOKEN` in inputs or state, and MUST NOT provision a
   public Artifact Registry repository or build the GitLab CI job image. It MUST
   print manual setup steps for adding `CODEMENDER_GITLAB_TOKEN` as a masked,
   hidden, unprotected, raw Reporter (`api`-scoped) variable and for building
   and pushing the GitLab CI job image to the customer's GitLab Container
   Registry (digest-pinned as `@sha256:...` for the CI template).

#### Scenario: Single apply sets up variables while keeping bot token and job image outside Terraform

- **GIVEN** an operator configures `gitlab` in `cloud_run` mode with
  allowlisted group ID `42` and project ID `108`
- **WHEN** `terraform apply` runs with `GITLAB_TOKEN` set
- **THEN** Terraform creates all six unprotected raw variables on group `42` and
  project `108`, exports `gitlab_ci_variables`, builds no GitLab job image and
  creates no public Artifact Registry repository, and prints manual setup steps
  for `CODEMENDER_GITLAB_TOKEN` and pushing the digest-pinned job image to
  GitLab Container Registry without accepting `CODEMENDER_GITLAB_TOKEN`
- **AND** when `gitlab` is unset (`null`), Terraform makes zero GitLab API
  calls.
