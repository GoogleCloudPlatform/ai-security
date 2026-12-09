<!--
sdd_spec_id: docs/openspec/specs/tech/components/runner-attribution/spec.md
sdd_level: COMPONENT
sdd_implements:
  - docs/openspec/specs/tech/systems/codemender-runner/spec.md
  - docs/openspec/specs/tech/systems/security-and-trust-zones/spec.md
sdd_extends: NONE
-->

# Design: Runner Attribution

## Context

`codemender-runner` collects no telemetry of its own. The CodeMender CLI (`cm`)
attaches a customer-configurable team identifier (`team_id`) to its backend
requests (the `X-CodeMender-Team-Id` header) and to its usage telemetry. `cm`
reads that identifier from the `--team-id` flag, `$CM_TEAM_ID`, the user
configuration file (`$CM_HOME/config.yaml` or `~/.codemender/config.yaml`), and
project-scoped configuration (`<project-root>/.codemender/config.yaml`), and
applies its own precedence between them.

Without a default, requests that `cm` sends for `codemender-runner` are
indistinguishable on the CodeMender service from direct `cm` CLI runs. The
runner therefore supplies an anonymous default, `cm-runner`, which says only
that a request came from `codemender-runner`, and it steps aside whenever the
customer has set a team identifier of their own, including an empty one to opt
out.

Governed by [Runner Attribution Specification](spec.md),
[CodeMender Runner System Design](../../systems/codemender-runner/design.md),
[Security and Trust Zones System Design](../../systems/security-and-trust-zones/design.md),
[Launcher Component Specification](../launcher/spec.md),
[ADR-0002](../../../../../adr/ADR-0002.md), and
[ADR-0003](../../../../../adr/ADR-0003.md).

---

## Decisions

### Decision 1: Set a Default `CM_TEAM_ID` per `cm` Subprocess Only When the Customer Has Not Set a Team Identifier {#decision-1}

