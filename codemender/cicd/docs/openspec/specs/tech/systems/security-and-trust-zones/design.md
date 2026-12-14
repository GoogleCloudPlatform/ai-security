<!--
sdd_spec_id: docs/openspec/specs/tech/systems/security-and-trust-zones/spec.md
sdd_level: SYSTEM
sdd_implements:
  - docs/openspec/specs/journeys/pr-automated-remediation/spec.md
  - docs/openspec/specs/journeys/pr-on-demand-verify/spec.md
sdd_extends: docs/openspec/specs/tech/systems/codemender-runner/spec.md
-->

# Design: Security and Trust Zones Architecture

## Context

This design defines the permission isolation model and runtime AuthN/AuthZ split
across the packages and classes defined in
[ADR-0005](../../../../../adr/ADR-0005.md)
and the [CodeMender Runner System Design](../codemender-runner/design.md).

**Design References**: Accompanies the [Security and Trust Zones System Specification](spec.md), extends the [CodeMender Runner System Specification](../codemender-runner/spec.md) ([Design](../codemender-runner/design.md)) alongside the [Distributed Execution and Transit System Specification](../distributed-execution-and-transit/spec.md) ([Design](../distributed-execution-and-transit/design.md)), builds on [ADR-0003](../../../../../adr/ADR-0003.md), [ADR-0004](../../../../../adr/ADR-0004.md), and [ADR-0005](../../../../../adr/ADR-0005.md), and governs [Terraform](../../components/terraform/spec.md), [Launcher](../../components/launcher/spec.md), [Worker](../../components/worker/spec.md), [ArtifactCache](../../components/artifact-cache/spec.md), [Runner Container Packaging](../../components/runner-container-packaging/spec.md), [RepoHost](../../components/repohost/spec.md), [GitHub](../../components/github/spec.md), and [GitLab](../../components/gitlab/spec.md).

## Goals / Non-Goals

### Goals

1. **Zero Repository Host Credentials in the Sandbox Container:** The sandbox
   container (`Worker` and `Runner`) must have zero access to repository hosting
   credentials or APIs. If untrusted repository code or a compromised agent
   escapes inside the container, it must not be able to push branches, read
   private repositories, or modify Pull/Merge Requests. All repository host
   credentials and API calls are therefore restricted to `RepoHost` on the outer
   CI host.
1. **Zero Cloud Credentials and Network Access When Executing Target Code:** The
   sandbox where the `cm` agent executes code (for example, running repository
   builds and tests during `fix` or `verify`) must have zero access to cloud
   credentials and no outbound network access. While `cm` itself requires GCP
   credentials to call Vertex AI models, untrusted build scripts and tests run
   by the agent must not be able to read those cloud credentials, query cloud
   metadata servers, or exfiltrate code over the network.
1. **Least-Privilege Cloud Identity Separation Between Orchestration and
   Execution:** Each runtime environment must hold only the GCP permissions
   required for its role, authenticated via short-lived keyless credentials
   (Workload Identity Federation). When compute is offloaded to Cloud Run, the
   outer CI host (`Launcher`) must only have permission to stage artifacts in
   `ArtifactCache` and trigger/monitor the Cloud Run Job (never to call Vertex
   AI directly), while the Cloud Run sandbox container (`Worker`) must only have
   permission to call Vertex AI and read/write `ArtifactCache` (never to trigger
   jobs or manage cloud resources).
1. **Boundary-Enforced Isolation Over In-Process Scrubbing
   ([ADR-0003](../../../../../adr/ADR-0003.md)):** Credential isolation must
   be enforced at the container boundary before `Worker` starts rather than via
   subprocess environment denylisting inside `Runner`. Per
   [ADR-0003](../../../../../adr/ADR-0003.md), `CmAdapter` passes its
   container environment directly and unmodified to `cm` so `cm` can authenticate
   to Vertex AI and run repository toolchains; `Launcher` is therefore
   responsible for bundling repository commits without checkout credentials into
   `shared/repo.bundle` and launching the sandbox container with only an explicit
   configuration allowlist and scoped GCP identity.

### Non-Goals

- Filtering environment variables via subprocess denylists or redirecting tool caches inside the repository workspace above `cm` in Zone 2 ([ADR-0003](../../../../../adr/ADR-0003.md)).
- Passing replayable presigned storage URLs or raw downscoped OAuth2 bearer tokens through remote job override arguments or environment metadata ([Distributed Execution and Transit System Design](../distributed-execution-and-transit/design.md)).
- Installing `packages/repohost` or durable `ArtifactStore` credentials inside `docker/runner.Dockerfile`.

---

## Architecture

