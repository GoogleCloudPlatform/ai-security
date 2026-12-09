<!--
sdd_spec_id: docs/openspec/specs/tech/components/runner-container-packaging/spec.md
sdd_level: COMPONENT
sdd_implements:
  - docs/openspec/specs/tech/systems/codemender-runner/spec.md
  - docs/openspec/specs/tech/systems/distributed-execution-and-transit/spec.md
  - docs/openspec/specs/tech/systems/security-and-trust-zones/spec.md
sdd_extends: NONE
-->

# Runner Container Packaging Component Specification: Lean Base Image & Modular BYOI

**Implements Spec:** [CodeMender Runner](../../systems/codemender-runner/spec.md), [Distributed Execution and Transit](../../systems/distributed-execution-and-transit/spec.md), [Security and Trust Zones](../../systems/security-and-trust-zones/spec.md)

**Extends Spec:** NONE

**Governing Journeys:**
- **Pull Request / Merge Request Contributor (`pr-author`, `pr-reviewer`)**: See [User Journeys](../../../index.md#user-journeys) (`docs/openspec/specs/journeys/pr-automated-remediation/spec.md`, `docs/openspec/specs/journeys/pr-on-demand-verify/spec.md`) for fast container pull times during scan, fix, and verification jobs.
- **Platform & Security Operator (`ci-operator`)**: As an operator governing sandboxed execution, I require a minimal base container image that isolates runtime Python packages in `/opt/codemender/venv`, excludes repository-host client code, and supports Bring-Your-Own-Image (BYOI) toolchain layering.

## Overview

This specification defines the container packaging and runtime environment
requirements for the CodeMender Runner image (`docker/runner.Dockerfile`), built
from the repository root context (`.`). Governed by
[ADR-0002](../../../../../adr/ADR-0002.md),
[CodeMender Runner](../../systems/codemender-runner/spec.md),
[Distributed Execution and Transit](../../systems/distributed-execution-and-transit/spec.md),
[Security and Trust Zones](../../systems/security-and-trust-zones/spec.md),
and
[ADR-0005](../../../../../adr/ADR-0005.md),
this container executes across GitHub Actions runner matrix jobs, local
Docker/gVisor sandboxes, and Google Cloud Run Jobs. The image implements a lean
container strategy, packaging strictly what is necessary for
`packages/codemender` (`cm-runner`), `packages/launcher[cloudrun]`
(`cm-worker`), and CodeMender (`cm`) execution—while never installing
`packages/repohost`—and deferring multi-language toolchains to post-launch
modular/BYOI containers. Because the orchestrated worker flow (`Launcher` ->
`Worker` / `cm-worker`) across local Docker/gVisor and Google Cloud Run Jobs is
the most common execution case, `ENTRYPOINT ["cm-worker"]` is the default
container entrypoint, while standalone `cm-runner` invocations remain supported
via `docker run --entrypoint cm-runner`.

## Requirements

### REQ-0001: Lean Base Container Image {#req-0001}

The container image MUST be based on a minimal Linux distribution
(`ubuntu:22.04` or `debian:bookworm-slim`) and install only essential utilities
(`git`, `curl`, `tar`, `gzip`, `ca-certificates`) and Python 3.11. To ensure
fast container pull times and minimize the security attack surface, monolithic
multi-language compiler suites (Node.js, Go, OpenJDK) SHALL NOT be pre-installed
in the initial base container image.

#### Scenario: Lean Container Startup

- **WHEN** the runner container is pulled in Cloud Run or GitHub Actions
- **THEN** the image pulls rapidly without transferring gigabytes of unneeded
  multi-language compiler toolchains.

______________________________________________________________________

### REQ-0002: CodeMender CLI Discovery via PATH {#req-0002}

The container MUST package `cm` (`0.23.0` or newer by default, supporting
[Security and Trust Zones REQ-0008](../../systems/security-and-trust-zones/spec.md#req-0008))
as an executable (`chmod +x`) on `$PATH` (overridable via `--cm-binary`).

#### Scenario: Discovering cm Binary With Project-Scoped Configuration Support

- **GIVEN** the default runner container image built without a custom CLI version or binary URL override
- **WHEN** the orchestrator or runner executes `cm --version`
- **THEN** the binary MUST resolve from `$PATH`, execute cleanly, and report version `0.23.0` or newer.

______________________________________________________________________

### REQ-0003: Isolated Python Virtual Environment {#req-0003}

The container MUST isolate orchestrator Python dependencies inside a dedicated
virtual environment at `/opt/codemender/venv`. This isolation MUST protect
orchestrator libraries from collisions with scanned repositories or user
dependencies.

#### Scenario: Target Repo Installs Conflicting Libraries

- **WHEN** a scanned repository executes `pip install` with incompatible library
  versions
- **THEN** `/opt/codemender/venv` remains unaffected and orchestrator imports
  continue functioning.

______________________________________________________________________

### REQ-0004: Complete Orchestrator Module Packaging {#req-0004}

The container build (`docker/runner.Dockerfile` built with the repository root
`.` as context) MUST copy `packages/codemender` and `packages/launcher` into
`/opt/codemender/packages/` and install them into the isolated virtual
environment via
`/opt/codemender/venv/bin/pip install --no-cache-dir ./packages/codemender "./packages/launcher[cloudrun]"`,
installing both the `cm-worker` console script
(`/opt/codemender/venv/bin/cm-worker`) and the `cm-runner` console script
(`/opt/codemender/venv/bin/cm-runner`) on `$PATH` alongside the installed
`codemender` and `launcher` runtime distributions. The container build MUST NOT
copy or install `packages/repohost`. Because the orchestrated worker flow
(`Launcher` -> `cm-worker`) is the most common execution path across local
Docker/gVisor and Google Cloud Run Jobs, the container MUST configure
`ENTRYPOINT ["cm-worker"]` as the default entrypoint (without a default `CMD`,
since `cm-worker` requires `--cache-uri` and `--task-id`), invoking `codemender`
commands in-process while keeping `cm-runner` on `$PATH` for standalone CLI
execution via `--entrypoint cm-runner`.

#### Scenario: Default Worker Flow Execution in Container

- **WHEN** the container is launched with `--cache-uri <uri> --task-id <id>`
  (without overriding the entrypoint, as invoked by `LocalDockerLauncher` or
  `CloudRunLauncher`)
- **THEN** the default `cm-worker` entrypoint executes from
  `/opt/codemender/venv/bin/cm-worker` and dispatches the requested `codemender`
  task in-process cleanly without errors.

#### Scenario: Standalone CLI Subcommand Execution in Container

- **WHEN** the container is launched with `--entrypoint cm-runner` and a
  subcommand (e.g., `docker run --rm --entrypoint cm-runner <image> version`)
- **THEN** `cm-runner` resolves from `/opt/codemender/venv/bin/cm-runner`,
  resolves its dependencies from `/opt/codemender/venv`, and executes
  the subcommand cleanly.

______________________________________________________________________

### REQ-0005: Automated Container Build CI Workflow {#req-0005}

The repository MUST provide a root GitHub Actions workflow
(`.github/workflows/codemender-cicd-build-image.yml`) that builds (`context: .`,
`file: docker/runner.Dockerfile`) and verifies the lean container
image upon changes to `docker/runner.Dockerfile`, `.dockerignore`,
`packages/codemender/**`, or `packages/launcher/**`, supporting dual CLI binary
sourcing (Artifact Registry production releases vs. manual custom binary URLs).
Because the upstream repository distributes source files only, the root workflow
MUST keep read-only permissions (`contents: read` without `packages: write`) and
MUST NOT log in to or push prebuilt container images to GHCR.
The standalone customer template workflow
(`codemender/cicd/.github/workflows/codemender-cicd-build-image.yml`) MUST keep
the same build and contract-verification steps while retaining GHCR publishing
so customers can copy or fork it to automate builds in their own repositories.
Both workflows' image contract verification step MUST assert that
`ENTRYPOINT ["cm-worker"]` is configured, that `cm-worker` and `cm-runner`
resolve cleanly from `/opt/codemender/venv`, and that
`docker run --rm --entrypoint cm-runner <image> version` succeeds.

#### Scenario: Upstream CI Verifies Without Publishing While Customer Template Retains Publishing

- **GIVEN** a pull request or push to `main` modifies `packages/codemender/`,
  `packages/launcher/`, `.dockerignore`, or `docker/runner.Dockerfile`
- **WHEN** the root CI workflow runs in the upstream repository
- **THEN** it MUST build the lean image with layer caching and verify the
  `ENTRYPOINT ["cm-worker"]` and `cm-runner` contracts
- **AND** it MUST NOT publish the image to GHCR or request `packages: write`
- **AND** the standalone customer template workflow MUST keep matching build and
  verification steps plus GHCR publishing for operator-owned repositories.
