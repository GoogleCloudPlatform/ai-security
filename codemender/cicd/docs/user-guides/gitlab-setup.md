# CodeMender GitLab CI: Setup & Usage Guide

CodeMender scans GitLab merge requests using Google Cloud Run Jobs (there is no local Docker or gVisor mode). It posts a summary note and one-click fix suggestions on each merge request, and saves the scan reports as job artifacts.

For architecture and security details, see the [GitLab](../openspec/specs/tech/components/gitlab/spec.md), [Terraform (GitLab)](../openspec/specs/tech/components/terraform-gitlab/spec.md), and [RepoHost](../openspec/specs/tech/components/repohost/spec.md) component specifications.

Setup takes four steps:

1. [Check prerequisites](#step-1-check-prerequisites)
2. [Set up infrastructure, bot token, and runner image](#step-2-set-up-infrastructure-bot-token-and-runner-image)
3. [Add CodeMender to your pipeline](#step-3)
4. [Customize fixes, telemetry, and troubleshooting](#step-4-customize-fixes-telemetry-and-troubleshooting)

<a id="prerequisites"></a>

## Step 1: Check Prerequisites

Before you start, make sure you have:

- **Google Cloud and Terraform:** Complete the [general prerequisites](../../README.md#prerequisites) (a billed Google Cloud project with Vertex AI enabled, Terraform `>= 1.9`, and authenticated `gcloud` credentials).
- **GitLab permissions:** Choose whole GitLab groups, individual projects, or both. You need **Owner** access on any group you add, and **Maintainer** or **Owner** access on any individual project you add.
- **A GitLab token for Terraform:** Create a personal access token that can manage CI/CD variables on those groups or projects (a fine-grained token scoped only to CI/CD variables works). You will export it as `GITLAB_TOKEN` in your shell in Step 2.
- **Your GitLab group or project IDs:** Look up the numeric ID for each group or project you want to scan (shown under the three-dot menu at the top of the GitLab page, or in **Settings -> General**). If you use self-managed GitLab, also grab your HTTPS base URL for the `url` setting in Step 2.

> [!IMPORTANT]
> `allowed_group_ids` only matches a project's **immediate parent group**, not higher ancestor groups. For projects inside nested subgroups, use the immediate subgroup's numeric ID, or list the individual project IDs in `allowed_project_ids`.

## Step 2: Set Up Infrastructure, Bot Token, and Runner Image

GitLab CI runs scans only on Google Cloud Run Jobs using a regional location (never `"global"`). See the [Cloud Run Setup Guide](cloud-run.md) and [Terraform Guide](../../terraform/README.md#gitlab-ci-integration) for shared Cloud Run details and the full [inputs and outputs reference](../../terraform/README.md#inputs-and-outputs).

### 2.1 Run Terraform

Create `codemender/cicd/terraform/terraform.tfvars` with your Google Cloud project, region, and GitLab IDs. If you start by copying `terraform.tfvars.example`, comment out or delete the placeholder `github_*` lines in Section 3.1 (Terraform skips GitHub cleanly when those are omitted) and uncomment the `gitlab` block in Section 3.2.

```hcl
gcp_project_id = "your-gcp-project-id"
gcp_region     = "us-central1"
execution_mode = "cloud_run"

gitlab = {
  # Set allowed_group_ids, allowed_project_ids, or both.
  allowed_group_ids = ["42"]
  # allowed_project_ids = ["108"]
  # url = "https://gitlab.example.com"
}
```

Export your GitLab token and apply the configuration:

```bash
cd codemender/cicd/terraform
export GITLAB_TOKEN="glpat-..."
terraform init
terraform apply
```

Terraform sets up three things for you:

- Keyless Google Cloud sign-in (Workload Identity Federation) that only trusts merge request pipelines from your allowed groups and projects.
- The shared Cloud Run Job and Google Cloud Storage transit bucket.
- Six non-secret CI/CD variables added directly to your allowed GitLab groups and projects (listed under [Required Variables](#reference-template-inputs-and-ci-variables)).

If you prefer to enter those variables in GitLab by hand, run `terraform output gitlab_ci_variables` to print them. You can also reprint the follow-up checklist anytime with `terraform output next_step_gitlab_manual_setup`.

### 2.2 Add the Bot Token in GitLab

Add `CODEMENDER_GITLAB_TOKEN` directly in the GitLab UI so runtime credentials stay out of Terraform state. This token is optional if you only want job logs and SARIF reports. It is required for merge request comments, fix suggestions, and on-demand verification, because GitLab's default job token cannot post MR notes.

Under **Settings -> CI/CD -> Variables** at your target group or project level, create the variable:

- **Name:** `CODEMENDER_GITLAB_TOKEN`
- **Value:** A Project Access Token, Group Access Token, or bot account PAT with the **Reporter** role and **`api`** scope.
- **Flags:** Enable **Masked**, **Hidden**, **Unprotected** (so feature branches can read it), and **Raw** (so `$` characters are not expanded).

### 2.3 Build and Pin the Runner Image

No prebuilt GitLab runner image ships yet, so build [`docker/gitlab.Dockerfile`](../../docker/gitlab.Dockerfile) and push it to your GitLab Container Registry. GitLab Runner pulls images from the same project without extra configuration. If other projects share this image, add those consuming groups or projects to the image project's CI/CD job token allowlist.

Run the build from `codemender/cicd/`, not the repository root:

```bash
cd codemender/cicd
docker build -f docker/gitlab.Dockerfile -t <gitlab-registry>/<group>/<project>/codemender-gitlab:latest .
docker push <gitlab-registry>/<group>/<project>/codemender-gitlab:latest
```

Copy the immutable `@sha256:...` digest printed by `docker push`, or inspect it locally:

```bash
docker inspect --format='{{index .RepoDigests 0}}' <gitlab-registry>/<group>/<project>/codemender-gitlab:latest
```

You will pass that full `@sha256:` image reference in Step 3, because [`templates/codemender.yml`](../../templates/codemender.yml) rejects tags such as `:latest`. See [Container Packaging](../../docker/README.md) for more container build options.

<a id="step-3"></a>

## Step 3: Add CodeMender to Your Pipeline

Because [`templates/codemender.yml`](../../templates/codemender.yml) sits in a subdirectory rather than a project root, GitLab cannot include it as a native component. Mirror it to a shared GitLab project for multiple teams, or copy it into a single project.

### Option A: Shared GitLab Mirror (Recommended for Multiple Projects)

Mirror or copy `codemender/cicd/templates/codemender.yml` into a shared GitLab project (such as `<group>/ai-security`). Pin `ref:` to a release tag or commit SHA so upstream updates do not break pipelines unexpectedly.

Add the mirrored template to each project's `.gitlab-ci.yml`:

```yaml
stages:
  - test

include:
  - project: "<group>/ai-security"
    ref: "v1.0.0"
    file: "/templates/codemender.yml"
    inputs:
      image: "<gitlab-registry>/<group>/<project>/codemender-gitlab@sha256:<64-hex>"
      stage: "test"
      git_depth: "0"
```

Make sure the `stage` you pass (default `test`) appears in your `.gitlab-ci.yml` `stages:` list.

### Option B: Single-Project Copy

For a single repository, copy `codemender/cicd/templates/codemender.yml` to `.gitlab/codemender.yml` and include it locally:

```yaml
stages:
  - test

include:
  - local: "/.gitlab/codemender.yml"
    inputs:
      image: "<gitlab-registry>/<group>/<project>/codemender-gitlab@sha256:<64-hex>"
      stage: "test"
      git_depth: "0"
```

### How Scans Run and Gate Merges

- **Triggers:** Scans run automatically on merge request pipelines (including Merged Results pipelines). CodeMender skips fork MRs for security; merge train pipelines are not supported.
- **Merge gating:** `CODEMENDER_FAIL_ON_FINDINGS` defaults to `false`, so `codemender-scan` exits `0` when findings are reported. This pairs with GitLab's **All threads must be resolved** merge check (Free, Premium, and Ultimate) or GitLab Ultimate SARIF approval policies, while keeping pipelines green so reviewers can run verification and resolve dismissed threads. Because CodeMender only opens MR discussion threads for findings with a posted fix, findings without a fix (`❌ No fix`, `⚠️ Failed`, or scans with `CODEMENDER_FIX_ENABLED="false"`) appear only in the sticky summary note, so they neither block merges under **All threads must be resolved** nor support `@codemender verify`. Teams that want unfixed findings to block merges should set `CODEMENDER_FAIL_ON_FINDINGS` to `"true"` and enable **Pipelines must succeed**.
- **Self-managed and proxies:** The runner honors self-managed GitLab TLS certificates and standard `HTTPS_PROXY` and `NO_PROXY` proxy settings.

## Step 4: Customize Fixes, Telemetry, and Troubleshooting

### Automatic Fixes

Automated patch generation runs by default after each scan. Set `CODEMENDER_FIX_ENABLED` to `"false"` in `.gitlab-ci.yml` if you want scan results without fixes.

CodeMender delivers patches in two ways (see [ADR-0004](../adr/ADR-0004.md)):

- **One-click inline suggestions:** Small single-hunk fixes inside the merge request diff appear as inline suggestions you can apply directly in GitLab.
- **Patch comments:** Multi-hunk fixes, or fixes outside the merge request diff, appear as collapsible unified diff comments you can apply locally.

The summary note's `Fix` column shows the state of each finding:

| Status | Meaning |
| :--- | :--- |
| `⏳ Working` | Generating a candidate fix in Cloud Run. |
| `✅ Suggested` | Posted an inline one-click suggestion on the MR. |
| `📎 Patch` | Posted a unified diff patch comment on the MR. |
| `❌ No fix` | Could not generate a verified patch; does not fail the job alone. |
| `⚠️ Failed` | Fix job failed or timed out; does not fail the job alone. |
| `🚫 Dismissed` | On-demand verification checked the finding on the current MR commit and dismissed it as non-exploitable or a false positive, so reviewers can resolve the thread. |

### Repository Config (`.codemender/`)

Add `.codemender/config.yaml` and `.codemender/command_policy.yaml` to customize build commands, excluded paths, and command policies. See the [CodeMender project configuration docs](https://docs.cloud.google.com/gemini-enterprise-agent-platform/agents/codemender/set-up-environment#project-configuration) for all options. Legacy root `.codemender.yaml` files are ignored.

```yaml
build:
  command: "pytest -q"
scan:
  exclude_dirs:
    - "third_party"
```

### On-Demand Verification

Reviewers can re-check specific findings on the current merge request commit using the manual `codemender-verify` job:

1. Reply `@codemender verify` on one or more bot finding threads in the merge request.
2. Click **Play** (or **Retry**) on the manual `codemender-verify` job in the MR pipeline.
3. Wait for the bot reply (`VERIFIED`, `DISMISSED`, `OPEN`, `FAILED`, or `Verification cancelled` with a pipeline job log link) on each thread. Once a finding is `DISMISSED`, CodeMender updates its `Fix` cell in the summary note to `🚫 Dismissed`, and you can manually resolve the thread.

Keep these rules in mind when running verification:

- **Token and permissions:** `CODEMENDER_GITLAB_TOKEN` is required. GitLab's manual job permissions control who can run `codemender-verify`; starting the job authorizes all queued non-bot finding threads currently on the MR, while bot-authored `@codemender verify` replies are ignored. Because `codemender-verify` sets `needs: []`, reviewers can still run it even when `codemender-scan` fails.
- **Skipped and retried findings:** Fork merge requests are skipped, and runs from an older pipeline after a newer commit has landed exit `0` without starting Cloud Run and direct you to the latest pipeline. Findings that already have a completed `VERIFIED`, `DISMISSED`, or `OPEN` verdict are skipped silently. If verification posts a `FAILED` or `Verification cancelled` reply, the manual job finishes with a non-blocking warning in the pipeline view; post a new `@codemender verify` reply and re-run `codemender-verify` to try again. If a run crashes before posting a reply, clicking **Retry** retries it automatically.
- **Batch timeout limit:** One `codemender-verify` job shares a 60-minute GitLab CI timeout while each verification sandbox can run up to 55 minutes. Queuing more than 4 slow findings at the default `CODEMENDER_MAX_WORKERS=4` can time out mid-batch and post `Verification cancelled` (or `FAILED`) replies on unfinished threads; raise `CODEMENDER_MAX_WORKERS` or run smaller batches.

### Telemetry

CodeMender sends an anonymous `cm-runner` team ID by default to indicate CI/CD origin (see [Telemetry](../../README.md#telemetry)).

On GitLab, setting `CM_TEAM_ID` in `.gitlab-ci.yml` has no effect. To change or remove the team ID, update your Cloud Run Job directly using your `CODEMENDER_CLOUD_RUN_JOB_NAME` and `CODEMENDER_GCP_REGION` values:

```bash
gcloud run jobs update codemender-runner \
  --region us-central1 \
  --update-env-vars CM_TEAM_ID=""
```

Future `terraform apply` runs reset this override on the Cloud Run Job, so rerun `gcloud run jobs update` after each apply.

### Reference: Template Inputs and CI Variables

**Template Inputs:**

| Input | Default | Description |
| :--- | :--- | :--- |
| `image` | *(required)* | Digest-pinned `@sha256:...` runner image |
| `stage` | `test` | Pipeline stage present in `stages:` |
| `git_depth` | `0` | Git clone depth (`0` fetches full history) |

**Optional Settings:** `CODEMENDER_FAIL_ON_FINDINGS` and `CODEMENDER_FIX_ENABLED` accept `true`/`1`/`yes` or `false`/`0`/`no`. `CODEMENDER_SCAN_ON_MR` requires the exact string `"false"` to skip jobs.

| Variable | Default | Purpose |
| :--- | :--- | :--- |
| `CODEMENDER_GITLAB_TOKEN` | `""` | Reporter `api` token for MR notes, fixes, and verification |
| `CODEMENDER_LOG_LEVEL` | `info` | Log level (`debug`, `info`, `warning`, `error`, `critical`) |
| `CODEMENDER_FAIL_ON_FINDINGS` | `false` | Fail the scan job when actionable findings remain |
| `CODEMENDER_FIX_ENABLED` | `true` | Generate candidate patches after scanning |
| `CODEMENDER_MAX_WORKERS` | `4` | Maximum parallel Cloud Run workers (`>= 1`) |
| `CODEMENDER_SCAN_ON_MR` | `true` | Set to `"false"` to skip CodeMender jobs |

Do not set `CODEMENDER_BACKEND` or any `CODEMENDER_SANDBOX_*` variable. Because GitLab runs strictly on Cloud Run Jobs, local-mode variables fail startup validation.

<details>
<summary><strong>Required Variables (Set Automatically)</strong></summary>

| Variable | Source | Description |
| :--- | :--- | :--- |
| `GCP_PROJECT_ID` | Terraform | Google Cloud project ID |
| `GCP_WIF_PROVIDER` | Terraform | Workload Identity Provider resource path |
| `GCP_SERVICE_ACCOUNT` | Terraform | Coordinator service account email |
| `CODEMENDER_GCS_TRANSIT_BUCKET` | Terraform | Bare GCS bucket name (no `gs://`) |
| `CODEMENDER_CLOUD_RUN_JOB_NAME` | Terraform | Cloud Run Job name |
| `CODEMENDER_GCP_REGION` | Terraform | Google Cloud region (never `global`) |
| `GCP_OIDC_TOKEN` | Template | Short-lived OIDC token minted by GitLab |

</details>

### Troubleshooting

1. **Feature branch cannot read CI variables:** Mark all CodeMender CI/CD variables **Unprotected**, because feature branches are usually unprotected.
2. **Sign-in fails for a project in a subgroup:** Add the immediate parent subgroup's numeric ID to `allowed_group_ids`, or list the project ID in `allowed_project_ids`.
3. **Scan fails to diff on shallow clones:** Keep `git_depth: "0"` so the source head, diff base, and common ancestor exist locally.
4. **Scan skipped on a fork MR or merge train:** CodeMender skips fork MRs for security, and merge train pipelines are not supported.

For symptom-based triage, log locations, Cloud Logging and GCS inspection commands, `fix` exit code 3, timeouts, and the escalation checklist, see the [Troubleshooting Guide](troubleshooting.md).
