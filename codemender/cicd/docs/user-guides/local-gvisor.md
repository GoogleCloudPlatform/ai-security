# Local Docker + gVisor (`runsc`)

## Overview

In Local Docker + gVisor mode (`execution_mode = "local"`), the `cm-runner`
container executes directly on the CI runner VM under Docker using the gVisor
(`runsc`) user-space kernel runtime for sandbox isolation and a local filesystem
artifact cache (`file://`).

For architecture specifications, see
[Terraform](../openspec/specs/tech/components/terraform/spec.md),
[ArtifactCache](../openspec/specs/tech/components/artifact-cache/spec.md), and the
[Distributed Execution and Transit System Design](../openspec/specs/tech/systems/distributed-execution-and-transit/design.md).

## How It Executes

1. **Single-SA WIF Authentication:** The CI runner exchanges its OIDC JWT for a
   short-lived Google Cloud credential impersonating `codemender-wif-sa`, which
   holds `roles/aiplatform.user` so `cm-runner` can call Vertex AI directly from
   the container. No Cloud Run Jobs or GCS transit buckets are used.
2. **gVisor (`runsc`) Kernel Isolation:** The CI orchestrator launches the
   [`runner.Dockerfile`](../../docker/runner.Dockerfile) container under Docker
   with `--runtime=runsc`, isolating candidate builds and verification inside
   gVisor's user-space kernel alongside CodeMender's inner `permissive-closed`
   sandbox.
3. **Local Filesystem Artifact Cache (`file://`):** Intermediate SARIF findings
   (`findings/*.sarif`), candidate patches (`fixes/*.diff`), and verification
   reports (`verified/*.sarif`) are staged on the runner host's local disk and
   persisted as CI pipeline artifacts across `find-diff`, `fix`, and `verify`
   runs.

## Terraform Configuration

To provision the Google Cloud identity resources for Local Docker + gVisor mode,
set the following in `terraform/terraform.tfvars`:

```hcl
execution_mode = "local"
```

When `execution_mode = "local"`, Terraform provisions `module.wif` (the
Workload Identity Pool, OIDC Provider, and `codemender-wif-sa` with
`roles/aiplatform.user`) and `module.github` (GitHub OIDC trust scoping and
optional repository CI secret/variable bootstrapping), and skips `module.gcp`.

See the
[Terraform Infrastructure Guide (`../../terraform/README.md`)](../../terraform/README.md)
for provisioning instructions, authentication options, and the full input and
output reference tables.

## Manual Setup Steps (Under the Hood)

> [!NOTE]
> You do not need to run these steps manually when using the
> [Terraform module (`../../terraform/README.md`)](../../terraform/README.md)
> and turnkey CI integrations. They are documented here so you can understand
> what is configured under the hood or pre-configure custom self-hosted runner
> VMs.

### 1. Workload Identity Federation & IAM (`roles/aiplatform.user`)

- Provision a Google Cloud Workload Identity Pool and OIDC Provider configured
  to trust your CI platform's OIDC issuer and repository/project claims.
- Create a dedicated service account (`codemender-wif-sa`), grant it
  `roles/aiplatform.user` on the target Google Cloud project, and bind
  `roles/iam.workloadIdentityUser` to the Workload Identity Pool principal set.

### 2. Docker & gVisor (`runsc`) Runtime on the Runner Host

- Install Docker and the gVisor `runsc` binary on the Linux CI runner VM (ephemeral hosted runners can install `runsc` dynamically during job setup; persistent self-hosted runner VMs can pre-install `runsc`).
- Register `runsc` in `/etc/docker/daemon.json` and restart Docker:

  ```json
  {
    "runtimes": {
      "runsc": {
        "path": "/usr/local/bin/runsc"
      }
    }
  }
  ```

  ```bash
  sudo systemctl restart docker
  docker run --rm --runtime=runsc hello-world
  ```

### 3. Build & Push Your Runner Container Image

Because this repository distributes source files only (no prebuilt images are
published to GHCR), build
[`runner.Dockerfile`](../../docker/runner.Dockerfile) and push it to your own
container registry (for example, your organization's GHCR namespace or Google
Artifact Registry) before running `.github/actions/codemender-local`:

```bash
cd codemender/cicd
make build-runner RUNNER_IMAGE=<your-registry>/codemender-runner:<tag>
docker push <your-registry>/codemender-runner:<tag>
```

- **Automate image builds:** Instead of building manually, you can automate
  rebuilds and registry pushes in CI. Copy
  [`codemender-cicd-build-image.yml`](../../.github/workflows/codemender-cicd-build-image.yml)
  if your repository is a copy of `codemender/cicd/`, or
  [`codemender-cicd-build-image-upstream.yml`](../../.github/workflows/codemender-cicd-build-image-upstream.yml)
  to auto-publish from upstream `GoogleCloudPlatform/ai-security` to your
  repository's GHCR namespace (`ghcr.io/<owner>/<repo>/codemender-runner`), or
  use a Cloud
  Build trigger with [`cloudbuild.yaml`](../../cloudbuild.yaml) for Artifact
  Registry. See
  [Automated Container Build & Publishing in `../../docker/README.md`](../../docker/README.md#3-automated-container-build--publishing)
  for setup details.
- See
  [Building Images in `../../docker/README.md`](../../docker/README.md#building-images)
  for additional build flags (such as `CM_VERSION`) and local verification
  commands.
- Orchestrated local runs invoke the default `cm-worker` entrypoint
  (`--cache-uri file:///cache --task-id <id>`) under `--runtime=runsc` with the
  local cache directory mounted at `/cache`, while standalone `cm-runner`
  commands (`find-diff`, `fix`, or `verify`) pass `--entrypoint cm-runner` with
  the repository and output directories mounted.

### 4. Configure Your Orchestration Platform

- Configure your CI/CD orchestration platform with the provisioned Workload
  Identity Provider resource name, service account email, Google Cloud project
  ID, and the `runner_image` URI you pushed above (via the `runner_image` action
  input or the `CODEMENDER_RUNNER_IMAGE` repository variable). If your image is
  in a private registry other than GHCR, authenticate Docker to that registry
  before invoking `.github/actions/codemender-local`.
- Return to your orchestration platform setup guide in
  [Choose Your Orchestration Platform (`../../README.md`)](../../README.md#step-1-choose-your-orchestration-platform)
  to enable workflows on your repositories.
- CodeMender telemetry includes an anonymous ID (`cm-runner`) indicating that
  the request came from a CI/CD pipeline. To opt out, see
  [Telemetry](../../README.md#telemetry).
- For log locations, current local Docker diagnostic limitations, and common
  setup playbooks, see the [Troubleshooting Guide](troubleshooting.md).