> [!NOTE]
> The diagrams below depict a CI + GCP Workload Identity Federation (WIF) reference run; host-less deployments (scheduled repository audits, fleet batch remediation campaigns, enterprise platform services, and standalone CLI runs) omit `RepoHost` and `REPO_HOST_TOKEN` while preserving identical three-zone and workload-identity boundaries. Optional `ArtifactStore` durable-sink credentials (`packages/artifactstore`) likewise terminate strictly in Zone 1 (omitted from `docker/runner.Dockerfile` alongside `packages/repohost`), and the Coordinator/Worker keyless identity split generalizes directly to GKE/Kubernetes Workload Identity, AWS IRSA, and Azure Workload Identity.

### Three-Zone Token & Trust Boundary Map

The diagram below groups the runtime components by **execution environment** and
shows **where credentials live and are used** across **Boundary A** (Container /
MicroVM Sandbox Boundary) and **Boundary B** (`cm` Code Execution Sandbox
Boundary):

```mermaid
classDiagram
    direction TB

    namespace OuterCIHost["Zone 1: Outer CI Host"] {
        class RepoHost {
            +REPO_HOST_TOKEN : e.g. GITHUB_TOKEN
        }
        class Launcher {
            +CI_OIDC_TOKEN
            +GCP_CREDENTIALS
        }
    }

    namespace SandboxContainer["Zone 2: Sandbox Container"] {
        class Worker {
            +GCP_CREDENTIALS
        }
        class Runner {
            +GCP_CREDENTIALS
        }
        class cm {
            +GCP_CREDENTIALS
        }
    }

    namespace CmCodeSandbox["Zone 3: cm Code Execution Sandbox"] {
        class TargetCodeSandbox
    }

    Launcher ..> Worker : Boundary A — Passes only GCP_CREDENTIALS
    Worker --> Runner : Inherits GCP_CREDENTIALS
    Runner --> cm : Inherits GCP_CREDENTIALS
    cm ..> TargetCodeSandbox : Boundary B — Spawns target code with zero tokens
```

> [!IMPORTANT]
> **Foundational Security Invariant:** No single zone possesses both **repository
> host credentials** (`REPO_HOST_TOKEN`) and **target repository code
> execution**. Zone 1 holds `REPO_HOST_TOKEN` (e.g., `GITHUB_TOKEN`) and
> exchanges `CI_OIDC_TOKEN` for `GCP_CREDENTIALS`, but never runs `cm`; Zone 2
> holds only `GCP_CREDENTIALS` for Vertex AI inference (and `ArtifactCache`
> access); Zone 3 (`TargetCodeSandbox`) executes target repository builds and
> tests with zero tokens and a closed network.

