<!--
sdd_spec_id: docs/openspec/specs/tech/components/runner-attribution/spec.md
sdd_level: COMPONENT
sdd_implements:
  - docs/openspec/specs/tech/systems/codemender-runner/spec.md
  - docs/openspec/specs/tech/systems/security-and-trust-zones/spec.md
sdd_extends: NONE
-->

# Runner Attribution Component Specification

**Implements Spec:** [CodeMender Runner](../../systems/codemender-runner/spec.md), [Security and Trust Zones](../../systems/security-and-trust-zones/spec.md)

**Extends Spec:** NONE

**Governing Journeys:**
- **Platform & Security Operator (`ci-operator`)**: As a customer operator running CodeMender through `codemender-runner`, I want to know which identifier is sent with my CodeMender requests, be assured that it does not identify me, and be able to replace it with my own team identifier or remove it.

## Overview

`codemender-runner` does not collect telemetry of its own. The CodeMender CLI
(`cm`) attaches a customer-configurable team identifier (`team_id`) to the
requests it sends. When the customer has not set one, `codemender-runner`
supplies the anonymous identifier `cm-runner`, so that the CodeMender service
can tell CI/CD pipeline usage apart from direct `cm` use. This specification
defines that default, how a customer replaces or removes it, and what the user
documentation must say about it.

Governed by and references:

- [design.md — Runner Attribution Design](design.md)
- [CodeMender Runner System Specification](../../systems/codemender-runner/spec.md)
- [Security and Trust Zones System Specification](../../systems/security-and-trust-zones/spec.md)
- [Launcher Component Specification](../launcher/spec.md)
- [ADR-0002: Split-Stream Machine-Readable CLI Output and Exit Code Contract](../../../../../adr/ADR-0002.md)
- [ADR-0003: Subprocess Environment Inheritance and Trust-Boundary Isolation](../../../../../adr/ADR-0003.md)

## Requirements

### REQ-0001: Default Anonymous Runner Identifier {#req-0001}

