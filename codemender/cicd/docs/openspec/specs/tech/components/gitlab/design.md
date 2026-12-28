<!--
sdd_spec_id: docs/openspec/specs/tech/components/gitlab/spec.md
sdd_level: COMPONENT
sdd_implements:
  - docs/openspec/specs/tech/systems/codemender-runner/spec.md
  - docs/openspec/specs/tech/systems/security-and-trust-zones/spec.md
sdd_extends: docs/openspec/specs/tech/components/repohost/spec.md
-->

# Design: GitLab CI Scanning, Remediation & Verification on Cloud Run

## Context

`cm-gitlab` (`packages/repohost/src/repohost/gitlab/`, packaged in `docker/gitlab.Dockerfile` and invoked by `templates/codemender.yml`) is the GitLab composition root from the [CodeMender Runner System Design](../../systems/codemender-runner/design.md). Governed by the [GitLab Component Specification](spec.md), [RepoHost Component Specification](../repohost/spec.md), and [Launcher Component Specification](../launcher/spec.md), this design records only the GitLab-specific decisions driven by two platform constraints:

1. GitLab's `script:` runs inside the job container without a Docker daemon, so an on-runner sandbox requires a privileged runner.
1. GitLab Runner injects `CI_JOB_TOKEN`, CI/CD variables, and `id_tokens:` into the job environment and embeds `CI_JOB_TOKEN` in `.git/config`.

