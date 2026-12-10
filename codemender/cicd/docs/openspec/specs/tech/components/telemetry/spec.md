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
   dataset, table schema (including partitioning, clustering, TTL, and deletion
   protection), and resource-scoped insert-only IAM ahead of time using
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
labels, and additional sink backends are deferred to V2 (which joins on
`run_id` and `task_id` or adds nullable columns and new sinks). Caller workflow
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

### REQ-0002: Telemetry Record and V1 BigQuery Schema Contract {#req-0002}

Each telemetry record MUST represent one executed task attempt and conform to
the five field groups below.

#### Identity and Correlation

| Field | Type | Mode | Description |
| :--- | :--- | :--- | :--- |
| `schema_version` | `INT64` | `REQUIRED` | Row contract version (`1` for V1). |
| `event_id` | `STRING` | `REQUIRED` | Unique attempt ID; best-effort transport-retry dedup key. |
| `recorded_at` | `TIMESTAMP` | `REQUIRED` | UTC emission timestamp; daily partition key. |
| `run_id` | `STRING` | `REQUIRED` | Opaque run correlation ID linking tasks and V2 tables. |
| `task_id` | `STRING` | `REQUIRED` | Logical task ID within a run (`find`, `fix-<id>`, `verify-<id>`). |
| `ci_run_id` | `STRING` | `NULLABLE` | Native CI workflow or pipeline run ID for log links. |
| `sandbox_execution_id` | `STRING` | `NULLABLE` | Sandbox execution ID (Cloud Run execution name or Docker container name). |

`run_id` MUST accept any non-empty opaque string (such as a CI run ID or UUID)
without enforcing a fixed format. `run_id`, `task_id`, `ci_run_id`, and
`sandbox_execution_id` MUST be persisted unmodified (never hashed, truncated, or
rewritten).

#### Repository and PR Context

| Field | Type | Mode | Description |
| :--- | :--- | :--- | :--- |
| `host_provider` | `STRING` | `REQUIRED` | Open lowercase host (`github`, `gitlab`, `cli`, etc.). |
| `host_domain` | `STRING` | `NULLABLE` | Lowercase hostname for self-hosted instances. |
| `organization` | `STRING` | `REQUIRED` | Top-level organization or namespace for rollups. |
| `repository` | `STRING` | `REQUIRED` | Host-relative repository slug (supports nested groups). |
| `pr_number` | `INT64` | `NULLABLE` | Positive PR/MR number (`NULL` for non-PR runs). |
| `head_sha` | `STRING` | `NULLABLE` | Target 40- or 64-character Git commit SHA. |

`host_provider`, `host_domain`, `organization`, and `repository` MUST be
trimmed, lowercased, open strings (not closed enums). `repository` MUST be a
normalized host-relative slug (for example `acme/platform/app`) and MUST reject
URLs, credentials, or local paths (such as values containing `://` or `@`).

#### Execution and Timings

| Field | Type | Mode | Description |
| :--- | :--- | :--- | :--- |
| `event_type` | `STRING` | `REQUIRED` | Open lowercase task type (`find-diff`, `fix`, `verify` in V1). |
| `execution_mode` | `STRING` | `REQUIRED` | Open lowercase runtime mode (`cloud_run`, `local`). |
| `cm_runner_version` | `STRING` | `NULLABLE` | Version of `codemender-runner` emitting the record. |
| `cm_version` | `STRING` | `NULLABLE` | Engine version reported from the sandbox when valid. |
| `task_status` | `STRING` | `REQUIRED` | `SUCCESS`, `NO_FIX`, `TIMEOUT`, `CANCELLED`, or `FAILURE`. |
| `exit_code` | `INT64` | `NULLABLE` | Observed numeric exit code (`NULL` if no process ran). |
| `error_code` | `STRING` | `NULLABLE` | Open code-free failure category (`NULL` on `SUCCESS` and `NO_FIX`). |
| `duration_seconds` | `FLOAT64` | `REQUIRED` | Non-negative finite end-to-end duration in seconds. |
| `worker_duration_seconds` | `FLOAT64` | `NULLABLE` | Non-negative finite inside-sandbox runtime in seconds. |

`event_type`, `execution_mode`, and `error_code` MUST remain open strings
(`event_type` and `execution_mode` trimmed and lowercased). `exit_code` MUST
record the observed exit code without remapping; when `fix` finishes cleanly
with no patch (exit `3` and no worker error), the record MUST set
`task_status = "NO_FIX"`, `exit_code = 3`, and `fix_produced = false`.

#### Run Outcomes