When the customer has not set a team identifier ([REQ-0002](#req-0002)),
`codemender-runner` MUST run every `cm` command with the team identifier
`cm-runner`. This applies in every execution mode (standalone CLI, local
container sandbox, and Cloud Run Job) and to every runner command, including
runs with `--no-init`.

The default identifier:

- MUST be the same constant value for every customer and every
  `codemender-runner` release, and MUST NOT contain customer, user, project,
  or repository information;
- MUST NOT be written to user or repository configuration files on disk; and
- MUST NOT cause diagnostics or other messages on `stdout`
  ([CodeMender Runner REQ-0007](../../systems/codemender-runner/spec.md#req-0007)).

#### Scenario: A run without a customer team identifier uses the anonymous runner identifier

- **GIVEN** a customer who has not set a team identifier
- **WHEN** `codemender-runner` runs a CodeMender operation (including with
  `--no-init`), directly or inside a sandbox
- **THEN** every `cm` command MUST run with `cm-runner` as its team identifier,
  user and repository configuration files MUST NOT gain a runner-written
  `team_id`, and `stdout` MUST contain exclusively the command's
  machine-readable output.

---

### REQ-0002: Customer Team Identifier Override and Opt-Out {#req-0002}

A customer sets their own team identifier, or an empty one (`""`) to opt out,
through either of these CodeMender options in the environment where `cm` runs:

- the `CM_TEAM_ID` environment variable; or
- the `team_id` setting in the CodeMender user configuration file
  (`~/.codemender/config.yaml` or `$CM_HOME/config.yaml`).

`codemender-runner` MUST honor these options as follows:

1. **No runner identifier when the customer has set one:** If the customer has
   set either option, including to an empty value, `codemender-runner` MUST NOT
   set its own identifier ([REQ-0001](#req-0001)).
2. **Customer settings reach `cm` unchanged:** `codemender-runner` MUST pass
   what the customer has set on to `cm` unchanged and MUST leave it to `cm` to
   decide which option applies.
3. **Invalid values:** A team identifier that CodeMender does not accept (one
   that does not match `^[A-Za-z0-9._-]{1,63}$`) is an error, never a reason
   to fall back: `codemender-runner` MUST NOT substitute its own identifier
   for it. Passed on unchanged (item 2), such a value is rejected by `cm`; a
   value that is to be forwarded into a sandbox (item 4) MUST be rejected
   before any sandbox starts.
4. **Sandboxed execution:** In local container and Cloud Run modes, `cm` runs
   inside a sandbox that sees neither the environment nor the user
   configuration file of the CI job that started it. The GitHub Actions entry
   point MUST forward a `CM_TEAM_ID` value set in the workflow environment,
   including an empty one, into the sandbox, and MUST NOT expose any other
   host environment variable to the sandbox in doing so
   ([Security and Trust Zones REQ-0002](../../systems/security-and-trust-zones/spec.md#req-0002),
   [Launcher REQ-0008](../launcher/spec.md#req-0008),
   [Launcher REQ-0009](../launcher/spec.md#req-0009)).

Project-level configuration is not covered: a `team_id` that is set only in a
repository's `.codemender/config.yaml` does not count as a customer setting
here. `cm` ranks `CM_TEAM_ID` above project-level configuration, so the default
identifier ([REQ-0001](#req-0001)) takes its place.

#### Scenario: A customer team identifier replaces the runner identifier

- **GIVEN** a customer who has set `CM_TEAM_ID="acme-security"` in the
  environment that starts `codemender-runner`
- **WHEN** `codemender-runner` runs a CodeMender operation in standalone CLI,
  local container, or Cloud Run mode
- **THEN** `codemender-runner` MUST NOT set its own identifier, and every `cm`
  command MUST run with `CM_TEAM_ID="acme-security"`.

#### Scenario: An empty team identifier opts out

- **GIVEN** a customer who has set `CM_TEAM_ID=""` in the environment that
  starts `codemender-runner`
- **WHEN** `codemender-runner` runs a CodeMender operation in standalone CLI,
  local container, or Cloud Run mode
- **THEN** `codemender-runner` MUST NOT set its own identifier, and every `cm`
  command MUST run with the customer's empty `CM_TEAM_ID`.

#### Scenario: A team identifier in the user configuration file is left for `cm` to apply

- **GIVEN** a customer whose CodeMender user configuration file sets `team_id`,
  to their own identifier or to `""`, and who has not set `CM_TEAM_ID`
- **WHEN** `codemender-runner` runs a CodeMender operation in the environment
  that holds that file
- **THEN** every `cm` command MUST run without a `CM_TEAM_ID` from
  `codemender-runner`, so that `cm` applies the setting from the file, and
  that setting MUST still be in the file afterwards.

#### Scenario: An invalid team identifier stops a sandboxed run before it starts

- **GIVEN** a customer who has set `CM_TEAM_ID="not valid!"` in a GitHub
  Actions workflow
- **WHEN** the GitHub Actions entry point starts a local container or Cloud Run
  run
- **THEN** the run MUST fail with an error that names the invalid value before
  any sandbox starts, and `cm-runner` MUST NOT be used in its place.

---

### REQ-0003: User Documentation {#req-0003}

The repository's user documentation MUST state:

1. that `codemender-runner` does not collect telemetry itself, and that the
   `cm` commands it runs carry the identifier `cm-runner` by default, which is
   anonymous and indicates only that the request came from
   `codemender-runner`; and
2. how a customer replaces that identifier with their own team identifier or
   removes it by setting an empty one, with an example for CI/CD workflows.

#### Scenario: A customer finds what is sent and how to remove it

- **GIVEN** a customer reading the repository README or a setup guide
- **WHEN** the customer looks up telemetry
- **THEN** the documentation MUST state the default `cm-runner` identifier,
  that it is anonymous, and how to replace or remove it.
