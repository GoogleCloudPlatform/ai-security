<!--
sdd_spec_id: docs/openspec/specs/tech/components/azuredevops/spec.md
sdd_level: COMPONENT
sdd_implements:
  - docs/openspec/specs/tech/systems/codemender-runner/spec.md
  - docs/openspec/specs/tech/systems/security-and-trust-zones/spec.md
sdd_extends: docs/openspec/specs/tech/components/repohost/spec.md
-->

# Design: Azure DevOps Pipelines Scanning & Remediation on Cloud Run

## Context

`cm-azuredevops` (`packages/repohost/src/repohost/azuredevops/`, packaged in `docker/azuredevops.Dockerfile` and invoked via `templates/azure-pipelines-codemender.yml`) is the Azure DevOps composition root for the [CodeMender Runner System Design](../../systems/codemender-runner/design.md). Governed by the [Azure DevOps Component Specification](spec.md), [RepoHost Component Specification](../repohost/spec.md), and [Launcher Component Specification](../launcher/spec.md), this design records only the Azure DevOps-specific choices shaped by two platform constraints:

1. Hosted and container-based Azure Pipelines agents do not provide an on-runner microVM sandbox for untrusted builds.
1. Azure Pipelines exposes `System.AccessToken` and `System.OidcRequestUri` in Zone 1, checks out a synthetic `refs/pull/<id>/merge` commit by default, permits arbitrary pipeline YAML filenames, lacks a native PR-comment trigger, and omits `Contribute to pull requests` from the Build Service by default.