| Field | Type | Mode | On Success | On Non-Success / Other Task |
| :--- | :--- | :--- | :--- | :--- |
| `finding_count` | `INT64` | `NULLABLE` | Non-negative count (`find-diff`) | `NULL` on any non-`SUCCESS` `find-diff` or other tasks |
| `fix_produced` | `BOOL` | `NULLABLE` | `true` if non-empty patch (`fix`) | `false` on any non-`SUCCESS` `fix`; `NULL` on other tasks |
| `verify_verdict` | `STRING` | `NULLABLE` | `DISMISSED`, `VERIFIED`, or `OPEN` (`FALSE_POSITIVE` -> `DISMISSED`) | `NULL` on any non-`SUCCESS` `verify` or other tasks |

#### Engine Usage (`cm_stats`)

`cm_stats` (`RECORD`, `NULLABLE`) holds the analysis engine's built-in usage
reporting (`NULL` when absent or unparseable) and MUST contain only these
typed subfields:

| Subfield | Type | Mode | Description |
| :--- | :--- | :--- | :--- |
| `models` | `STRING` | `REPEATED` | Deduplicated, sorted model IDs used during the task. |
| `input_tokens` | `INT64` | `NULLABLE` | Non-negative input token count. |
| `cached_tokens` | `INT64` | `NULLABLE` | Non-negative cached input tokens (subset of `input_tokens`). |
| `output_tokens` | `INT64` | `NULLABLE` | Non-negative output token count. |
| `thought_tokens` | `INT64` | `NULLABLE` | Non-negative reasoning or thought token count. |
| `total_tokens` | `INT64` | `NULLABLE` | Non-negative total token count. |
| `total_turns` | `INT64` | `NULLABLE` | Non-negative agent turn count. |
| `tool_calls` | `INT64` | `NULLABLE` | Non-negative engine tool call count. |
| `duration_seconds` | `FLOAT64` | `NULLABLE` | Non-negative finite internal engine runtime in seconds. |

#### Example: One PR Run (`acme/payments` PR #42, 3 Rows)

Illustrative subset of columns for one PR run where `find-diff` finds 2 issues,
`fix-0` produces a patch, and `fix-1` finishes cleanly with no patch:

| `event_id` | `run_id` | `task_id` | `event_type` | `task_status` | `exit_code` | `error_code` | `finding_count` | `fix_produced` | `cm_stats.total_tokens` |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| `evt-001` | `run-999` | `find` | `find-diff` | `SUCCESS` | `0` | `NULL` | `2` | `NULL` | `20300` |
| `evt-002` | `run-999` | `fix-0` | `fix` | `SUCCESS` | `0` | `NULL` | `NULL` | `true` | `47300` |
| `evt-003` | `run-999` | `fix-1` | `fix` | `NO_FIX` | `3` | `NULL` | `NULL` | `false` | `22800` |

#### Scenario: Clean fix with no patch maps to `NO_FIX` while worker errors map to `FAILURE`

- **GIVEN** two `fix` attempts that exit with code `3`: one completing cleanly
  with no worker error (`error_code = NULL`) and no patch, and one failing due
  to a sandbox crash (`error_code = "CM_CRASH"`)
- **WHEN** telemetry records are emitted for both attempts
- **THEN** the clean attempt MUST record `task_status = "NO_FIX"`,
  `exit_code = 3`, `error_code = NULL`, and `fix_produced = false`, while the
  crashed attempt MUST record `task_status = "FAILURE"`, `exit_code = 3`,
  `error_code = "CM_CRASH"`, and `fix_produced = false`.

---

### REQ-0003: Zero-Code Privacy and Untrusted Sandbox Usage Handling {#req-0003}

Telemetry records MUST enforce a strict zero-code privacy boundary and treat
all usage and version data from the untrusted sandbox as untrusted input.

