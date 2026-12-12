# Architecture Decision Records (ADRs)

This directory contains the Architecture Decision Records (ADRs) governing the
CodeMender Runner (`codemender-runner`) architecture, runtime boundaries, and
engineering conventions.

| ADR | Title | Status | Date | Primary Focus |
| :--- | :--- | :--- | :--- | :--- |
| [ADR-0001](ADR-0001.md) | Foundational Technical Stack, Build Tooling, and Engineering Conventions | Accepted | 2026-10-08 | Python minimum version and PEP 621 workspace conventions, scoped optional extras, colocated `pytest` suites, Docker and Terraform minimum version build tooling, and OpenSpec SDD domain organization. |
| [ADR-0002](ADR-0002.md) | Split-Stream Machine-Readable CLI Output and Exit Code Contract | Accepted | 2026-09-24 | Machine-readable `stdout` (NDJSON events, compact SARIF 2.1.0, or raw binary unified diff), human diagnostics on `stderr`, and frozen `0` / `2` / `3` exit codes across `cm-runner`. |
| [ADR-0003](ADR-0003.md) | Environment Variable Scrubbing When Running `cm` | Accepted | 2026-09-30 | Unmodified environment inheritance in `CmAdapter` without in-process denylists or in-repo cache redirection, enforcing credential and workspace isolation at outer host/launch boundaries. |
| [ADR-0004](ADR-0004.md) | Pull Request Remediation Routing and Security Quality Gate | Accepted | 2026-09-26 | Differential PR/MR finding filtering, two-tier non-mutating review delivery (one-click inline diff suggestions vs. collapsible patch/artifact fallbacks), and post-publication fail-closed merge gating (commit status or exit code). |
| [ADR-0005](ADR-0005.md) | Single Multi-Platform Repository with Independently Installable Packages | Accepted | 2026-10-08 | Single canonical multi-platform repository decomposed into independently installable workspace packages so sandboxed `cm` execution never loads repository-host clients or unused provider SDKs. |

See the [OpenSpec Specifications Index](../openspec/specs/index.md) for the
user journeys, technical systems, and component specifications implementing
these decisions.
