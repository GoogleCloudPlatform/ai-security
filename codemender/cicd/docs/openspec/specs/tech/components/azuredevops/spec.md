<!--
sdd_spec_id: docs/openspec/specs/tech/components/azuredevops/spec.md
sdd_level: COMPONENT
sdd_implements:
  - docs/openspec/specs/tech/systems/codemender-runner/spec.md
  - docs/openspec/specs/tech/systems/security-and-trust-zones/spec.md
sdd_extends: docs/openspec/specs/tech/components/repohost/spec.md
-->

# Azure DevOps Component Specification: Cloud Run PR Scanning, Remediation & Azure Repos Integration

**Implements Spec:** [CodeMender Runner](../../systems/codemender-runner/spec.md), [Security and Trust Zones](../../systems/security-and-trust-zones/spec.md)

**Extends Spec:** [RepoHost Component Specification](../repohost/spec.md)

**Governing Journeys:**

- **Pull Request Author & Reviewer (`pr-author`, `pr-reviewer`)**: As an Azure Repos developer ([User Journeys](../../../index.md#user-journeys)), I want pull requests scanned automatically, with findings and suggestions posted to a single summary thread and SARIF published to Azure Pipelines, without managing static Google Cloud keys.
- **CI & Security Operator (`ci-operator`)**: As a platform operator, I require untrusted repository code to run only in Cloud Run Jobs, with Azure DevOps and OIDC credentials kept off worker containers.

## Overview

`templates/azure-pipelines-codemender.yml` adds pull request scanning and remediation (`cm-azuredevops find`) to Azure Pipelines using shared Cloud Run and GCS transit resources ([Terraform REQ-0004](../terraform/spec.md#req-0004), [Terraform (Azure DevOps)](../terraform-azuredevops/spec.md)). On-demand verification, inbound comment-webhook dispatching, and scheduled deep-scan campaigns are out of scope for this revision.

This specification inherits unchanged contracts from [Find-Diff](../find-diff/spec.md), [Fix](../fix/spec.md), [Timeouts](../timeouts/spec.md), [Runner Attribution](../runner-attribution/spec.md), [Launcher](../launcher/spec.md), [RepoHost](../repohost/spec.md), and [ADR-0002](../../../../../adr/ADR-0002.md)–[ADR-0005](../../../../../adr/ADR-0005.md), and defines only the behavior specific to Azure DevOps.

## Requirements

### REQ-0001: Pipeline Configuration & Platform Mapping {#req-0001}

`cm-azuredevops` MUST validate all configuration and runtime variables in a single pass before any network or API call, exiting `1` naming every missing or invalid variable. It MUST parse booleans case-insensitively (Azure Pipelines expands boolean template parameters to `True`/`False`) and reject `CODEMENDER_BACKEND` and any `CODEMENDER_SANDBOX_*` variable fail-closed.

| Variable(s) | Requirement / Default | Contract |
| :--- | :--- | :--- |
| `GCP_PROJECT_ID`, `GCP_WIF_PROVIDER`, `GCP_SERVICE_ACCOUNT`, `CODEMENDER_GCS_TRANSIT_BUCKET`, `CODEMENDER_CLOUD_RUN_JOB_NAME`, `CODEMENDER_GCP_REGION` | Required (no defaults) | `GCP_WIF_PROVIDER` uses the numeric project-number resource name; bucket and job names are bare identifiers; `'global'` is invalid for region. |
| `ADO_SERVICE_CONNECTION_ID`, `SYSTEM_ACCESSTOKEN`, `SYSTEM_OIDCREQUESTURI`, `SYSTEM_COLLECTIONURI`, `SYSTEM_TEAMPROJECTID`, `BUILD_REPOSITORY_ID`, `BUILD_BUILDID`, `SYSTEM_PULLREQUEST_PULLREQUESTID` | Required runtime | Service connection, project, and repository IDs must be valid UUIDs; `SYSTEM_ACCESSTOKEN` is always required for OIDC minting. |
| `SYSTEM_PULLREQUEST_SOURCECOMMITID`, `SYSTEM_PULLREQUEST_ISFORK`, `AGENT_TEMPDIRECTORY` | Optional runtime | Preferred PR head SHA (falls back to `HEAD^2`), local fork indicator, and default parent directory for staged outputs. |
| `CODEMENDER_ADO_TOKEN` | Optional (`''`) | Overrides Azure DevOps Git, Repos, and Builds REST calls only; MUST NOT be used for OIDC token minting. |
| `CODEMENDER_GATE_MODE`, `CODEMENDER_FAIL_ON_FINDINGS` | `'pr_status'`, `'true'` | Gate mode accepts `'pr_status'` or `'exit_code'` (`'both'` MUST be rejected); see `REQ-0007`. |
| `CODEMENDER_FIX_ENABLED`, `CODEMENDER_MAX_WORKERS`, `CODEMENDER_DIFF_WORKERS`, `CODEMENDER_LOG_LEVEL` | `'true'`, `'4'`, `'8'`, `'info'` | `CODEMENDER_MAX_WORKERS >= 1`; `CODEMENDER_DIFF_WORKERS` in `1..16`. |
| `CODEMENDER_PROTECTED_PATHS` | `''` | Comma-separated repo-relative paths or wildcard globs, trimmed, normalized to POSIX slashes with leading `./`/`/` and trailing `/` stripped, matched case-insensitively. NUL bytes and `..` segments MUST be rejected. Entries with glob metacharacters (`*`, `?`, `[`) match by glob; plain paths match an exact file or directory prefix. |
| `CODEMENDER_OUT_DIR`, `CODEMENDER_SARIF_DIR` | `$(Agent.TempDirectory)/codemender-out`, `$(Agent.TempDirectory)/codemender-sarif` | Output staging directory and sibling isolated single-file SARIF directory. |
| `CM_TEAM_ID` | Unset | Optional customer team identifier (`""` opts out; governed by [Runner Attribution](../runner-attribution/spec.md)). |
| `HTTPS_PROXY`, `NO_PROXY`, `REQUESTS_CA_BUNDLE`, `AGENT_CAINFO` | Unset | Proxy and custom CA settings for outbound Azure DevOps REST and OIDC/STS HTTP requests (`REQ-0006`). |

#### Scenario: Failing closed on invalid or missing configuration before network calls

- **GIVEN** `GCP_PROJECT_ID` is unset, `CODEMENDER_GCP_REGION="global"`, and `CODEMENDER_BACKEND="local"`
- **WHEN** `cm-azuredevops find` starts
- **THEN** it MUST exit `1` before any Azure DevOps or Google Cloud request, naming every missing or invalid variable.

### REQ-0002: Cloud Run-Only Sandbox Execution {#req-0002}

Azure Pipelines runs MUST execute scanning and fix generation exclusively on Google Cloud Run Jobs via [Launcher](../launcher/spec.md), with no local container or sandbox mode ([design Decision 1](design.md#decision-1)).

### REQ-0003: Cloud Run Execution & Override Hardening {#req-0003}

Implementing [Launcher REQ-0009](../launcher/spec.md#req-0009) and [Runner Attribution REQ-0002](../runner-attribution/spec.md#req-0002): Cloud Run execution overrides MUST pass only the worker cache/task arguments and variables defined by [Launcher REQ-0009](../launcher/spec.md#req-0009) plus the optional validated `CM_TEAM_ID` override (`""` opts out). No other host environment variables, Azure DevOps tokens, OIDC JWTs, or host authentication variables may be forwarded. All task I/O MUST remain under the scan's GCS prefix (`REQ-0008`), and active Cloud Run executions MUST be cancelled on task timeout or `SIGTERM`/`SIGINT`.

#### Scenario: Hardened overrides and cancellation on `SIGTERM`

- **GIVEN** valid Cloud Run configuration, `CM_TEAM_ID="sec-team"`, and host `SYSTEM_ACCESSTOKEN`
- **WHEN** `cm-azuredevops find` dispatches a Cloud Run task and receives `SIGTERM`
- **THEN** the execution override MUST contain only worker cache/task selectors and `CM_TEAM_ID="sec-team"` with zero host tokens, and the active Cloud Run execution MUST be cancelled.

### REQ-0004: CLI Subcommand & Stream Contract {#req-0004}

`cm-azuredevops` MUST provide the `find` subcommand to execute PR differential scanning and optional parallel fix generation. Human diagnostics MUST write to `stderr`, and only Azure Pipelines logging commands (`##vso[...]`) MAY write to `stdout`.

### REQ-0005: On-Demand Keyless WIF Impersonation {#req-0005}

Implementing [Security and Trust Zones REQ-0004](../../systems/security-and-trust-zones/spec.md#req-0004): `cm-azuredevops` MUST authenticate to Google Cloud via keyless Workload Identity Federation impersonating `GCP_SERVICE_ACCOUNT`, minting Entra-issuer OIDC assertions on demand in memory from `SYSTEM_OIDCREQUESTURI` using `SYSTEM_ACCESSTOKEN` without requiring the `az` CLI.

`cm-azuredevops` MUST refresh Google Cloud access tokens automatically across runs exceeding 60 minutes without writing raw OIDC JWTs or temporary credential files to disk. It MUST ignore any pre-existing `GOOGLE_APPLICATION_CREDENTIALS` (logging a warning), never fall back to VM or GCE metadata, never log tokens or JWTs, and exit `1` before Cloud Run dispatch if token acquisition fails.

#### Scenario: Rejecting ambient credentials when OIDC minting fails

- **GIVEN** `GOOGLE_APPLICATION_CREDENTIALS` points to an existing key file and the OIDC token endpoint fails
- **WHEN** `cm-azuredevops find` runs
- **THEN** it MUST exit `1` without using the ambient key or starting Cloud Run, write zero credential files to disk, and scrub `SYSTEM_ACCESSTOKEN` and JWTs from logs.

### REQ-0006: Synthetic Merge-Commit Checkout, Path Hygiene & Custom CA {#req-0006}

1. **Fork and workspace hygiene:** Before WIF exchange or Cloud Run dispatch, `cm-azuredevops find` MUST reject cross-repo fork PRs (`SYSTEM_PULLREQUEST_ISFORK` locally and PR `forkSource` remotely) and reject symlinked checkout roots, symlinked `.git` entries, `.git` worktree pointers, submodules, or partial clones (inheriting [Launcher REQ-0002](../launcher/spec.md#req-0002) and [Security and Trust Zones REQ-0003](../../systems/security-and-trust-zones/spec.md#req-0003)).
1. **Merge-commit detach and diff range:** Capture merge parents (`HEAD^1` as target commit and `HEAD^2` as source commit) when Azure Pipelines checks out a synthetic `refs/pull/<id>/merge` commit before detaching `HEAD`, so local merge-base fallback works without `origin/<target_branch>` (never `HEAD~1`). Resolve `head_sha` from the build's checked-out PR source commit (`SYSTEM_PULLREQUEST_SOURCECOMMITID`, falling back to `HEAD^2`), match the latest PR iteration whose `sourceRefCommit` matches `head_sha` and (when `HEAD^1` is captured) whose `targetRefCommit` matches `HEAD^1` so PR retargeting picks the updated merge base without racing concurrent pushes, and resolve `base_sha` from that iteration's `commonRefCommit` (falling back to local `git merge-base`). Verify local presence of `head_sha`, `base_sha`, and their common ancestor (exiting `1` advising `fetchDepth: 0` if shallow), then detach `HEAD` at `head_sha` with Git hooks disabled before snapshot bundling.
1. **Transport, path normalization, and protected paths:** Honor `HTTPS_PROXY`, `NO_PROXY`, `REQUESTS_CA_BUNDLE`, and `AGENT_CAINFO` on outbound Azure DevOps REST and OIDC/STS HTTPS requests. Strip Azure Pipelines workspace prefixes (`/__w/<n>/s/` and `/home/vsts/work/<n>/s/`) without dropping repository subdirectories. Downgrade any remediation patch touching `.azuredevops/`, `.azure-pipelines/`, `azure-pipelines.yml`, `azure-pipelines.yaml`, `azure-pipelines-*.y(a)ml` (case-insensitively, at repo root or in subdirectories), or any `CODEMENDER_PROTECTED_PATHS` entry from Tier 1 inline suggestions to Tier 2 patches ([Security and Trust Zones REQ-0007](../../systems/security-and-trust-zones/spec.md#req-0007)).

#### Scenario: Detaching a synthetic merge commit and handling PR retargeting without running hooks

- **GIVEN** a synthetic `refs/pull/42/merge` checkout with an executable `.git/hooks/post-checkout`, `head_sha != HEAD`, no `origin/<target_branch>`, two PR iterations sharing `sourceRefCommit` across different target commits, and a reported path `/__w/1/s/src/app.py`
- **WHEN** `cm-azuredevops find` prepares the repository snapshot
- **THEN** it MUST match the iteration matching both `sourceRefCommit` and `targetRefCommit`, detach `HEAD` at `head_sha` without executing hooks, and normalize the path to `src/app.py`
- **AND** a cross-repo fork PR MUST fail closed with exit code `1` before WIF exchange.

### REQ-0007: Auth Fail-Fast, Gating, CI Outputs & Sticky PR Summary {#req-0007}

1. **Fail-fast auth and artifact staging:** Before opening the GCS transit cache or dispatching Cloud Run, `cm-azuredevops find` MUST validate the Azure DevOps REST credential and resolve the caller's user ID via `connectionData`, treating HTTP `401`, `403`, `203` (HTML sign-in page), and unexpected `3xx` redirects as auth failures and exiting `1`. Skip artifact export if scanning fails before dispatch; otherwise stage `report.sarif`, `report.md`, per-finding SARIF, and non-empty `.diff` patches best-effort under `CODEMENDER_OUT_DIR`, plus a single `report.sarif` in sibling `CODEMENDER_SARIF_DIR` (logging staging errors as warnings without changing the exit code).
1. **Exit codes and security gating:** Exit `1` if scanning fails or yields no valid SARIF report (non-empty `runs`), without posting or updating the summary thread on scan failure. Individual fix or PR comment failures MUST NOT change the exit code. Following [ADR-0004](../../../../../adr/ADR-0004.md) and [RepoHost REQ-0005](../repohost/spec.md#req-0005):
   - `CODEMENDER_GATE_MODE='pr_status'` with `CODEMENDER_FAIL_ON_FINDINGS='true'` (default): publish PR status under context genre `codemender` and name `security-gate` scoped to the scanned PR `iterationId` (`pending` → `succeeded`, `failed`, or `error`; description `<= 140` chars; linking to build results) and exit `0` on findings (exit `1` only on error or cancellation).
   - `CODEMENDER_GATE_MODE='exit_code'` with `CODEMENDER_FAIL_ON_FINDINGS='true'`: MUST NOT publish or update `codemender/security-gate`, and MUST exit `1` when findings remain.
   - `CODEMENDER_FAIL_ON_FINDINGS='false'`: MUST NOT publish or update `codemender/security-gate`, and MUST exit `0` on completed scans even when findings remain (execution failures, timeouts, and cancellations MUST still exit `1`).
1. **Sticky summary and VSO outputs:** Update `<!-- codemender-summary -->` only on a top-level thread authored by the caller's user ID; neutralize `@` mentions and `/` commands outside code fences; truncate at 140,000 characters on a line boundary with open fences and `<details>` closed. Emit CI outputs via VSO-escaped `##vso[task.setvariable ...]` (`%` → `%AZP25`, `\r` → `%0D`, `\n` → `%0A`) and `ci-outputs.json`, neutralizing leading `##` directives on untrusted output. Before emitting `##vso[build.addbuildtag]` (`codemender-pr-<pr_id>`, `codemender-sha-<head_sha>`), validate `pr_id` as a positive integer and `head_sha` as strict 40-character hex.

#### Scenario: Failing fast on HTTP `203`

- **GIVEN** an expired Azure DevOps token causing `connectionData` to return HTTP `203`
- **WHEN** `cm-azuredevops find` executes
- **THEN** it MUST exit `1` without opening GCS, dispatching Cloud Run, or exporting artifacts.

#### Scenario: Ignoring spoofed summaries and neutralizing VSO directives

- **GIVEN** an existing human-authored `<!-- codemender-summary -->` thread and finding text containing `@all` and `##vso[task.setvariable ...]`
- **WHEN** `cm-azuredevops find` publishes scan results
- **THEN** it MUST leave the human thread untouched and post a new bot summary thread with `@all` and leading `##` directives neutralized.

### REQ-0008: Scan Prefix, Job Image & Reusable Template {#req-0008}

1. **Deterministic scan prefix:** Each PR and commit MUST map to one deterministic GCS transit cache prefix scoped by `azuredevops`, immutable repository UUID, PR ID, and head SHA ([design Decision 6](design.md#decision-6)).
1. **Job image:** The container image MUST be digest-pinned, contain `cm-azuredevops` and `git` (no `cm` or `az` CLI), run Python in isolated mode with GCE metadata probing disabled, and satisfy Azure Pipelines Linux container-job startup requirements (glibc, `bash`, `groupadd`/`useradd`, no `ENTRYPOINT`, and root default user for agent UID mapping).
1. **Reusable template:** `templates/azure-pipelines-codemender.yml` MUST support Azure Pipelines `extends:` (enabling Required Template Checks on the WIF service connection) as a `container:` job only:
   - Reject unpinned or non-`@sha256:` image references at YAML compile time before container pull (verifying `@sha256:` delimiter, no whitespace, non-empty repository prefix with no stray `@`, and 64-character digest suffix), and accept an optional `containerRegistryEndpoint` parameter for private ACR or Artifact Registry pulls.
   - Accept a compile-time service connection template parameter so Azure Pipelines authorizes OIDC token minting for that connection and enforces its Protected Resource checks without executing a cloud CLI task, map `SYSTEM_ACCESSTOKEN: $(System.AccessToken)` on the scan step, and preserve unset vs. empty `CM_TEAM_ID` semantics (never emitting unexpanded `$(CM_TEAM_ID)` or an unconditional empty default).
   - Configure `checkout: self` with `fetchDepth: 0`, `submodules: false`, `persistCredentials: false`, and `clean: true`.
   - Set `cancelTimeoutInMinutes: 5` and a `timeoutInMinutes` parameter defaulting to `60` ([Timeouts](../timeouts/spec.md)).
   - Publish artifacts on `succeededOrFailed()` outside the scan container using `$(Agent.TempDirectory)` paths: pipeline artifact `codemender-findings` from `CODEMENDER_OUT_DIR`, build artifact `CodeAnalysisLogs` from sibling `CODEMENDER_SARIF_DIR` when SARIF exists, and optional GitHub Advanced Security for Azure DevOps SARIF publication from `CODEMENDER_SARIF_DIR`.

#### Scenario: Reusing or invalidating cached bundles, publishing artifacts on findings, and blocking unpinned images

- **GIVEN** a prior scan cached `shared/repo.bundle` for a PR, `HEAD` SHA, `base_ref`, and resolved `base_ref` SHA
- **WHEN** `cm-azuredevops find` retries on the same PR with matching `HEAD`, `base_ref`, and resolved `base_ref` SHA and produces findings
- **THEN** it MUST reuse the cached repository bundle and publish `codemender-findings` from `CODEMENDER_OUT_DIR` and `CodeAnalysisLogs` from sibling `CODEMENDER_SARIF_DIR`
- **AND** if the PR is retargeted so the resolved `base_ref` commit SHA changes, it MUST invalidate and regenerate `shared/repo.bundle` per [Launcher REQ-0002](../launcher/spec.md#req-0002)
- **AND** a pipeline referencing a tag-only image MUST fail YAML compilation before container pull.

### REQ-0009: PR Threads, Inline Suggestions, Fallbacks & Pagination {#req-0009}

Extending [RepoHost REQ-0003 and REQ-0009](../repohost/spec.md#req-0009):

1. **GUID addressing, authorship, and pagination:** Address project and repository API endpoints by immutable GUIDs. Count only non-deleted text comments carrying `<!-- codemender-finding:<id> -->` authored by the caller's user ID as current bot findings. Mark resolved/closed threads and threads no longer tracked onto the active diff as outdated while keeping active threads tracked by Azure DevOps across iterations. Support both `$top`/`$skip` (`nextTop`/`nextSkip`) pagination (for iteration changes and PR lists) and `x-ms-continuationtoken` pagination with bounded page counts, never forwarding credentials across cross-origin redirects.
1. **Inline suggestions, fallbacks, and reactions:** Tier 1 inline suggestions require a single-file, single-hunk, fence-safe patch on a non-protected path present in the scanned iteration's changes, formatted with ```` ```suggestion ````, leading `/` on `filePath`, 1-based line and CRLF-stripped UTF-16 code-unit offsets (empty-line offset `1`), `changeTrackingId`, and iteration context. Ineligible edits or HTTP `400` MUST downgrade once to a collapsible unified-diff Tier 2 patch thread (file-anchored if in diff, else top-level); HTTP `401`, `403`, `203`, `429`, and `5xx` MUST fail closed without downgrading. Overlapping-line notices MUST be posted as replies on affected bot threads. Comment emoji reactions MUST be ignored as a no-op.

#### Scenario: Paginating large diffs and computing UTF-16 offsets

- **GIVEN** a PR with 150 changed files and a CRLF file containing a multi-byte UTF-16 character
- **WHEN** `cm-azuredevops find` publishes an inline suggestion on file #150
- **THEN** iteration changes MUST paginate via `$top`/`$skip` to resolve `changeTrackingId` and the end offset MUST match 1-based CRLF-stripped UTF-16 code units.

#### Scenario: Downgrading protected paths and HTTP `400` while failing closed on HTTP `403`

- **GIVEN** a fix touching `ci/azure-pipelines.yml`, an inline suggestion rejected with HTTP `400`, and another rejected with HTTP `403`
- **WHEN** `cm-azuredevops find` publishes remediations
- **THEN** `ci/azure-pipelines.yml` and the HTTP `400` suggestion MUST downgrade once to Tier 2 patch threads, and HTTP `403` MUST fail closed.
