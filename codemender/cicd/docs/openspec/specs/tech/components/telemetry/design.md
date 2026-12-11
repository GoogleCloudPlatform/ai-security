<!--
sdd_spec_id: docs/openspec/specs/tech/components/telemetry/spec.md
sdd_level: COMPONENT
sdd_implements:
  - docs/openspec/specs/tech/systems/codemender-runner/spec.md
  - docs/openspec/specs/tech/systems/security-and-trust-zones/spec.md
sdd_extends: NONE
-->

# Design: BigQuery CI/CD Telemetry

## Context

Platform and security operators running `codemender-runner` across multiple
repositories or organizations in one GCP project need visibility into CI health,
token spend by organization, repository, and pull request, and lightweight run
outcomes. Cloud Billing reports only one combined project total, and
`codemender-runner` sends no telemetry to any Google-hosted service.

This design realizes the [Telemetry Component Specification](spec.md) across the
outer CI workflow layer, the sandbox-to-host transit boundary, and
customer-managed Terraform provisioning:

- Governing ADRs: [ADR-0001](../../../../../adr/ADR-0001.md) (Python workspace
  and optional extras), [ADR-0002](../../../../../adr/ADR-0002.md) (clean
  `stdout`, diagnostics on `stderr`), and
  [ADR-0005](../../../../../adr/ADR-0005.md) (independently installable
  packages keeping outer-host integrations out of the sandbox).
- System boundaries:
  [CodeMender Runner](../../systems/codemender-runner/design.md) and
  [Security and Trust Zones](../../systems/security-and-trust-zones/design.md).
- Component seams: [RepoHost](../repohost/design.md),
  [Launcher](../launcher/design.md), [Worker](../worker/design.md),
  [ArtifactCache](../artifact-cache/design.md),
  [Terraform](../terraform/design.md), and
  [Runner Attribution](../runner-attribution/spec.md).

## Goals / Non-Goals

### Goals

- Keep telemetry strictly opt-in with zero BigQuery SDK dependencies in base
  installs or the sandbox image (`docker/runner.Dockerfile`).
- Enforce outer-host-only telemetry emission across both `cloud_run` and `local`
  execution modes so BigQuery credentials never enter the sandbox.
- Confine Zone 1 writer access to the narrowest resource-scoped predefined
  BigQuery roles on the target table and dataset (zero project-wide BigQuery
  roles, zero `bigquery.jobs.create` query permissions, and zero BigQuery IAM in
  Zone 2), with configurable tables and datasets for multi-org isolation.
- Preserve fail-open CI execution within a bounded per-write timeout budget,
  while still capturing outcomes and usage on crashes, timeouts, and
  cancellations.
- Support staggered upgrades across customer tables, CI workflows, and sandbox
  images through additive-only schema evolution and hermetic schema-drift tests.

### Non-Goals

- Operating a Google-hosted telemetry backend or collecting customer run data
  outside the customer's GCP project.
- Per-finding history, merged-fix tracking, PR-less baseline scan workflows,
  deployment label columns, or additional sink backends such as Pub/Sub (all
  deferred to V2 as additive extensions).
- Coupling run telemetry to `ArtifactStore` (`packages/artifactstore`), which
  persists durable SARIF findings and patches rather than code-free run records.

## Decisions

### Decision 1: Independent `packages/telemetry` Package with Scoped `[bigquery]` Extra

