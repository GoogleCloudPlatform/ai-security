<!--
sdd_spec_id: docs/openspec/specs/tech/components/telemetry/spec.md
sdd_level: COMPONENT
sdd_implements:
  - docs/openspec/specs/tech/systems/codemender-runner/spec.md
  - docs/openspec/specs/tech/systems/security-and-trust-zones/spec.md
sdd_extends: NONE
-->

# Telemetry Component Specification

**Implements Spec:** [CodeMender Runner](../../systems/codemender-runner/spec.md), [Security and Trust Zones](../../systems/security-and-trust-zones/spec.md)

**Extends Spec:** NONE

**Governing Journeys:**
- **Platform & Security Operator (`ci-operator`)**: As a platform or security operator running `codemender-runner` across one or more organizations in my GCP project, I want opt-in, code-free run telemetry written to my own BigQuery table so that I can track CI health, token spend by organization, repository, and pull request, and lightweight run outcomes without exposing source code or disrupting CI pipelines.

## Overview

This specification defines V1 opt-in CI/CD telemetry in `codemender-runner`:
how records are shaped, validated, and written from the trusted CI workflow job
(outside the sandbox) to a BigQuery table in the customer's own GCP project. It
never sends data to a Google-hosted telemetry service and is separate from the
anonymous `cm-runner` request identifier in
[Runner Attribution](../runner-attribution/spec.md).

How the lifecycle works:

1. **Pre-provisioning (Terraform):** The customer creates the BigQuery
   dataset, table schema (including partitioning, clustering, TTL, and Terraform
   deletion protection), and resource-scoped BigQuery IAM ahead of time using
   [Terraform](../terraform/spec.md).
