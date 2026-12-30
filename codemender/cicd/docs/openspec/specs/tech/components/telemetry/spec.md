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
   streams one code-free row per task attempt to BigQuery. Writes use
   [request and retry timeouts](#req-0004) and do not fail CI. Telemetry
   credentials stay in the CI workflow job and never enter the sandbox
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
  package is missing, the destination is malformed (for example, a blank
  dataset or a table name containing a dot), or credentials fail to load,
  the component MUST warn on `stderr`, write nothing to `stdout`, and fall
  back to a No-Op. Destination errors reported by BigQuery during an insert
  follow [REQ-0004](#req-0004).

#### Scenario: Missing BigQuery package or invalid config degrades to No-Op

- **GIVEN** telemetry is enabled, but the BigQuery package is missing or the
  configured dataset is blank
- **WHEN** the telemetry sink is initialized
- **THEN** it MUST log a warning to `stderr`, write zero bytes to `stdout`, and
  fall back to a No-Op without raising an unhandled exception.

---

### REQ-0002: Telemetry Record Categories and Behavioral Contract {#req-0002}

Each telemetry record MUST represent one executed task attempt and cover the
five information categories below. Exact column names, BigQuery types, modes,
and descriptions live in code as the single source of truth; adding fields in
existing categories requires no spec update, and examples below are
non-normative.

| Category | Information Captured (Examples) | Behavioral Invariants |
| :--- | :--- | :--- |
| Identity and correlation | Schema version, attempt ID, UTC emission timestamp, run ID, task ID, optional CI and sandbox execution IDs | Telemetry MUST preserve run, task, CI run, and sandbox execution IDs exactly as supplied, without a length cap, trimming, hashing, or truncation. |
| Repository and PR context | Host provider, optional domain, org, repo slug, optional PR/MR number and commit SHA | Host, domain, org, and repo MUST be trimmed, lowercased open strings; repo slug MUST be host-relative and reject URLs, credentials, or local paths (`://`, `@`). |
| Execution and timings | Task type (`find-diff`, `fix`, `verify`), mode (`cloud_run`, `local`), status (`SUCCESS`, `NO_FIX`, `TIMEOUT`, `CANCELLED`, `FAILURE`), exit code, optional failure category, durations, versions | Task type, mode, and failure category MUST stay open strings; observed exit codes MUST NOT be remapped; clean `fix` exit `3` with no worker error MUST map to `NO_FIX` (not `FAILURE`); durations MUST be non-negative finite numbers. |
| Run outcomes | Task-scoped scalars (finding count, patch produced, verification verdict) | Outcomes for non-matching tasks MUST be null; counts and verdicts MUST be null on non-`SUCCESS` (`FALSE_POSITIVE` maps to `DISMISSED`); `fix` patch-produced MUST be `false` on non-`SUCCESS`. |
| Engine usage | Optional usage summary (deduplicated sorted model IDs, token/turn/tool counts, engine duration) | Missing or unparseable usage MUST degrade to null without dropping the record. |

Telemetry MUST treat empty or whitespace-only optional host strings (commit SHA,
CI run ID, sandbox execution ID, host domain, and runner version) as absent.
Required IDs MUST NOT be blank. Nonblank correlation IDs MAY contain Unicode
format and private-use characters but MUST NOT contain control characters,
surrogates, or line or paragraph separators.

If a valid outcome conflicts with the task type or status, telemetry MUST warn
on `stderr` without logging the supplied value, apply the outcome rules above,
and preserve the record and its usage. A missing patch flag on an unsuccessful
`fix` defaults to `false` without a warning.

#### Scenario: A failed verification retains its token usage

- **GIVEN** a failed `verify` attempt with a valid verdict, a blank optional
  commit SHA, a 513-character task ID, and a valid token count
- **WHEN** telemetry builds the record
- **THEN** it MUST warn without echoing the verdict, set the verdict and SHA
  to null, and preserve the full task ID and token count.

#### Illustrative Example (Non-Normative): One PR Run

| Event ID | Run ID | Task ID | Task Type | Status | Exit Code | Failure Category | Findings | Patch Produced | Total Tokens |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| `evt-001` | `run-999` | `find` | `find-diff` | `SUCCESS` | `0` | `NULL` | `2` | `NULL` | `20300` |
| `evt-002` | `run-999` | `fix-0` | `fix` | `SUCCESS` | `0` | `NULL` | `NULL` | `true` | `47300` |
| `evt-003` | `run-999` | `fix-1` | `fix` | `NO_FIX` | `3` | `NULL` | `NULL` | `false` | `22800` |

#### Scenario: Clean fix with no patch maps to `NO_FIX` while worker errors map to `FAILURE`

- **GIVEN** two `fix` attempts exiting with code `3`: one clean with no patch and
  no worker error, and one failing due to a sandbox crash
- **WHEN** telemetry records are emitted
- **THEN** the clean attempt MUST record `NO_FIX`, exit `3`, null failure
  category, and patch-produced `false`, while the crashed attempt MUST record
  `FAILURE`, exit `3`, a non-null failure category, and patch-produced `false`.

---

### REQ-0003: Zero-Code Privacy and Untrusted Sandbox Usage Handling {#req-0003}

Telemetry records MUST enforce a strict zero-code privacy boundary and treat
all usage and version data from the untrusted sandbox as untrusted input.

- **Zero-code allowlist:** Serialized payloads MUST include only fields defined
  in the component's code-owned telemetry schema ([REQ-0002](#req-0002)), drop
  any extra keys, and MUST NOT include source code, diffs, file paths, prompts,
  finding text, dismissal reasons, raw `cm` output, stack traces, free-form
  error text, or credentials. Failure categories MUST be validated as
  single-line, length-bounded safe identifiers.
- **Outer-host validation:** For malformed host fields, including invalid
  outcome values (such as a negative finding count or an unknown verdict),
  the component MUST skip the record, warn on `stderr` without echoing rejected
  values, and let the workflow continue. Blank optional host strings and valid
  but inapplicable outcomes follow [REQ-0002](#req-0002) instead.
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

- **Request and retry timeouts:** The sink MUST accept a configurable, finite,
  positive timeout governing requests and retries. Individual retries MAY each
  take up to the configured request timeout, so total write duration can exceed
  the configured value.
- **Fail open:** BigQuery and network errors MUST NOT escape the sink or fail
  CI. If a write fails permanently or no further retry is possible, the sink
  MUST log one concise warning to `stderr`, write nothing to `stdout`, and
  return cleanly. The warning MUST name the table, `run_id`, `event_id`, and
  failure cause or status without exposing credentials or auth headers.
- **CI retries:** Every task execution or CI retry MUST use a fresh `event_id`
  so each token-spending attempt writes its own row.
- **Credential refresh:** Expired credentials receiving HTTP `401` MAY be
  refreshed and the write replayed within the same emission attempt.
- **Network retries:** Transient streaming write failures MAY be retried within
  the configured retry window while reusing the same row and `event_id` for
  best-effort deduplication. Row-level rejections in an HTTP `200` response
  MUST NOT be retried.

#### Scenario: Credential refresh recovers an expired token

- **GIVEN** a BigQuery insert receives HTTP `401` due to expired credentials
- **WHEN** credentials are refreshed and the replayed request succeeds
- **THEN** the sink MUST return cleanly without logging a warning or writing to
  `stdout`.

#### Scenario: Exhausted transient retries fail open

- **GIVEN** a BigQuery insert repeatedly fails with transient HTTP `503`
  responses until the retry window expires
- **WHEN** retries are exhausted
- **THEN** the sink MUST log one redacted warning to `stderr` naming the table,
  `run_id`, `event_id`, and failure cause, write nothing to `stdout`, and
  return without raising.

#### Scenario: Network retry reuses `event_id` while a CI retry emits a new `event_id`

- **GIVEN** a BigQuery write that succeeds after a retryable failure, followed
  by a separate CI retry of the same task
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
