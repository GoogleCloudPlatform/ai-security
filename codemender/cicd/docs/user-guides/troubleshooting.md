# CodeMender CI/CD: Troubleshooting Guide

Use this guide to diagnose why a CodeMender CI/CD run failed, did not run, or returned unexpected output, then fix it or gather the right details to escalate. For how the components fit together, see the [Component Overview](../../README.md#component-overview).

## Quick Triage

| What you see | First check | Jump to |
| :--- | :--- | :--- |
| Green GitHub job, red `CodeMender / Security Gate` | Open the PR summary comment; findings fail the gate, not the job. | [Green job with a red Security Gate](#green-job-with-a-red-security-gate-or-failed-gitlab-job) |
| Failed GitLab `codemender-scan` job (exit `1`) | Match the error line: findings detected, `cm-gitlab ...` startup error, or `scan failed`. | [Green job with a red Security Gate](#green-job-with-a-red-security-gate-or-failed-gitlab-job) |
| No run started, job `Skipped`, or green job with no PR comment | Check the trigger event, target branch, job filter, and `::notice::` lines. | [Scan did not run or posted no comment](#scan-did-not-run-or-posted-no-comment) |
| Green GitLab job, but no MR comment or fixes | Search the job log for `WARNING:` (usually `CODEMENDER_GITLAB_TOKEN`). | [Scan did not run or posted no comment](#scan-did-not-run-or-posted-no-comment) |
| Failed GitHub job, truncated PR banner, or `409` / `exit code 1` | Open the raw job log; check annotations stop at the first newline. | [Scan failed or PR banner is truncated](#scan-failed-or-pr-banner-is-truncated) |
| Fix row shows `❌ No fix` or `⚠️ Failed` | Confirm fixes are enabled first; then check whether `fix` exited `3`, failed, or failed to post. | [Fix shows `No fix` or `Failed`](#fix-shows-no-fix-or-failed) |
| `@codemender verify` got no reply or said `Verification worker failed` | Check whether a run started, was `Skipped`, or printed `::notice::Pre-flight skip:`. | [`@codemender verify` gave no reply or failed](#codemender-verify-gave-no-reply-or-failed) |
| Job cancelled at 60 min, `PR delta scan incomplete`, or exit `124` / `143` | Match the log line to find whether `cm`, the worker container, or CI timed out. | [Scan, fix, or job timed out](#scan-fix-or-job-timed-out-or-was-cancelled) |
| Auth, WIF, `401`, or `403` error | Check which step failed: WIF exchange, GCP/registry call, or GitHub/GitLab API. | [Auth, WIF, or `401`/`403` error](#auth-wif-or-401403-permission-error) |
| Missing merge-base, shallow clone, or rejected repository bundle | Check `fetch-depth` / `git_depth` and unsupported repo contents (`.gitmodules`, partial clones, symlinks). | [Checkout or bundle rejected](#checkout-shallow-clone-or-repository-bundle-rejected) |
| `Can't find 'action.yml'` or worker crashes immediately at startup | Check the `uses:` path and match the action/template ref to the runner image. | [Missing `action.yml` or image skew](#missing-actionyml-or-runner-image-version-skew) |
| Need full logs, `gcloud` commands, local repro, or handoff steps | Jump to the reference tools below. | [Find logs](#find-logs-and-artifacts) · [Operators](#inspect-cloud-run-logs-and-gcs-files-operators) · [Escalate](#escalate-an-issue) |

Each section below starts with checks inside your CI job log, then tells you when to ask a Google Cloud operator for Cloud Run logs or GCS files.

## Diagnose by Symptom

### Green job with a red Security Gate (or failed GitLab job)

Actionable findings are reported differently from tool errors, and differently on GitHub and GitLab:

- **GitHub Actions:** When the scan finds vulnerabilities and `CODEMENDER_FAIL_ON_FINDINGS` is enabled (the default), the workflow job exits `0` (green) and sets the `CodeMender / Security Gate` commit status to failed. Fix or dismiss the findings in the PR summary comment rather than debugging the workflow. To report without failing the gate, set `CODEMENDER_FAIL_ON_FINDINGS: 'false'` in workflow or job `env:` (it is not an action input).
- **GitLab CI:** `cm-gitlab` gates merge requests by job exit code, not commit status, so check the exact error line in the job log:
  - `CodeMender detected <N> actionable security finding(s)`: findings gate (not a tool error). Fix or dismiss the findings, or set `CODEMENDER_FAIL_ON_FINDINGS: "false"` to report without failing the pipeline.
  - `cm-gitlab configuration error:`: missing or invalid CI/CD variable (such as `GCP_OIDC_TOKEN`, `GCP_WIF_PROVIDER`, or disallowed `CODEMENDER_BACKEND` / `CODEMENDER_SANDBOX_*`). See [Auth, WIF, or `401`/`403` permission error](#auth-wif-or-401403-permission-error) and [GitLab CI Setup](gitlab-setup.md#reference-template-inputs-and-ci-variables).
  - `cm-gitlab transit cache error:` or `cm-gitlab launcher error:`: GCS bucket or Cloud Run Job configuration or IAM failure. See [Auth, WIF, or `401`/`403` permission error](#auth-wif-or-401403-permission-error).
  - `cm-gitlab: <message>`: repository checkout, shallow clone, fork/MR validation, or GitLab API error. See [Checkout, shallow clone, or repository bundle rejected](#checkout-shallow-clone-or-repository-bundle-rejected).
  - `CodeMender scan failed:`: worker or scan failure. See [Scan failed or PR banner is truncated](#scan-failed-or-pr-banner-is-truncated).

Per-finding `fix` failures mark that row `⚠️ Failed` in the summary table, but they do not fail the CI job on their own.

### Scan did not run or posted no comment

- **GitHub Actions: no workflow run started.** Check that the PR targets a branch listed under `pull_request.branches` (the sample workflow defaults to `[main, master]`) and that the event is `opened`, `synchronize`, or `reopened`.
- **GitHub Actions: job shows `Skipped`.** In the sample workflow, the job-level `if:` skips fork PRs even if fork write tokens are enabled in repository settings. See [Permissions & Fork Pull Request Security](../../.github/SETUP.md#permissions--fork-pull-request-security).
- **GitHub Actions: green job, no scan and no comment.**
  - Check for `::notice::CodeMender is not configured for this repository` in the `Check CodeMender configuration` step. Set `CODEMENDER_GCP_PROJECT_ID` (variable), `CODEMENDER_WORKLOAD_IDENTITY_PROVIDER` (secret), and `CODEMENDER_SERVICE_ACCOUNT` (secret).
  - Check the triggering event. If you invoke the action on an unsupported event (`push`, `workflow_dispatch`, `pull_request_target`, or `issue_comment`), preflight exits `0` silently with no notice.
- **GitLab CI: no `codemender-scan` job in the pipeline.** The template skips runs when `CODEMENDER_SCAN_ON_MR` is `"false"`, when the pipeline is a merge train or a fork MR, or when the pipeline source is not `merge_request_event`.
- **GitLab CI: green job, no MR comment or fixes.** Because `cm-gitlab` posts MR summaries as best effort, a missing, expired, or unauthorized (`401`/`403`) `CODEMENDER_GITLAB_TOKEN` logs `WARNING:` lines and skips MR comments without failing the job. Verify the token settings in [Auth, WIF, or `401`/`403` permission error](#auth-wif-or-401403-permission-error). (Reports still appear in job artifacts.)
- **Either platform: failed scan left no comment (or an old one).** When `find-diff` fails, CodeMender does not create or update the PR/MR summary comment. Check the failed CI job log instead.

### Scan failed or PR banner is truncated

- **Open the raw CI job log, not the PR check banner.** When `find-diff` fails with `receipt.error` empty (including exit code `3`), the CI step embeds up to 10,485,760 characters (~10 MiB for ASCII) of `runner.log` directly into the error message, writing two full copies (`Find command failed or timed out: ...` and `CodeMender scan failed: ...`) after the bounded tail. On GitHub Actions, the PR check annotation stops at the first newline (so the banner shows `CodeMender scan failed: find-diff failed with exit code <code> (status=<status>):` plus only the first line of `runner.log`, such as `init check [cm_binary] pass`), and when `CODEMENDER_FAIL_ON_FINDINGS` is enabled, the `CodeMender / Security Gate` error description is truncated to 140 characters.
- **Search from the bottom of `runner.log`.** Search for `Error:` or `[ERROR]` near the end of the block. Skip these routine, non-fatal lines unless nothing else failed:
  - `Sandbox violations detected during session:` for `/root/.codemender/config.yaml`, `/root/.codemender/audit.log`, or `<repo>/.git/index.lock`.
  - `No build command configured (running in headless environment). Post-fix verification will be skipped.`
  - `No artifacts will be uploaded.` on runs that exited before writing reports.
- **No `runner.log` in the CI log (or `WARNING Cloud Run Job execution failed: 409 ...`).** The worker exited before uploading `runner.log`, or the upload failed.
  - Note the `409 Task <execution>-task0 failed with exit code: <N>` line if present. `409` is Cloud Run's status for a non-zero container exit, not a lock conflict, and `<N>` is the real exit code (CI logs `exit code 1` whenever `receipt.json` is missing).
  - Have a GCP operator check Cloud Logging and GCS using [Inspect Cloud Run Logs and GCS Files (Operators)](#inspect-cloud-run-logs-and-gcs-files-operators) (including `137` for OOM kills and `FALLBACK LOG SPILL` for failed uploads).

### Fix shows `No fix` or `Failed`

- **`⚠️ Failed`:** Can happen in the worker (abnormal exit or 55-minute container timeout) or on the CI host after a successful worker run:
  - Check the CI job log first for `Failed to process remediation for finding ...` (an exception while posting the suggestion or patch comment to GitHub or GitLab; the worker's `runner.log` shows success) or a patch artifact exceeding the 10 MiB limit.
  - Otherwise, check the bounded `runner.log` tail in the CI job log (up to 64 KiB / 100 lines), or check for a Cloud Run `409` / timeout line. If parallel `fix` tasks failed on Cloud Run, the `409` warning omits the task ID; inspect GCS or describe each execution to match them.
- **`❌ No fix`:**
  - **Check whether fixes are enabled first.** When fixes are disabled (`fix: 'false'` on GitHub Actions; `CODEMENDER_FIX_ENABLED: "false"` on GitLab CI), every finding starts and stays `❌ No fix`. No fix worker runs, and no `tasks/fix-finding-NNN/` directory is created in GCS.
  - **When fixes are enabled (`cm-runner fix` exited `3`):** `cm-runner` has only three exit codes: `0` (success), `2` (usage error), and `3` (`FAILED`). On exit `3`, the worker leaves `receipt.error` empty and the CI step suppresses the `runner.log` tail spill, so a real failure (build error, auth/quota error, 50-minute `cm` timeout, or crash) looks identical to a genuine "no fix" in CI. (An empty or missing patch artifact on a `SUCCESS` receipt also maps to `❌ No fix`.)

**How to inspect an `❌ No fix` result (when fixes are enabled):**

1. **Cloud Run mode (GCP operator):** Map the PR/MR finding fingerprint to its sequential task ID (`fix-finding-001`, `fix-finding-002`, ...) using `shared/scan-meta.json` (see [Task IDs](#task-ids-and-gcs-paths)). Open `tasks/fix-finding-NNN/output/runner.log` in GCS or check Cloud Logging, then search for `[ERROR]` and these outcome lines:
   - **Genuine no fix:** `cm fix finished, but finding <id> is <status>, not FIXED. No patch was produced.`
   - **Unexpected empty diff (inspect or escalate):** `cm marked the finding FIXED, but the working tree has no changes.` This appears only after `cm` reports `FIXED` yet leaves no diff outside `.cm_project`, `.exploit`, and gitignored files. Treat it as a contradictory `cm` result rather than a normal "no fix".
   - **Real failure:** `'cm fix <id>' failed (exit <code>, error <err>).` (read the `cm fix stdout:` and `cm fix stderr:` lines logged immediately before it). Earlier exit-`3` failures during auto-`init`, `cm report`, or `cm report import` do not print that line, so searching `[ERROR]` catches them too.
2. **Local Docker + gVisor mode:** The temporary cache directory is deleted when the step exits and container stderr is discarded, so `runner.log` is gone after a `fix` exit `3`. Download the single-finding SARIF (for example, `findings/finding-001.sarif`) from the workflow artifact (default 3-day retention) and reproduce it with [Reproduce Locally with `cm-runner`](#reproduce-locally-with-cm-runner), or re-run in Cloud Run mode.

**If `runner.log` shows a build, missing-tool, or network error during `fix` (or `verify`):**
`cm`'s inner sandbox defaults to `permissive-closed` (no network access for agent commands), and the base [runner.Dockerfile](../../docker/runner.Dockerfile) includes only Python 3.11, Node.js 22 (with `npm`, `yarn`, and `pnpm`), Java 17 (Maven and Gradle), and Go 1.22.6. Build a custom image `FROM` `runner.Dockerfile` with your extra toolchains and dependencies pre-installed (see [Container Packaging](../../docker/README.md)). Local Docker mode does not forward `CODEMENDER_SANDBOX_NETWORK_PROFILE`, and `cm-gitlab` rejects `CODEMENDER_SANDBOX_*` variables.

### `@codemender verify` gave no reply or failed

On-demand verification applies to **GitHub Actions** only. On GitLab CI, `codemender-verify` is unavailable in this release and exits with an error even when `CODEMENDER_GITLAB_TOKEN` is set.

On GitHub Actions, match what happened in the **Actions** tab first:

- **No workflow run started:**
  - Top-level PR timeline comments fire `issue_comment`. The sample workflow subscribes only to `pull_request` and `pull_request_review_comment`. Reply directly inside a CodeMender inline finding review thread instead. (Even if a custom workflow subscribes to `issue_comment`, preflight exits `0` silently with no notice.)
  - Organization Repository Ruleset workflows do not trigger on `pull_request_review_comment`. See [Organization-Wide Rollout](../../.github/SETUP.md#organization-wide-rollout-fork--repository-rulesets).
- **Job shows `Skipped` (no step logs):** The sample workflow's job-level `if:` skips fork PRs, top-level review comments that are not replies (`in_reply_to_id == null`), comments that do not contain `@codemender verify`, and callers whose association is not `OWNER`, `MEMBER`, or `COLLABORATOR`. (Direct composite-action callers without that `if:` run preflight and log `::notice::Pre-flight skip:` for those cases instead.)
- **Job ran and exited `0` with no reply:** Search the `Pre-flight check` step for `::notice::Pre-flight skip:`. Common reasons that pass the job `if:` are:
  - A bot author triggered the comment.
  - The parent comment is not a trusted CodeMender finding thread (for example, a human comment or the summary comment).
  - `@codemender verify` is inside inline backticks, a fenced code block, or an HTML comment.
  - A verification is already locked in progress (see below).
  - *(Note: already-verified findings and hitting the 4-concurrent-verification limit per PR do post a thread reply.)*
- **Stuck `in-progress` reply (45-minute lock):** Preflight posts an `in-progress` reply before WIF auth, gVisor setup, Docker pull, or worker execution. If the job fails before the verify step updates it to `done` or `failed`, retries silently skip with `Verification already in-progress for finding <id>` for **45 minutes**, after which a new `@codemender verify` reply recovers the stale lock automatically.
- **Green job, thread reply says `Verification worker failed`:** Whenever `verify` posts a failure or cancellation reply, the workflow exits `0` with only a `::warning::` annotation. On exit code `3`, `receipt.error` is empty so the reply stays generic. Unlike `fix`, `verify` spills the bounded `runner.log` tail (up to 64 KiB / 100 lines) to the CI job log, so check the job log first (or GCS if you need the full log; note the [verify task ID and commit SHA rules](#task-ids-and-gcs-paths)).
- **Warning about falling back to bot comments:** If the original scan artifact expired (default 3 days) or `actions: read` is missing, `verify` logs a warning and reconstructs minimal SARIF from the CodeMender comment instead of failing with `403`. Grant `actions: read` or adjust `artifact_retention_days` if you want full SARIF retained longer.

### Scan, fix, or job timed out (or was cancelled)

Check which ceiling fired:

| Symptom in CI log | Limit hit | Result / status |
| :--- | :--- | :--- |
| Job cancelled before 60 min (GitHub Actions or GitLab CI) | On GitHub Actions, a newer push to the same PR cancelled the prior run via the workflow's `concurrency` group. On GitLab CI, `codemender-scan` sets `interruptible: true`, so a newer MR pipeline cancels it when **Auto-cancel redundant pipelines** is enabled. | Check the newer run. |
| Job cancelled at 60 min | Shared CI job ceiling (`timeout-minutes: 60` on GitHub; `timeout: 60 minutes` on GitLab) covering `find-diff` **and** all `fix` jobs combined. | Scan or fixes aborted mid-run. |
| `Error: PR delta scan incomplete: X/Y diff audit job(s) timed out (<file>): context deadline exceeded` | Per-file `cm` audit limit (10 min default, up to 20 min for files over 32 KB). One timed-out file fails the whole `find-diff`. | Exit `3`; `runner.log` is present. |
| `'cm find --diff=<base>' failed (exit None, error timed out after 1800.0 s)` | Whole-`find-diff` `cm` limit (30 min). | Exit `3`; `runner.log` is present. |
| `timed out after 3000.0 s` inside `fix` or `verify` `runner.log` | Inner `cm fix` or `cm verify` limit (50 min). | Exit `3` (`❌ No fix` on `fix`; generic failure reply + tail spill on `verify`). |
| Worker exit `124` (or `143` on Cloud Run) | Container ceiling: 35 min for `find-diff`, 55 min for `fix` / `verify`. | `find-diff` fails; `fix` shows `⚠️ Failed`; `verify` fails with tail spill if uploaded. |

**Understanding Cloud Run `124` vs. `143`:** When the CI step's polling timeout expires (35 min or 55 min), it calls Cloud Run `cancel_execution()` and returns `124` immediately without waiting for the container to handle `SIGTERM`, then checks GCS once right away. CI therefore normally logs `124` on Cloud Run timeouts even if the worker catches `SIGTERM` seconds later and uploads `runner.log` (and a `143` receipt) to GCS. Always wait a few seconds and check GCS on a Cloud Run `124`. Exit `143` reaches CI reliably only when Cloud Run stops the job itself first (for example, `runner_timeout` lowered below the container ceiling, or a manual cancel), or in the narrow race where the worker uploads `143` before CI reads GCS. Note that the CI launcher does not override the Cloud Run Job's own `timeout` (controlled by `runner_timeout` in Terraform, default `3600s`). In local Docker mode, timed-out containers are killed with `SIGKILL` (`124`), so `runner.log` is usually lost.

**How to fix or work around timeouts:**

- **Per-file or whole-`find-diff` timeout:** Check which file timed out and retry once if it looks transient. Split large PRs or MRs into smaller diffs (1-hop neighbor files also spawn audit jobs). On GitHub Actions, `diff_workers` (`1` to `16`, default `8`) increases concurrency across files, not the per-file limit (`cm-runner` does not expose `--diff-job-timeout` yet). On GitLab CI, `cm-gitlab` does not read `CODEMENDER_DIFF_WORKERS`, so concurrency stays at `8`.
- **Job cancelled at 60 minutes:** `fix` runs by default and each finding takes 10 minutes or more, sharing the 60-minute job budget with `find-diff`. Do not simply raise `timeout-minutes` past 60 minutes, because GCP WIF credentials expire after 1 hour. Instead:
  - Disable automatic fixes when scanning large changes (`fix: 'false'` on GitHub Actions; `CODEMENDER_FIX_ENABLED: "false"` on GitLab CI).
  - Or raise fix concurrency when more than 4 findings queue into waves (`max_parallel_fixes` on GitHub Actions; `CODEMENDER_MAX_WORKERS` on GitLab CI; watch CPU, memory, and disk when raising it in local Docker mode).

### Auth, WIF, or `401`/`403` permission error

Check which step failed in the CI job log: WIF token exchange, a GCP or registry call, or a repository-host API call.

- **GitHub Actions WIF exchange fails:**
  - Confirm `id-token: write` is set under `permissions:`.
  - Confirm `gcp_workload_identity_provider` is the full resource name (`projects/<num>/locations/global/workloadIdentityPools/<pool>/providers/<provider>`) and `gcp_service_account` is the WIF caller service account email.
  - Confirm the WIF pool `principalSet` is granted `roles/iam.workloadIdentityUser` **on** the WIF caller service account (required in both Cloud Run and local Docker modes), and confirm the provider's `attribute_condition` permits the calling repository or owner.
  - For fork PRs, GitHub withholds secrets and write tokens by default; see [Permissions & Fork Pull Request Security](../../.github/SETUP.md#permissions--fork-pull-request-security).
- **GitLab CI WIF exchange fails:**
  - Confirm all six Terraform-managed CI/CD variables (`GCP_PROJECT_ID`, `GCP_WIF_PROVIDER`, `GCP_SERVICE_ACCOUNT`, `CODEMENDER_GCS_TRANSIT_BUCKET`, `CODEMENDER_CLOUD_RUN_JOB_NAME`, `CODEMENDER_GCP_REGION`) are marked **Unprotected** so feature branches can read them.
  - Confirm `CODEMENDER_GCS_TRANSIT_BUCKET` is a bare bucket name with no `gs://` prefix or `/`.
  - For nested subgroups, `allowed_group_ids` matches only the **immediate parent group**, not higher ancestors. Use the immediate subgroup's numeric ID or list the project ID in `allowed_project_ids`.
- **GCP permission denied after WIF succeeds:**
  - First check for a Terraform `execution_mode` mismatch (`"cloud_run"` vs. `"local"`), because Terraform grants mutually exclusive IAM roles for the two modes.
  - **Cloud Run mode, WIF caller SA** (`codemender-wif-sa` or `codemender-gitlab-wif-sa`): verify job-scoped `roles/run.jobsExecutorWithOverrides` on the target Cloud Run Job, project-level `roles/run.viewer`, `roles/storage.objectUser` on the transit bucket, and `roles/iam.serviceAccountUser` (`iam.serviceAccounts.actAs`) scoped strictly to `codemender-runner-sa` (see [Cloud Run Setup](cloud-run.md)). Also verify you are targeting the intended bucket, job, and region (see [Locating bucket, job, and region](#locating-bucket-job-and-region)).
  - **Cloud Run mode, runtime SA** (`codemender-runner-sa`): verify `roles/aiplatform.user`, `roles/logging.logWriter`, and `roles/storage.objectUser` on the transit bucket.
  - **Local Docker + gVisor mode:** verify `codemender-wif-sa` has `roles/aiplatform.user` (see [Local Docker + gVisor](local-gvisor.md)).
- **Container registry permission denied (local Docker mode):** For private GHCR `runner_image` pulls, grant `packages: read` or pass `registry_token`. For other private registries, authenticate Docker before calling the action.
- **Repository-host API errors (`401`/`403`):**
  - **GitHub Actions:** confirm `contents: read`, `pull-requests: write`, `statuses: write`, and `actions: read` (for `@codemender verify` artifact downloads). When `CODEMENDER_FAIL_ON_FINDINGS` is enabled, missing `statuses: write` fails the job before `find-diff` starts.
  - **GitLab CI:** check `CODEMENDER_GITLAB_TOKEN` (Reporter role, `api` scope, **Masked**, **Hidden**, **Unprotected**, and **Raw**; see [GitLab CI Setup](gitlab-setup.md#22-add-the-bot-token-in-gitlab)).
- **Direct CLI auth errors:** confirm the mounted ADC file is valid, `GOOGLE_APPLICATION_CREDENTIALS` points to the in-container path, `GOOGLE_CLOUD_PROJECT` is set, and your principal has `roles/aiplatform.user`.

### Checkout, shallow clone, or repository bundle rejected

Before starting a worker container, the CI step validates the checkout and builds a Git bundle.

- **Shallow clone or missing merge-base (`find-diff`):**
  - *Errors:*
    - GitHub preflight: `Base commit <sha> not in shallow clone; attempting git fetch...` followed by `Base commit <sha> is not present in the local checkout. Set 'fetch-depth: 0' on actions/checkout.`
    - GitLab checkout: `The <label> <sha> (...) is missing from the local Git clone because the clone is too shallow.` or `Cannot find a common ancestor between merge request diff-base <sha> and source commit <sha> in the local Git clone...`
    - Bundling: `Base ref '<ref>' has no common merge-base with HEAD (shallow clone missing history).` (This can still happen on GitHub Actions if preflight fetches the base commit with `--depth=1` without enough history to reach `HEAD`.)
  - *Fix:* Set `fetch-depth: 0` on `actions/checkout` (GitHub), keep `git_depth: "0"` and `GIT_STRATEGY: "clone"` (GitLab), or run `git fetch --unshallow` / `git fetch origin <base-ref>` locally.
- **Other repository layouts rejected unconditionally during bundling:**
  - **Submodules** (`Submodules detected in repository snapshot.`): triggered whenever `.gitmodules` or `.git/modules` exists, even when `submodules: false` is set on `actions/checkout` or `GIT_SUBMODULE_STRATEGY: "none"` is set in GitLab's template.
  - **Partial clones** (`Partial clone detected in repository snapshot.`): remove partial-clone flags such as `filter: blob:none` or `promisor` settings so the checkout is a full clone.
  - **Git worktrees** (`Git worktree pointer files are not supported.`): triggered when `.git` is a file instead of a directory. Use a normal clone.
  - **Unsafe symlinks or special files** (`Absolute symlink target rejected`, `Symlink ... escapes repository root`, `Symlink loop detected`, or `Special device or FIFO file rejected in repository`): remove or replace absolute, backslash-containing, escaping, or looping symlinks, and any device nodes, FIFOs, or sockets in the checkout.

### Missing `action.yml` or runner image version skew

- **`Can't find 'action.yml', 'action.yaml' or 'Dockerfile'`:**
  - Verify `uses:` points to `GoogleCloudPlatform/ai-security/codemender/cicd/.github/actions/codemender@<commit-sha>` (or `.../codemender-local@<commit-sha>` for local gVisor).
  - For a local `./...` path, run `actions/checkout` first. Do not copy an action directory alone into another repository; both actions install sibling packages from `../../../packages`.
  - If you use a **Private** or **Internal** fork, enable **Settings → Actions → General → Access → Accessible from repositories in the organization** on the fork.
- **Worker exits immediately at startup (for example, Cloud Run exit `2` masked as `exit code 1`):**
  - The CI action or template ref is likely out of sync with the runner container image. Match the pinned GitHub action ref with the Cloud Run Job image or `runner_image` (or the GitLab template `image` with the Cloud Run Job image).
  - **Cloud Run image did not update after `terraform apply`:** Terraform sets `ignore_changes` on the Cloud Run Job container image after initial bootstrap. Update the image with `make deploy-cloudrun`, Cloud Build, or `gcloud run jobs update` (see [Container Packaging](../../docker/README.md#2-google-cloud-build--cloud-run-deployment-make-deploy-cloudrun)).
  - **Fork still tracking upstream `@main`:** If you forked `ai-security` without running `make init-fork` (or pinning a tag/SHA), your workflow still resolves actions from upstream `GoogleCloudPlatform/ai-security@main`. See [Organization-Wide Rollout](../../.github/SETUP.md#organization-wide-rollout-fork--repository-rulesets).
  - **Verify a runner image's default entrypoint locally:** Run `docker run --rm <runner-image> --help` without `--entrypoint` and confirm it prints `cm-worker` help accepting `--cache-uri` and `--task-id`. Reserve `--entrypoint cm-runner` for reproducing `cm-runner` commands directly.

## Find Logs and Artifacts

Full `runner.log` and `receipt.json` files are not uploaded as CI job artifacts yet. Where you look depends on your environment and Google Cloud access.

| Environment | Audience | Where to look | What is available |
| :--- | :--- | :--- | :--- |
| **GitHub Actions + Cloud Run** | Repo user | Workflow job log and artifact `codemender-report-pr-<pr-or-run-id>` (default 3-day retention) | CI logs at `INFO`, annotations, bounded `runner.log` failure tails (except `fix` exit `3`), and the full `find-diff` `runner.log` on unset-error failures. The artifact holds only `report.sarif`, `report.md`, `findings/*.sarif`, `fixes/*.diff`, and `verified/*.sarif`. |
| **GitHub Actions + Cloud Run** | GCP operator | Cloud Logging (`cloud_run_job`) and GCS transit bucket (default 7-day TTL) | `cm-worker` and `cm-runner` stderr logs (plus `cm` output after `cm` exits). Full `tasks/<task-id>/output/runner.log` and `receipt.json` under `gs://<bucket>/<owner>/<repo>/prs/<pr-number>/<head-sha>/`. |
| **GitHub Actions + Local Docker** | Repo user | Workflow job log and artifact `codemender-report-pr-<pr-or-run-id>` (default 3-day retention) | Same CI logs, tails, and report-only artifact when `cm-worker` finishes before exit. Container stdout/stderr pipes are discarded, containers run with `--rm`, and `RUNNER_TEMP/codemender-cache-*` is deleted on step exit. |
| **GitLab CI + Cloud Run** | Project user | Job log (`codemender-scan` / `codemender-verify`) and artifacts (`access: developer`, `when: always`, 7-day expiry) | CI logs (controlled by `CODEMENDER_LOG_LEVEL`), bounded tails (except `fix` exit `3`), and the full `find-diff` `runner.log` on unset-error failures. Artifacts hold `report.sarif`, `report.md`, `findings/`, and `fixes/` (`verified/` for verify). |
| **GitLab CI + Cloud Run** | GCP operator | Cloud Logging (`cloud_run_job`) and GCS transit bucket (default 7-day TTL) | `cm-worker` and `cm-runner` stderr logs. Full `tasks/<task-id>/output/runner.log` and `receipt.json` under `gs://<bucket>/gitlab/<numeric-project-id>/prs/<mr-iid>/<head-sha>/`. |
| **Direct `cm-runner` CLI** | Local user | Terminal stderr | Logs write to stderr; stdout carries structured output (such as SARIF, NDJSON events, or patches). Redirect stderr to save a file (see [Reproduce Locally](#reproduce-locally-with-cm-runner)). |

### Task IDs and GCS paths

- **`find`:** always `find`.
- **`fix`:** sequential IDs (`fix-finding-001`, `fix-finding-002`, ...), **not** the SARIF fingerprint shown in the PR/MR summary table or comment tags. Read `gs://<bucket>/<prefix>/shared/scan-meta.json` to map `finding-001` to its fingerprint.
- **`verify`:** `verify-<fingerprint>` whenever the finding ID matches `^[a-zA-Z0-9_-]+$`. If it contains other allowed characters such as `.` or `:`, the task ID falls back to `verify-verify_<16-hex-sha256>` (first 16 lowercase hex chars of the SHA-256 of the finding ID).
- **GitHub `verify` commit SHA:** on `pull_request_review_comment` runs, `<head-sha>` in the GCS prefix comes from `comment.commit_id` first, falling back to `pull_request.head.sha` (and then `GITHUB_SHA`).

### Locating Bucket, Job, and Region

- **GitHub Actions:** `cm-github` checks the action inputs `gcs_transit_bucket`, `cloud_run_job_name`, and `cloud_run_region` first (passed as `GCS_TRANSIT_BUCKET`, `CLOUD_RUN_JOB_NAME`, `CLOUD_RUN_REGION`), then the fallback **environment variables** `CODEMENDER_GCS_TRANSIT_BUCKET`, `CODEMENDER_CLOUD_RUN_JOB_NAME`, and `CODEMENDER_GCP_REGION`, and finally defaults to `codemender-reports-<project>`, `codemender-runner`, and `us-central1`. Note that the composite action does **not** auto-load `vars.CODEMENDER_*` repository variables into `env:`; if you invoke the action directly instead of copying the sample workflow, pass those values via `with:` or `env:`.
- **GitLab CI:** check `CODEMENDER_GCS_TRANSIT_BUCKET`, `CODEMENDER_CLOUD_RUN_JOB_NAME`, and `CODEMENDER_GCP_REGION` in CI/CD variables or Terraform outputs.

### Bounded failure tails and `FALLBACK LOG SPILL`

On non-zero worker exit, the CI step prints the last **64 KiB** (65,536 bytes), capped at the last **100 lines**, of `tasks/<task-id>/output/runner.log` directly to the CI job log. No tail appears when:

- The task is a `fix` task that exited `3`.
- The worker terminated before uploading `runner.log` (OOM kill, startup crash, or local Docker `SIGKILL` timeout).
- The upload failed inside the worker. In that case, `cm-worker` dumps `runner.log` to container stderr between these markers:

  ```text
  === [FALLBACK LOG SPILL: ArtifactCache sync failed (<reason>)] ===
  ...
  === [END FALLBACK LOG SPILL] ===
  ```

  In Cloud Run mode, search Cloud Logging for `FALLBACK LOG SPILL`. In local Docker mode, container stderr is discarded so that spill is lost.

### Log Verbosity (`CODEMENDER_LOG_LEVEL`)

- **GitHub Actions CI step:** fixed at `INFO`. Setting `log_level` or `CODEMENDER_LOG_LEVEL` does not change verbosity yet.
- **GitLab CI step:** applies `CODEMENDER_LOG_LEVEL` (`debug`, `info`, `warning`, `error`, or `critical`). `ERROR` logs stay visible even at `critical`.
- **Orchestrated worker containers:** always `INFO` (`log_level` is not forwarded to worker manifests yet).
- **`cm` CLI:** receives no extra verbosity flags from the runner.
- **Direct `cm-runner` CLI:** pass `--log-level debug` (or `info`, `warning`, `error`).

## Inspect Cloud Run Logs and GCS Files (Operators)

> [!IMPORTANT]
> **Save GCS logs before retrying the same commit.** GCS prefixes are keyed by `<pr>/<head-sha>` without a run ID, and Terraform disables bucket versioning. Re-running a job on the same commit overwrites `runner.log` and `receipt.json` in place.

Keep these two Cloud Run behaviors in mind before reading `receipt.json`:

- **Finding the execution name:** CI does not hold `roles/logging.viewer` and omits the Cloud Run execution ID at dispatch and on timeout (match those by job name, region, and UTC timestamp). On a non-zero container exit, CI logs `WARNING Cloud Run Job execution failed: 409 Task <execution>-task0 failed with exit code: <N> ...`. Drop the trailing `-task0` to get `<execution>`.
- **Synthesized `receipt.json` and OOM kills:** If the container exits without writing `receipt.json`, the CI step logs `Worker exited with code 1 but receipt unreadable` and writes a synthesized fallback `receipt.json` (`exit_code: 1` with `Worker process terminated abnormally with exit code 1.`, or `124` on timeout) back into GCS. `gcloud storage cat .../receipt.json` will therefore return a file rather than a 404. Always read the real exit code `<N>` from the `409` warning or `executions describe`. If `<N>` is `137` (`SIGKILL` / OOM), confirm the terminal condition in `executions describe` and increase `runner_memory` in Terraform (default `8Gi`).

1. List recent executions:

   ```bash
   gcloud run jobs executions list \
     --job=<job-name> \
     --region=<region> \
     --project=<project-id> \
     --limit=10
   ```

2. Inspect an execution's status, exit code, and terminal condition (such as OOM or timeout):

   ```bash
   gcloud run jobs executions describe <execution-name> \
     --region=<region> \
     --project=<project-id>
   ```

3. Read the latest worker logs (newest-first so `--freshness` applies and `--limit` keeps the trailing failure lines; pipe to `tac` on Linux or `tail -r` on macOS to read in order, or replace `--freshness` with `timestamp>="..."` for older logs or `--order=asc`):

   ```bash
   gcloud logging read \
     'resource.type="cloud_run_job" AND resource.labels.job_name="<job-name>" AND resource.labels.location="<region>" AND labels."run.googleapis.com/execution_name"="<execution-name>"' \
     --project=<project-id> \
     --freshness=2h \
     --limit=200 \
     --order=desc \
     --format='value(timestamp,severity,textPayload)'
   ```

4. Read `scan-meta.json`, list task outputs, and inspect `receipt.json` and `runner.log` in GCS (within the bucket TTL, default 7 days):

   ```bash
   # GitHub <prefix>: <owner>/<repo>/prs/<pr-number>/<head-sha>
   # GitLab <prefix>: gitlab/<numeric-project-id>/prs/<mr-iid>/<head-sha>
   # Optional: present after a successful scan (maps finding-001 to SARIF fingerprint)
   gcloud storage cat 'gs://<bucket>/<prefix>/shared/scan-meta.json'
   gcloud storage ls -r 'gs://<bucket>/<prefix>/tasks/'
   gcloud storage cat 'gs://<bucket>/<prefix>/tasks/<task-id>/output/receipt.json'
   gcloud storage cat 'gs://<bucket>/<prefix>/tasks/<task-id>/output/runner.log'
   ```

### Reproduce Locally with `cm-runner`

Keep `--out` and `runner.log` **outside** the repository clone so you do not dirty the working tree. `cm-runner fix` and `verify` refuse to run when `git status` reports any uncommitted or untracked file outside `.cm_project` and `.exploit` (unless gitignored), because `cm` starts with `git checkout HEAD -- . && git clean -fd`. The container also runs as `root`, and `fix` leaves the generated patch applied in `/workspace`, so always run against a **fresh clone or throwaway copy** checked out at the exact commit CI scanned (the PR/MR head SHA, or `comment.commit_id` for GitHub `verify`).

```bash
OUT_DIR="$(mktemp -d)"
# Replace <path-to-clean-clone> with a fresh clone checked out at the PR/MR head SHA
# (or comment.commit_id for verify), and <base-sha> with the PR/MR base commit SHA.
docker run --rm --runtime=runsc --cap-add SYS_ADMIN \
  --entrypoint cm-runner \
  -v "<path-to-clean-clone>:/workspace" \
  -v "${OUT_DIR}:/out" \
  -v "$HOME/.config/gcloud/application_default_credentials.json:/creds/adc.json:ro" \
  -e GOOGLE_APPLICATION_CREDENTIALS=/creds/adc.json \
  -e GOOGLE_CLOUD_PROJECT="<project-id>" \
  -e GIT_CONFIG_COUNT=1 -e GIT_CONFIG_KEY_0=safe.directory -e GIT_CONFIG_VALUE_0=/workspace \
  <runner-image> --log-level debug find-diff \
  --repo /workspace --base <base-sha> --out /out 2> "${OUT_DIR}/runner.log"
echo "exit=$? logs=${OUT_DIR}/runner.log"
```

To reproduce a single `fix` failure, make sure `<path-to-clean-clone>` is checked out at the scanned commit (so line numbers in the SARIF match), copy its SARIF file from the CI artifact (for example, `findings/finding-001.sarif`) into `${OUT_DIR}/`, and replace `find-diff --repo /workspace --base <base-sha> --out /out` with `fix --repo /workspace --finding /out/finding-001.sarif --out /out`.

## Known Diagnostic Limitations

- **No `cm-logs/` CI artifacts:** only reports, finding SARIFs, and patches are uploaded ([Find Logs and Artifacts](#find-logs-and-artifacts)).
- **Raw `runner.log` embedded in failed `find-diff` CI logs:** up to 10,485,760 characters are printed twice, while GitHub annotations and commit statuses are truncated ([Scan failed or PR banner is truncated](#scan-failed-or-pr-banner-is-truncated)).
- **Ephemeral local Docker diagnostics:** container stderr (including `FALLBACK LOG SPILL`) is discarded, cache directories are deleted on exit, and timeouts send `SIGKILL` before `runner.log` or `receipt.json` can flush.
- **Limited Cloud Run context in CI logs:** execution IDs are omitted at dispatch and on timeout, `409` warnings omit the task ID, Logs Explorer links and progress heartbeats are absent, and missing-receipt crashes report `exit code 1`.
- **Buffered `cm` output:** the worker buffers `cm` stdout and stderr until `cm` exits; an OOM kill or hard kill mid-run loses in-flight `cm` output even in Cloud Logging.
- **Late `runner.log` attachment:** `cm-worker` attaches the `runner.log` file handler after workspace setup (manifest fetch, bundle download, `git clone`, and finding fetch), so early setup failures append only the caught exception summary line.
- **Unclassified `fix` exit code `3`:** genuine "no fix" results and real failures look identical in CI logs and PR/MR tables ([Fix shows `No fix` or `Failed`](#fix-shows-no-fix-or-failed)).
- **Partial `CODEMENDER_LOG_LEVEL` support:** GitHub host logs and orchestrated worker containers stay at `INFO`, and `cm` receives no extra verbosity flags ([Log Verbosity](#log-verbosity-codemender_log_level)).
- **No automatic log file in direct CLI runs:** redirect stderr manually to keep a log file.
- **No GCS history across retries:** re-running on the same commit overwrites `runner.log` and `receipt.json` in place.

## Escalate an Issue

### What to Include

- **Environment and command:** CI host and backend (GitHub Actions + Cloud Run, GitHub Actions + local gVisor, GitLab CI + Cloud Run, or direct `cm-runner` CLI), plus command (`find-diff`, `fix`, or `verify`).
- **Symptom and failing step:** where the run failed (CI step, worker container, or `cm`) and the exact error message or bounded failure tail (including any `FALLBACK LOG SPILL` header).
- **Run identifiers:** CI run or job URL (for internal escalation), approximate UTC timestamp, PR or MR number, target commit SHA (or `comment.commit_id` for GitHub `verify`), and task ID (`find`, `fix-finding-NNN`, or `verify-<id>`).
- **Configuration versions:** pinned action or template ref, `runner_image` tag or `@sha256:` digest, `container_runtime`, `fetch-depth` or `git_depth`, and whether `.codemender/config.yaml` or `.codemender/command_policy.yaml` is present.
- **Operator details (Cloud Run):** Cloud Run Job execution name, `cm --version` (if available), and redacted `receipt.json` and `runner.log` excerpts.
- **Reproducibility:** whether retrying reproduces the same failure.

### What to Redact or Never Share

- **Credentials and tokens:** `GITHUB_TOKEN`, `CODEMENDER_GITLAB_TOKEN`, `GITLAB_TOKEN`, `registry_token`, OIDC JWTs, Google Cloud ADC JSON files, API keys, and proxy credentials.
- **Bearer headers and signed URLs:** strip `Authorization` headers and any temporary pre-signed storage links.
- **Sensitive repository data:** source code snippets, diffs, proprietary file paths, and unpatched vulnerability details. Because `runner.log` and Cloud Logging can contain `cm` output, build logs, and code paths, inspect and redact them before sharing. On failed `find-diff` runs, the raw CI job log can contain the full raw `runner.log` (and the GitHub check annotation and commit status keep prefixes of it), so redact those too.
- **Private identifiers (for public issues):** internal GCP project IDs or numbers, internal hostnames, internal URLs, internal issue tracker IDs, email addresses, and customer names.

### Where to Send It

- **Internal teams (no GCP access):** send the non-secret run details (UTC timestamp, repo, PR or MR number, commit SHA, task ID, CI job link, and redacted failure tail) to your team's GCP or platform operator so they can inspect Cloud Logging and GCS.
- **Public bug reports:** open a GitHub issue on `GoogleCloudPlatform/ai-security` after removing all secrets, private identifiers, and sensitive repository content.
- **Security vulnerabilities:** do not open a public GitHub issue. Follow the repository [Security Policy](../../../../SECURITY.md).
