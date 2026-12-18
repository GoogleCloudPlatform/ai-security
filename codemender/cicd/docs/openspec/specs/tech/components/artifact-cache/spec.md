<!--
sdd_spec_id: docs/openspec/specs/tech/components/artifact-cache/spec.md
sdd_level: COMPONENT
sdd_implements:
  - docs/openspec/specs/tech/systems/codemender-runner/spec.md
  - docs/openspec/specs/tech/systems/distributed-execution-and-transit/spec.md
  - docs/openspec/specs/tech/systems/security-and-trust-zones/spec.md
sdd_extends: NONE
-->

# ArtifactCache Component Specification: Atomic Transit Storage & Wire Protocol (`launcher.cache`)

**Implements Spec:** [CodeMender Runner](../../systems/codemender-runner/spec.md), [Distributed Execution and Transit](../../systems/distributed-execution-and-transit/spec.md), [Security and Trust Zones](../../systems/security-and-trust-zones/spec.md)

**Extends Spec:** NONE

**Governing Journeys:**
- **Pull Request Contributor (`pr-author`)**: See [User Journeys](../../../index.md#user-journeys) (`docs/openspec/specs/journeys/pr-automated-remediation/spec.md`, `docs/openspec/specs/journeys/pr-on-demand-verify/spec.md`); as a developer waiting on
  automated security scans, patch synthesis, and exploit verification, I need
  `Launcher` and `Worker` (`cm-worker`) to exchange repository snapshots, task
  manifests, single-finding SARIF inputs, diffs, logs, and execution receipts
  atomically and deterministically across local Docker/gVisor (`file://`),
  Google Cloud Run Jobs (`gs://`), and GKE (`gs://`) without partial reads,
  stale caches, or corrupted line endings.
- **Platform & Security Operator (`ci-operator`)**: As an operator governing
  untrusted code execution in
  [Runner Container Packaging](../runner-container-packaging/spec.md) and
  [Worker](../worker/spec.md), I need `ArtifactCache` to strictly confine
  all cache keys within `<cache_root>`, block path-traversal (`..`) and symlink
  escapes, enforce the Two-Way Door lazy-import invariant so local `file://`
  runs never import cloud SDKs, and automatically expire short-lived GCS transit
  objects under least-privilege IAM.

## Overview

This specification defines the normative functional requirements, atomic
low-level storage primitives, typed client–worker protocol methods
(`vcs-cloudrun-comms`), shared wire schemas (`RunManifest`,
`ExecutionReceipt`), `<cache_root>` URI and branch-sanitization helpers
(`sanitize_branch_name`, `build_gcs_cache_uri`), path-traversal and symlink
security invariants, Two-Way Door lazy-import boundary, typed exception
hierarchy, and GCS transit bucket lifecycle/IAM configuration for
`launcher.cache`.

As established in
the [CodeMender Runner System Design](../../systems/codemender-runner/design.md)
(Decision 2 and Runtime Contracts) and
[Worker Component Specification](../worker/spec.md), the outer
host `Launcher` client (`LocalDockerLauncher` / `CloudRunLauncher`) and the
inside-container `Worker` server (`cm-worker`) communicate exclusively through
`ArtifactCache` in an acyclic hub-and-spoke dependency hierarchy
(`Launcher --> ArtifactCache <-- Worker`). Implemented over
[`fsspec`](https://filesystem-spec.readthedocs.io/) (`filesystem-spec` +
`gcsfs`), `ArtifactCache` unifies `LocalArtifactCache` (`file://`) and
`GcsArtifactCache` (`gs://`) behind a single root-scoped protocol interface
where all read and write operations are atomic. This file/object-based protocol
enables a single universal worker container image ([Runner Container Packaging](../runner-container-packaging/spec.md)
with `ENTRYPOINT ["cm-worker"]`) to run identically across local Docker/gVisor
(`file://`), Google Cloud Run Jobs (`gs://`), and Google Kubernetes Engine / GKE
(`gs://`), while standalone local runs outside CI/CD can still invoke
`cm-runner` directly by overriding `--entrypoint cm-runner`.

This specification is governed by and references:

- [design.md — `ArtifactCache` Implementation Using `fsspec`](design.md)
- [Worker Component Specification (`launcher.worker` / `cm-worker`)](../worker/spec.md)
- [Find-Diff Component Specification: Differential Scan (`cm-runner find-diff`)](../find-diff/spec.md)
- [Fix Component Specification: Patch One Finding (`cm-runner fix`)](../fix/spec.md)
- [Verify Component Specification: Finding Verification (`cm-runner verify`)](../verify/spec.md)
- [RepoHost Component Specification: Generic CI Workflow Orchestrator & `RepoHost` Contract](../repohost/spec.md)
- [GitHub Component Specification: Repository Distribution, Actions Workflows & `GitHubRepoHost`](../github/spec.md)
- [GitLab Component Specification: Cloud Run MR Scanning, Remediation, Verification & `GitLabRepoHost`](../gitlab/spec.md)
- [Runner Container Packaging Component Specification: Lean Base Image & Modular BYOI](../runner-container-packaging/spec.md)
- [Terraform & Mode-Aware WIF Specification](../terraform/spec.md)
- [Launcher Component Specification: Host-Side Client & Container Orchestrator](../launcher/spec.md)
- [Launcher Component Design](../launcher/design.md)
- [ADR-0002: Machine-Readable Output Contract](../../../../../adr/ADR-0002.md)
- [Distributed Execution and Transit System Specification](../../systems/distributed-execution-and-transit/spec.md) and [Design](../../systems/distributed-execution-and-transit/design.md)
- [Security and Trust Zones System Specification](../../systems/security-and-trust-zones/spec.md) and [Design](../../systems/security-and-trust-zones/design.md)
- [ADR-0005: Single Multi-Platform Repository with Independently Installable Packages](../../../../../adr/ADR-0005.md)
- [CodeMender Runner System Specification](../../systems/codemender-runner/spec.md) and [Design](../../systems/codemender-runner/design.md)

## Requirements

### REQ-0001: Atomic Low-Level Storage Primitives & `fsspec` Backend Contract {#req-0001}

`launcher.cache` MUST export `ArtifactCache`, `LocalArtifactCache`,
`GcsArtifactCache`, and `open_artifact_cache(uri)` providing root-scoped,
atomic read and write primitives backed by `fsspec`:

1. **`put_bytes(key: str, data: bytes) -> None` (Atomic Byte Write):**
   - MUST validate `key` and atomically write `data` to the resolved location
     under `<cache_root>` so concurrent readers or interrupted writes never
     expose a partial or truncated artifact, and no temporary staging files
     remain if the write fails.
2. **`get_bytes(key: str) -> bytes` (Single-Operation Atomic Byte Read):**
   - MUST validate `key` and read the complete byte payload of `key` in a single
     atomic read operation without a separate pre-flight existence check that
     could introduce Time-Of-Check to Time-Of-Use (TOCTOU) races.
   - MUST raise `ArtifactNotFoundError` if `key` does not exist or refers to a
     directory or virtual prefix.
3. **`put_file(key: str, src: Path | str) -> None` (Atomic File Upload):**
   - MUST validate `key` and verify that `src` exists on the local filesystem
     as a regular file (not a symbolic link), raising `ArtifactNotFoundError`
     if `src` does not exist, is a symlink, or is a directory.
   - MUST atomically publish `src` to `key` under `<cache_root>` as raw bytes
     (preserving exact byte content including `\r\n` and binary sequences) so
     no partial file is visible during or after an interrupted transfer, any
     prior cached artifact at `key` remains intact on error, and no temporary
     staging files remain on error.
4. **`get_file(key: str, dest: Path | str) -> Path` (Atomic Local File Materialization):**
   - MUST validate `key` and verify that `dest` is not an existing directory on
     the local filesystem (raising `ArtifactCacheError` if `dest` is an existing
     directory).
   - MUST create any missing parent directories for `dest`, atomically
     materialize `key` to `dest` so an interrupted or failed download never
     leaves a truncated file at `dest` or leftover temporary staging files, and
     return `Path(dest)`.
   - MUST raise `ArtifactNotFoundError` if `key` does not exist or refers to a
     directory or virtual prefix.
5. **`put_json(key: str, data: dict[str, Any]) -> None` &
   `get_json(key: str) -> dict[str, Any]` (Atomic JSON Object Read/Write):**
   - `put_json` MUST verify that `data` is a mapping, serialize it
     deterministically as UTF-8 JSON with sorted keys and a trailing newline,
     and atomically write the payload via `put_bytes`, raising
     `ArtifactIntegrityError` if `data` is not a mapping or is not
     JSON-serializable.
   - `get_json` MUST atomically read bytes via `get_bytes`, decode as UTF-8,
     parse the JSON document, and verify that the root JSON value is a `dict`,
     raising `ArtifactIntegrityError` if UTF-8 decoding fails, the JSON is
     malformed or truncated, or the root JSON value is not a `dict`.
6. **`get_tail_bytes(key: str, max_bytes: int) -> tuple[bytes, int]` (Bounded Tail Byte Read):**
   - MUST validate `key` and require `max_bytes` to be a non-negative integer,
     raising `ValueError` for booleans or negative values.
   - MUST read at most the trailing `max_bytes` bytes of `key` without
     buffering an entire oversized object in memory, and return
     `(tail_bytes, total_size)`.
   - MUST return `(b"", total_size)` when `max_bytes == 0` and `(b"", 0)` for
     empty files.
   - MUST raise `ArtifactNotFoundError` if `key` does not exist or refers to a
     directory or virtual prefix, and translate other backend errors into the
     `ArtifactCacheError` hierarchy ([REQ-0004](#req-0004)).

#### Scenario: Atomic Round-Trip and Directory-Prefix Rejection Across Backends

- **GIVEN** a `LocalArtifactCache` or `GcsArtifactCache` instance bound to a
  `<cache_root>`
- **WHEN** `cache.put_json("tasks/find/input/manifest.json", {"task_id": "find"})`
  is called
- **THEN** `cache.get_json("tasks/find/input/manifest.json")` returns
  `{"task_id": "find"}`, while `cache.get_bytes("tasks/find")` raises
  `ArtifactNotFoundError`.

#### Scenario: Failed Write or Download Preserves Prior File and Leaves Zero Temporary Files

- **GIVEN** a cache containing `"shared/repo.bundle"` with content `b"original"`
  and an existing local destination file `dest_file` with content `b"original"`
- **WHEN** a subsequent `put_file` or `get_file` fails mid-transfer due to an
  underlying storage error
- **THEN** the prior cached artifact and `dest_file` still contain
  `b"original"` and no temporary staging files remain in the cache or
  `dest_file.parent`.

#### Scenario: Missing or Directory Key/Path in `get_file` and `put_file`

- **GIVEN** a cache instance where `"tasks/find/input/manifest.json"` is stored
- **WHEN** `cache.get_file("tasks/find", dest_file)` or
  `cache.get_file("missing.txt", dest_file)` or
  `cache.put_file("shared/repo.bundle", directory_path)` is called
- **THEN** each call raises `ArtifactNotFoundError`.

#### Scenario: Bounded Tail Read Returns Trailing Bytes and Rejects Invalid Limits

- **GIVEN** a cache containing `"tasks/find/output/runner.log"` with content
  `b"0123456789"` and an empty file `"tasks/find/output/empty.log"`
- **WHEN** a caller calls `cache.get_tail_bytes` with `max_bytes=4` on
  `runner.log`, `max_bytes=0` on `runner.log`, `max_bytes=4` on `empty.log`,
  `max_bytes=-1` (or `True`) on `runner.log`, and `max_bytes=4` on the
  directory prefix `"tasks/find"`
- **THEN** the first three calls return `(b"6789", 10)`, `(b"", 10)`, and
  `(b"", 0)`, the negative or boolean limit raises `ValueError`, and the
  directory prefix raises `ArtifactNotFoundError`.

---

### REQ-0002: Key Normalization, `<cache_root>` URI Helpers, Branch Sanitization & Path-Traversal Security {#req-0002}

`ArtifactCache` MUST enforce a strict boundary between host filesystem paths,
multi-tenant `<cache_root>` URIs, and logical cache keys:

1. **`<cache_root>` URI Helpers (`open_artifact_cache`, `sanitize_branch_name`, `build_gcs_cache_uri`):**
   - `open_artifact_cache(uri)` MUST accept `pathlib.Path` objects and `file://`
     URIs (`file:///path/to/cache`) to construct a `LocalArtifactCache`, and
     `gs://<bucket>[/<prefix>]` URIs to construct a `GcsArtifactCache`. Empty
     URIs, bare string paths without a scheme, or unsupported URI schemes MUST
     raise `InvalidCacheKeyError`.
   - `sanitize_branch_name(branch: str) -> str` MUST strip an optional leading
     `refs/heads/` prefix, replace characters outside `[a-zA-Z0-9_.-]` with `-`,
     and return `f"{slug[:40]}-{sha256(raw_branch.encode('utf-8')).hexdigest()[:8]}"`
     ([Distributed Execution and Transit REQ-0002](../../systems/distributed-execution-and-transit/spec.md#req-0002)),
     raising `InvalidCacheKeyError` if `branch` is empty.
   - `build_gcs_cache_uri(bucket, owner, repo, commit_sha, *, pr_number=None, branch=None) -> str`
     MUST validate `bucket`, `owner`, `repo`, and `commit_sha` as single safe
     segments, require exactly one of `pr_number` ($\ge 1$) or `branch`, and
     return `gs://<bucket>/<owner>/<repo>/prs/<pr_number>/<commit_sha>` or
     `gs://<bucket>/<owner>/<repo>/branches/<sanitize_branch_name(branch)>/<commit_sha>`.
2. **Logical Cache Key & Single-Segment Identifier Validation:**
   - Logical cache keys MUST normalize Windows backslashes (`\`) to POSIX
     forward slashes (`/`).
   - Logical cache keys MUST be non-empty relative strings and MUST NOT start
     or end with `/`, contain empty segments (`//`), traversal segments (`.` or
     `..`), null bytes (`\x00`), colon characters or Windows drive prefixes
     (e.g., `C:`), or reserved temporary staging prefixes (`.tmp.`). Any
     violation MUST raise `InvalidCacheKeyError`.
   - Domain identifiers (`task_id`, `finding_id`, `filename`) passed to typed
     protocol methods MUST each be a single non-empty path segment containing no
     `/` or `\` separators, `:`, `.`, `..`, null bytes, or `.tmp.` prefix; any
     violation MUST raise `InvalidCacheKeyError`.
3. **Local Root Canonicalization & In-Cache Symlink Rejection:**
   - `LocalArtifactCache` MUST canonicalize its `root_dir` once at
     initialization (permitting OS-level symbolic links in parent directories
     *above* `root_dir`, such as macOS `/tmp` $\rightarrow$ `/private/tmp`),
     and MUST reject any symbolic link segment *inside* `root_dir` along the
     resolved cache path or any path that resolves outside `root_dir`, raising
     `InvalidCacheKeyError`.

#### Scenario: Path Traversal and Symlink Escape Rejection

- **GIVEN** a `LocalArtifactCache` whose root directory contains a symbolic link
  `"escape"` pointing to `/etc`
- **WHEN** a caller invokes `cache.get_bytes("../secret")`,
  `cache.get_bytes("/etc/passwd")`, `cache.get_bytes("C:/Windows/win.ini")`,
  `cache.get_bytes(".tmp.partial")`, `cache.get_bytes("escape/passwd")`,
  `cache.get_manifest("../escape")`, or
  `cache.put_task_output("find", "../escape.diff", src_file)`
- **THEN** each call raises `InvalidCacheKeyError`.

---

### REQ-0003: Two-Way Door Lazy-Import Isolation & `GcsArtifactCache` Consistency {#req-0003}

The `codemender-launcher` package MUST isolate Google Cloud dependencies so
local `file://` executions never import cloud storage SDKs:

1. **Dependency Packaging:**
   - Base `dependencies` MUST include `"attrs>=23.1.0"`, `"codemender"`, and
     `"fsspec>=2024.2.0"` with zero cloud SDK dependencies.
   - Optional `cloudrun` extras MUST include
     `"gcsfs>=2024.2.0"`, `"google-cloud-run>=0.10.0"`, and
     `"google-cloud-storage>=2.14.0"`.
2. **Lazy Import in `open_artifact_cache(uri)`:**
   - Importing `launcher.cache` and opening or operating on a `file://` or
     local-path `ArtifactCache` MUST NOT import `gcsfs` or `google.cloud`.
   - When `uri` uses the `gs://` scheme, `open_artifact_cache(uri)` MUST lazily
     load the GCS backend and raise `CacheConfigurationError` with an actionable
     `pip install 'codemender-launcher[cloudrun]'` message if `gcsfs` is not
     installed.
3. **Cross-Process GCS Read-After-Write Consistency & Retries:**
   - `GcsArtifactCache` MUST disable local directory metadata caching so
     `Launcher` immediately observes objects written by `Worker` containers
     without stale cache misses, and MUST automatically retry transient HTTP
     `429`/`5xx` responses (see [design.md Section 3.3](design.md#33-atomic-reading-writing-and-path-resolution-design)).

#### Scenario: Local Cache Operations Succeed Without Cloud Storage Packages Installed

- **GIVEN** optional cloud storage packages (`gcsfs` and `google.cloud`) are
  unavailable in the Python environment
- **WHEN** `open_artifact_cache("file:///tmp/cache")` is used to write and read
  artifacts
- **THEN** all local cache operations succeed without importing `gcsfs` or
  `google.cloud`, whereas `open_artifact_cache("gs://bucket/prefix")` raises
  `CacheConfigurationError`.

---

### REQ-0004: Typed Exception Hierarchy {#req-0004}

`launcher.cache` (`launcher.cache.errors`) MUST translate backend-specific
filesystem, POSIX, and cloud storage errors into a single typed hierarchy
rooted at `ArtifactCacheError` (carrying `op`, `uri`, and `key` context; see
[design.md Section 5.3](design.md#53-artifactcacheerror-hierarchy--exit-code-mapping-launchercacheerrors)
and [Worker Component Specification](../worker/spec.md)
for `Worker` and `Launcher` process exit-code mapping):

1. **`InvalidCacheKeyError(ArtifactCacheError, ValueError)`:** Raised on invalid
   keys, multi-segment `task_id`/`finding_id`/`filename` arguments, caller
   `task_id` argument mismatch against `manifest.task_id` in `put_manifest` or
   `receipt.task_id` in `put_receipt`, unsupported URI schemes, or symlink
   escapes inside `root_dir`.
2. **`ArtifactNotFoundError(ArtifactCacheError, FileNotFoundError)`:** Raised
   when a requested cache key or local source file (`put_file`,
   `put_repo_archive`, `put_finding`, `put_task_output`) does not exist, is a
   symlink, or is a directory.
3. **`ArtifactIntegrityError(ArtifactCacheError, ValueError)`:** Raised when
   `get_json` encounters invalid UTF-8, malformed JSON, or a non-`dict` root,
   `put_json` receives a non-mapping or unserializable value, or `get_manifest`
   / `get_receipt` encounters a payload that fails wire schema validation or
   whose stored `task_id` does not match the requested `task_id`.
4. **`CacheConfigurationError(ArtifactCacheError)`:** Raised when `gcsfs` is
   missing for a `gs://` URI or cloud credentials cannot be loaded.
5. **`CachePermissionError(ArtifactCacheError, PermissionError)`:** Raised on
   cloud HTTP `401`/`403` or POSIX `EACCES`/`EPERM`.
6. **`CacheTransientError(ArtifactCacheError, OSError)`:** Raised on cloud HTTP
   `408`/`429`/`500`/`502`/`503`/`504`, `TimeoutError`, `ConnectionError`
   (including `aiohttp` connection errors and `google.auth` `TransportError`)
   after retries, or other OS-level I/O failures such as local `ENOSPC`.
7. **Base `ArtifactCacheError`:** Storage conflicts (`FileExistsError`, HTTP
   `409`/`412`) and unclassified backend exceptions MUST surface as the base
   `ArtifactCacheError` (never `CacheTransientError`) so callers do not retry
   deterministic failures. Translation MUST prefer structured signals
   (`errno`, HTTP status attributes) over message text.

#### Scenario: Translating Backend Permission and Transient Failures

- **GIVEN** an `ArtifactCache` whose underlying storage backend raises an HTTP
  `403` permission failure on write and an HTTP `503` service unavailable error
  on read
- **WHEN** `cache.put_bytes("a.txt", b"x")` and `cache.get_bytes("a.txt")` are
  called
- **THEN** `put_bytes` raises `CachePermissionError` and `get_bytes` raises
  `CacheTransientError`, each populated with `op`, `uri`, and `key`.

---

### REQ-0005: GCS Transit Bucket Lifecycle & Least-Privilege Access {#req-0005}

Cloud deployments provisioning the GCS transit bucket (wired into the WIF
infrastructure module via the [Terraform & Mode-Aware WIF Specification](../terraform/spec.md#req-0004))
MUST enforce short-lived `GcsArtifactCache` transit hygiene and least-privilege
access across `Launcher` and `Worker` ([Security and Trust Zones REQ-0005](../../systems/security-and-trust-zones/spec.md#req-0005)):

1. **Configurable Retention TTL:**
   - Cloud infrastructure provisioning MUST expose a configurable integer
     transit-bucket retention TTL defaulting to `7` days (validated $\ge 1$).
   - The transit bucket MUST configure a `Delete` object lifecycle rule matching
     the configured retention TTL in days and a `1`-day
     `AbortIncompleteMultipartUpload` lifecycle rule.
2. **Immediate Expiration Without Noncurrent/Soft-Delete Retention:**
   - The transit bucket MUST enable uniform bucket-level access, enforce public
     access prevention, disable object versioning, and set soft-delete retention
     duration to `0` seconds so expired or replaced transit objects leave zero
     retained versions.
3. **Least-Privilege 3-SA Transit Bucket IAM (`CoordinatorSa` vs. `WorkerSa`):**
   - In local execution mode, `LocalWifSa` MUST receive zero GCS transit-bucket
     permissions.
   - In Cloud Run execution mode, host-side `Launcher` (`CoordinatorSa` in Zone
     1) MUST receive `roles/storage.objectUser` on the transit bucket
     ([Terraform & WIF REQ-0004](../terraform/spec.md#req-0004)), while
     inside-container `Worker` (`WorkerSa` in Zone 2) MUST be restricted to
     write-once `roles/storage.objectCreator` + `roles/storage.objectViewer`
     (or equivalent bucket policy omitting object overwrite and delete
     privileges).

#### Scenario: Transit Bucket Enforces Short-Lived Expiry and Write-Once Worker Access

- **GIVEN** the Cloud Run deployment infrastructure is configured with default
  retention settings (or a custom retention override of `14` days)
- **WHEN** the GCS transit bucket and identity bindings are evaluated
- **THEN** the bucket enforces uniform bucket-level access, enforced public
  access prevention, disabled versioning, `0`-second soft-delete retention, a
  `7`-day default (or `14`-day overridden) `Delete` lifecycle rule, a `1`-day
  `AbortIncompleteMultipartUpload` rule, `roles/storage.objectUser` for
  `CoordinatorSa`, and write-once `roles/storage.objectCreator` +
  `roles/storage.objectViewer` for `WorkerSa`.

---

### REQ-0006: Typed `vcs-cloudrun-comms` Wire Schemas & Protocol Methods for `Worker` and `Launcher` {#req-0006}

`launcher.cache` MUST export the shared wire schemas (`RunManifest`,
`ExecutionReceipt`) and expose all typed protocol methods required by `Worker`
([Worker Component Specification](../worker/spec.md))
and `Launcher` on `ArtifactCache` so neither peer hardcodes internal cache paths
or imports the other (`Launcher --> ArtifactCache <-- Worker`):

1. **Wire Schemas (`RunManifest`, `ExecutionReceipt`):**
   - **`RunManifest` ([design.md Section 5.1](design.md#51-runmanifest-taskstask_idinputmanifestjson)):**
     Immutable value object (`command`, `task_id`, `base_ref`, `finding_key`,
     `diff_workers`, `log_level`, `extra_args`) validating `command` in
     `{"init", "find-diff", "fix", "verify"}`, requiring `base_ref` when
     `command == "find-diff"`, requiring a canonical `findings/<id>.sarif`
     `finding_key` when `command in {"fix", "verify"}`, and validating
     `diff_workers` in `1..16` ([Find-Diff `REQ-0002`](../find-diff/spec.md#req-0002)).
     When `log_level` is not `None`, `log_level` MUST be one of the canonical
     lowercase levels `{"debug", "info", "warning", "error"}`. When `log_level`
     is `None`, serialization MUST omit `log_level` (no new wire fields are
     added).
   - **`ExecutionReceipt` ([design.md Section 5.2](design.md#52-executionreceipt-taskstask_idoutputreceiptjson)):**
     Immutable value object (`status`, `exit_code`, `command`, `task_id`,
     `started_at`, `completed_at`, `duration_seconds`, `finding_count`,
     `artifacts`, `error`) validating `status` in `{"SUCCESS", "FAILURE"}`
     (`status == "SUCCESS"` iff `exit_code == 0`), finite `duration_seconds >= 0.0`
     rounded to three decimal places, and `command` as a non-empty string
     (canonical commands `"init"`, `"find-diff"`, `"fix"`, `"verify"`, or
     `"unknown"` when `Worker` writes a failure receipt after a manifest load
     error), preserving `error=None` on `exit_code == 0` and normal `cm-runner`
     exit `3` ([Fix `REQ-0007`](../fix/spec.md#req-0007),
     [Launcher REQ-0004](../launcher/spec.md#req-0004)), requiring a non-empty
     `error` for non-zero exit codes other than `3`, and preserving
     non-dismissed `finding_count` ([Verify `REQ-0005`](../verify/spec.md#req-0005)).
2. **Typed Protocol Methods on `ArtifactCache`:**
   - **`get_manifest(task_id: str) -> RunManifest` &
     `put_manifest(task_id: str, manifest: RunManifest) -> None`:** Atomically
     read and write `RunManifest` at `"tasks/<task_id>/input/manifest.json"`,
     validating `task_id` as a single safe segment, raising
     `InvalidCacheKeyError` if `put_manifest` receives
     `manifest.task_id != task_id`, and translating schema or stored `task_id`
     mismatch errors in `get_manifest` into `ArtifactIntegrityError`.
   - **`get_repo_archive(dest: Path) -> Path` &
     `put_repo_archive(src: Path) -> None`:** Atomically download and upload the
     bounded-history repository Git bundle ([Launcher `REQ-0002`](../launcher/spec.md#req-0002),
     [Find-Diff `REQ-0002`](../find-diff/spec.md#req-0002))
     at `"shared/repo.bundle"` via `get_file` / `put_file`.
   - **`get_finding(finding_key: str, dest: Path) -> Path` &
     `put_finding(finding_id: str, src: Path) -> str`:** Atomically download and
     upload single-finding SARIF 2.1.0 files at `"findings/<finding_id>.sarif"`,
     validating `finding_id` as a single safe segment (`put_finding` returns
     `"findings/<finding_id>.sarif"`; `get_finding` accepts
     `"findings/<id>.sarif"` or bare `"<id>"` / `"<id>.sarif"` and rejects keys
     outside `"findings/"` or not ending in `".sarif"` with
     `InvalidCacheKeyError`).
   - **`get_task_output(task_id: str, filename: str, dest: Path) -> Path` &
     `put_task_output(task_id: str, filename: str, src: Path) -> str`:**
     Atomically download and upload raw-byte task output files (`runner.log`,
     `report.sarif`, `report.md`, `<finding>.diff`, `<finding>.sarif`) at
     `"tasks/<task_id>/output/<filename>"`, validating both `task_id` and
     `filename` as single safe segments (`put_task_output` returns
     `"tasks/<task_id>/output/<filename>"`).
   - **`get_receipt(task_id: str) -> ExecutionReceipt` &
     `put_receipt(task_id: str, receipt: ExecutionReceipt) -> None`:**
     Atomically read and write `ExecutionReceipt` at
     `"tasks/<task_id>/output/receipt.json"`, validating `task_id` as a single
     safe segment, raising `InvalidCacheKeyError` if `put_receipt` receives
     `receipt.task_id != task_id`, and translating schema or stored `task_id`
     mismatch errors in `get_receipt` into `ArtifactIntegrityError`.

#### Scenario: End-to-End Typed Protocol Flow Between `Launcher` and `Worker`

- **GIVEN** a `LocalArtifactCache` or `GcsArtifactCache` instance
- **WHEN** `Launcher` calls `cache.put_repo_archive(bundle_src)`,
  `cache.put_finding("finding-001", sarif_src)`, and
  `cache.put_manifest("fix-finding-001", RunManifest(command="fix", task_id="fix-finding-001", finding_key="findings/finding-001.sarif"))`,
  and `Worker` calls `cache.get_manifest("fix-finding-001")`,
  `cache.get_repo_archive(work_dir / "inputs" / "repo.bundle")`,
  `cache.get_finding(manifest.finding_key, work_dir / "inputs" / "finding-001.sarif")`,
  `cache.put_task_output("fix-finding-001", "finding-001.diff", diff_src)`,
  `cache.put_task_output("fix-finding-001", "runner.log", log_src)`, and
  `cache.put_receipt("fix-finding-001", receipt)`
- **THEN** `cache.get_receipt("fix-finding-001")` returns the matching
  `ExecutionReceipt` and
  `cache.get_task_output("fix-finding-001", "finding-001.diff", out_diff)`
  atomically materializes the exact raw diff bytes without either caller
  hardcoding `"shared/"`, `"findings/"`, or `"tasks/"` paths.