**Implements:** [REQ-0001](spec.md#req-0001), [REQ-0003](spec.md#req-0003), [REQ-0004](spec.md#req-0004)

**Choice**: Place telemetry in a new workspace package `packages/telemetry`
(`codemender-telemetry`, import root `telemetry`):

- Keep base dependencies minimal (`attrs`) and isolate `google-cloud-bigquery`
  behind an optional `[bigquery]` extra.
- Have `packages/repohost` depend on base `codemender-telemetry` (for the
  `TelemetrySink` interface with thread-safe `emit()` and idempotent fail-open
  `close()`, `NoOpTelemetrySink`, `TelemetryRecord`, `CmStats`, and the sink
  factory), with `packages/telemetry/src/telemetry/models.py` paired with
  `terraform/modules/telemetry/schema/task_runs_v1.json` acting as the
  authoritative schema contract in code and enforcing the zero-code allowlist
  and untrusted sandbox input validation in Zone 1 before any sink serializes a
  row.
- Keep `packages/launcher`, `packages/codemender`, and `docker/runner.Dockerfile`
  completely free of `codemender-telemetry` and BigQuery dependencies.
- Install `packages/telemetry[bigquery]` in CI actions only when a telemetry
  destination is configured, and lazily import `BigQueryTelemetrySink` (the
  concrete BigQuery implementation of `TelemetrySink`) in the sink factory only
  when activated, falling back to `NoOpTelemetrySink` with a `stderr` warning if
  the extra is missing, config is invalid, or credentials fail to load.

**Rationale**: This mirrors `packages/artifactstore` under
[ADR-0001](../../../../../adr/ADR-0001.md) and
[ADR-0005](../../../../../adr/ADR-0005.md). Keeping telemetry out of
`packages/launcher` guarantees that BigQuery client code never enters the
sandbox image. Keeping it out of `packages/repohost` preserves
[REQ-0004](spec.md#req-0004)'s independence from repository hosts so future
headless batch or CLI orchestrators can emit telemetry without pulling host
integrations.

**Alternatives considered**:

- *Subpackage inside `packages/repohost` with a `repohost[bigquery]` extra*:
  Couples telemetry models and sinks to repository-host clients, blocking reuse
  by host-less CLI or scheduled audit orchestrators.
- *Reusing `packages/artifactstore` as the telemetry seam*:
  - Disjoint interface and lifecycle: `ArtifactStore` hydrates code-bearing
    SARIF findings across workflows (`get_finding_sarif()`), while telemetry
    appends run records (`emit()`), so the two share zero methods. Typing both
    under one `ArtifactStore` interface gives no code reuse, forces every
    findings backend (GitHub Actions, GitLab, Wiz) and telemetry backend to
    carry unsupported stubs for the other half of the interface, and breaks
    type safety (a caller could pass the telemetry store into `Workflow`'s
    findings slot and only fail at runtime during `@codemender verify`).
  - Opposite privacy and IAM boundary: `ArtifactStore` handles sensitive source
    code and SARIF payloads and requires read access, whereas telemetry must
    stay code-free and strictly scoped to the telemetry table and dataset in
    Zone 1 ([REQ-0003](spec.md#req-0003), [REQ-0006](spec.md#req-0006)).
  - Opposite failure semantics: `ArtifactStore` raises on auth or API errors so
    `verify` fails fast without a missing finding, whereas telemetry must always
    fail open without breaking CI ([REQ-0004](spec.md#req-0004)).

### Decision 2: Direct `tabledata.insertAll` Streaming Writes with Custom Retry Predicate

**Implements:** [REQ-0004](spec.md#req-0004), [REQ-0005](spec.md#req-0005), [REQ-0007](spec.md#req-0007)

**Choice**: Implement `BigQueryTelemetrySink` over BigQuery's
`tabledata.insertAll` REST streaming endpoint using `google-cloud-bigquery`:

- Call the JSON row insert API directly with the configured
  `project.dataset.table` string (skipping any client-side schema lookup).
- Send each event with `ignore_unknown_values=True`, `skip_invalid_rows=False`,
  and `row_ids=[event_id]`.
- Enforce the per-write timeout budget strictly across retries by sizing each
  HTTP attempt to the remaining budget (rather than stacking independent attempt
  and retry deadlines):
  - Retry only transient failures: non-TLS connection/timeout errors, transient
    auth transport errors, HTTP `429`, HTTP `500`/`502`/`503`/`504`, and HTTP
    `403` with reason `rateLimitExceeded`.
  - Fail open immediately (with a `stderr` warning) on permanent failures:
    TLS/SSL errors, auth refresh errors, all other `4xx` responses (including
    `403` IAM, billing, or `quotaExceeded` denials), and HTTP `200 OK`
    responses returning row-level `insertErrors`.

**Rationale**:

- Single round-trip latency: passing the table ID string avoids a separate
  pre-flight `tables.get` RPC, keeping every write to one network hop
  ([REQ-0005](spec.md#req-0005)).
- High concurrency, scalability, and ephemeral CI fit:
  - Lock-free concurrency: append-only writes from many organizations run in
    parallel without table locks and are exempt from BigQuery's 100 req/sec
    per-user core API cap.
  - Stateless CI fit: REST calls suit short-lived CI jobs with no long-lived
    streaming connections to manage.
  - Scale and availability: expected enterprise load (25,000 to 250,000 small
    rows/day, ~3 rows/sec average, 50 to 500 MB/day) sits well inside BigQuery's
    streaming throughput and cost bounds, with rows queryable immediately
    (requires a billing-enabled GCP project).
- Forward-compatible schema evolution: `ignore_unknown_values=True` lets
  upgraded CI workflows send new optional columns to older customer tables
  without requiring a prior Terraform apply ([REQ-0007](spec.md#req-0007)).
- Deduplicating HTTP retries without hiding CI re-runs:
  - Network retry of the same write: passing `row_ids=[event_id]` (BigQuery's
    `insertId`) tells BigQuery to drop duplicate writes for ~1 minute if a timed-out
    HTTP call is retried, avoiding double-counted tokens for one run.
  - Full CI job re-run: re-running a CI job executes CodeMender again and spends
    new tokens, so it generates a new `event_id` and writes a second row.
  - Quota headroom: sending `insertId` lowers BigQuery's streaming rate ceiling
    compared to omitting it, but ~3 rows/sec average leaves orders of magnitude
    of headroom.
- Separating throttling from permanent failures: BigQuery surfaces streaming
  rate limits as HTTP `403 rateLimitExceeded` and row rejections inside HTTP
  `200 OK` `insertErrors`, so inspecting both the error reason and the returned
  error list retries transient throttling without wasting timeout budget on
  permanent denials or silently dropping rejected rows.

**Alternatives considered**:

- *BigQuery Storage Write API (gRPC, `google-cloud-bigquerystorage`)*: Offers
  lower per-GB ingestion pricing and exact-once streams, but targets long-lived
  gRPC connections (discouraged for short-lived ephemeral CI jobs due to
  connection and stream-creation quotas). In Python it also adds heavy gRPC
  dependencies, requires protobuf or Apache Arrow serialization that rejects
  unknown columns on older tables, and yields negligible savings (<$1/month) at
  50 to 500 MB/day.
- *Pub/Sub topic with a BigQuery subscription*: Provides a built-in publish-only
  IAM role and central dead-lettering, but requires customers to provision and
  manage extra GCP services for V1. Keeping direct BigQuery writes behind
  `TelemetrySink` leaves Pub/Sub as a clean additive V2 sink option.

### Decision 3: Deterministic Defaults for Naming, Retention, and Timeout Budget

**Implements:** [REQ-0004](spec.md#req-0004), [REQ-0005](spec.md#req-0005)

**Choice**: When telemetry is explicitly enabled, apply these configurable
defaults:

| Setting | Default | Rationale |
| :--- | :--- | :--- |
| Dataset name | `codemender_telemetry` | Avoids collisions with generic datasets in shared GCP projects; configurable for multi-deployment isolation. |
| Table name | `task_runs` | Matches the one-row-per-task grain and leaves room for V2 sibling tables. |
| Partition retention TTL | `365` days | Covers a full annual review cycle while bounding storage (~182 GB/year at 500 MB/day). |
| Per-write timeout budget | `10.0` seconds | Fits WIF token refresh plus one transient retry comfortably while capping worst-case CI delay. |

**Rationale**: Operators who want zero naming decisions get predictable
defaults, while multi-deployment projects can override dataset or table names to
separate staging and production or share one central table. A 10-second write
budget tolerates cold TLS setup and one transient retry without turning a
BigQuery outage into a noticeable CI slowdown across parallel `fix` tasks.

**Alternatives considered**:

- *5-second per-write timeout budget*: Too tight when a cold WIF token exchange
  and a single transient `503` retry occur in the same call, increasing
  avoidable drops.
- *90-day default retention TTL*: Cuts annual YoY ROI and token-spend trend
  queries short for security teams that report quarterly across a fiscal year;
  operators with stricter retention policies can lower the Terraform variable.

### Decision 4: Independent Terraform Telemetry Module and Resource-Scoped Predefined BigQuery IAM

**Implements:** [REQ-0002](spec.md#req-0002), [REQ-0005](spec.md#req-0005), [REQ-0006](spec.md#req-0006), [REQ-0007](spec.md#req-0007)

**Choice**: Provision BigQuery telemetry in an independent child module
`terraform/modules/telemetry/` invoked from root `terraform/main.tf` only when
`telemetry_enabled = true` (never nested inside `terraform/modules/gcp/`), using
resource-scoped predefined BigQuery IAM roles:

| Resource | Module | Configuration & Guardrails |
| :--- | :--- | :--- |
| BigQuery API (`bigquery.googleapis.com`) | `terraform/modules/telemetry/` | Enabled when `telemetry_enabled = true`; `disable_on_destroy = false`. |
| Dataset (`google_bigquery_dataset`) | `terraform/modules/telemetry/` | `delete_contents_on_destroy = false`; omit inline `access` blocks. |
| Table (`google_bigquery_table`) | `terraform/modules/telemetry/` | Partitioned (`DAY(recorded_at)`) and clustered (`organization, repository, event_type`) from `schema/task_runs_v1.json`; `deletion_protection = true` (Terraform client-side teardown guard). |
| Table IAM (`google_bigquery_table_iam_member`) | `terraform/modules/telemetry/` | Predefined `roles/bigquery.dataEditor` bound strictly to the target `task_runs` table (zero `bigquery.jobs.create`, zero access to other tables or datasets). |
| Dataset metadata IAM (`google_bigquery_dataset_access`) | `terraform/modules/telemetry/` | Predefined `roles/bigquery.metadataViewer` bound on the telemetry dataset for `bigquery.datasets.get` (zero row reads on sibling tables; avoids conflicts with inline `access` blocks or authorized views on pre-existing datasets). |
| Org-wide outputs | `terraform/outputs.tf` | Exports destination values (and `LocalTelemetrySa` email in `local` mode). |
| GitHub CI bootstrap | `terraform/modules/github/` | Bootstraps destination variables and `LocalTelemetrySa` secret when enabled. |

- Schema source of truth in code: `terraform/modules/telemetry/schema/task_runs_v1.json`
  (standard BigQuery JSON schema with per-column `description` strings, loaded
  via `file("${path.module}/schema/task_runs_v1.json")`) and
  `packages/telemetry/src/telemetry/models.py` (`TelemetryRecord` and `CmStats`)
  own the V1 schema instead of `spec.md`. Both carry `# Governing:` anchors
  pointing back to `REQ-0002` (on the Terraform file loading the JSON schema and
  in Python). A co-located `pytest` test in `packages/telemetry` loads
  `schema/task_runs_v1.json` directly during `make test-package` and asserts
  1-to-1 field parity, `REQUIRED` invariants, and BigQuery types offline (zero
  GCP credentials; excluded from built wheels). Once these files land in the
  implementation PR, `design.md` and operator guides link directly to them via
  relative Markdown links.
- Downward IAM inheritance: GCP IAM inherits strictly downward
  (`project -> dataset -> table`), and BigQuery's documented `tabledata.insertAll`
  contract requires `bigquery.tables.updateData` and `bigquery.tables.get` on
  the table plus `bigquery.datasets.get` on the dataset. Binding
  `roles/bigquery.dataEditor` on the table and `roles/bigquery.metadataViewer`
  on the dataset via `google_bigquery_dataset_access` satisfies all three
  permissions without granting write or row-read access to sibling tables.

**Rationale**:

- Local-mode distribution compatibility: keeping `terraform/modules/telemetry/`
  outside `terraform/modules/gcp/` prevents local-mode packaging (which strips
  Cloud Run GCP assets per [Terraform Design](../terraform/design.md#decision-2))
  from removing BigQuery telemetry.
- Narrowest predefined roles over custom roles: `roles/bigquery.dataEditor` is
  the smallest predefined BigQuery role that grants `bigquery.tables.updateData`
  and `bigquery.tables.get`, and pairing a single-table binding with
  dataset-level `roles/bigquery.metadataViewer` avoids custom-role maintenance,
  removes the project-level `roles/iam.roleAdmin` prerequisite during
  `terraform apply`, and eliminates GCP's 37-to-44-day post-delete custom role
  ID lock (after the 7-day undelete window). Because telemetry credentials stay
  strictly in deterministic, trusted Zone 1 (zero BigQuery IAM in Zone 2), the
  narrower table-level REST surface of custom roles does not justify their
  operational overhead. Multi-org deployments that want stronger isolation can
  configure separate tables per org (isolating row data) or separate datasets
  per org (isolating both row data and table/schema metadata).
- Safe Terraform teardown: `disable_on_destroy = false`,
  `delete_contents_on_destroy = false`, and `deletion_protection = true` ensure
  disabling telemetry in Terraform never turns off BigQuery project-wide or
  silently drops historical data during `terraform apply` or `terraform destroy`
  (noting that `deletion_protection = true` is a Terraform client-side guard,
  not a BigQuery server-side API lock).

**Alternatives considered**:

- *Custom insert-only BigQuery IAM roles (`bigquery.tables.updateData` + `bigquery.tables.get` on the table, `bigquery.datasets.get` on the dataset)*:
  Would remove REST row reads (`tabledata.list`), schema updates
  (`tables.patch`), and table deletion (`tables.delete`) on the target table,
  but requires `roles/iam.roleAdmin` to provision, adds custom role lifecycle
  overhead across customer projects, and introduces GCP's 37-to-44-day role-ID
  lock after permanent deletion (beyond the 7-day undelete window). Because
  Zone 1 runs trusted deterministic CI code without an agent, predefined
  resource-scoped roles are the default; operators requiring hard write-only
  enforcement on a single shared table can bind customer-managed custom roles
  externally or isolate organizations into separate tables or datasets.
- *Binding `roles/bigquery.dataEditor` at the dataset or project level*:
  Unnecessarily exposes unrelated tables or datasets in the project instead of
  confining data writes to the single telemetry table ([REQ-0006](spec.md#req-0006)).

### Decision 5: Dual-Mode Zone 1 Credential Isolation (`cloud_run` vs. `local` Dual-WIF)

**Implements:** [REQ-0006](spec.md#req-0006)

**Choice**: Keep BigQuery credentials strictly on the trusted outer CI host
(Zone 1) across both execution modes so no sandbox workload (Zone 2) ever holds
BigQuery IAM or credentials:

| Layer | `cloud_run` Mode | `local` Mode |
| :--- | :--- | :--- |
| Zone 1 Telemetry SA | `CoordinatorSa` (existing WIF SA) | New `LocalTelemetrySa` (`codemender-telemetry-sa`) |
| Zone 2 Sandbox SA (zero BQ IAM) | `WorkerSa` (attached to Cloud Run Job) | `LocalWifSa` (mounted to Docker `/creds/adc.json`) |
| WIF pool authorization | Already bound in `terraform/modules/wif/` | `modules/wif/` exports pool name; `modules/telemetry/` binds `LocalTelemetrySa` |
| GitHub Action WIF auth | Single existing WIF step | Adds second WIF step (`export_environment_variables: false`) -> `CODEMENDER_TELEMETRY_CREDENTIALS_PATH` |
| `BigQueryTelemetrySink` auth (`cm-github`) | Uses default WIF ADC on outer CI host | Loads `LocalTelemetrySa` file with explicit BigQuery write scopes and project ID |
| Action package install | Installs `packages/telemetry[bigquery]` when enabled | Installs `packages/telemetry[bigquery]` when enabled |

**Rationale**:

- Trust-zone parity across modes: `cloud_run` already separates `CoordinatorSa`
  from `WorkerSa`; splitting `LocalTelemetrySa` from `LocalWifSa` gives `local`
  mode the same
  [Security and Trust Zones](../../systems/security-and-trust-zones/spec.md#req-0001)
  guarantee by keeping BigQuery credentials completely out of `/creds/`.
- Preventing credential overwrite in CI: disabling environment-variable export
  on the second WIF step keeps the default GCP credentials pointed strictly at
  `LocalWifSa` for Vertex AI and prevents later workflow steps from inheriting
  `LocalTelemetrySa`.

**Alternatives considered**:

- *Granting BigQuery IAM directly to `LocalWifSa`*: Leaks BigQuery write
  credentials into the untrusted Docker sandbox via `/creds/adc.json`, violating
  [REQ-0006](spec.md#req-0006) and
  [Security and Trust Zones](../../systems/security-and-trust-zones/spec.md#req-0001).

### Decision 6: Additive Sandbox Usage Handoff, `NO_FIX` Discriminator, and Failure Receipt Preservation

**Implements:** [REQ-0002](spec.md#req-0002), [REQ-0003](spec.md#req-0003), [REQ-0004](spec.md#req-0004)

**Choice**: Extend the existing `ArtifactCache`, `codemender`, `Worker`,
`Launcher`, and `RepoHost` seams additively without importing `telemetry` into
`launcher` or `codemender`:

| Component | Zone | Additive Seam Changes |
| :--- | :--- | :--- |
| `ArtifactCache` | Transit | Ignore unknown JSON keys on read; add optional `cm_version`, `cm_stats`, and `error_code` to `ExecutionReceipt`. |
| `codemender` runner | Zone 2 | Return a structured error discriminator alongside exit codes so clean `NO_FIX` separates from Layer 1 timeouts and crashes. |
| `Worker` (`cm-worker`) | Zone 2 | Capture `cm --version` and `cm stats --json` (best-effort on failure/preemption); set `error_code` on all failures and timeouts (leaving `error_code = None` on `SUCCESS` and clean `NO_FIX`). |
| `Launcher` | Zone 1 | Expose `execution_mode` and `sandbox_execution_id` (Cloud Run execution name or Docker container name) on outcomes and all post-dispatch `LauncherError`s; recover post-stop receipts on cancel. |
| `RepoHost` & `Workflow` | Zone 1 | Expose host/org/CI metadata (retaining `ChangeContext` in `verify`); gate `NO_FIX` on `error_code is None`; emit once per task via thread-safe `TelemetrySink` (default No-Op) without PR warnings. |

End-to-end storage and transit back to Zone 1:

- **Inside Zone 2 (`cm-worker`):**
  - Retains the `cm --version` string it already checks on startup.
  - Runs `cm stats --json` in memory after `dispatch()` completes (best-effort on
    failures and preemption, normalizing single-`model` and multi-`models` output).
  - Attaches `cm_version`, `cm_stats`, and `error_code` as optional fields on
    `ExecutionReceipt`.
- **Transit storage (`ArtifactCache`):**
  - Writes `ExecutionReceipt` via existing `cache.put_receipt(task_id, receipt)`
    to `tasks/<task_id>/output/receipt.json` with no separate cache file.
  - Stored in the bind-mounted `file://` cache directory in `local` mode or the
    `gs://` transit bucket in `cloud_run` mode.
- **Back to Zone 1 (`Launcher` -> `Workflow` -> `TelemetrySink`):**
  - After the container or Cloud Run Job exits (or stops on timeout/cancel),
    `Launcher` fetches `tasks/<task_id>/output/receipt.json` via
    `cache.get_receipt(task_id)` (or synthesizes a fallback receipt with
    `cm_stats = None` if the sandbox dies before writing one).
  - `Launcher` surfaces those fields on `FindOutcome`/`FixOutcome`/`VerifyOutcome`
    and post-dispatch `LauncherError`s.
  - `Workflow` merges them with Zone 1 org, repo, PR, and CI metadata and passes
    the record to `packages/telemetry` for untrusted-input validation and
    BigQuery emission.

Teardown and rollout ordering:

- Local Docker timeout teardown: `LocalDockerLauncher` uses graceful container
  stop before forced kill on Layer 2 timeouts so `Worker` can flush `cm_stats`
  (degrading to `cm_stats = NULL` if killed before flushing).
- One-time rollout order: existing deployed CI workflows currently use strict
  `ExecutionReceipt` JSON parsing, so lenient deserialization must ship to outer
  CI workflows before releasing a sandbox image that writes the new receipt
  fields (see Deployment & Rollback).

**Rationale**:

- Strict layer ownership: every package stays within its boundary from
  [CodeMender Runner](../../systems/codemender-runner/design.md) (`codemender`
  and `Worker` report engine usage and exit semantics, `Launcher` reports
  execution metadata without knowing about PRs or BigQuery, and `Workflow` adds
  org/repo/PR context before emitting through `TelemetrySink`).
- Atomic usage transit: co-locating `cm_stats` on `ExecutionReceipt` avoids an
  extra `ArtifactCache` round-trip per task and keeps stats atomic with the
  receipt commit.

**Alternatives considered**:

- *Separate `usage.json` task artifact key in `ArtifactCache`*: Adds an extra
  storage write and read per task and a partial-failure edge case where
  `receipt.json` exists without `usage.json`, when `cm_stats` is only a few
  hundred bytes of structured scalars.

## Architecture

The diagram below shows how component boundaries, credentials, and IAM separate
across `cloud_run` and `local` execution modes so BigQuery credentials stay
strictly in Zone 1 and never enter Zone 2 sandboxes.

```mermaid
flowchart TB
    subgraph Z1["Zone 1: Trusted Outer CI Host"]
        WF["Workflow (packages/repohost)<br/>Adds org, repo, PR context"]
        TS["Telemetry Models & Sink (packages/telemetry)<br/>Allowlist + sandbox validation + fail-open"]
        L["Launcher (packages/launcher)<br/>CloudRunLauncher | LocalDockerLauncher"]
        Z1_IAM["Zone 1 Telemetry Identity (table dataEditor + dataset metadataViewer)<br/>cloud_run: CoordinatorSa (default WIF login)<br/>local: LocalTelemetrySa (separate WIF creds file, outer host only)"]

        WF -->|"emit(TelemetryRecord)"| TS
        WF -->|"find / fix / verify"| L
        TS --> Z1_IAM
    end

    subgraph Z2["Zone 2: Untrusted Sandbox (Cloud Run Job or Local Docker)"]
        W["cm-worker -> cm<br/>(shared runner image; zero telemetry pkg or BQ creds)"]
        Z2_IAM["Zone 2 Sandbox Identity (zero BQ IAM)<br/>cloud_run: WorkerSa (Cloud Run attached: Vertex AI + GCS)<br/>local: LocalWifSa (mounted /creds/adc.json: Vertex AI only)"]

        W --> Z2_IAM
    end

    subgraph GCP["Customer GCP Project"]
        BQ["BigQuery Table (task_runs)<br/>DAY(recorded_at), CLUSTER(organization, repository, event_type)<br/>deletion_protection=true, TTL=365d"]
        MON["Cloud Monitoring, STREAMING_TIMELINE & Billing<br/>Write-error alerts + Run/Vertex reconciliation"]
        VERTEX["Vertex AI"]
    end

    L <-->|"ArtifactCache (file:// or gs://)<br/>receipt.json (cm_version, cm_stats, error_code)"| W
    Z1_IAM -->|"tabledata.insertAll<br/>(ignore_unknown_values=true)"| BQ
    Z2_IAM -->|"LLM calls"| VERTEX
    BQ -.->|"Reconcile rows & tokens"| MON
```

## Risks / Trade-offs

- **Silent telemetry drops across large multi-org fleets** -> Because writes
  fail open, a mistyped table name or broken IAM in one organization keeps PR
  builds green while silently dropping telemetry. Rather than posting warnings
  on developer PRs or running a separate heartbeat service, mitigated by
  structured `stderr` warnings (naming table, `run_id`, `event_id`, and status)
  plus two zero-infra GCP checks:
  - Write-error detection: alert in Cloud Monitoring on non-2xx BigQuery
    streaming responses (`serviceruntime.googleapis.com/api/request_count` for
    `TableDataService.InsertAll`, project-scoped) and query
    `INFORMATION_SCHEMA.STREAMING_TIMELINE_BY_PROJECT` for table-scoped auth,
    missing-table, and row-level schema errors (`TableDataService.InsertAll` is
    exempt from Cloud Audit Logs).
  - Totals reconciliation: compare BigQuery row and token totals against GCP's
    own counts (Cloud Run Job `completed_execution_count` in `cloud_run` mode,
    and Vertex AI `token_count` or Cloud Billing export across both modes) to
    spot misconfigured organizations.
- **Broader table permissions under predefined `roles/bigquery.dataEditor` and
  dataset metadata visibility under `roles/bigquery.metadataViewer`** ->
  Table-level `roles/bigquery.dataEditor` grants zero `bigquery.jobs.create` and
  zero access to other tables or datasets, but still allows REST row reads
  (`tabledata.list`), schema/metadata updates (`tables.patch`), and table
  deletion (`tables.delete`) on that single table (`deletion_protection = true`
  is a Terraform client-side guard only and does not block API deletion).
  Dataset-level `roles/bigquery.metadataViewer` grants zero row reads on sibling
  tables, but allows listing and inspecting sibling table names and schemas in
  the same dataset. Mitigated by confining telemetry credentials strictly to
  deterministic, trusted Zone 1 (zero BigQuery IAM in Zone 2), relying on
  BigQuery Time Travel for API deletion recovery, and supporting separate tables
  (row isolation) or separate datasets (row and metadata isolation) per
  organization.
- **Bounded sequential CI delay during a full BigQuery outage** -> Because
  `Workflow` emits synchronously on the orchestrator thread as each task
  finishes, a total BigQuery outage adds up to the `10.0s` per-write timeout
  budget per task. Mitigated by keeping the timeout budget configurable and
  failing open immediately on permanent `4xx` errors so non-outage misconfigs
  add negligible latency.

## Deployment & Rollback

### Rollout

1. **Release outer orchestrator before the new sandbox image:** Ship lenient
   `ExecutionReceipt` parsing (telemetry off by default) before publishing a
   worker image that writes new receipt fields, so older workflows do not fail
   on unknown keys.
2. **Provision BigQuery before enabling CI writes:** Operators run
   `terraform apply` with `telemetry_enabled = true` to create the dataset,
   table, resource-scoped BigQuery IAM, and (`local` mode) `LocalTelemetrySa`.
3. **Enable CI emission and verify:** Configure the telemetry destination in CI
   and confirm rows land in BigQuery with zero `stderr` warnings.
4. **Turn on GCP monitoring:** Configure the write-error alerts and
   reconciliation checks listed in `Risks / Trade-offs`.

### Rollback

- **Disable runtime emission immediately:** Clear or unset the CI telemetry
  destination variable in repository or organization settings. Workflows revert
  to `NoOpTelemetrySink` immediately without touching Terraform or existing
  BigQuery data.
- **Reverse release order if reverting images/workflows:** If rolling back a
  release, revert the sandbox image before reverting outer CI workflows to a
  pre-lenient version, so older strict `ExecutionReceipt` parsers never read
  unrecognized keys from a newer worker image.
- **Preserve historical data and APIs on teardown:** Because the table sets
  `deletion_protection = true`, the dataset sets `delete_contents_on_destroy = false`,
  and `bigquery.googleapis.com` sets `disable_on_destroy = false`, setting
  `telemetry_enabled = false` in Terraform will not silently drop historical
  data or disable BigQuery project-wide during `terraform apply` or
  `terraform destroy` until an operator explicitly lifts Terraform deletion
  protection.

## Open Questions

- None.
