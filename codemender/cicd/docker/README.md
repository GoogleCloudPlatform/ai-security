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
```

### 3. Automated Container Build & Publishing

To automate building and publishing your runner image instead of running
`make build-runner` and `docker push` manually:

- **GitHub Actions -> GHCR (recommended for Local Docker mode):** Copy the
  template workflow
  [`../.github/workflows/codemender-cicd-build-image.yml`](../.github/workflows/codemender-cicd-build-image.yml)
  into `.github/workflows/` in your fork or standalone repository (ensure
  GitHub Actions has `packages: write` enabled for the repository). On pushes
  to `main`, `v*` tags, or manual `workflow_dispatch` runs, it builds
  [`runner.Dockerfile`](runner.Dockerfile), verifies the `["cm-worker"]`
  entrypoint, `cm-runner` CLI, and Python package isolation, and publishes:
  - `ghcr.io/<owner>/codemender-runner:latest`
  - `ghcr.io/<owner>/codemender-runner:<commit-sha>`
  - An optional custom GHCR target URI when the `CODEMENDER_RUNNER_IMAGE`
    repository variable is set.
- **Google Cloud Build -> Artifact Registry:** Configure a Cloud Build push
  trigger against [`../cloudbuild.yaml`](../cloudbuild.yaml) (see Section 2
  above and [`../terraform/README.md`](../terraform/README.md)).

> **Note:** The upstream repository itself runs a verify-only workflow and does
> not publish prebuilt images to GHCR; operators automate builds in their own
> repository or GCP project using the templates above.