1. **Zone 1 (Trusted Outer Host / Orchestrator — `OuterCIHost`):**
   - **Tokens Held:**
     - **`REPO_HOST_TOKEN` (e.g., `GITHUB_TOKEN`):** Held exclusively by
       `RepoHost` to read pull request diffs, post review comments/suggestions,
       and report merge-gate status (see
       [GitHub REQ-0007](../../components/github/spec.md#req-0007) and
       [GitLab REQ-0001](../../components/gitlab/spec.md#req-0001) for platform-specific
       token scopes).
     - **`CI_OIDC_TOKEN` & `GCP_CREDENTIALS`:** `Launcher` exchanges the CI
       platform's short-lived `CI_OIDC_TOKEN` via Workload Identity Federation
       for `GCP_CREDENTIALS` (`codemender-wif-sa`).
   - **How Tokens Travel Across Boundary A:** `RepoHost` consumes
     `REPO_HOST_TOKEN` strictly on the outer CI host. Before `Launcher` starts
     the Zone 2 container, it bundles repository commits without checkout
     credentials into `shared/repo.bundle`, excludes `REPO_HOST_TOKEN` and
     `CI_OIDC_TOKEN` from the container environment, and provides only
     `GCP_CREDENTIALS` (via a read-only `/creds/adc.json` mount in `local` mode
     or the attached `WorkerSa` in `cloud_run` mode).
1. **Zone 2 (Worker / Sandbox Container — `SandboxContainer` in
   `docker/runner.Dockerfile`: `Worker` $\rightarrow$ `Runner` $\rightarrow$
   `cm`):**
   - **Tokens Held:** Holds only `GCP_CREDENTIALS` (`packages/repohost` is never
     installed in `docker/runner.Dockerfile`).
   - **How Tokens Travel Inside Zone 2:** `Worker` (`cm-worker`) uses
     `GCP_CREDENTIALS` to read/write `ArtifactCache` (when backed by GCS) and
     spawns `Runner` (`cm-runner`), which passes the container environment
     unmodified to `cm` (per
     [ADR-0003](../../../../../adr/ADR-0003.md)) so `cm` can authenticate to
     Vertex AI Gemini models over gRPC.
1. **Zone 3 (CodeMender Native Sandbox — `CmCodeSandbox`:
   `TargetCodeSandbox`):**
   - **Tokens Held:** None (`TargetCodeSandbox` has zero tokens).
   - **How Tokens Are Isolated at Boundary B:** When the `cm` agent executes
     target repository code (such as compiler invocations, build scripts, and
     test suites during `fix` or `verify`), `cm` spawns those commands inside an
     isolated sandbox that mounts only the unpacked repository workspace
     (`/tmp/work/repo`) and scratch directories—omitting `/creds`—and disables
     outbound network access.

---

### Mode-Switched GCP WIF & Service Account Topology (`local` vs. `cloud_run`)

The diagram below groups the GCP identities by execution mode
([Terraform](../../components/terraform/spec.md)) and shows the IAM roles granted to
each Service Account in `local` mode (single Service Account) versus `cloud_run`
mode (Coordinator SA and Worker SA split):

```mermaid
classDiagram
    direction TB

    namespace OuterCIHost_WIF["Zone 1: Outer CI Host"] {
        class WifPoolProvider {
            +CI_OIDC_TOKEN
        }
    }

    namespace LocalMode["local Mode: Single-SA Topology"] {
        class LocalWifSa {
            <<codemender-wif-sa in Zone 2>>
            +Vertex_AI_User
        }
    }

    namespace CloudRunMode["cloud_run Mode: Dual-SA Split"] {
        class CoordinatorSa {
            <<codemender-wif-sa in Zone 1>>
            +Storage_Object_User
            +Run_Jobs_Executor_With_Overrides
            +Run_Viewer
        }
        class WorkerSa {
            <<codemender-runner-sa in Zone 2>>
            +Vertex_AI_User
            +Storage_Object_Creator
            +Storage_Object_Viewer
            +Logs_Writer
        }
    }

    namespace GCP_Services["Target GCP Services"] {
        class GcsArtifactCache
        class CloudRunJob
        class VertexAI
    }

    WifPoolProvider ..> LocalWifSa : Exchanges CI_OIDC_TOKEN in local mode
    WifPoolProvider ..> CoordinatorSa : Exchanges CI_OIDC_TOKEN in cloud_run mode

    LocalWifSa --> VertexAI : Calls Vertex AI from Zone 2

    CoordinatorSa --> GcsArtifactCache : Stages repo bundle and reads receipts
    CoordinatorSa --> CloudRunJob : Triggers and polls job
    CloudRunJob --> WorkerSa : Attaches to Zone 2 container
    WorkerSa --> GcsArtifactCache : Reads inputs and writes outputs
    WorkerSa --> VertexAI : Calls Vertex AI from Zone 2
```

1. **`local` Mode (Single-SA Topology):**
   - `LocalDockerLauncher` runs the sandbox container on the CI host using
     `LocalArtifactCache` (`file:///cache`), requiring no GCS bucket or Cloud
     Run Job.
   - `LocalWifSa` (`codemender-wif-sa`) is granted **only
     `roles/aiplatform.user` (`Vertex_AI_User`)**
     ([Terraform REQ-0003](../../components/terraform/spec.md#req-0003)) and mounted
     read-only into Zone 2 at `/creds/adc.json`.
1. **`cloud_run` Mode (Dual-SA Split):**
   - `CloudRunLauncher` stages artifacts through `GcsArtifactCache` (`gs://`)
     and dispatches remote Cloud Run Job executions, splitting permissions
     across two Service Accounts
     ([Terraform REQ-0004](../../components/terraform/spec.md#req-0004),
     [REQ-0005](../../components/terraform/spec.md#req-0005)):
     - **`CoordinatorSa` (`codemender-wif-sa` in Zone 1):** Held by `Launcher`
       on the outer CI host. Granted `roles/storage.objectUser`
       (`Storage_Object_User`) on the transit bucket (to stage
       `shared/repo.bundle`, read output artifacts, and delete staged run
       objects) and job-scoped `roles/run.jobsExecutorWithOverrides`
       (`Run_Jobs_Executor_With_Overrides`) plus `roles/run.viewer`
       (`Run_Viewer`) to trigger (`run.jobs.runWithOverrides`), poll
       (`run.executions.get`), and cancel (`run.executions.cancel`) the
       pre-provisioned Cloud Run Job, without `roles/aiplatform.user`,
       `roles/run.developer`, or `roles/iam.serviceAccountUser` (`actAs`) on
       `WorkerSa` (`WorkerSa` is bound to `google_cloud_run_v2_job` at Terraform
       deploy time, and `RunJob` at runtime neither checks
       `iam.serviceAccounts.actAs` nor permits overriding `service_account`).
     - **`WorkerSa` (`codemender-runner-sa` in Zone 2):** Attached to the Cloud
       Run Job container at deploy time. Granted `roles/aiplatform.user`
       (`Vertex_AI_User`), `roles/storage.objectCreator`
       (`Storage_Object_Creator`) and `roles/storage.objectViewer`
       (`Storage_Object_Viewer`) on the transit bucket, and
       `roles/logging.logWriter` (`Logs_Writer`). Because all Cloud Run Job
       executions run as the same `WorkerSa` principal and access GCS via
       in-container `GcsArtifactCache` SDK calls, static IAM on `WorkerSa` is
       **bucket-wide across the short-lived transit bucket** rather than per-run
       prefix-isolated by IAM (`<run_prefix>` provides namespace partitioning
       against path collisions across runs, while `objectCreator` +
       `objectViewer` denies `storage.objects.update` and
       `storage.objects.delete` so a compromised worker cannot overwrite or
       delete already-staged inputs, sibling task outputs, or receipts).

---

### Runtime AuthN/AuthZ & Credential Lifecycle Sequence

The sequence diagram below traces how credentials are acquired, isolated, used,
and cleaned up across the three zones during a workflow run:

```mermaid
sequenceDiagram
    autonumber
    box Zone 1: Outer CI Host
        participant RH as RepoHost
        participant L as Launcher
    end

    box GCP Services
        participant GCP as WIF / ArtifactCache / Vertex AI
    end

    box Zone 2: Sandbox Container
        participant W as Worker / Runner / cm
    end

    box Zone 3: cm Code Execution Sandbox
        participant CS as TargetCodeSandbox
    end

    RH->>RH: Read PR diff context using REPO_HOST_TOKEN (e.g., GITHUB_TOKEN)
    L->>GCP: Exchange CI_OIDC_TOKEN for GCP_CREDENTIALS
    L->>L: Scrub REPO_HOST_TOKEN & CI_OIDC_TOKEN from env, bundle shared/repo.bundle via git bundle create
    L->>GCP: Stage shared/repo.bundle & RunManifest to ArtifactCache

    L->>W: Spawn container across Boundary A with explicit env allowlist & GCP_CREDENTIALS
    W->>GCP: Read RunManifest & clone shared/repo.bundle into /tmp/work/repo
    W->>GCP: Authenticate to Vertex AI using GCP_CREDENTIALS

    W->>CS: Spawn build/test command across Boundary B (/creds unmounted, network closed)
    CS-->>W: Execute target repo build/test commands & return tool outputs

    W->>GCP: Write receipt.json, runner.log & SARIF/diff artifacts to ArtifactCache
    W-->>L: Container exits

    L->>GCP: Read receipt.json & output artifacts from ArtifactCache
    L->>RH: Return structured outcomes -> Post PR suggestions & status using REPO_HOST_TOKEN
    L->>L: finally: Unlink ephemeral credential files
```

---

## Decisions

### Decision 1: Three-Zone Privilege Separation & Outer-Host VCS Termination

**Implements:** [REQ-0001](spec.md#req-0001)

- **Design:** Partition runtime execution into three nested zones—**Zone 1 (Trusted Outer Host / Orchestrator)**
  (running `RepoHost` and `Launcher`), **Zone 2 (Worker / Sandbox Container)**
  (running `Worker`, `Runner`, and `cm`), and **Zone 3 (CodeMender Native Sandbox)**
  (the sandbox where the `cm` agent executes target repository builds and tests)—and
  terminate all repository host API calls and `REPO_HOST_TOKEN` credentials
  (e.g., `GITHUB_TOKEN`) exclusively in Zone 1. `docker/runner.Dockerfile`
  installs only `packages/codemender` and `packages/launcher[cloudrun]`,
  omitting `packages/repohost`
  ([ADR-0005](../../../../../adr/ADR-0005.md),
  [CodeMender Runner System Design](../codemender-runner/design.md)).
- **Why:**
  - **Zero VCS Blast Radius Inside the Sandbox:** `Worker` and `Runner` only
    transform a staged repository bundle (`shared/repo.bundle`) into output
    artifacts (`report.sarif`, `<finding>.diff`, `receipt.json`) in
    `ArtifactCache`, so Zone 2 and Zone 3 never require `REPO_HOST_TOKEN`.
  - **Defense-in-Depth Across Boundary A and Boundary B:** Even if an untrusted
    build script escapes Zone 3 (Boundary B) or a step in `cm` executes directly
    in Zone 2, **Boundary A** (gVisor container or Cloud Run microVM) confines
    execution to an environment with **zero `REPO_HOST_TOKEN` access**, no
    `packages/repohost` code, and `GCP_CREDENTIALS` restricted to
    `roles/aiplatform.user` (plus write-once/read transit storage access in
    `cloud_run` mode).
- **Alternatives Rejected:**
  - *Monolithic runner with subprocess environment denylisting:* Rejected in
    [ADR-0003](../../../../../adr/ADR-0003.md); denylists miss ambient
    CI tokens, custom repository secrets, and file-based credentials, and
    provide zero protection if a process reads `/proc/<ppid>/environ` without a
    container boundary.
  - *Sandbox-accessible token broker / proxy sidecar:* Exposes whatever VCS or
    cloud operations the proxy permits to any compromised process inside the
    sandbox that can reach the proxy socket, while adding sidecar deployment
    complexity across local containers and Cloud Run Jobs.

### Decision 2: Isolating Cloud Credentials and Network When `cm` Executes Target Code

**Implements:** [REQ-0001](spec.md#req-0001), [REQ-0002](spec.md#req-0002)

- **Design:** In `local` mode, `Launcher` stages short-lived WIF credentials
  (`GCP_CREDENTIALS`—either as a single read-only `/creds/adc.json` file mount as
  in `LocalDockerLauncher` or as an atomic `/creds/oidc.jwt` + `/creds/adc.json`
  directory pair written with `0600` permissions inside a `0700` directory),
  bind-mounts them read-only and non-executable (`ro,nosuid,nodev,noexec`) under
  `/creds` into the Zone 2 container **outside** the unpacked repository
  workspace (`/tmp/work/repo`), and unlinks temporary host credential files in a
  `finally` block upon termination. When the `cm` agent executes
  target repository code in Zone 3 across **Boundary B**, that sandbox mounts
  only the rehydrated repository workspace (`/tmp/work/repo`) and isolated
  scratch directories, omitting `/creds` and disabling outbound network access.
- **Why:**
  - **Separates Authenticated Model Inference from Target Code Execution:** `cm`
    requires `GCP_CREDENTIALS` (`/creds/adc.json` in `local` mode or `WorkerSa`
    in `cloud_run` mode) to call Vertex AI over gRPC, whereas untrusted
    repository compilers and test suites run by the agent have no legitimate
    need for cloud credentials or network access.
  - **Blocks Symlink & Metadata Server Exfiltration:** Omitting `/creds` from
    Zone 3's filesystem mounts and closing its network prevents untrusted build
    scripts from reading `/creds` (even via a repository symlink) or querying
    `169.254.169.254`.
- **Alternatives Rejected:**
  - *Mounting WIF credentials inside the repository workspace or `$HOME/.config`:*
    Exposes credentials to target code execution because the workspace and
    selected `$HOME` subdirectories are mounted inside Zone 3.
  - *Enforcing an environment variable allowlist inside `CmAdapter`
    ([ADR-0003](../../../../../adr/ADR-0003.md)):* `CmAdapter` sits above
    `cm` in Zone 2 and therefore cannot strip `GCP_CREDENTIALS` that `cm` needs
    to call Vertex AI; isolating Zone 3 from Zone 2 must happen at Boundary B
    inside `cm`.

### Decision 3: Mode-Switched Least-Privilege GCP WIF (`local` Single-SA vs. `cloud_run` Coordinator/Worker Dual-SA Split)

**Implements:** [REQ-0004](spec.md#req-0004), [REQ-0005](spec.md#req-0005)

- **Design:** Provision keyless OIDC Workload Identity Federation in
  `terraform/` ([Terraform](../../components/terraform/spec.md)) with two mode-specific
  IAM topologies:
  1. **`local` Mode (`execution_mode = "local"`):** Provisions a single WIF
     Service Account (`LocalWifSa` / `codemender-wif-sa`) granted **only
     `roles/aiplatform.user`**, with zero GCS or Cloud Run permissions.
  1. **`cloud_run` Mode (`execution_mode = "cloud_run"`):** Splits permissions
     across two Service Accounts:
     - **`CoordinatorSa` (`codemender-wif-sa` in Zone 1):** Granted
       `roles/storage.objectUser` on the transit bucket and job-scoped
       `roles/run.jobsExecutorWithOverrides` plus `roles/run.viewer` on the
       Cloud Run Job, while **omitting `roles/aiplatform.user`,
       `roles/run.developer`, and `roles/iam.serviceAccountUser` (`actAs` on
       `WorkerSa`)**.
     - **`WorkerSa` (`codemender-runner-sa` in Zone 2):** Bound to
       `google_cloud_run_v2_job` at Terraform deploy time and granted
       `roles/aiplatform.user`, bucket-wide `roles/storage.objectCreator` +
       `roles/storage.objectViewer` on the short-lived transit bucket, and
       `roles/logging.logWriter`.

> [!NOTE]
> Live `terraform/modules/wif/iam.tf` implements job-scoped `roles/run.jobsExecutorWithOverrides` plus project-level `roles/run.viewer` (for `run.operations.get` polling) on `CoordinatorSa` without `roles/run.developer`, while retaining `roles/iam.serviceAccountUser` (`actAs`) scoped strictly to `WorkerSa` (`var.cloud_run_runtime_sa_emails`) so `jobs:run` with container overrides remains authorized. Live `terraform/modules/gcp/iam.tf` (`runner_reports_admin`) temporarily retains `roles/storage.objectUser` on `WorkerSa` until per-run unique GCS transit paths allow switching to write-once `roles/storage.objectCreator` + `roles/storage.objectViewer` in a follow-up.

- **Why:**
  - **Zero Unnecessary Cloud Services in `local` Mode:** Local deployments never
    enable `run.googleapis.com` or `storage.googleapis.com` and grant zero
    storage or compute roles.
  - **Prevents Job Mutation and Transitive `WorkerSa` Escalation
    (`CoordinatorSa`):** Binding `WorkerSa` to the Cloud Run Job definition at
    Terraform deploy time and granting `CoordinatorSa` only
    `roles/run.jobsExecutorWithOverrides` + `roles/run.viewer` (without
    `run.jobs.update` or `iam.serviceAccounts.actAs`) ensures `Launcher` on the
    CI host can trigger, poll, and cancel executions with per-run `args`/`env`
    overrides, but cannot invoke Vertex AI directly, modify the job's container
    image, or attach `WorkerSa` to new resources to transitively assume
    `WorkerSa`'s permissions.
  - **Write-Once Transit Storage and Bounded Blast Radius (`WorkerSa`):**
    `Worker` inside Cloud Run authenticates via identity-bound IAM (avoiding
    replayable GCS signed URL bearer tokens per
    [Distributed Execution and Transit](../distributed-execution-and-transit/design.md)) and
    cannot trigger new Cloud Run Jobs. Because all Cloud Run Job executions
    share `WorkerSa` and call GCS via `GcsArtifactCache`, static IAM on
    `WorkerSa` is bucket-wide across the dedicated transit bucket
    (`<run_prefix>` partitions object paths across runs rather than enforcing a
    per-run IAM boundary). Granting `WorkerSa` `roles/storage.objectCreator` +
    `roles/storage.objectViewer` instead of `roles/storage.objectUser` denies
    `storage.objects.update` and `storage.objects.delete`, preventing a
    compromised worker from overwriting or deleting staged inputs, sibling task
    outputs, or receipts, while the transit bucket's short lifecycle TTL and
    zero stored credentials bound the exposure of objects within that bucket.
- **Alternatives Rejected:**
  - *Sharing a single GCP Service Account between the CI host and the Cloud Run
    Job in `cloud_run` mode:* Violates least privilege by granting the CI host
    unnecessary Vertex AI access and granting the untrusted Cloud Run container
    Cloud Run job-execution permissions.
  - *Granting `CoordinatorSa` project-wide `roles/run.developer` and
    `roles/iam.serviceAccountUser` (`actAs`) on `WorkerSa`:*
    `roles/run.developer` includes `run.jobs.update`, which—combined with
    `iam.serviceAccounts.actAs` on `WorkerSa`—would allow a caller holding
    `CoordinatorSa` (including across repositories when `CoordinatorSa` is
    shared at the organization level) to replace the Cloud Run Job's container
    image and execute arbitrary workloads as `WorkerSa`.
  - *Passing GCS V4 Signed URLs into the Cloud Run container:* Rejected in
    [Distributed Execution and Transit](../distributed-execution-and-transit/design.md) because
    signed URLs act as bearer tokens if leaked in logs or environment variables.
  - *Minting per-execution GCP Credential Access Boundary (CAB) downscoped
    OAuth2 tokens for prefix-scoped GCS access:* Rejected for three reasons: (1)
    Cloud Run's metadata server cannot attach a per-execution CAB via
    `RunJobRequest.Overrides`, requiring `Launcher` to pass a raw OAuth2 bearer
    token in job `env`/`args` overrides where it persists in
    `run.executions.get` metadata and Cloud Audit Logs (violating
    [Distributed Execution and Transit](../distributed-execution-and-transit/design.md)); (2)
    minting a downscoped token from Zone 1 requires either downscoping
    `CoordinatorSa` itself or granting `CoordinatorSa`
    `roles/iam.serviceAccountTokenCreator` on `WorkerSa` (defeating the
    `CoordinatorSa`/`WorkerSa` privilege split); and (3) downscoped OAuth2
    access tokens have a hard 1-hour lifetime with no metadata-server
    auto-refresh inside the container.

### Decision 4: Boundary-Enforced Workspace, `.git/config`, and Environment Sanitization in `Launcher`

**Implements:** [REQ-0002](spec.md#req-0002), [REQ-0003](spec.md#req-0003)

- **Design:** Consistent with [ADR-0003](../../../../../adr/ADR-0003.md)
  (`Runner` / `CmAdapter` performs zero in-process env scrubbing and passes
  the container environment unmodified to `cm`), `Launcher` enforces three sanitization
  gates in Zone 1 before staging `shared/repo.bundle` or starting the Zone 2
  container ([Launcher REQ-0002](../../components/launcher/spec.md#req-0002),
  [RepoHost REQ-0001](../../components/repohost/spec.md#req-0001),
  [GitHub REQ-0007](../../components/github/spec.md#req-0007),
  [GitLab REQ-0006](../../components/gitlab/spec.md#req-0006)):
  1. **Explicit Container Environment Allowlist:** `Launcher` constructs the
     Zone 2 container environment strictly from an allowlist (never inheriting
     the ambient host process environment) and scrubs `REPO_HOST_TOKEN` (e.g.,
     `GITHUB_TOKEN`) and `CI_OIDC_TOKEN` from the host process environment after
     reading them.
  2. **Git Bundle Transit (`shared/repo.bundle`):** `Launcher` packages the
     repository via `git bundle create`, excluding host `.git/config`, hooks,
     and untracked files. When `Worker` clones the bundle into
     `/tmp/work/repo`, Git creates a clean `.git/config` with inactive hooks.
     Committed `.codemender/` files pass through unmodified for Zone 2
     evaluation ([REQ-0008](spec.md#req-0008),
     [Decision 6](#decision-6-global-container-baseline-vs-native-cm-project-scoped-configuration-overlay)).
  3. **Submodule, Partial-Clone, and Symlink Containment:** `Launcher` fails
     closed before staging or launching Zone 2 on unmaterialized Git submodules,
     promisor/partial clones, linked worktrees, or escaping workspace symlinks,
     and rejects symlinked mount or credential paths.
- **Why:**
  - **Enforces Isolation at Boundary A While Preserving Toolchain Compatibility
    Inside Zone 2 ([ADR-0003](../../../../../adr/ADR-0003.md)):** Filtering
    environment variables and excluding host `.git/` metadata before `Launcher`
    starts the container prevents `REPO_HOST_TOKEN` and `CI_OIDC_TOKEN` from
    entering Zone 2, while allowing `Runner` (`CmAdapter`) inside Zone 2 to pass
    its clean container environment directly to `cm` unmodified.
  - **Prevents Git Config Command Execution in Zone 2:** `git bundle create`
    and `git clone` ensure host hooks and `.git/config` directives (such as
    `diff.<driver>.textconv`, `core.fsmonitor`, `includeIf`, and
    `http.extraheader`) never enter Zone 2.
- **Alternatives Rejected:**
  - *In-process env denylisting in `CmAdapter`:* Rejected
    in [ADR-0003](../../../../../adr/ADR-0003.md) as incomplete and at the
    wrong architectural boundary.
  - *Host-side tarball staging with `.git/config` and `.codemender.yaml`
    filtering:* Requires custom config parsers and duplicates `cm`'s native
    project-config protections.

### Decision 5: Pre-Execution Caller Authorization and Trusted Pipeline Definition Integrity

**Implements:** [REQ-0006](spec.md#req-0006), [REQ-0007](spec.md#req-0007)

- **Design:** Enforce three fail-closed Zone 1 orchestrator controls before cloud
  credential exchange, during runner invocation, and before remediation comment
  publication:
  1. **Pre-WIF Caller & Fork Authorization (`REQ-0006`):** On interactive review
     triggers and untrusted external changes, Zone 1 orchestration (`Workflow` /
     `RepoHost`) verifies maintainer or collaborator authorization before
     exchanging `CI_OIDC_TOKEN` for `GCP_CREDENTIALS` or invoking `Launcher`
     ([GitHub REQ-0007](../../components/github/spec.md#req-0007),
     [GitLab REQ-0008](../../components/gitlab/spec.md#req-0008),
     [RepoHost REQ-0008](../../components/repohost/spec.md#req-0008)), and rejects cross-repository
     fork triggers fail-closed unless explicitly configured in a token-forfeited
     read-only fork mode.
  1. **Trusted Base-Revision & Digest-Pinned Runner Execution (`REQ-0007`):**
     Zone 1 runs exclusively trusted base-branch or immutable SHA-/digest-pinned
     workflows, reusable composite actions, and pre-built
     `docker/runner.Dockerfile` sandbox images, never executing or building
     candidate-revision runner workflows, container definitions, or `terraform/`
     configurations from an untrusted change.
  1. **Protected CI/CodeMender Configuration Patch Downgrade (`REQ-0007`):** Before
     publishing generated `fix` patches
     ([ADR-0004](../../../../../adr/ADR-0004.md),
     [RepoHost REQ-0009](../../components/repohost/spec.md#req-0009),
     [GitHub REQ-0008](../../components/github/spec.md#req-0008),
     [GitLab REQ-0009](../../components/gitlab/spec.md#req-0009)), Zone 1 checks
     whether modified paths touch protected CI/CodeMender configuration files
     (`.github/`, `.gitlab-ci.yml`, `.gitlab-ci.yaml`, `.gitlab/`,
     `.codemender/`, `.codemender.y(a)ml`, `codemender.y(a)ml`) or contain
     Markdown code-fence breakout markers, downgrading those fixes from
     committable inline suggestions to plain non-committable patch comments and
     relying on host-adapter try-inline-then-fallback for diff-hunk eligibility.
- **Why:**
  - **Prevents Unauthorized Quota Spend and Sandbox Probing:** Gatekeeping
    interactive and fork triggers prior to OIDC token exchange stops arbitrary
    public commenters or unauthorized forks from minting cloud credentials,
    consuming Vertex AI quota, or dispatching Zone 2 containers.
  - **Neutralizes Self-Modifying Pipeline Escalation Without Scan Blind Spots:**
    Executing immutable base-revision workflows and pre-built container images
    allows untrusted changes touching `.github/`, Dockerfiles, or `terraform/`
    to be scanned safely as passive files in `shared/repo.bundle`, while
    downgrading CI-path patches prevents 1-click inline suggestions from landing
    workflow or pipeline privilege modifications without explicit manual application.
- **Alternatives Rejected:**
  - *Running privileged `pull_request_target` workflows that check out and
    execute candidate `HEAD` actions/containers or mint WIF credentials before
    checking caller association:* Exposes Zone 1 `REPO_HOST_TOKEN` and cloud
    identity exchange directly to untrusted fork or commenter payloads.
  - *Aborting scans pre-flight whenever an untrusted diff modifies workflow,
    `Dockerfile`, or `terraform/` files:* Leaves infrastructure and CI edits
    unscanned while providing no extra isolation once runner workflows and
    sandbox images are already pinned to trusted base revisions.
  - *Offering committable inline suggestions on `.github/workflows/*` or
    `.gitlab-ci.yml`:* Converts a single reviewer click on a generated diff into
    immediate CI configuration mutation and privileged runner execution.

### Decision 6: Global Container Baseline vs. Native `cm` Project-Scoped Configuration Overlay

**Implements:** [REQ-0008](spec.md#req-0008), [REQ-0009](spec.md#req-0009)

- **Design:** Keep container defaults and repository settings separate:
  1. **Global Baseline (`~/.codemender/config.yaml`):** `cm-runner init` runs `cm init` if `~/.codemender/config.yaml` is missing, then overwrites `~/.codemender/config.yaml` with container defaults scoped to `--repo` ([REQ-0008](spec.md#req-0008)). Passing `--no-init` to a workflow command leaves an existing config untouched.
  2. **Project Configs (`.codemender/`):** `docker/runner.Dockerfile` packages `cm` `0.23.0+` ([Runner Container Packaging REQ-0002](../../components/runner-container-packaging/spec.md#req-0002)), and `cm-runner` runs `cm` commands (including `cm report`) with `cwd=--repo`. All `<repo>/.codemender/` handling and security protections are delegated directly to `cm`.
  3. **Legacy Root Configs ([REQ-0009](spec.md#req-0009)):** `cm-runner init` ignores legacy root `.codemender.y(a)ml` / `codemender.y(a)ml` files and logs a `stderr` warning pointing to `.codemender/config.yaml`.
- **Why:**
  - Merging repo YAML into `~/.codemender/config.yaml` elevates untrusted repo settings to global trust; delegating to `cm` `0.23.0+` avoids that and keeps security enforcement inside `cm`.
  - Setting `build.command` in `.codemender/config.yaml` gives projects one standard mechanism instead of wrapper-specific `CODEMENDER_BUILD_COMMAND` overrides.
- **Alternatives Rejected:**
  - *Re-implementing project-config validation or env-var overrides in `cm-runner`:* Duplicates `cm`'s built-in checks and risks policy drift.
  - *Failing `cm-runner init` on legacy root configs:* Breaks existing repos during migration; warning and ignoring keeps scans running.