2. **Runtime emission (CI workflow job):** When a destination table is
   configured, the trusted CI workflow job validates task metadata and untrusted
   usage data returned from the sandbox, strips anything outside the schema, and
   streams one code-free row per task attempt to BigQuery within a bounded
   fail-open timeout. Telemetry credentials stay in the CI workflow job and
   never enter the sandbox
   ([Security and Trust Zones](../../systems/security-and-trust-zones/spec.md#req-0001)),
   and the runner never creates or alters tables.
3. **Schema upgrades:** Future releases add only `NULLABLE` columns to both the
   runner and Terraform's table schema. Upgraded CI workflows emitting newly
   added optional fields keep writing all recognized V1 columns cleanly into
   older tables until the customer applies the Terraform schema update.

V1 covers run-level health, timings, engine usage, and lightweight outcome
scalars behind a thin sink interface (No-Op by default, or BigQuery).
Per-finding history, merged-fix tracking, baseline scan workflows, deployment
labels, and additional sink backends are deferred to V2 (which joins on run and
task correlation IDs or adds nullable columns and new sinks). Caller workflow
wiring, sandbox usage collection, CI inputs, and Terraform module layouts live
in their respective component specifications.

Governed by and references:

- [CodeMender Runner System Specification](../../systems/codemender-runner/spec.md)
- [Security and Trust Zones System Specification](../../systems/security-and-trust-zones/spec.md)
- [Runner Attribution Component Specification](../runner-attribution/spec.md)
- [Terraform Component Specification](../terraform/spec.md)
- [RepoHost Component Specification](../repohost/spec.md)
- [Find-Diff Component Specification](../find-diff/spec.md)
- [Fix Component Specification](../fix/spec.md)
- [Verify Component Specification](../verify/spec.md)
- [Launcher Component Specification](../launcher/spec.md)
- [Worker Component Specification](../worker/spec.md)
- [ADR-0001: Foundational Technical Stack, Build Tooling, and Engineering Conventions](../../../../../adr/ADR-0001.md)
- [ADR-0002: Split-Stream Machine-Readable CLI Output and Exit Code Contract](../../../../../adr/ADR-0002.md)
- [ADR-0005: Single Multi-Platform Repository with Independently Installable Packages](../../../../../adr/ADR-0005.md)

## Requirements

### REQ-0001: Opt-In Activation and Optional Dependencies {#req-0001}

Telemetry MUST stay off by default and activate only when a BigQuery destination
is explicitly configured, even when a GCP project or credentials are already
present for other operations.

- **Disabled by default:** When no destination is configured, the component MUST
  act as a silent No-Op with no network calls, credential lookups, or warnings.
- **No required cloud SDK:** Base installs and sandbox images MUST run without
  BigQuery client packages installed; BigQuery packages are required only when
  BigQuery telemetry is enabled.
- **Fail-open startup:** If BigQuery telemetry is enabled but the BigQuery
  package is missing, the destination config is invalid, or credentials fail to
  load, the component MUST log a warning to `stderr`, write nothing to
  `stdout`, and fall back to a No-Op without failing the workflow.

#### Scenario: Missing BigQuery package or invalid config degrades to No-Op

- **GIVEN** telemetry is enabled, but the BigQuery package is not installed or
  the destination configuration is invalid
- **WHEN** the telemetry sink is initialized or invoked
- **THEN** it MUST log a warning to `stderr`, write zero bytes to `stdout`, and
  fall back to a No-Op without raising an unhandled exception.

---

### REQ-0002: Telemetry Record Categories and Behavioral Contract {#req-0002}

Each telemetry record MUST represent one executed task attempt and cover the
five information categories below. Exact column names, BigQuery data types,
modes, and column descriptions are owned in code as the single source of truth;
adding fields within these existing categories does not require updating this
specification, and all field names and rows shown in examples below are
illustrative only.

- **Identity and correlation:** Each record MUST capture a schema contract
  version, a unique per-attempt event ID (also used as BigQuery's best-effort
  transport-retry deduplication key), a UTC emission timestamp (used as the
  daily partition key), an opaque run correlation ID linking tasks within a run
  and future V2 tables, a logical task ID within the run, and optional native CI
  run and sandbox execution IDs. The run correlation ID MUST accept any
  non-empty opaque string (such as a CI run ID or UUID) without enforcing a
  fixed format, and correlation and execution IDs MUST be persisted unmodified
  (never hashed, truncated, or rewritten).
- **Repository and PR context:** Each record MUST capture the hosting provider,
  top-level organization or namespace, and normalized host-relative repository
  slug (supporting nested groups), plus optional self-hosted domain, PR/MR
  number, and Git commit SHA. Hosting provider, domain, organization, and
  repository identifiers MUST be trimmed, lowercased, open strings (not closed
  enums). The repository slug MUST reject URLs, credentials, or local paths
  (such as values containing `://` or `@`).
- **Execution and timings:** Each record MUST capture the task type (for example
  `find-diff`, `fix`, `verify`), runtime execution mode (for example
  `cloud_run`, `local`), normalized task status (`SUCCESS`, `NO_FIX`, `TIMEOUT`,
  `CANCELLED`, or `FAILURE`), end-to-end duration, and optional runner version,
  engine version, observed numeric exit code (null when no process ran),
  code-free failure category, and inside-sandbox duration. Task type, execution
  mode, and failure category MUST remain open strings (with task type and
  execution mode trimmed and lowercased). Observed exit codes MUST be recorded
  without remapping; when `fix` finishes cleanly with no patch (exit `3` and no
  worker error), the record MUST set status to `NO_FIX` with no failure category
  rather than `FAILURE`. All durations MUST be non-negative finite numbers.
- **Run outcomes:** Each record MUST support lightweight task-scoped outcome
  scalars (such as a finding count for `find-diff`, whether a non-empty patch
  was produced for `fix`, and a normalized verification verdict of `DISMISSED`,
  `VERIFIED`, or `OPEN`, mapping `FALSE_POSITIVE` to `DISMISSED`, for `verify`).
  Outcome fields for non-matching task types MUST be null, finding counts and
  verification verdicts MUST be null on non-`SUCCESS` attempts, and
  patch-produced status MUST be `false` on non-`SUCCESS` `fix` attempts.
- **Engine usage:** Each record MUST support an optional structured usage
  summary reported by the analysis engine (such as deduplicated, sorted model
  identifiers, non-negative token, turn, and tool-call counts, and internal
  engine duration). Missing or unparseable engine usage MUST degrade to null
  without preventing the rest of the record from emitting.

#### Illustrative Example (Non-Normative): One PR Run

Non-normative example showing an illustrative subset of fields for one PR run
where `find-diff` finds 2 issues, `fix-0` produces a patch, and `fix-1` finishes
cleanly with no patch:

| Event ID | Run ID | Task ID | Task Type | Status | Exit Code | Failure Category | Findings | Patch Produced | Total Tokens |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| `evt-001` | `run-999` | `find` | `find-diff` | `SUCCESS` | `0` | `NULL` | `2` | `NULL` | `20300` |
| `evt-002` | `run-999` | `fix-0` | `fix` | `SUCCESS` | `0` | `NULL` | `NULL` | `true` | `47300` |
| `evt-003` | `run-999` | `fix-1` | `fix` | `NO_FIX` | `3` | `NULL` | `NULL` | `false` | `22800` |

#### Scenario: Clean fix with no patch maps to `NO_FIX` while worker errors map to `FAILURE`

- **GIVEN** two `fix` attempts that exit with code `3`: one completing cleanly
  with no worker error and no patch, and one failing due to a sandbox crash
  (with a failure category such as `CM_CRASH`)
- **WHEN** telemetry records are emitted for both attempts
- **THEN** the clean attempt MUST record status `NO_FIX`, exit code `3`, a null
  failure category, and patch-produced `false`, while the crashed attempt MUST
  record status `FAILURE`, exit code `3`, a non-null failure category, and
  patch-produced `false`.

---

### REQ-0003: Zero-Code Privacy and Untrusted Sandbox Usage Handling {#req-0003}

Telemetry records MUST enforce a strict zero-code privacy boundary and treat
all usage and version data from the untrusted sandbox as untrusted input.

- **Zero-code allowlist:** Serialized payloads MUST include only fields defined
  in the component's code-owned telemetry schema ([REQ-0002](#req-0002)), drop
  any extra keys, and MUST NOT include source code, diffs, file paths, prompts,
  finding text, dismissal reasons, raw `cm` output, stack traces, free-form
  error text, or credentials. Failure categories MUST be validated as
  single-line, length-bounded safe identifiers. If an outer-host field fails
  validation (such as a credentialed URL in the repository slug), the component
  MUST skip writing that record, log a warning to `stderr` without echoing raw
  rejected values, and fail open without failing the workflow.
- **Untrusted sandbox input validation:** Usage and version data from the
  sandbox MUST be validated before emission; any violation MUST log a warning
  to `stderr` and degrade as follows while still emitting the rest of the
  record:

| Sandbox Input | Validation Rule | On Missing or Invalid |
| :--- | :--- | :--- |
| Raw usage payload | Max byte size before parsing valid JSON | Set usage summary to `NULL` |
| Usage integer counts (tokens, turns, tool calls) | Non-negative 64-bit integer (`0` to `2^63 - 1`; no bools/floats) | Set field to `NULL` (never `0`) |
| Usage duration | Non-negative finite number (no bools) | Set to `NULL` |
| Engine version, failure category, and model IDs | Single-line, length-bounded safe IDs (no control chars) | Set version/category to `NULL`; drop invalid model entries (`[]` if non-list) |

#### Scenario: Adversarial sandbox usage fails open without leaking payloads

- **GIVEN** a sandbox usage payload containing a negative input token count, a
  multi-line code snippet inside the model list, a valid output token count, and
  an extra key `raw_prompt`
- **WHEN** the telemetry record is built
- **THEN** the component MUST log a warning to `stderr`, drop `raw_prompt` and
  the invalid model entry, set the invalid input token count to `NULL`, preserve
  the valid output token count, and emit the outer-host record with zero leaked
  content.

---

### REQ-0004: Sink Contract, Fail-Open Timeout, and Retries {#req-0004}

The component MUST expose a sink interface safe for concurrent record emission
with an idempotent fail-open close, providing No-Op and BigQuery implementations
in V1 and zero dependency on repository-host or sandbox packages.

- **Fail-open with a timeout budget:** Emitting a record MUST NEVER raise an
  unhandled exception or fail the CI job on any BigQuery or network error
  (outage, rate limit, permission denial, missing table, row error, or timeout).
  Every BigQuery write MUST enforce a configurable finite timeout budget. On
  any permanent failure or timeout, the sink MUST abort, log one concise
  warning to `stderr` (redacting credentials and auth headers while naming the
  target table, `run_id`, `event_id`, and failure cause/status), write nothing
  to `stdout`, and return cleanly.
- **CI retries:** Every task execution or CI retry MUST use a fresh `event_id`
  so each token-spending attempt writes its own row.
- **Network retries:** Transient write errors (non-TLS connection resets,
  timeouts, transient auth transport errors, HTTP `429`, `403`
  `rateLimitExceeded`, and transient `5xx` `500`/`502`/`503`/`504`) MAY be
  retried only within the remaining timeout budget and MUST reuse that
  `event_id` as BigQuery's best-effort deduplication key. Deterministic errors
  (TLS/SSL errors, auth refresh errors, HTTP `400`, `401`, non-rate-limit `403`
  permission, billing, or `quotaExceeded` denials, `404`, and HTTP `200 OK`
  row-level insert rejections) MUST NOT be retried and MUST fail open
  immediately with the `stderr` warning above.

#### Scenario: Hung BigQuery write aborts within the timeout budget

- **GIVEN** a BigQuery sink configured with a finite timeout budget and an
  unresponsive endpoint
- **WHEN** a record is emitted
- **THEN** the sink MUST abort within the configured timeout budget, log a
  redacted warning to `stderr`, write nothing to `stdout`, and return without
  raising.

#### Scenario: Network retry reuses `event_id` while a CI retry emits a new `event_id`

- **GIVEN** a BigQuery write that hits one transient `503` (or `403`
  `rateLimitExceeded`) before succeeding, followed by a separate CI retry of
  the same task
- **WHEN** both attempts emit telemetry
- **THEN** the network retry MUST reuse the first attempt's `event_id`, while
  the CI retry MUST emit a distinct `event_id`.

---

### REQ-0005: BigQuery Table Provisioning and Lifecycle (Terraform) {#req-0005}

BigQuery table provisioning MUST keep ownership in the customer's GCP project,
bound query and storage costs, and prevent accidental teardown of historical
data.

- **Pre-provisioned, configurable destination:** The dataset and table (matching
  the component's code-owned schema in [REQ-0002](#req-0002)) MUST be
  pre-provisioned in the customer's GCP project via
  [Terraform](../terraform/spec.md). The telemetry sink MUST write directly to
  the configured table without separate schema-fetch RPCs and MUST NEVER create
  datasets, create tables, or alter table schemas at runtime. Destination GCP
  project, dataset name, and table name MUST be configurable (with deterministic
  defaults for dataset and table names once telemetry is explicitly enabled) so
  deployments in one GCP project can share a single table or isolate
  organizations into separate tables or datasets.
- **Table layout and teardown protection:** The table MUST configure daily
  (`DAY`) partitioning on the UTC emission timestamp, clustering on
  organization, repository, and task type, a configurable finite positive
  partition retention TTL (in days), and Terraform table deletion protection
  enabled by default. Disabling telemetry MUST NOT delete dataset contents or
  disable the BigQuery API project-wide.

#### Scenario: Provisioned table enforces cost bounds and safe teardown

- **GIVEN** telemetry provisioning is enabled in Terraform with default or
  custom dataset, table, and retention TTL settings
- **WHEN** Terraform provisions the BigQuery resources and an operator later
  disables telemetry
- **THEN** the provisioned table MUST configure daily partitioning, clustering
  on organization, repository, and task type, a positive retention TTL, and
  Terraform deletion protection, and disabling telemetry MUST leave existing
  dataset contents and the project's BigQuery API intact.

---

### REQ-0006: Outer-Host Trust Boundary and Resource-Scoped BigQuery IAM {#req-0006}

Telemetry emission and BigQuery IAM MUST preserve the trust boundary between the
outer CI host and the untrusted sandbox and confine writer privileges strictly
to the target telemetry resources.

- **Outer-host-only trust boundary:** Telemetry MUST emit exclusively from the
  trusted CI workflow job (Zone 1) across both `cloud_run` and `local` modes,
  using credentials that MUST NEVER enter the sandbox (requiring a separate
  outer-host identity in `local` mode when telemetry is enabled; see
  [Security and Trust Zones](../../systems/security-and-trust-zones/spec.md#req-0001)).
  Zone 2 sandbox workload identities MUST have zero BigQuery permissions.
- **Resource-scoped predefined BigQuery IAM:** The Zone 1 CI workflow identity
  writing telemetry MUST receive only the narrowest predefined BigQuery roles
  required for streaming writes, scoped strictly to the target table (data write
  access) and target dataset (dataset metadata access required by BigQuery's
  streaming insert API). The identity MUST NOT receive project-wide BigQuery
  roles, query-execution permissions (`bigquery.jobs.create`), or access to
  unrelated tables or datasets. Operator read and query access MUST be
  provisioned separately.

#### Scenario: Zone 1 writes stay resource-scoped while Zone 2 has zero BigQuery access

- **GIVEN** a pre-provisioned BigQuery telemetry dataset and table in a customer
  GCP project across `cloud_run` or `local` mode
- **WHEN** the Zone 1 CI workflow identity streams a valid row to the target
  table, attempts to run a BigQuery query job or access another table or
  dataset, or a Zone 2 sandbox workload attempts any BigQuery API call
- **THEN** the Zone 1 streaming write MUST succeed, Zone 1 BigQuery job creation
  and access to unrelated tables or datasets MUST be denied by IAM, and all
  Zone 2 sandbox BigQuery calls MUST be denied by IAM.

---

### REQ-0007: Additive Schema Evolution (Table & Writer Version Skew) {#req-0007}

Telemetry schema changes and BigQuery writes MUST tolerate asynchronous upgrades
across customer tables and CI workflows.

- **Additive-only schema changes:** Future schema updates (in both Terraform
  table definitions and the runtime record contract) MUST add only `NULLABLE`
  columns (or `NULLABLE` nested usage subfields) and MUST NOT rename, retype,
  remove, or tighten existing columns to `REQUIRED`.
- **Forward-compatible writes to older tables:** Writing a record containing
  newly added optional columns (or nested usage subfields) not yet present in an
  older customer table MUST succeed and persist all recognized columns without
  requiring a prior table-schema update.

#### Scenario: Upgraded CI workflow writes to an older customer table

- **GIVEN** a CI workflow emitting a record with a new optional column not yet
  added to a customer's BigQuery table
- **WHEN** the BigQuery sink writes the record
- **THEN** the write MUST succeed and persist all existing V1 columns without
  requiring the customer table schema to be updated first.