**Non-Goals:** On-runner `cm` execution ([Decision 1](#decision-1)); default-branch or scheduled scans (GitLab marks findings absent from the latest default-branch scan as resolved); merge train pipelines; and fork MRs (their ID tokens come from untrusted projects outside the WIF pool).

### Reused vs. New Components

- **Reused Unchanged:**
  - `packages/codemender` (`cm-runner`, SARIF splitting/fingerprinting) and `docker/runner.Dockerfile` (`cm-worker` Cloud Run Job container).
  - `GcsArtifactCache`, `CloudRunLauncher`, `ensure_repo_snapshot()`, and `Launcher.find()`/`fix()`/`verify()` in `packages/launcher` ([Launcher Component Design](../launcher/design.md), [CodeMender Runner System Design](../../systems/codemender-runner/design.md)).
  - `terraform/modules/gcp` provisioning the shared Cloud Run Job, runtime service account, and GCS transit bucket ([Terraform](../terraform/design.md)).
- **Brand New:**
  - `packages/repohost/src/repohost/gitlab/`: `cm-gitlab` CLI entrypoint, `GitLabRepoHost` REST adapter (MR notes and `suggestion:-N+0` diff discussions, bot authorship verification, `/` and `@` neutralization), `GitLabArtifactStore`, in-process WIF `external_account` ADC builder, and merged-results checkout helper.
  - `docker/gitlab.Dockerfile` (slim Python + `git` job image, no `cm`) and `templates/codemender.yml` (`codemender-scan` and manual `codemender-verify` jobs).

## Decisions

### Decision 1: Cloud Run Jobs as the Only Execution Backend {#decision-1}

- **Implements:** [REQ-0001](spec.md#req-0001), [REQ-0002](spec.md#req-0002), [REQ-0004](spec.md#req-0004).
- **Choice:** `cm-gitlab` always dispatches `cm` to Cloud Run Jobs.
- **Alternatives Considered:**
  - *On-runner gVisor (`local` backend):* Requires a privileged runner, custom per-task network namespaces/NAT, and host egress filtering.
  - *Runner-level gVisor (`runtime = "runsc"` / GKE Sandbox):* Isolates the host from the job, not the job's GitLab/OIDC tokens from `cm`'s post-fix build running outside `cm`'s inner sandbox.

### Decision 2: Slim Job Image {#decision-2}

- **Implements:** [REQ-0001](spec.md#req-0001), [REQ-0007](spec.md#req-0007), [REQ-0008](spec.md#req-0008).
- **Choice:** `docker/gitlab.Dockerfile` is a digest-pinned slim Python image containing only `git` and `artifactstore`, `codemender`, `launcher[cloudrun]`, and `repohost[gitlab]` in an isolated virtualenv (no `cm`), avoiding pulling the multi-gigabyte runner image on every MR pipeline. `templates/codemender.yml` exports `report.sarif`, `report.md`, `findings/`, `fixes/`, and `cm-logs/` from `codemender-scan` and `verified/` from `codemender-verify` (`access: developer`, `when: always`, `expire_in: 7 days`); `cm-logs/` is held from `codemender-verify` until `cm-gitlab verify` is implemented so the job does not capture unrelated workspace files. For `CODEMENDER_LOG_LEVEL`, `cm-gitlab` reuses `codemender.log_format.parse_log_level` (defaulting unset, empty, or whitespace-only values to `info`, matching GitHub Actions) while still accepting `critical` for backward compatibility and clamping it to `error` at config-parse time for both host logging and `RunManifest.log_level` so `ERROR` diagnostics remain visible. Because `cm-gitlab` runs from a digest-pinned Layer 1 image, updating GitLab logging and `cm-logs/` staging requires rebuilding and re-pinning that image. Because `cm-gitlab` exports directly into the repository workspace, any pre-existing or committed `cm-logs/` entries are left in place rather than deleted (matching `findings/` and `fixes/`).

### Decision 3: Merged-Results Checkout & Git-Bundle/Override Hygiene {#decision-3}

- **Implements:** [REQ-0003](spec.md#req-0003), [REQ-0006](spec.md#req-0006), aligned with [Launcher](../launcher/design.md) & [CodeMender Runner System Design](../../systems/codemender-runner/design.md) Decision 2.
- **Choice:** `templates/codemender.yml` defaults `git_depth` to `"0"` so GitLab Runner clones full history natively (handling `CI_JOB_TOKEN`, proxy, and `CI_SERVER_TLS_CA_FILE`); `cm-gitlab find` verifies local `head`, `base`, and merge-base availability, detaches `HEAD` at `CI_MERGE_REQUEST_SOURCE_BRANCH_SHA` with hooks disabled and unsafe Git config keys overridden when GitLab Runner checked out a merged-results commit (`cm-gitlab verify` runs this same checkout check before snapshot reuse or bundling), delegates `shared/repo.bundle` packaging and repository hygiene to `Launcher.ensure_repo_snapshot()`, and dispatches Cloud Run tasks with `--cache-uri`, `--task-id`, and a task-bounded timeout only (zero environment variables).
- **Alternatives Considered:**
  - *Default `git_depth: "1"` with in-Python `git fetch`:* Re-implements GitLab Runner's clone auth, proxy, and custom CA transport inside Python and expands the `CI_JOB_TOKEN` attack surface, whereas `GIT_DEPTH: "0"` clones needed history before the job starts.

### Decision 4: Reporter Bot Token & Thread-Resolution-First Merge Gating {#decision-4}

- **Implements:** [REQ-0001](spec.md#req-0001), [REQ-0007](spec.md#req-0007), [REQ-0008](spec.md#req-0008) ([ADR-0004](../../../../../adr/ADR-0004.md), [RepoHost REQ-0005](../repohost/spec.md#req-0005)).
- **Choice:** `cm-gitlab` reads and posts MR notes with an optional non-Protected, Masked-and-hidden `api`-scoped Reporter token (`CODEMENDER_GITLAB_TOKEN`). When unset, `find` still scans and stages SARIF, while `verify` exits `1` on non-fork merge requests. Instead of setting commit statuses, `cm-gitlab find` defaults `CODEMENDER_FAIL_ON_FINDINGS` to `'false'` so the scan job exits `0` on findings. This pairs with GitLab's native **"All threads must be resolved"** merge check across Free, Premium, and Ultimate, or with Ultimate SARIF approval policies. Teams preferring strict pipeline failure can set `CODEMENDER_FAIL_ON_FINDINGS` to `'true'` so findings exit `1`.
- **Rationale:** `CI_JOB_TOKEN` cannot read bot user identity or write MR discussions, Protected variables miss feature-branch MR pipelines, and Reporter limits leaks to reading and commenting. Once `codemender-scan` exits `1`, a later manual `codemender-verify` job in the same pipeline cannot clear that failure. Defaulting `CODEMENDER_FAIL_ON_FINDINGS` to `'false'` keeps the pipeline green on findings so reviewers can verify, confirm `DISMISSED`, and resolve threads across all tiers. It also allows GitLab Ultimate to ingest `reports: sarif:` without extra configuration. MR discussion threads remain tied to posted fixes, and MR authors or Developers resolve threads manually. Unfixed findings (and scans with `CODEMENDER_FIX_ENABLED='false'`) open no discussion thread and stay only in the sticky summary note, so they bypass GitLab's "All threads must be resolved" check and cannot receive `@codemender verify` replies; teams that need unfixed findings to block merges can set `CODEMENDER_FAIL_ON_FINDINGS='true'`.
- **Alternatives Considered:**
  - *Open finding-only MR threads for unfixed findings:* Closes the thread-gating and `@codemender verify` gaps for unfixed findings, but increases MR comment volume and requires cross-host workflow, formatting, and deduplication changes outside this component.
  - *Default `CODEMENDER_FAIL_ON_FINDINGS='true'` (fail the scan job by default):* Enforces a tamper-resistant block via `"Pipelines must succeed"`, but prevents `codemender-verify` dismissals from unblocking a failing pipeline without code changes or maintainer override.
  - *Upgrade `CODEMENDER_GITLAB_TOKEN` to Developer to post commit statuses or auto-resolve threads:* Uses GitLab's external-CI Commit Status API inside a native CI job, fights its state machine, and grants an unprotected token repository write access.
  - *Separate retryable `codemender-gate` CI job:* Keeps the Reporter token, but adds a second job to every MR pipeline, uses MR comments as CI state, and requires manually retrying the gate job after `codemender-verify`.
  - *Rely solely on GitLab Ultimate SARIF approval policies:* Leaves GitLab Free and Premium projects without merge gating and depends on default-branch baseline scans, which are a non-goal.

### Decision 5: In-Process WIF Impersonation of Shared Coordinator Service Account {#decision-5}

- **Implements:** [REQ-0005](spec.md#req-0005).
- **Choice:** `cm-gitlab` writes `GCP_OIDC_TOKEN` and an `external_account` ADC file (`0600`, outside `$CI_PROJECT_DIR`) impersonating the shared coordinator `GCP_SERVICE_ACCOUNT` ([Terraform (GitLab) Decision 2](../terraform-gitlab/design.md#decision-2), [Terraform REQ-0004](../terraform/spec.md#req-0004)), since Cloud Run does not support federated principals directly.

### Decision 6: Deterministic MR + Commit Scan Prefix {#decision-6}

- **Implements:** [REQ-0008](spec.md#req-0008), [REQ-0009](spec.md#req-0009).
- **Choice:** Scans call the shared `build_gcs_cache_uri` helper to write under `gs://<bucket>/gitlab/<CI_PROJECT_ID>/prs/<mr_iid>/<head_sha>/`, using GitLab's numeric `CI_PROJECT_ID` and `CI_MERGE_REQUEST_IID`.
- **Rationale:** Using `CI_PROJECT_ID` keeps the project identifier a single safe path segment across nested GitLab subgroups and project renames, while reusing the shared cache URI helper without a GitLab-specific builder. Scoping by merge request keeps two merge requests on the same commit with different target branches from overwriting each other. A deterministic prefix lets retries and manual `codemender-verify` jobs reuse the cached repository bundle when warm (or re-bundle from a full clone if the transit cache expired).
- **Alternatives Considered:**
  - *Per-job subfolder with a pointer file:* Adds extra cache handles, extra objects, and pointer-write failure paths, and prevents retries from reusing the cached bundle.
  - *Commit-only `<CI_PROJECT_ID>/<head_sha>` prefix:* Lets two merge requests sharing a head commit against different target branches overwrite each other's scan state.
  - *Nested `CI_PROJECT_PATH` prefix:* Requires maintaining a separate GitLab URI builder instead of reusing `build_gcs_cache_uri`.

### Decision 7: MR Diff SHA-Tuple Positioning & Single-Hunk `suggestion:-N+0` {#decision-7}

- **Implements:** [REQ-0008](spec.md#req-0008), [REQ-0009](spec.md#req-0009) ([ADR-0004](../../../../../adr/ADR-0004.md)).
- **Choice:** `GitLabRepoHost` anchors MR diff discussions with the SHA tuple (`base_sha`, `start_sha`, `head_sha`) from the MR's live `diff_refs`, sending `new_line` on added lines, both `old_line` and `new_line` on unchanged context lines (GitLab rejects either alone), and GitLab's raw `old_path`/`new_path` so renamed files anchor. It fetches the MR `/diffs` once per scanned head, only after confirming `diff_refs.head_sha` matches that head. Tier 1 posts ` ```suggestion:-N+0 ` on the last replaced line; GitLab's 100-line cap, ineligible edits, or oversized bodies downgrade to an anchored patch discussion. A `400`/`422` rejection, a moved MR head, or a line outside the diff falls back to a top-level `POST /discussions` (not `/notes`, so overlap and `verify` replies thread), while `401`/`403`/`429`/`5xx` fail closed.
- **Alternatives Considered:**
  - *One suggestion per hunk, deleted on partial failure:* GitLab has no atomic multi-note write, so reviewers can see or apply half a fix, and [ADR-0004](../../../../../adr/ADR-0004.md) limits Tier 1 to single-hunk edits.
  - *Pinning to the scanned commit's older MR diff version (`/versions`) when someone pushes mid-scan:* Needs extra API calls and version matching for a rare case, and the push already starts a new pipeline that scans the new commit.

### Decision 8: Thread-Driven Manual Verification for Thread-Resolution Gating {#decision-8}

- **Implements:** [REQ-0008](spec.md#req-0008), [REQ-0009](spec.md#req-0009), [RepoHost REQ-0004](../repohost/spec.md#req-0004), [RepoHost REQ-0010](../repohost/spec.md#req-0010) ([ADR-0004](../../../../../adr/ADR-0004.md)).
- **Choice:** Reviewers reply `@codemender verify` on bot finding threads and click Play on the manual `codemender-verify` job. That job sets `needs: []`, `allow_failure: true`, and `resource_group: codemender-verify-$CI_MERGE_REQUEST_IID`. `cm-gitlab verify` rejects forks, validates config, checks that the pipeline's source commit still matches the live MR head, selects current finding threads with a non-bot `@codemender verify` reply, and skips findings with a completed verdict. If no eligible threads remain, it exits `0` without exchanging WIF credentials. Otherwise it authenticates via WIF, prepares the checkout, and runs parallel batch verification in `Workflow` bounded by `CODEMENDER_MAX_WORKERS`. `GitLabArtifactStore` finds the pipeline's `codemender-scan` job with `CODEMENDER_GITLAB_TOKEN` and downloads `report.sarif` once per batch with `CI_JOB_TOKEN`, never forwarding credentials across redirect hosts. Missing or unreadable artifacts fall back to bot notes; verdicts post in-thread and update the sticky summary without changing commit statuses or auto-resolving threads.

  `GitLabRepoHost` walks discussion replies chronologically so any bot-authored `failed` verification reply clears earlier `@codemender verify` requests. Retrying after a posted failure therefore requires a newer human `@codemender verify` reply (matching GitHub), while threads whose job crashed before replying remain eligible on the next run.
- **Rationale:**
  - GitLab CI has no MR-comment pipeline trigger without an external webhook receiver. Pairing thread replies with one detached manual job lets reviewers pick findings in the diff even after a failing scan.
  - Rejecting forks, stale pipelines (preventing older pipelines from marking findings `DISMISSED` on the live MR summary), and bot replies before WIF exchange avoids unnecessary cloud auth. GitLab's manual job permissions restrict who can start `codemender-verify` on non-fork merge requests, avoiding per-commenter member API calls; as a trade-off, clicking Play authorizes every queued non-bot thread currently on the MR, including threads queued by non-Developers who can comment.
  - Per-MR `resource_group` serialization and `CODEMENDER_MAX_WORKERS` prevent overlapping runs and bound parallelism without comment-based locks, TTL timers, or lock rollback. Because the full batch shares one 60-minute GitLab job while each verification sandbox allows up to 55 minutes, queuing more than 4 slow findings at the default `CODEMENDER_MAX_WORKERS=4` can hit the job timeout mid-batch; unfinished threads receive `Verification cancelled` (or `FAILED`) replies when cleanup runs and can be retried, or teams can raise `CODEMENDER_MAX_WORKERS`.
  - Extending shared `Workflow` in place avoids a parallel GitLab workflow class.
  - Fetching `report.sarif` with `CI_JOB_TOKEN` keeps `CODEMENDER_GITLAB_TOKEN` at the Reporter role, survives short GCS bucket TTLs (`reports_bucket_ttl_days`), and matches GitHub's two-tier `ArtifactStore` hydration.
  - Posting `DISMISSED` verdicts in-thread without auto-resolving keeps `CODEMENDER_GITLAB_TOKEN` at Reporter while fitting GitLab's "All threads must be resolved" merge check under the default `CODEMENDER_FAIL_ON_FINDINGS='false'`. Teams opting in to `CODEMENDER_FAIL_ON_FINDINGS='true'` accept that dismissed findings keep the failed scan job red until the code changes or a maintainer overrides.
- **Alternatives Considered:**
  - *External webhook receiver auto-triggering on MR comments:* Gives zero-click parity with GitHub, but forces every customer to deploy and secure an external webhook service outside GitLab CI templates.
  - *Dynamic child pipeline with one manual button per finding:* Avoids comment scraping, but generated child pipelines after a failing scan have sharp GitLab CI failure modes. They also require sanitizing untrusted finding labels in YAML and pull reviewers out of the diff view.
  - *Manual job with typed finding-selector variables (`CODEMENDER_VERIFY_FINDING`):* Simplest code, but GitLab does not pre-fill variables on individual manual jobs. Reviewers would have to open the job page and type both the variable name and finding ID by hand.
  - *Comment-based `in-progress` locks, 45-minute TTLs, and a per-MR cap:* Mirrors GitHub's webhook lock protocol, but adds lock-rollback complexity that GitLab's built-in `resource_group` serialization already prevents.
  - *Persisting dismissals in the transit cache so a retried scan unblocks the gate:* Turns a 7-day ephemeral transit cache into merge-gate state and forces reviewers to rerun a full static scan after verifying.
  - *Reading prior finding SARIF directly from the GCS transit cache:* Breaks when teams shorten GCS bucket retention (`reports_bucket_ttl_days`) below GitLab's 7-day artifact window and adds a GitLab-only hydration path to `Workflow`.
  - *Upgrading `CODEMENDER_GITLAB_TOKEN` to Developer to read scan artifacts:* Expands blast radius for an unprotected CI variable when `CI_JOB_TOKEN` already inherits the Developer+ role of whoever runs the manual job.
  - *Auto-retrying failed threads without a new comment (or splitting transient vs. permanent failure tags):* Saves one comment after a transient outage, but lets deterministic crashes loop on unrelated runs. Splitting failure types adds tag, formatter, and batch error-caching plumbing for little gain.

## Open Questions

1. **Per-project Cloud Run isolation ([Terraform REQ-0004](../terraform/spec.md#req-0004)):** Onboarded GitLab projects currently share one Cloud Run Job, runtime SA, and transit bucket, so a post-fix build running outside the Zone 3 inner sandbox could access another project's transit objects until Terraform provisions a per-project Cloud Run Job/runtime SA or bucket prefix IAM condition.
