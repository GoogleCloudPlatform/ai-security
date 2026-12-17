# CodeMender CI/CD: Troubleshooting Guide

Use this guide to trace a single CodeMender CI/CD run, locate logs for your platform and backend, resolve common setup errors, and gather safe context when escalating an issue. It reflects the current behavior on `main`.

- [Execution Layers](#execution-layers)
- [Where Logs and Outputs Live](#where-logs-and-outputs-live)
- [Bounded Failure Tails in CI Logs](#bounded-failure-tails-in-ci-logs)
- [Log Verbosity (`CODEMENDER_LOG_LEVEL`)](#log-verbosity-codemender_log_level)
- [Inspecting Cloud Run Logs and GCS Transit Files (Operators)](#inspecting-cloud-run-logs-and-gcs-transit-files-operators)
- [Common Playbooks](#common-playbooks)
  - [Authentication, WIF, and Repository Tokens](#authentication-wif-and-repository-tokens)
  - [Shallow Clones and Missing Git History](#shallow-clones-and-missing-git-history)
  - [`fix` Exit Code 3 (Failed Fix Shown as "No Fix")](#fix-exit-code-3-failed-fix-shown-as-no-fix)
  - [Scan Timeouts (`PR delta scan incomplete`)](#scan-timeouts-pr-delta-scan-incomplete)
  - [Action Path and Version Mismatches](#action-path-and-version-mismatches)
- [Current Limitations](#current-limitations)
- [Safe Escalation Checklist](#safe-escalation-checklist)

## Execution Layers

CodeMender CI/CD runs across three execution layers separated by the `ArtifactCache` transit boundary (see the [Component Overview](../../README.md#component-overview)). Knowing which layer failed tells you where to look for logs.

![CodeMender CI/CD components](../../assets/components.svg)

| Layer | Component in Overview | What runs here | What fails here |
| :--- | :--- | :--- | :--- |
| **Layer 1: Outer host** | Repo Hosting and Action Runner | CI entrypoint (`cm-github` or `cm-gitlab`), `Workflow`, and `Launcher` (`CloudRunLauncher` or `LocalDockerLauncher`). Holds repository host credentials. | Preflight checks, Git checkout and bundling, WIF authentication, dispatch/polling errors, and PR or MR comment API errors. |
| **Transit boundary** | Artifact Cache | `ArtifactCache` carrying manifests, repository bundles, findings, `runner.log`, `receipt.json`, and patches between Layer 1 and Layer 2 (`gs://` in Cloud Run mode; temporary `file://` directory in local Docker mode). | Upload and download errors appear in whichever layer hit them (Layer 1 logs or `cm-worker` logs). |
| **Layer 2: Worker sandbox** | Isolated Execution Environment (`cm-worker` and `cm-runner`) | Ephemeral container (Cloud Run Job or local Docker + gVisor) running `cm-worker` and `cm-runner` (`find-diff`, `fix`, `verify`). Holds zero repository host credentials. | Workspace cloning from the bundle, manifest/input validation, timeouts, OOM kills, container startup crashes, and transit upload failures. |
| **Layer 3: `cm` binary** | Isolated Execution Environment (`cm`) | Upstream CodeMender CLI (`cm`) and its inner native sandbox. Has no direct access to the repository host or cloud storage. | Target-repository builds and tests, analysis/fix logic, `.codemender/` config issues, and Vertex AI model or API errors. |

Direct `cm-runner` CLI runs outside CI skip Layer 1 and `cm-worker`. They invoke `cm-runner` directly in your terminal or via `docker run --entrypoint cm-runner` (see [Container Packaging](../../docker/README.md)).

## Where Logs and Outputs Live

Full `runner.log` and `receipt.json` files are not exported to CI job artifacts yet. Where you inspect a run depends on your environment and whether you have Google Cloud access.

| Environment | Audience | Where to look | What is available today |
| :--- | :--- | :--- | :--- |
| **GitHub Actions + Cloud Run** | CI developer (repo read access) | Workflow job log and workflow artifact `codemender-report-pr-<pr-or-run-id>` (default 3-day retention) | Layer 1 logs on stderr at `INFO`, `::error::` / `::notice::` annotations, and bounded `runner.log` failure tails (up to 64 KiB / 100 lines, except `fix` exit 3). When `find-diff` fails with `receipt.error` unset (such as exit code 3), the error log also embeds the full `runner.log` (see below). The artifact contains only `report.sarif`, `report.md`, `findings/*.sarif`, `fixes/*.diff`, and `verified/*.sarif`. |
| **GitHub Actions + Cloud Run** | GCP operator (project IAM) | Cloud Logging (`cloud_run_job`) and GCS transit bucket (default 7-day TTL) | `cm-worker` and `cm-runner` stderr logs (plus `cm` output after `cm` exits) in Cloud Logging. Full `tasks/<task-id>/output/runner.log` and `receipt.json` in GCS under `gs://<bucket>/<owner>/<repo>/prs/<pr-number>/<head-sha>/` (or `branches/<sanitized-branch>/<head-sha>/`). |
| **GitHub Actions + Local Docker / gVisor** | CI developer (repo read access) | Workflow job log and workflow artifact `codemender-report-pr-<pr-or-run-id>` (default 3-day retention) | Layer 1 logs on stderr at `INFO`, runtime notice, and bounded `runner.log` failure tails (except `fix` exit 3) when `cm-worker` finishes before exit, plus the full `find-diff` `runner.log` when `find-diff` fails with `receipt.error` unset. Same report-only artifact. Container stdout and stderr pipes are discarded, containers run with `--rm`, and the temporary `RUNNER_TEMP/codemender-cache-*` directory is deleted when the step exits. |
| **GitLab CI + Cloud Run** | CI developer (project access) | Job log (`codemender-scan` / `codemender-verify`) and job artifacts (`access: developer`, `when: always`, 7-day expiry) | Layer 1 logs on stderr (controlled by `CODEMENDER_LOG_LEVEL`), bounded `runner.log` failure tails (except `fix` exit 3), and the full `find-diff` `runner.log` when `find-diff` fails with `receipt.error` unset. Artifacts contain `report.sarif`, `report.md`, `findings/`, and `fixes/` for scan (`verified/` for verify; on-demand verify is not enabled on GitLab in this release). |
| **GitLab CI + Cloud Run** | GCP operator (project IAM) | Cloud Logging (`cloud_run_job`) and GCS transit bucket (default 7-day TTL) | `cm-worker` and `cm-runner` stderr logs in Cloud Logging. Full `tasks/<task-id>/output/runner.log` and `receipt.json` in GCS under `gs://<bucket>/gitlab/<numeric-project-id>/prs/<mr-iid>/<head-sha>/`. |
| **Direct `cm-runner` CLI** (outside CI) | Local user | Terminal stderr | `cm-runner` writes formatted logs to stderr and reserves stdout for structured output (such as NDJSON events or patches). No `runner.log` file is written into `--out`; redirect stderr to save a file (for example, `2> runner.log`). |

Task IDs (`<task-id>`) follow three forms: `find`, `fix-<finding-id>`, and `verify-<finding-id>`. To locate `<bucket>`, `<job-name>`, and `<region>`:

- **GitHub Actions:** `cm-github` checks the `gcs_transit_bucket`, `cloud_run_job_name`, and `cloud_run_region` action inputs first (`GCS_TRANSIT_BUCKET`, `CLOUD_RUN_JOB_NAME`, `CLOUD_RUN_REGION`), then `CODEMENDER_GCS_TRANSIT_BUCKET`, `CODEMENDER_CLOUD_RUN_JOB_NAME`, and `CODEMENDER_GCP_REGION`, and falls back to `codemender-reports-<project>`, `codemender-runner`, and `us-central1` when none are set. Check Terraform outputs if you provisioned the stack with Terraform.
- **GitLab CI:** Check `CODEMENDER_GCS_TRANSIT_BUCKET`, `CODEMENDER_CLOUD_RUN_JOB_NAME`, and `CODEMENDER_GCP_REGION` in CI/CD variables or Terraform outputs.

## Bounded Failure Tails in CI Logs

When a worker finishes with a non-zero exit code, `Launcher` reads `tasks/<task-id>/output/runner.log` from `ArtifactCache` and prints its tail directly to Layer 1 stderr so it appears in the CI job log.

- **Size limit:** The last **64 KiB** (65,536 bytes), then at most the last **100 lines** of that slice.
- **Exception for failed `find-diff` runs:** When `find-diff` fails with `receipt.error` unset (including exit code `3`, where `cm-worker` leaves `error` empty), `Launcher.find()` also reads `runner.log` (capped at 10,485,760 characters, ~10 MiB for ASCII) into its `LauncherError` message. The raw CI job log receives the bounded tail plus two full copies of that log (`Find command failed or timed out: ...` and `CodeMender scan failed: ...`). On GitHub Actions, `::error::CodeMender scan failed: ...` writes the full text to the raw job log, while the PR check annotation stops at the first newline (showing `CodeMender scan failed: find-diff failed with exit code <code> (status=<status>):` plus only the first line of `runner.log`, such as `init check [cm_binary] pass`), so open the raw job log instead of trusting the banner. When commit-status gating is enabled on GitHub Actions (`CODEMENDER_FAIL_ON_FINDINGS`, `true` by default), the security-gate commit-status description (`state=error`) is truncated to 140 characters.
- **Finding the real error in a failed `find-diff` log:** Search for `Error:` or `[ERROR]` near the end of a `runner.log` block rather than reading from the top. Skip past these routine, non-fatal lines unless nothing else failed:
  - `Sandbox violations detected during session:` for paths such as `/root/.codemender/config.yaml`, `/root/.codemender/audit.log`, or `<repo>/.git/index.lock`.
  - `No build command configured (running in headless environment). Post-fix verification will be skipped.`
  - `No artifacts will be uploaded.` on failed scans that exited before writing reports.
- **When no tail appears:**
  - The task is a `fix` task that exited with code `3` (see [`fix` Exit Code 3](#fix-exit-code-3-failed-fix-shown-as-no-fix)).
  - `cm-worker` did not write or upload `runner.log` before terminating (for example, an OOM kill, a container startup crash, or a local Docker timeout killed with `SIGKILL`).
  - `ArtifactCache` upload failed inside the worker. On non-zero exit with an upload failure, `cm-worker` writes the log directly to container stderr between these marker lines:

    ```text
    === [FALLBACK LOG SPILL: ArtifactCache sync failed (<reason>)] ===
    ...
    === [END FALLBACK LOG SPILL] ===
    ```

    In Cloud Run mode, search Cloud Logging for `FALLBACK LOG SPILL`. In local Docker mode, that spill is lost because `LocalDockerLauncher` discards container stderr pipes.

## Log Verbosity (`CODEMENDER_LOG_LEVEL`)

How verbosity behaves today varies by layer and platform:

- **GitHub Actions (Layer 1):** `cm-github` currently configures logging at a fixed `INFO` level. Setting the `log_level` action input (or `CODEMENDER_LOG_LEVEL`) does not change GitHub host log verbosity yet.
- **GitLab CI (Layer 1):** `cm-gitlab` applies `CODEMENDER_LOG_LEVEL` (`debug`, `info`, `warning`, `error`, or `critical`) to Layer 1 host logs. Even when set to `critical`, `ERROR` logs remain visible.
- **Orchestrated workers (Layer 2):** `Launcher` does not yet copy `log_level` into the worker task manifest, so `cm-worker` always starts at `INFO`.
- **`cm` binary (Layer 3):** Verbosity settings stop at the runner and do not pass extra verbosity flags to `cm`.
- **Direct `cm-runner` CLI:** Pass `--log-level debug` (or `info`, `warning`, `error`) to adjust `cm-runner` stderr output locally.

## Inspecting Cloud Run Logs and GCS Transit Files (Operators)

CI does not hold `roles/logging.viewer`, and it omits the Cloud Run execution ID at dispatch and on timeout (match those runs by job name, region, and UTC timestamp). On a **non-zero container exit**, however, CI logs:

`WARNING Cloud Run Job execution failed: 409 Task <execution>-task0 failed with exit code: <N> ...`

- **Reading the `409` warning:** Drop the trailing `-task0` to pass `<execution>` directly into the `gcloud` commands below. The `409` status is Cloud Run's response for a failed task (non-zero container exit), not a lock conflict. When parallel `fix` tasks fail, the warning omits the task ID, so inspect `tasks/fix-<finding-id>/output/runner.log` in GCS or describe each execution to match them.
- **Masked exit codes when `receipt.json` is missing:** On Cloud Run, if the container exits before writing `receipt.json` (for example, an entrypoint/CLI mismatch or an OOM kill), CI logs `Worker exited with code 1 but receipt unreadable` and `Worker process terminated abnormally with exit code 1` even when the container returned another code. Read the actual exit code `<N>` from the `409` warning line (and `gcloud run jobs executions describe`) instead of trusting `exit code 1`.

1. List recent executions for the Cloud Run Job:

   ```bash
   gcloud run jobs executions list \
     --job=<job-name> \
     --region=<region> \
     --project=<project-id> \
     --limit=10
   ```

2. Check an execution's status, exit code, and terminal conditions (such as OOM or timeout):

   ```bash
   gcloud run jobs executions describe <execution-name> \
     --region=<region> \
     --project=<project-id>
   ```

3. Read the latest `cm-worker` and `cm-runner` stderr logs for that execution (ordered newest-first so `--freshness` applies and `--limit` keeps the trailing failure lines; pipe to `tac` on Linux or `tail -r` on macOS to read chronologically, or replace `--freshness` with a `timestamp>="..."` filter when searching older logs or using `--order=asc`):

   ```bash
   gcloud logging read \
     'resource.type="cloud_run_job" AND resource.labels.job_name="<job-name>" AND resource.labels.location="<region>" AND labels."run.googleapis.com/execution_name"="<execution-name>"' \
     --project=<project-id> \
     --freshness=2h \
     --limit=200 \
     --order=desc \
     --format='value(timestamp,severity,textPayload)'
   ```

4. List and read the per-task `receipt.json` and `runner.log` stored in GCS (within the bucket TTL, default 7 days):

   ```bash
   # GitHub <prefix>: <owner>/<repo>/prs/<pr-number>/<head-sha>
   # GitLab <prefix>: gitlab/<numeric-project-id>/prs/<mr-iid>/<head-sha>
   gcloud storage ls -r 'gs://<bucket>/<prefix>/tasks/'
   gcloud storage cat 'gs://<bucket>/<prefix>/tasks/<task-id>/output/receipt.json'
   gcloud storage cat 'gs://<bucket>/<prefix>/tasks/<task-id>/output/runner.log'
   ```

For direct CLI debugging of a container image locally, redirect stderr to a file and print the exit code while keeping stdout clean:

```bash
docker run --rm --runtime=runsc --cap-add SYS_ADMIN \
  --entrypoint cm-runner \
  -v "$(pwd):/workspace" \
  -v "$(pwd)/out:/out" \
  -v "$HOME/.config/gcloud/application_default_credentials.json:/creds/adc.json:ro" \
  -e GOOGLE_APPLICATION_CREDENTIALS=/creds/adc.json \
  -e GOOGLE_CLOUD_PROJECT="<project-id>" \
  -e GIT_CONFIG_COUNT=1 -e GIT_CONFIG_KEY_0=safe.directory -e GIT_CONFIG_VALUE_0=/workspace \
  <runner-image> --log-level debug find-diff \
  --repo /workspace --base HEAD~1 --out /out 2> runner.log; echo "exit=$?"
```

## Common Playbooks

### Authentication, WIF, and Repository Tokens

Auth failures happen at one of three hops: CI to GCP (WIF), GCP caller/worker IAM, or CI to the repository host API. Check the exact failing step in the CI job log first.

- **GitHub Actions WIF token exchange fails:**
  - Confirm `id-token: write` is set under `permissions:` in the calling workflow.
  - Confirm `gcp_workload_identity_provider` is the full resource name (`projects/<num>/locations/global/workloadIdentityPools/<pool>/providers/<provider>`) and `gcp_service_account` matches the WIF caller service account email.
  - Confirm the WIF provider's `attribute_condition` (for example, `assertion.repository_owner` or `assertion.repository`) permits the repository triggering the run.
  - If the PR comes from a fork, note that GitHub withholds secrets and write tokens by default. See [Permissions & Fork Pull Request Security](../../.github/SETUP.md#permissions--fork-pull-request-security).
- **GitLab CI WIF token exchange fails:**
  - Confirm all six Terraform-managed CI/CD variables (`GCP_PROJECT_ID`, `GCP_WIF_PROVIDER`, `GCP_SERVICE_ACCOUNT`, `CODEMENDER_GCS_TRANSIT_BUCKET`, `CODEMENDER_CLOUD_RUN_JOB_NAME`, `CODEMENDER_GCP_REGION`) are marked **Unprotected** so feature branches can read them.
  - Confirm `CODEMENDER_GCS_TRANSIT_BUCKET` is a bare bucket name without a `gs://` prefix or `/`.
  - For projects inside nested subgroups, remember `allowed_group_ids` matches only the **immediate parent group**, not higher ancestor groups. Use the immediate subgroup's numeric ID or list the project ID in `allowed_project_ids`.
- **GCP permission denied after WIF succeeds (Cloud Run mode):**
  - **WIF caller SA** (`codemender-wif-sa` or `codemender-gitlab-wif-sa`): verify job-scoped `roles/run.jobsExecutorWithOverrides` on the target Cloud Run Job, project-level `roles/run.viewer`, `roles/storage.objectUser` on the transit bucket, and `roles/iam.serviceAccountUser` (`iam.serviceAccounts.actAs`) scoped strictly to `codemender-runner-sa` (see [Cloud Run Setup](cloud-run.md)).
  - **Cloud Run runtime SA** (`codemender-runner-sa`): verify `roles/aiplatform.user`, `roles/logging.logWriter`, and `roles/storage.objectUser` on the transit bucket.
- **GCP or registry permission denied (Local Docker + gVisor mode):**
  - Verify `codemender-wif-sa` has `roles/iam.workloadIdentityUser` and `roles/aiplatform.user` (see [Local Docker + gVisor](local-gvisor.md)).
  - For private GHCR `runner_image` pulls, grant `packages: read` or supply `registry_token`. For other private registries, authenticate Docker before calling the action.
- **Repository host API errors (`401` / `403` or missing PR/MR comments):**
  - **GitHub Actions:** confirm `contents: read`, `pull-requests: write`, `statuses: write`, and `actions: read` (for `@codemender verify` artifact downloads).
  - **GitLab CI:** check `CODEMENDER_GITLAB_TOKEN` (Reporter role, `api` scope, **Masked**, **Hidden**, **Unprotected**, and **Raw**; see [GitLab CI Setup](gitlab-setup.md#22-add-the-bot-token-in-gitlab)). When unset, `cm-gitlab find` still runs for job logs and SARIF artifacts. Note that on-demand `cm-gitlab verify` is unavailable on GitLab in this release and exits with an error even when the token is set (without the token, it fails upfront during startup validation).
- **Direct CLI auth errors:** confirm the mounted ADC file is valid, `GOOGLE_APPLICATION_CREDENTIALS` points to the in-container path, `GOOGLE_CLOUD_PROJECT` is set, and the principal has `roles/aiplatform.user`.

### Shallow Clones and Missing Git History

Differential scans (`find-diff`) need both `HEAD`, the base commit, and their common merge-base in the local checkout before Layer 1 can build the repository bundle for Layer 2.

- **Typical errors in Layer 1 logs:**
  - GitHub Actions preflight: `Base commit <sha> not in shallow clone; attempting git fetch...` followed by `Base commit <sha> is not present in the local checkout. Set 'fetch-depth: 0' on actions/checkout.`
  - GitLab CI checkout (missing commit): `The <label> <sha> (...) is missing from the local Git clone because the clone is too shallow. Increase git_depth (GIT_DEPTH) or set git_depth: "0" to fetch full history.`
  - GitLab CI checkout (missing common ancestor when `git_depth` is greater than `0`): `Cannot find a common ancestor between merge request diff-base <sha> and source commit <sha> in the local Git clone (the clone is too shallow or the branches have unrelated histories). Increase git_depth (GIT_DEPTH) or set git_depth: "0" to fetch full history.`
  - Repository bundling: `Base ref '<ref>' has no common merge-base with HEAD (shallow clone missing history).` This can still happen on GitHub Actions if preflight fetches the base commit with `--depth=1` without enough history to connect it to `HEAD`.
- **How to fix:**
  - **GitHub Actions:** set `fetch-depth: 0` on `actions/checkout` in your scan workflow.
  - **GitLab CI:** keep `git_depth: "0"` (the template default) and `GIT_STRATEGY: "clone"` in your pipeline configuration.
  - **Direct CLI:** fetch missing history before running `find-diff` (for example, `git fetch --unshallow` or `git fetch origin <base-ref>`).

### `fix` Exit Code 3 (Failed Fix Shown as "No Fix")

Today, `cm-runner` uses only three exit codes: `0` (success), `2` (usage error), and `3` (`FAILED`). Because of how exit code `3` is currently handled across layers, a broken `fix` run looks identical to a genuine "no fix" result in CI:

1. `cm-runner fix` returns exit code `3` whenever it does not produce a patch. That includes both a genuine "no fix" and real errors (repository check errors, `cm` build or test failures, model/API auth or quota errors, `cm` timeouts, or crashes).
2. `cm-worker` leaves `receipt.error` empty (`null`) on exit code `3`.
3. `Launcher` suppresses the 100-line / 64 KiB failure-tail spill for `fix` tasks that exit with `3`, and `Workflow` records the finding as `No fix` instead of `Failed`.

**How to verify what actually happened:**

- **Cloud Run mode (GCP operator):** open `tasks/fix-<finding-id>/output/runner.log` in GCS (or the execution logs in Cloud Logging) and search for the outcome line:
  - **Genuine no fix:** `cm fix finished, but finding <id> is <status>, not FIXED. No patch was produced.` (or `cm marked the finding <id>, but the working tree has no changes.`).
  - **Real failure:** `'cm fix <id>' failed (exit <code>, error <err>).` followed or preceded by `cm fix stdout:` and `cm fix stderr:` lines showing the underlying build, auth, quota, or runtime error.
- **Local Docker + gVisor mode:** because the temporary `ArtifactCache` is removed when the step exits and container stderr is discarded, `runner.log` is not retrievable from CI after a `fix` exit `3`. Reproduce the finding with a direct `cm-runner fix` run (or re-run on Cloud Run mode) to inspect full output.

### Scan Timeouts (`PR delta scan incomplete`)

Differential scans fail the entire `find-diff` run (exit code `3`) if even one per-file audit job times out, even when the other jobs pass.

- **Symptom:** `Error: PR delta scan incomplete: X/Y diff audit job(s) timed out (<file>): context deadline exceeded` (and `timed out after <duration>`, typically `10m` to `20m` depending on file size), with `runner.log` present.
- **Compare with Layer 2 container timeouts:** A container timeout exits `124` (local Docker `SIGKILL`, or Cloud Run when no receipt is written, so `runner.log` is usually missing) or `143` (Cloud Run `SIGTERM` cancel, where `runner.log` is normally uploaded while buffered in-flight `cm` output is lost).
- **What to do:**
  - Check which file timed out and retry once if the stall looks transient.
  - Split large PRs or MRs into smaller diffs (1-hop neighbor files also spawn audit jobs).
  - On GitHub Actions, `diff_workers` (`1` to `16`, default `8`) increases concurrency across files, not the per-file timeout for a single slow file. The GitLab CI template does not expose `diff_workers`.
- **Current limits:** `cm` defaults to 10 minutes per file (scaling up to 20 minutes for files over 32 KB) inside a 30-minute `find-diff` limit (35-minute container ceiling, 60-minute job ceiling). `cm-runner` does not expose `--diff-job-timeout` yet.

### Action Path and Version Mismatches

- **Missing `action.yml`:** If GitHub Actions reports `Can't find 'action.yml', 'action.yaml' or 'Dockerfile'`, verify `uses:` points to `GoogleCloudPlatform/ai-security/codemender/cicd/.github/actions/codemender@<commit-sha>` (or `.../codemender-local@<commit-sha>` for local gVisor). When referencing a local `./...` path, run `actions/checkout` first. Do not copy the action directory alone into a consumer repository, because both actions install sibling packages from `../../../packages`.
- **Host and runner image version skew:** If a Cloud Run container exits `2` with a missing `receipt.json` (masked as `exit code 1`) or a worker fails immediately at startup, verify the CI entrypoint and runner image are built from compatible revisions (pinned GitHub action ref with the Cloud Run Job image or `runner_image`; GitLab CI `image` with the Cloud Run Job image). On Cloud Run, inspect Cloud Logging for the container's startup or CLI error. To verify a runner image locally (Cloud Run or local gVisor), invoke its default `cm-worker` entrypoint instead of overriding to `cm-runner`, for example `docker run --rm <runner-image> --help` (confirm it reports `cm-worker` and accepts `--cache-uri` and `--task-id`). Reserve `--entrypoint cm-runner` for reproducing `cm-runner` commands directly.

## Current Limitations

Keep these current behaviors in mind when debugging runs on `main`:

- **No downloadable `cm-logs/` CI artifacts:** only `report.sarif`, `report.md`, `findings/`, `fixes/`, and `verified/` are uploaded as CI artifacts.
- **Raw `runner.log` in failed `find-diff` errors:** when `find-diff` fails with `receipt.error` unset, `Launcher.find()` embeds up to 10,485,760 characters of `runner.log` in its error string and writes two full copies to the raw CI job log in addition to the bounded tail. On GitHub Actions, the PR check annotation stops at the first newline, and when commit-status gating is enabled the security-gate commit-status description is truncated to 140 characters.
- **Ephemeral local Docker diagnostics:** local gVisor runs delete `RUNNER_TEMP/codemender-cache-*` on exit, discard container stdout and stderr pipes (including `FALLBACK LOG SPILL` output), and stop timed-out containers with `docker kill` (`SIGKILL`) before `cm-worker` can flush `runner.log` or `receipt.json`.
- **Limited Cloud Run context in CI logs:** Layer 1 logs print the task ID and Cloud Run Job path at dispatch, and omit the execution ID at dispatch and on timeout (on non-zero container exits, `<execution>-task0` appears inside the `409` warning without the task ID). They also omit a Logs Explorer link, periodic progress heartbeats, and Cloud Run API terminal conditions on missing-receipt crashes (such as OOM kills), and report exit code `1` when `receipt.json` is missing.
- **Buffered `cm` output:** Layer 2 buffers `cm` stdout and stderr in memory until the `cm` process exits. If a container is OOM-killed or hard-killed mid-run, in-flight `cm` output is lost even in Cloud Logging.
- **Late `runner.log` file handler:** `cm-worker` attaches the `runner.log` file handler after workspace setup (manifest fetch, bundle download, `git clone`, and finding fetch). Early setup failures append only the caught exception summary line rather than full setup logs.
- **Unclassified `fix` exit code 3:** failed `fix` runs cannot be separated from clean "no fix" results in CI logs or PR/MR summaries (see above).
- **Partial `CODEMENDER_LOG_LEVEL` support:** GitHub host logging stays at `INFO`, and `log_level` does not propagate to orchestrated `cm-worker` containers or `cm`.
- **No automatic file logging for direct CLI runs:** `cm-runner` writes logs only to terminal stderr unless you redirect it yourself.

## Safe Escalation Checklist

### What to Include

- **Environment and workflow:** CI host and backend (GitHub Actions + Cloud Run, GitHub Actions + local gVisor, GitLab CI + Cloud Run, or direct `cm-runner` CLI), plus command (`find-diff`, `fix`, or `verify`).
- **Symptom and failing layer:** which layer failed (if known) and the exact error message or bounded failure tail (including any `FALLBACK LOG SPILL` header).
- **Run identifiers:** CI run or job URL (for internal escalation), approximate UTC timestamp, PR or MR number, target commit SHA, and task ID (`find`, `fix-<finding-id>`, or `verify-<finding-id>`).
- **Configuration versions:** pinned action or template ref, `runner_image` tag or `@sha256:` digest, `container_runtime`, `fetch-depth` or `git_depth`, and whether `.codemender/config.yaml` or `.codemender/command_policy.yaml` is present.
- **Operator details (Cloud Run):** Cloud Run Job execution name, `cm --version` (if available), and the relevant redacted `receipt.json` and `runner.log` excerpt.
- **Reproducibility:** whether retrying reproduces the same failure.

### What to Redact or Never Share

- **Credentials and tokens:** `GITHUB_TOKEN`, `CODEMENDER_GITLAB_TOKEN`, `GITLAB_TOKEN`, `registry_token`, OIDC JWTs, Google Cloud ADC JSON files, API keys, and proxy credentials.
- **Bearer headers and signed URLs:** strip `Authorization` headers and any temporary pre-signed storage links.
- **Sensitive repository data:** source code snippets, diffs, proprietary file paths, and unpatched vulnerability details. Note that `runner.log` and Cloud Logging excerpts can contain `cm` output, build logs, and code paths. On failed `find-diff` runs, the raw CI job log itself (including the `::error::` command output on GitHub Actions) can contain the full raw `runner.log`, while the GitHub check annotation captures the error prefix plus the first line of `runner.log` and the commit-status description keeps a 140-character prefix, so inspect and redact them before sharing.
- **Private identifiers (for public issues):** internal GCP project IDs or numbers, internal hostnames, internal URLs, internal issue tracker IDs, email addresses, and customer names.

### Where to Send It

- **Internal teams (developer without GCP access):** send the non-secret run details (UTC timestamp, repo, PR or MR number, commit SHA, task ID, CI job link, and redacted failure tail) to your team's GCP or platform operator so they can check Cloud Logging and the GCS transit bucket.
- **Public bug reports:** open a GitHub issue on `GoogleCloudPlatform/ai-security` after removing all secrets, private identifiers, and sensitive repository content.
- **Security vulnerabilities:** do not open a public GitHub issue. Follow the repository [Security Policy](../../../../SECURITY.md).