**Non-Goals:** Local on-runner execution ([Decision 1](#decision-1)), host-venv execution fallback, fork PR execution, on-demand verification (deferred until shared batch-verify semantics settle; see [Decision 7](#decision-7)), inbound comment-webhook dispatching, and scheduled deep-scan campaigns.

### Reused vs. New Components

- **Reused unchanged:** `packages/codemender` (`cm-runner`, SARIF splitting/fingerprinting), `docker/runner.Dockerfile`, `GcsArtifactCache`, `CloudRunLauncher`, `ensure_repo_snapshot()`, `safe_git_run`, and `terraform/modules/gcp`.
- **Shared additions:** Optional backward-compatible `credentials` parameter on `CloudRunClient` and `workflow.create_cloudrun_launcher()` (preserving lazy imports), optional `extra_protected_paths` on `is_protected_config_path()` and `WorkflowConfig`, and Azure Pipelines workspace prefix stripping in `normalize_repo_relative_path()`.
- **New:** `packages/repohost/src/repohost/azuredevops/` (`runner.py`, `wif.py`, `checkout.py`, `repo_host.py`, `ado_workflow.py`, `__main__.py`), `docker/azuredevops.Dockerfile`, and `templates/azure-pipelines-codemender.yml`.

## Decisions

### Decision 1: Cloud Run Jobs as the Only Execution Backend {#decision-1}

- **Implements:** [REQ-0001](spec.md#req-0001), [REQ-0002](spec.md#req-0002), [REQ-0004](spec.md#req-0004).
- **Choice:** Dispatch all scanning and remediation tasks to Cloud Run Jobs via `CloudRunLauncher` and omit `local` mode.
- **Alternatives Considered:**
  - *On-agent gVisor (`local` backend):* Requires privileged self-hosted agents with Docker socket access and custom egress isolation, and cannot run on Microsoft-hosted agents.

### Decision 2: Slim Container-Only Image, Container Init Constraints & `target: host` Split {#decision-2}

- **Implements:** [REQ-0008](spec.md#req-0008).
- **Choice:**
  - Package `cm-azuredevops` and `git` in a digest-pinned `python:3.11-slim-bookworm` image (`docker/azuredevops.Dockerfile`, matching `docker/gitlab.Dockerfile`, without `cm` or `az`). Keep `USER root` and omit `ENTRYPOINT` because the Azure Pipelines Linux agent creates a UID-matched user via `groupadd`/`useradd` during container init and runs steps as that user.
  - Use inline job `container: { image, endpoint }` syntax inside an `extends:`-compatible `templates/azure-pipelines-codemender.yml` with optional `containerRegistryEndpoint` for private ACR or Artifact Registry pulls. Enforce `@sha256:` pinning at YAML compile time via `${{ if ... }}` expressions (`contains`, `split`, `length`, and `not(contains(split(parameters.image, '@sha256:')[0], '@'))`) so unpinned or malformed references fail before container pull.
  - Preserve unset vs. empty `CM_TEAM_ID` semantics (inheriting a pipeline variable or gating an optional template parameter behind an unset sentinel rather than `$(CM_TEAM_ID)` or an empty default) and expose `timeoutInMinutes` defaulting to `60` alongside `cancelTimeoutInMinutes: 5`.
  - Run `checkout: self` on the host (its default; `checkout` does not accept `target: host`) and apply `target: host` only to publish steps referencing `$(Agent.TempDirectory)/codemender-out` (`PublishPipelineArtifact@1` → `codemender-findings`) and sibling `$(Agent.TempDirectory)/codemender-sarif` (`PublishBuildArtifacts@1` → `CodeAnalysisLogs`, plus optional `AdvancedSecurity-Publish@1`). Separating the SARIF directory prevents duplicate `report.sarif` uploads and avoids passing container-internal paths to host steps.
- **Alternatives Considered:**
  - *Host-venv fallback (installing packages on the agent at runtime):* Introduces OS/Python drift, runtime PyPI access, and supply-chain risk on every PR run.
  - *Bundling Node and `az` CLI in the job image:* Adds image size and maintenance surface that `target: host` and in-process OIDC avoid.

### Decision 3: Compile-Time Service Connection Parameter & In-Memory WIF Refresh {#decision-3}

- **Implements:** [REQ-0005](spec.md#req-0005).
- **Choice:**
  - Pass the WIF service connection as a compile-time `azureServiceConnection` template parameter to an `AzureCLI@2` step with `condition: eq(1, 2)` (Variable Group macros such as `$(ADO_SERVICE_CONNECTION_ID)` are not resolved when YAML evaluates `azureSubscription`), and map `SYSTEM_ACCESSTOKEN: $(System.AccessToken)` explicitly on the scan step. `SYSTEM_ACCESSTOKEN` always authenticates `POST $(System.OidcRequestUri)` (`api-version=7.1-preview.1`); optional `CODEMENDER_ADO_TOKEN` overrides only Git, Repos, and Builds calls.
  - Implement `google.auth.identity_pool.SubjectTokenSupplier` in `wif.py` paired directly with `google.auth.identity_pool.Credentials` configured with `service_account_impersonation_url` (`https://iamcredentials.googleapis.com/v1/projects/-/serviceAccounts/<sa>:generateAccessToken`) and `scopes=["https://www.googleapis.com/auth/cloud-platform"]` (required by `gcsfs` and IAM Credentials; do not double-wrap in `impersonated_credentials.Credentials`). Pass the credentials into `open_artifact_cache(..., token=creds)` and via optional `credentials=` on `CloudRunClient` and `workflow.create_cloudrun_launcher()`.
  - Keep `[azuredevops]` in `packages/repohost/pyproject.toml` at `["requests>=2.31.0,<3"]` and lazy-import `google.auth.identity_pool` in `wif.py` (provided by `launcher[cloudrun]`). When `AGENT_CAINFO` is set and `REQUESTS_CA_BUNDLE` is unset, propagate `REQUESTS_CA_BUNDLE` in-process and bind the injected `requests.Session` via `google.auth.transport.requests.Request(session=...)` so TLS calls to `sts.googleapis.com`, `iamcredentials.googleapis.com`, GCS, and Cloud Run honor `AGENT_CAINFO` and proxies. `SubjectTokenSupplier` refreshes 60-minute GCP STS/impersonated access tokens automatically across long runs.
- **Alternatives Considered:**
  - *Executable ADC (`GOOGLE_APPLICATION_CREDENTIALS` + `GOOGLE_EXTERNAL_ACCOUNT_ALLOW_EXECUTABLES=1` + CLI subprocess):* Writes temporary files, spawns a subprocess per refresh, and requires opting into executable credentials.
  - *Runtime `AzureCLI@2` writing a static token file:* Fails on subscription-less connections lacking Azure RBAC and expires mid-run without refresh.

### Decision 4: Synthetic Merge-Commit Detach, Iteration Matching & Path Hygiene {#decision-4}

- **Implements:** [REQ-0003](spec.md#req-0003), [REQ-0006](spec.md#req-0006), aligned with [Launcher](../launcher/design.md).
- **Choice:**
  - Because Azure Pipelines fetches `refs/pull/<id>/merge` without `origin/<target_branch>`, capture `HEAD^1` and `HEAD^2` before detaching `HEAD`. Resolve `head_sha` from `System.PullRequest.SourceCommitId` (falling back to `HEAD^2`) and match it to its PR iteration (`sourceRefCommit.commitId`) rather than reading the live latest iteration, avoiding spurious `fetchDepth: 0` failures if a new commit is pushed mid-run. Detach `HEAD` at `head_sha` via `safe_git_run` (hooks disabled, scoped `safe.directory`), then delegate validation and `shared/repo.bundle` creation to `Launcher.ensure_repo_snapshot()`.
  - In `packages/codemender/src/codemender/vcs/git.py`, strip `^/?__w/\d+/s/` and `^/?home/vsts/work/\d+/s/` before the GitHub `/__w/<repo>/<repo>/` fallback so `src/` subdirectories are preserved. Extend `is_protected_config_path()` and `WorkflowConfig` with `extra_protected_paths` using hybrid matching: entries with glob metacharacters (`*`, `?`, `[`) match via `fnmatch.fnmatchcase`, while plain normalized paths match as exact files or directory prefixes (`path == entry or path.startswith(f"{entry}/")`).
- **Alternatives Considered:**
  - *Reading the latest PR iteration blindly:* Races with concurrent pushes.
  - *Pure `fnmatch` for `CODEMENDER_PROTECTED_PATHS`:* Misses `ci/build.yml` when an operator configures `ci` or `deploy/`.

### Decision 5: Fail-Fast Auth, Gate Modes & PR Status Policy {#decision-5}

- **Implements:** [REQ-0001](spec.md#req-0001), [REQ-0007](spec.md#req-0007) ([ADR-0004](../../../../../adr/ADR-0004.md), [RepoHost REQ-0005](../repohost/spec.md#req-0005)).
- **Choice:**
  - Call `GET {collectionUri}_apis/connectionData?api-version=7.1-preview` before GCS or Cloud Run setup, treating HTTP `203` (HTML sign-in response) and unexpected `3xx` redirects as `RepoHostAuthError` before calling `repohost.rest.check_response()`. Skip `workflow.export_scan_artifacts()` in `finally:` if `run_find()` fails before dispatch so stale artifacts from an earlier run on the same GCS prefix are not exported.
  - Default to `pr_status` with `CODEMENDER_FAIL_ON_FINDINGS='true'` (passing `fail_on_findings = config.fail_on_findings and config.gate_mode == "pr_status"` into `WorkflowConfig`), publishing an iteration-scoped `GitStatusContext` (`genre: "codemender"`, `name: "security-gate"`, `iterationId`) and exiting `0` on findings. Omit `'both'` per [ADR-0004](../../../../../adr/ADR-0004.md).
  - Because `connectionData` verifies authentication rather than repo write authorization, setup docs instruct operators to grant `<Project> Build Service (<Org>)` the `Contribute to pull requests` permission (or provide `CODEMENDER_ADO_TOKEN`). Because `verify` must not mutate `codemender/security-gate` ([RepoHost REQ-0004](../repohost/spec.md#req-0004)), unblocking a PR after a false-positive dismissal requires a branch-policy override until shared `Workflow.run_find()` dismissal carry-forward lands.
- **Alternatives Considered:**
  - *Exit-code gating only:* Breaks parity with Azure Repos PR status checks and prevents distinguishing execution errors from security findings in branch policies.

### Decision 6: Deterministic UUID-Keyed GCS Scan Prefix {#decision-6}

- **Implements:** [REQ-0008](spec.md#req-0008).
- **Choice:** Call `build_gcs_cache_uri` with `azuredevops`, `Build.Repository.ID`, `pr_id`, and `head_sha` to produce `gs://<bucket>/azuredevops/<Build.Repository.ID>/prs/<pr_id>/<head_sha>/`.
- **Rationale:** Repository UUIDs survive renames and avoid spaces in display names; scoping by PR ID prevents collisions between PRs sharing a commit against different target branches.
- **Alternatives Considered:**
  - *Display-name paths:* Break on spaces and renames.
  - *Per-build prefix (`Build.BuildId`):* Prevents retries from reusing `shared/repo.bundle`.

### Decision 7: REST v7.1 Dual Pagination, Thread Anchoring & Deferred `verify` {#decision-7}

- **Implements:** [REQ-0004](spec.md#req-0004), [REQ-0009](spec.md#req-0009).
- **Choice:**
  - Inject `requests.Session` into `AzureDevOpsRepoHost` and reuse `scrub`, `check_response`, `parse_json`, and `parse_utc_timestamp` from `repohost.rest`, blocking cross-origin credential forwarding on redirects. Implement both `$top`/`$skip` (`nextTop`/`nextSkip`) for `iterations/{id}/changes` (`changeEntries`, default 100 entries/page) and PR lists, and `x-ms-continuationtoken` for continuation-based endpoints.
  - Inject `workspace_dir` into `AzureDevOpsRepoHost` to read target lines from `HEAD:<path>` via `safe_git_run` and compute CRLF-stripped 1-based UTF-16 code-unit end offsets (`len(line.encode("utf-16-le")) // 2 + 1`, empty-line offset `1`; downgrading to Tier 2 if unreadable or out of range). Populate `pullRequestThreadContext` (`changeTrackingId`, `iterationContext`, `trackingCriteria`) so threads stay tracked across pushes. Implement `add_reaction` as a `DEBUG`-logged no-op.
  - Defer manual `verify` to a follow-up revision after shared batch-verify semantics settle on `repohost`. That revision will avoid thread auto-resolution on `DISMISSED`, keep comment-based lock TTLs (Azure Pipelines lacks dynamic per-PR `resource_group`), call `launcher.stop()` directly on signals so `codemender/security-gate` stays untouched, and prefer checking the Git Repositories Security Namespace (`Contribute` bit) or Project Contributors group over raw Boards Team membership.

## Risks / Trade-offs

- **Shared-project Cloud Run transit isolation:** Projects sharing one Cloud Run Job, runtime SA, and transit bucket share a Zone 2 boundary ([Terraform REQ-0004](../terraform/spec.md#req-0004)). Teams requiring hard isolation deploy separate stacks with distinct `resource_prefix` values.
- **60-minute Microsoft-hosted free-tier job cap:** Free hosted pools stop jobs at 60 minutes regardless of `timeoutInMinutes`; paid hosted or self-hosted pools can raise `timeoutInMinutes`.
- **24-hour Entra OIDC token lifetime:** Entra-format ADO OIDC tokens remain valid up to ~24 hours and can be reused across runs, making strict log scrubbing and zero disk persistence necessary.
- **`target: host` on self-hosted rootless agents:** `target: host` is in public preview; on self-hosted rootless Docker/Podman agents where container and host UIDs differ, `0700` staging directories may trigger `EACCES` on host publish steps.
- **Arbitrary pipeline YAML paths:** Built-in protection covers `.azuredevops/`, `.azure-pipelines/`, and `azure-pipelines*.y(a)ml` (root and subdirectories), supplemented by `CODEMENDER_PROTECTED_PATHS` and a Required Template Check on the service connection.
- **Self-hosted Azure DevOps Server:** Requires reachable proxy and CA configuration (`HTTPS_PROXY`, `NO_PROXY`, `AGENT_CAINFO` / `REQUESTS_CA_BUNDLE`) for both Azure DevOps and Google Cloud endpoints.

## Open Questions

1. **Per-project Cloud Run isolation:** Whether to provision per-project Cloud Run Jobs and bucket-prefix IAM conditions in a future tier (shared with [GitLab Design](../gitlab/design.md#open-questions)).
1. **Shared `verify` and dismissal carry-forward convergence:** Aligning deferred `cm-azuredevops verify` and `pr_status` re-scan unblocking with upcoming shared `Workflow` batch-verify and dismissal carry-forward updates.
