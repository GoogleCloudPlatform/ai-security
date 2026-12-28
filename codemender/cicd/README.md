# CodeMender CI/CD

CodeMender CI/CD is an orchestrator for
[CodeMender](https://cloud.google.com/security/codemender) for integrating
CodeMender's advanced AI security scanning in headless, scaled environments such
as in CI/CD pipelines. This orchestration provides:

1. **Predefined, customizable Workflows:** Turnkey integration for common use
   cases.
   - Provides default workflows for common use cases such as scanning pull and
     merge requests.
   - Easy setup via provided terraform configurations.
   - See [Supported Workflows](#supported-workflows) for this list of currently
     provided workflows.
   - See [Supported Environments](#supported-environments) for the environments
     currently supported.
1. **Building blocks for custom solutions:** Provide the toolkit for rapid
   adaptation to unique scenarios.
   - Provides modular components that can be adapted to each unique use case.
   - See [Component Overview](#component-overview) and
     [Supported Environments](#supported-environments) for more information.
1. **Stateless, ephemeral execution:** Manage the `cm` state so `find`, `fix`,
   and `verify` can run independently.
   - Supports horizontal scale & long timeouts to allow parallel `fix` or
     `verify`.
   - Enables multi-turn state across ephemeral runs so that `fix` or `verify`
     can be triggered asynchronously hours or even days after `find`.
1. **Defense-in-depth sandboxing:** Contain the powerful agent at multiple
   layers.
   - Utilize CodeMender’s native sandbox as a first line of isolation.
   - Strengthen this sandboxing with architecture support (e.g. VPC, gVisor) and
     environment isolation (dedicated projects, permission isolation).
   - Even if the agent escapes one layer of sandboxing, the impact is contained.

## How It Works

CodeMender CI/CD separates the lightweight orchestration plane (usually the
CI/CD runner) from sandboxed code execution. When the orchestration starts a
CodeMender job--e.g. on a Pull Request--the orchestrator packages the repository
checkout, dispatches the `cm-runner` container inside an isolated sandbox, and
posts the resulting findings and candidate patches to the appropriate location.

This is illustrated in the [Component Overview](#component-overview) section
below with the currently supported environments and workflows discussed in their
respective sections below.

### Component Overview

![Components](assets/components.svg)

CodeMender CI/CD uses four main components to keep repository credentials in
your CI control plane while isolating code execution inside an ephemeral
sandbox:

1. **Repo Hosting:** Your source control platform (e.g., GitHub, GitLab,
   Bitbucket). Pull/Merge Request events trigger CI runs, and the host's Status
   & Comments API surfaces scan summaries, commit statuses, and 1-click fix
   suggestions.
1. **Action Runner:** The lightweight orchestrator running inside your CI/CD
   pipeline (e.g., GitHub Actions, GitLab Runners). It checks out code,
   authenticates via Workload Identity Federation (WIF), stages inputs to the
   Artifact Cache, dispatches sandbox jobs, and publishes results back to the
   repository host.
1. **Artifact Cache:** Shared storage (Cloud Storage or local files) that passes
   **PR Diffs**, **Source Snapshots**, **SARIF Reports**, and **Fix Patches**
   between the Action Runner and the sandbox so `find`, `fix`, and `verify` can
   share state across independent runs.
1. **Isolated Execution Environment:** An ephemeral sandbox container (e.g.,
   Cloud Run, GKE, or local Docker + gVisor) that runs with zero repository
   credentials. Inside the container, **CM Runner** reads staged inputs from the
   Artifact Cache, runs the **CodeMender CLI** (`cm find --diff`, `cm verify`,
   `cm fix`), and writes reports and patches back to the cache.

### Supported Environments

CodeMender CI/CD pairs your CI/CD orchestration platform with your preferred
sandboxed execution environment:

- **Orchestration Platforms (CI/CD):**
  - **[GitHub Actions](.github/SETUP.md):** Turnkey reusable workflows and
    composite actions for pull request scanning, patching, and verification.
  - **[GitLab CI](docs/user-guides/gitlab-setup.md):** Turnkey pipeline
    template for merge request scanning, inline fix suggestions, and SARIF
    reporting on Google Cloud Run Jobs.
  - **[Custom CI & CLI](packages/codemender/README.md):** Modular CLI and
    library building blocks
    ([`packages/launcher/`](packages/launcher/README.md),
    [`packages/repohost/`](packages/repohost/README.md)) for integrating with
    other CI systems or custom automation.
- **Sandboxed Execution Environments:**
  - **[Google Cloud Run Jobs](docs/user-guides/cloud-run.md):** Serverless,
    horizontally scalable container execution backed by Cloud Storage (`gs://`)
    and keyless Workload Identity Federation (WIF) via
    [Terraform](terraform/README.md).
  - **[Local Docker + gVisor](docs/user-guides/local-gvisor.md):** Runs the
    sandbox container directly on a dedicated CI runner VM using the gVisor
    (`runsc`) kernel and a local file cache (`file://`). Currently GitHub
    Actions only.
  - **[Custom Container Runtimes](docker/README.md):** Standard worker image
    portable to GKE or other container platforms.

### Supported Workflows

CodeMender CI/CD provides two turnkey Pull/Merge Request workflows out of the
box, along with modular building blocks for custom workflows:

- **Pull / Merge Request Scan & Fix (`find --diff` + `fix`):** On a pull or
  merge request, scans the changed code against the base branch (`find --diff`).
  It updates the summary comment and reports the result (commit status on GitHub,
  job exit code on GitLab). When enabled, it launches parallel sandbox jobs
  (`fix`) to generate candidate patches and 1-click suggestions.
- **On-Demand Verification (`@codemender verify`):** Triggered asynchronously
  when a reviewer comments `@codemender verify` on a finding—even hours or days
  after the initial scan. Runs an exploitability check against the cached
  snapshot in the sandbox, replies on the review thread, and automatically
  dismisses false positives.
- **[Custom Workflows](packages/codemender/README.md):** Compose the
  standalone `cm-runner` stages (`find`, `fix`, `verify`) and
  [`packages/launcher/`](packages/launcher/README.md) building blocks to build
  custom scanning, triage, or remediation pipelines.

## Getting Started

### Prerequisites

Before provisioning CodeMender CI/CD, confirm that you have:

- **Google Cloud Project:** A Google Cloud project with billing enabled and
  Vertex AI API access for CodeMender.
- **Terraform & Google Cloud SDK:** Terraform (`>= 1.9`) and the Google Cloud
  SDK (`gcloud`) authenticated (`gcloud auth application-default login`) for
  one-time infrastructure provisioning.
- **Repository Host Authentication *(Optional — for automated Terraform
  setup)*:** Credentials or CLI authentication for your source control platform
  (such as GitHub or GitLab) when using Terraform to automatically bootstrap
  repository or project CI secrets, variables, and labels.

### Quickstart (Terraform)

All workflows and supported environments are configurable via Terraform. Follow
our [Terraform Instructions](terraform/README.md) to quickly get started.

### Step-by-Step Guided Setup

There are three steps for setting up CodeMender CI/CD, listed below. Each step
has its own dedicated guide linked to below. To follow the install steps, simply
follow the correct links for your particular environment. The setup steps are:

1. **Setup orchestration platform (CI/CD platform):** First we select and
   configure the control plane for our integration. This is normally your
   existing CI/CD platform.
1. **Provision your sandboxed execution environment:** Then we configure the
   sandboxed environment the `cm` binary executes in. This includes the
   authentication and authorization methods as well as setting up the
   ArtifactCache so that the orchestrator and the execution environment can
   communicate.
1. **Enable workflows on your repositories:** Finally, we tie it all together
   and enable our desired workflows.

### Step 1: Choose Your Orchestration Platform

Select your CI/CD platform or CLI workflow below to begin:

- [**GitHub Actions**](.github/SETUP.md)
- [**GitLab CI**](docs/user-guides/gitlab-setup.md)
- [**Custom CI**](packages/codemender/README.md)

## Component Reference

Looking for standalone component references? Jump directly to:

- **Execution Environment Guides:**
  - [Google Cloud Run Jobs](docs/user-guides/cloud-run.md)
  - [Local Docker + gVisor](docs/user-guides/local-gvisor.md)
- **Troubleshooting:**
  - [Troubleshooting Guide](docs/user-guides/troubleshooting.md)
- **Infrastructure & Container References:**
  - [Terraform Modules (`terraform/README.md`)](terraform/README.md)
  - [Container Packaging (`docker/README.md`)](docker/README.md)
- **Workspace Package Guides:**
  - [`packages/codemender/README.md`](packages/codemender/README.md)
  - [`packages/launcher/README.md`](packages/launcher/README.md)
  - [`packages/repohost/README.md`](packages/repohost/README.md)

## Telemetry

This repository does not collect any user-identifying information or telemetry.
The CodeMender CLI (`cm`) may collect telemetry; see the
[CodeMender Telemetry](https://docs.cloud.google.com/gemini-enterprise-agent-platform/agents/codemender/set-up-environment#telemetry)
documentation for more information.

This repository does set a single, anonymous identifier on the `cm` commands it
runs (`CM_TEAM_ID=cm-runner`) to indicate that the command originated from a
CodeMender Runner CI/CD pipeline. A `team_id` that you supply through the
`CM_TEAM_ID` environment variable or your CodeMender user configuration
completely overrides this value, and setting it to an empty string (for
example, `CM_TEAM_ID=""`) removes it entirely. A `team_id` that is set only in
a repository's `.codemender/config.yaml` does not override it yet; use
`CM_TEAM_ID` instead. See the
[CodeMender documentation](https://docs.cloud.google.com/gemini-enterprise-agent-platform/agents/codemender/set-up-environment)
on how to configure `team_id`. For platform-specific instructions, see the
[GitHub Actions setup guide](.github/SETUP.md#telemetry) or the
[GitLab CI setup guide](docs/user-guides/gitlab-setup.md#telemetry).

## Security & Terms of Service

Eligibility for the
[Google Open Source Software Vulnerability Rewards Program](https://bughunters.google.com/open-source-security)
is determined by the
[Google Open Source Software Vulnerability Reward Program Rules](https://bughunters.google.com/about/rules/open-source/google-open-source-software-vulnerability-reward-program-rules).

Use of CodeMender and Google Cloud services with this project is subject to the
[Google Cloud Terms of Service](https://cloud.google.com/terms). This project is
licensed under the [Apache 2.0 License](../../LICENSE).

