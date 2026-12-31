# Container Packaging (`docker/`)

## Overview

The `docker/` directory contains the container image definitions used by
CodeMender Runner across supported execution environments:

| Dockerfile | Purpose | Used By |
| :--- | :--- | :--- |
| [`runner.Dockerfile`](runner.Dockerfile) | Unified sandbox worker image (`ENTRYPOINT ["cm-worker"]`) with `cm`, `cm-worker`, and `cm-runner`. | [Cloud Run Jobs](../docs/user-guides/cloud-run.md), [Local gVisor](../docs/user-guides/local-gvisor.md), and CLI runs. |
| [`gitlab.Dockerfile`](gitlab.Dockerfile) | GitLab CI orchestrator image (`ENTRYPOINT ["/usr/local/bin/cm-gitlab"]`) with `repohost[gitlab]`. | GitLab CI merge request pipelines. |

For more information, see:

- **Architecture Specification:**
  [Runner Container Packaging](../docs/openspec/specs/tech/components/runner-container-packaging/spec.md)
- **Execution Environment Guides:**
  - [Google Cloud Run Jobs + GCS Cache (`gs://`)](../docs/user-guides/cloud-run.md)
  - [Local Docker + gVisor (`runsc`)](../docs/user-guides/local-gvisor.md)
- **Troubleshooting:**
  - [Troubleshooting Guide](../docs/user-guides/troubleshooting.md)

## Building Images

All Docker builds use the **repository root** (`.`) as the build context so
workspace packages and entrypoints resolve cleanly.

### 1. Local Builds via `Makefile`

Run the following targets from the repository root (see
[`../Makefile`](../Makefile)):

```bash
# Build unified runner image (tagged codemender-runner:local)
make build-runner

# Build Cloud Run image tag from runner.Dockerfile (tagged codemender-cloudrun:local)
make build-cloudrun

# Build GitLab CI orchestrator image (tagged codemender-gitlab:local)
make build-gitlab

# Optional: override the CodeMender CLI (cm) release version (defaults to CM_DEFAULT_VERSION in docker/runner.Dockerfile)
make build-runner CM_VERSION=0.23.0

# Optional: omit unused language toolchains to reduce image size and CVE surface
docker build -f docker/runner.Dockerfile \
  --build-arg INSTALL_NODE=false \
  --build-arg INSTALL_JAVA=false \
  --build-arg INSTALL_GO=false \
  -t codemender-runner:slim .
```

To push your own image for Local Docker + gVisor GitHub Actions
(`.github/actions/codemender-local`), build with your registry URI and push:

```bash
make build-runner RUNNER_IMAGE=<your-registry>/codemender-runner:<tag>
docker push <your-registry>/codemender-runner:<tag>
```

Then pass `<your-registry>/codemender-runner:<tag>` via the `runner_image`
action input (or the `CODEMENDER_RUNNER_IMAGE` repository variable). For
private registries other than GHCR, authenticate Docker before calling
`.github/actions/codemender-local`.

Verify the container contract locally:

```bash
# Verify default worker entrypoint (cm-worker)
docker run --rm codemender-runner:local --help

# Verify standalone cm-runner CLI via --entrypoint cm-runner
docker run --rm --entrypoint cm-runner codemender-runner:local version

# Run a standalone diff scan locally under the gVisor (runsc) runtime
docker run --rm --runtime=runsc --cap-add SYS_ADMIN \
  --entrypoint cm-runner \
  -v "$(pwd):/workspace" \
  -v "$(pwd)/out:/out" \
  -v "$HOME/.config/gcloud/application_default_credentials.json:/creds/adc.json:ro" \
  -e GOOGLE_APPLICATION_CREDENTIALS=/creds/adc.json \
  -e GOOGLE_CLOUD_PROJECT="$GOOGLE_CLOUD_PROJECT" \
  -e GIT_CONFIG_COUNT=1 -e GIT_CONFIG_KEY_0=safe.directory -e GIT_CONFIG_VALUE_0=/workspace \
  codemender-runner:local find-diff \
  --repo /workspace \
  --base HEAD~1 \
  --out /out
```

### 2. Google Cloud Build & Cloud Run Deployment (`make deploy-cloudrun`)

When `execution_mode = "cloud_run"` and `auto_build_image = true` (default),
Terraform performs a one-time Day-0 bootstrap by submitting
[`../cloudbuild.yaml`](../cloudbuild.yaml) to Google Cloud Build (tagging both
`:initial` and `:latest`) if `:latest` does not yet exist in Artifact Registry.
Subsequent container updates are managed out-of-band by the optional Cloud Build
push trigger (`SHORT_SHA` commit tag), `make deploy-cloudrun`, or
`gcloud builds submit`.

To rebuild and update the `codemender-runner` Cloud Run Job after modifying
`packages/codemender`, `packages/launcher`, or `docker/`:

```bash
# Reads gcp_project_id, gcp_region, and resource_prefix from terraform/terraform.tfvars
make deploy-cloudrun

# Or pass project and region explicitly:
make deploy-cloudrun GCP_PROJECT_ID=my-gcp-project GCP_REGION=us-central1

# Optional: deploy an ad-hoc CodeMender CLI (cm) release override:
make deploy-cloudrun CM_VERSION=0.23.0

# Optional: omit unused language toolchains via Cloud Build substitutions:
gcloud builds submit --config=cloudbuild.yaml --project=<gcp-project> \
  --substitutions=_REGION=<region>,_REPO_NAME=<repo>,_INSTALL_NODE=false,_INSTALL_GO=false .
```

### 3. Automated Container Build & Publishing

To automate building and publishing your runner image instead of running
`make build-runner` and `docker push` manually:

Two GitHub Actions -> GHCR templates are provided (recommended for Local Docker
mode). Pick the one that matches how your repository holds the runner source:

- **Your repository is a copy of `codemender/cicd/` (local source):** Copy
  [`../.github/workflows/codemender-cicd-build-image.yml`](../.github/workflows/codemender-cicd-build-image.yml)
  into `.github/workflows/` (ensure GitHub Actions has `packages: write`
  enabled for the repository). On pushes to `main` that touch `packages/`,
  `docker/runner.Dockerfile`, or `.dockerignore`, on `v*` tags, or on manual
  `workflow_dispatch` runs (with optional `cm_version`, `cm_custom_url`,
  `install_node`, `install_java`, and `install_go` inputs), it builds
  [`runner.Dockerfile`](runner.Dockerfile) from your repository, verifies the
  `["cm-worker"]` entrypoint, `cm-runner` CLI, and Python package isolation, and
  publishes:
  - `ghcr.io/<owner>/codemender-runner:latest`
  - `ghcr.io/<owner>/codemender-runner:<commit-sha>`
  - An optional custom GHCR target URI when the `CODEMENDER_RUNNER_IMAGE`
    repository variable is set.
- **Your repository does not contain the runner source (upstream source):**
  Copy
  [`../.github/workflows/codemender-cicd-build-image-upstream.yml`](../.github/workflows/codemender-cicd-build-image-upstream.yml)
  to `.github/workflows/codemender-cicd-build-image-upstream.yml` on your
  repository's default branch (`main`). No edits are required for default
  usage; optional `# TODO (optional):` comments mark where you can customize the
  default branch, polling schedule, upstream fork, pinned `UPSTREAM_REF`, or
  optional language toolchain toggles (`INSTALL_NODE`, `INSTALL_JAVA`,
  `INSTALL_GO`).
  - **Source & Triggers:** Because GitHub Actions does not support native
    cross-repo push triggers (and the upstream repository cannot hold dispatch
    tokens for external consumer repositories), the workflow checks out the
    public `GoogleCloudPlatform/ai-security` repository (`codemender/cicd/`),
    polls upstream daily via `schedule` (`cron: '17 6 * * *'`), and skips
    rebuilding unless upstream runner inputs (`packages/codemender`,
    `packages/launcher`, `docker/runner.Dockerfile`, `.dockerignore`) or
    configured `INSTALL_*` toolchain toggles changed relative to the published
    image's `org.codemender.upstream-source-sha` OCI label. It also runs on
    pushes to `main` that touch
    `.github/workflows/codemender-cicd-build-image-upstream.yml`, on pull
    requests that touch that file (verify-only, no push), and on manual
    `workflow_dispatch` (with optional `upstream_ref`, `cm_version`,
    `cm_custom_url`, `install_node`, `install_java`, and `install_go` inputs).
    Note that GitHub only runs `schedule` triggers from your repository's default
    branch, pauses schedules after 60 days of inactivity on public repositories,
    and disables schedules by default on forks until enabled in the Actions tab.
  - **Verification & Publishing:** The workflow builds
    [`runner.Dockerfile`](runner.Dockerfile), verifies the `["cm-worker"]`
    entrypoint, `cm-runner` CLI, and Python package isolation, links the GHCR
    package to your repository via
    `org.opencontainers.image.source=https://github.com/<owner>/<repo>`, and
    publishes:
    - `ghcr.io/<owner>/<repo>/codemender-runner:latest` and
      `ghcr.io/<owner>/<repo>/codemender-runner:<upstream-commit-sha>` by
      default (repo-scoped to avoid collisions across repositories in the same
      organization), or
    - exclusively the `ghcr.io/*` URI in `vars.CODEMENDER_RUNNER_IMAGE` (plus
      `:<upstream-commit-sha>` in that package) when configured.
  - **Permissions & Consumer Setup:** Ensure your repository or organization
    Actions settings permit `GITHUB_TOKEN` package writes (`packages: write`).
    Newly created GHCR packages default to private visibility and inherit your
    repository's access permissions when linked. Set the
    `CODEMENDER_RUNNER_IMAGE` repository variable (for example,
    `ghcr.io/example-org/example-repo/codemender-runner:latest`) so
    `.github/actions/codemender-local` pulls the published image.

To publish to Artifact Registry instead, configure a Cloud Build push trigger
against [`../cloudbuild.yaml`](../cloudbuild.yaml) (see Section 2 above and
[`../terraform/README.md`](../terraform/README.md)).

> **Note:** The upstream repository itself runs a verify-only workflow and does
> not publish prebuilt images to GHCR; operators automate builds in their own
> repository or GCP project using the templates above.