**Implements:** [REQ-0001](spec.md#req-0001), [REQ-0002](spec.md#req-0002)

- **Choice:** For each `cm` command, `CmAdapter`
  ([`codemender/cm.py`](../../../../../../packages/codemender/src/codemender/cm.py))
  sets `CM_TEAM_ID=cm-runner` on a per-subprocess copy of the environment, and
  only when neither of the following is present:
  1. a `CM_TEAM_ID` key in the subprocess environment, including an empty
     value; or
  2. a top-level `team_id` key, including `""` or `null`, in the user
     configuration file (`$CM_HOME/config.yaml` or
     `$HOME/.codemender/config.yaml`).

  When either is present, `CmAdapter` passes the environment on exactly as it
  received it: whatever the customer configured reaches `cm` unchanged, and
  `cm` applies its own precedence and validation. The `--team-id` flag is not
  a customer option here, because `codemender-runner` builds every `cm`
  command line itself and never passes that flag.
- **The value is a constant:** `cm-runner` is the same for every customer and
  every `codemender-runner` release and carries no customer, project, or
  repository information, so the CodeMender service can match it exactly.
- **Reading the user configuration file:** The file is parsed as YAML, with
  the parser that `codemender-runner` already uses to read and update that
  same file. A file that does not exist means the customer has set no
  `team_id` there. A file that exists but cannot be read or parsed is treated
  as if it set one, and the default is not applied. This keeps two
  guarantees: the runner never replaces a customer's setting by mistake, and
  deciding on the default never fails a `cm` command. The parser is loaded
  only when there is a file to parse, so importing `CmAdapter` still needs no
  third-party package.
- **Why:**
  - **Nothing on disk changes, and every `cm` command is covered:** Setting
    `CM_TEAM_ID` on a copy of the child environment never touches
    `~/.codemender/config.yaml` or repository files, so the runner identifier
    cannot leak into later direct `cm` runs on the same machine, and it applies
    to every `cm` command the runner starts, including `cm init` and runs with
    `--no-init`.
  - **`cm` stays the only place that decides precedence:** The runner answers
    one question—has the customer set a team identifier?—and otherwise leaves
    every setting untouched, so it never has to mirror `cm`'s precedence rules.
  - **Works with every `cm` release:** A `cm` release that predates `team_id`
    ignores an environment variable it does not know, whereas it would reject
    an unknown `--team-id` flag.
  - **Environment pass-through stays intact:** `CmAdapter` removes and
    rewrites nothing. It adds this one non-secret variable, and only when the
    customer has set none. [ADR-0003](../../../../../adr/ADR-0003.md) records
    that exception, and the pass-through requirements that restate the ADR
    ([Find-Diff REQ-0004](../find-diff/spec.md#req-0004),
    [Fix REQ-0007](../fix/spec.md#req-0007),
    [Verify REQ-0007](../verify/spec.md#req-0007),
    [Worker REQ-0005](../worker/spec.md#req-0005)) still hold for every
    variable that `cm` inherits.
- **Follow-up (project-level configuration):** `cm` gives `CM_TEAM_ID`
  precedence over a `team_id` set in a repository's `.codemender/config.yaml`,
  so today the runner's default supersedes a team identifier that is set only
  there. Stepping aside for that option as well belongs with the adoption of
  official project-level configuration in `codemender-runner` and is left to
  that work; until then, customers set `CM_TEAM_ID`.
- **Alternatives Considered:**
  - *Writing `team_id: cm-runner` into a configuration file (the user
    `~/.codemender/config.yaml`, or the repository's
    `.codemender/config.yaml`) instead of setting an environment variable:*
    Considered because a configuration file ranks below `CM_TEAM_ID` in `cm`,
    so a customer's environment variable would override the default without
    the runner checking for it. It makes the code more complex, not simpler:
    1. **It still has to inspect customer settings.** A `team_id` that the
       customer already has in the user file must not be overwritten, so the
       runner would read that file before writing, as it does now.
    2. **Opt-out and `--no-init` get harder.** Removing the identifier with
       `CM_TEAM_ID=""` would work only if `cm` lets an empty variable override
       a `team_id` in the user file, which is not for the runner to decide,
       and a `--no-init` run would either miss the default or inherit a stale
       one from an earlier `init`.
    3. **It changes state that outlives the run.** A default written to the
       user file leaks into later direct `cm` runs on the same machine, and
       one written to the repository dirties the Git working tree (violating
       [CodeMender Runner REQ-0005](../../systems/codemender-runner/spec.md#req-0005)
       and the clean-tree checks of `cm-runner fix` and `verify`).
  - *Appending the runner release version (`cm-runner-<version>`):* Not
    adopted. A single constant is enough to tell runner traffic from direct
    `cm` usage, is identical for every customer, and can be matched exactly by
    the service. A version can be added later if per-release reporting is
    needed.
  - *Combining the runner identifier with the customer's team identifier (for
    example, `cm-runner--<team_id>`):* Rejected because it alters the value the
    customer set and leaves the customer no way to opt out.
  - *Loopback TLS/HTTP2 proxy mutating `user-agent` / `x-goog-api-client`:*
    Rejected because terminating TLS locally adds heavy dependencies, bypasses
    `cm`'s regional endpoint handling, and risks stalling long-running
    streaming sessions.

### Decision 2: The GitHub Actions Entry Point Forwards `CM_TEAM_ID` into the Sandbox Explicitly {#decision-2}

**Implements:** [REQ-0002](spec.md#req-0002)

- **Choice:** The GitHub Actions entry point (`gha_runner.create_launcher`)
  reads `CM_TEAM_ID` from its own environment and hands it to the launcher it
  creates as an explicit, tri-state `Optional[str]` argument:
  - `None` (the variable is absent): nothing is forwarded, so Zone 2 applies
    its own user configuration or the default `cm-runner`.
  - `""` (the variable is present and empty): the empty value is forwarded, as
    `-e CM_TEAM_ID=` by `LocalDockerLauncher` and as
    `EnvVar(name="CM_TEAM_ID", value="")` on the Cloud Run Job execution
    (through `create_cloudrun_launcher` and `CloudRunConfig`), so Zone 2 can
    tell an opt-out from "not set".
  - Any other value: checked against `^[A-Za-z0-9._-]{1,63}$` when the
    launcher is constructed and then forwarded unchanged. An invalid value
    raises `ValueError`, which the entry point reports as an error before any
    sandbox starts.

  In both backends the sandbox starts `cm-worker`, which runs `CmAdapter` in
  the container's own environment, so the forwarded variable is exactly what
  [Decision 1](#decision-1) inspects.
- **Why:**
  - **An opt-out must survive the trust boundary:** Treating `""` like `None`
    would drop a customer's `CM_TEAM_ID=""` before it reached the sandbox, and
    Zone 2 would then set `cm-runner`.
  - **Explicit, never ambient:** Neither launcher reads `CM_TEAM_ID` from its
    own process environment; only a value that the entry point passes is
    forwarded. This keeps the launch-boundary allowlist explicit
    ([Launcher REQ-0008](../launcher/spec.md#req-0008),
    [Launcher REQ-0009](../launcher/spec.md#req-0009)):
    `-e CM_TEAM_ID=<value>` is a `KEY=VALUE` pair, never a bare `-e VAR`, and
    it is the only customer-supplied value on the Cloud Run execution.
  - **Fail before the sandbox starts:** Checking the value at the launch
    boundary means that only a constrained, non-secret value crosses into
    Zone 2, and that a mistyped value is reported once, up front, instead of
    by every `cm` command inside the sandbox.
- **GitLab CI:** `cm-gitlab` does not dispatch sandbox tasks yet, and its
  Cloud Run overrides are specified to carry no variables from the GitLab job
  ([GitLab REQ-0003](../gitlab/spec.md#req-0003)). Forwarding a job-level
  `CM_TEAM_ID` there needs the same exception when dispatch is added. A
  `CM_TEAM_ID` set on the Cloud Run Job itself reaches `cm` on any platform,
  because it is part of the sandbox's own environment
  ([Decision 1](#decision-1)).
- **Alternatives Considered:**
  - *An action input (`with: team-id: ...`) instead of a variable in the
    workflow's `env:`:* Rejected. In GitHub Actions an input that the caller
    leaves out evaluates to `""`, so the entry point could not tell "not set"
    from the empty opt-out. An environment variable keeps the two apart, and
    it is the same `CM_TEAM_ID` that `cm` itself reads.

### Decision 3: User-Facing Documentation Under "Telemetry" {#decision-3}

**Implements:** [REQ-0003](spec.md#req-0003)

- **Choice:** Keep one canonical explanation and point to it from the places
  customers start:
  - **Canonical text:** the
    [`README.md` Telemetry section](../../../../../../README.md#telemetry)
    states that this repository collects no telemetry itself, that the `cm` CLI
    may, and that the runner sets the anonymous `cm-runner` identifier,
    together with how to replace or remove it.
  - **GitHub Actions example:**
    [`.github/SETUP.md`](../../../../../../.github/SETUP.md#telemetry) shows
    setting `CM_TEAM_ID` in a workflow.
  - **Pointers:** one-line notes in
    [`packages/codemender/README.md`](../../../../../../packages/codemender/README.md)
    and the Cloud Run and Local Docker + gVisor guides
    ([`docs/user-guides/cloud-run.md`](../../../../../user-guides/cloud-run.md),
    [`docs/user-guides/local-gvisor.md`](../../../../../user-guides/local-gvisor.md)).
- **Why:** Customers reach `codemender-runner` through different entry points;
  a single short source of truth in `README.md` keeps the wording consistent,
  and describing the value as an anonymous identifier under "Telemetry" tells
  customers plainly what is sent and that it does not identify them.

---

## Architecture

```mermaid
flowchart TD
    Z1["Zone 1: GitHub Actions entry point\n(CM_TEAM_ID unset | '' | 'my-team')"]
    L["Launcher, explicit argument only\n(LocalDockerLauncher -e CM_TEAM_ID=... /\nCloud Run execution EnvVar)"]
    Z2["Zone 2: cm-worker -> CmAdapter.run()"]
    CHECK{"Customer set CM_TEAM_ID (incl. '')\nor team_id in user config?"}
    PASS["Set nothing\n(cm applies the customer's setting)"]
    DEF["Set CM_TEAM_ID=cm-runner"]
    CM["cm CLI -> X-CodeMender-Team-Id"]

    Z1 --> L --> Z2 --> CHECK
    CHECK -- Yes --> PASS --> CM
    CHECK -- No --> DEF --> CM
```