- **Zero-code allowlist:** Serialized payloads MUST include only the allowlisted
  fields in [REQ-0002](#req-0002), drop any extra keys, and MUST NOT include
  source code, diffs, file paths, prompts, finding text, dismissal reasons, raw
  `cm` output, stack traces, free-form error text, or credentials. `error_code`
  MUST be validated as a single-line, length-bounded safe identifier. If an
  outer-host field fails validation (such as a credentialed URL in
  `repository`), the component MUST skip writing that record, log a warning to
  `stderr` without echoing raw rejected values, and fail open without failing
  the workflow.
- **Untrusted sandbox input validation:** Usage and version data from the
  sandbox MUST be validated before emission; any violation MUST log a warning
  to `stderr` and degrade as follows while still emitting the rest of the
  record:

| Sandbox Input | Validation Rule | On Missing or Invalid |
| :--- | :--- | :--- |
| Raw usage payload | Max byte size before parsing valid JSON | Set `cm_stats = NULL` |
| `cm_stats` integer counts | Non-negative `INT64` (`0` to `2^63 - 1`; no bools/floats) | Set field to `NULL` (never `0`) |
| `cm_stats.duration_seconds` | Non-negative finite number (no bools) | Set to `NULL` |
| `cm_version`, `error_code`, `cm_stats.models` | Single-line, length-bounded safe IDs (no control chars) | `cm_version = NULL`; `error_code = NULL`; drop bad `models` (`[]` if non-list) |

#### Scenario: Adversarial sandbox usage fails open without leaking payloads

- **GIVEN** a sandbox usage payload with negative `input_tokens`, a multi-line
  code snippet in `models`, a valid `output_tokens` count, and an extra key
  `raw_prompt`
- **WHEN** the telemetry record is built
- **THEN** the component MUST log a warning to `stderr`, drop `raw_prompt` and
  the invalid `models` entry, set `cm_stats.input_tokens = NULL`, keep
  `output_tokens`, and emit the outer-host record with zero leaked content.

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

### REQ-0005: BigQuery Table Provisioning (Terraform) and Insert-Only IAM {#req-0005}

BigQuery table setup and IAM MUST keep ownership in the customer's GCP project,
bound query and storage costs, and isolate organizations sharing one table.

- **Pre-provisioned, configurable destination:** The dataset and table (matching
  the schema in [REQ-0002](#req-0002)) MUST be pre-provisioned in the customer's
  GCP project via [Terraform](../terraform/spec.md). The telemetry sink MUST write
  directly to the configured table without separate schema-fetch RPCs and MUST
  NEVER create datasets, create tables, or alter table schemas at runtime.
  Destination GCP project, dataset name, and table name MUST be configurable
  (with deterministic defaults for dataset and table names once telemetry is
  explicitly enabled) so multiple deployments in one GCP project can share a
  single table or write to separate tables.
- **Table layout and protection:** The table MUST configure daily (`DAY`)
  partitioning on `recorded_at`, clustering on
  `(organization, repository, event_type)`, a configurable finite positive
  partition retention TTL (in days), and table deletion protection enabled by
  default; disabling telemetry MUST NOT delete dataset contents or disable the
  BigQuery API project-wide.
- **Outer-host-only trust boundary:** Telemetry MUST emit exclusively from the
  trusted CI workflow job across both `cloud_run` and `local` modes, using
  credentials that MUST NEVER enter the sandbox (requiring a separate
  outer-host identity in `local` mode when telemetry is enabled). The sandbox
  workload identity MUST have zero BigQuery permissions.
- **Resource-scoped insert-only IAM:** The CI workflow identity writing telemetry
  MUST receive row-write access scoped strictly to the target table, plus only
  the minimum table and dataset metadata-read permissions BigQuery requires to
  accept streaming writes, with zero permission to read or export table rows,
  run queries, create datasets or tables, mutate schemas, or delete rows or
  tables. Operator read and query access MUST be provisioned separately.

#### Scenario: Shared multi-org table enforces insert-only CI access and zero sandbox access

- **GIVEN** two organizations writing telemetry to a shared pre-provisioned
  BigQuery table in one GCP project
- **WHEN** a CI workflow identity inserts a valid row, attempts to read or
  export rows, query, mutate schemas, delete rows, or create a table, or a
  sandbox workload attempts any BigQuery API call
- **THEN** the CI workflow row insert MUST succeed, all CI workflow row-read,
  export, query, schema-mutation, delete, and table-creation attempts MUST be
  denied by IAM, and all sandbox BigQuery calls MUST be denied by IAM.

---

### REQ-0006: Additive Schema Evolution (Table & Writer Version Skew) {#req-0006}

Telemetry schema changes and BigQuery writes MUST tolerate asynchronous upgrades
across customer tables and CI workflows.

- **Additive-only schema changes:** Future schema updates (in both Terraform
  table definitions and the runtime record contract) MUST add only `NULLABLE`
  columns (or `NULLABLE` subfields inside `cm_stats`) and MUST NOT rename,
  retype, remove, or tighten existing columns to `REQUIRED`.
- **Forward-compatible writes to older tables:** Writing a record containing
  newly added optional columns (or `cm_stats` subfields) not yet present in an
  older customer table MUST succeed and persist all recognized columns without
  requiring a prior table-schema update.

#### Scenario: Upgraded CI workflow writes to an older customer table

- **GIVEN** a CI workflow emitting a record with a new optional column not yet
  added to a customer's BigQuery table
- **WHEN** the BigQuery sink writes the record
- **THEN** the write MUST succeed and persist all existing V1 columns without
  requiring the customer table schema to be updated first.
