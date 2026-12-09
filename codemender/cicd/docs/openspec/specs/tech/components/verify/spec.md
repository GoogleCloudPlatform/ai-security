<!--
sdd_spec_id: docs/openspec/specs/tech/components/verify/spec.md
sdd_level: COMPONENT
sdd_implements:
  - docs/openspec/specs/tech/systems/codemender-runner/spec.md
  - docs/openspec/specs/tech/systems/security-and-trust-zones/spec.md
sdd_extends: NONE
-->

# Verify Component Specification: Verify One Finding (`cm-runner verify`)

**Implements Spec:** [CodeMender Runner](../../systems/codemender-runner/spec.md), [Security and Trust Zones](../../systems/security-and-trust-zones/spec.md)

**Extends Spec:** NONE

**Governing Journeys:**
- **Change Reviewer & Contributor (`pr-reviewer`, `pr-author`)**: See [User Journeys](../../../index.md#user-journeys) (`docs/openspec/specs/journeys/pr-on-demand-verify/spec.md`, `docs/openspec/specs/journeys/pr-automated-remediation/spec.md`) for exploitability verification outcomes (`DISMISSED`, `VERIFIED`, `OPEN`).
- **Platform & Security Operator (`ci-operator`)**: Local SARIF I/O, fail-open remediation unless refuted (`DISMISSED`), and clean repository resets.

## Overview

This specification defines the command-line interface, input contract, SARIF
metadata update contract, `stdout` output contract, and `--out` artifact
contract for the `cm-runner verify` subcommand.

`cm-runner verify` is a generic, storage-agnostic local CLI runner that takes
**one finding as a local SARIF file** (or on `stdin` with `--finding -`)—the
exact same single-finding SARIF input that `cm-runner fix` consumes (see
[Fix](../fix/spec.md))—imports it into `cm` with `cm report import`, runs
`cm verify` on the newly assigned finding ID, resets any working-tree changes
outside `.cm_project` and `.exploit/`, and inspects the finding's post-verify
status in `cm`'s database. Rather than overwriting the input file in place or
interacting with cloud storage directly, `cm-runner verify` emits the updated
single-finding SARIF 2.1.0 document on `stdout` and (when `--out DIR` is passed)
writes a **new** file `DIR/<finding-name>.sarif`.

It leaves the `cm` sandbox intact and relies on `cm`'s defaults, global
`~/.codemender/config.yaml`, and project-scoped `<repo>/.codemender/` configs
([Security and Trust Zones REQ-0008](../../systems/security-and-trust-zones/spec.md#req-0008)).

Downstream orchestration (GitHub Actions, GitLab CI, or Cloud Run) inspects the
emitted SARIF JSON and **skips `cm-runner fix` only when `verify` successfully
demonstrates the finding is not exploitable (`status == "DISMISSED"`)**. If
`verify` confirms the finding (`VERIFIED`), is inconclusive (`OPEN`), or fails
for any reason (exit `3`), the orchestrator continues to `cm-runner fix` (see
[design.md — Verification Outcomes & Expected Downstream Behaviour](design.md#verification-outcomes--expected-downstream-fix-behaviour)).

The core `cm report import` and `cm verify` behaviour this spec builds on was
originally checked against `cm` 0.11.0 (see
[design.md](design.md#verified-cm-behaviour)), while project-scoped
configuration relies on **`cm` `0.23.0` or newer**
([Security and Trust Zones REQ-0008](../../systems/security-and-trust-zones/spec.md#req-0008)).

This specification is governed by and references:

- [Find-Diff Component Specification](../find-diff/spec.md) — produces the SARIF findings this
  command consumes.
- [Fix Component Specification](../fix/spec.md) — shares single-finding CLI flags, pre-flight, and import semantics,
  and consumes the finding SARIF input when `verify` does not dismiss it.
- [CodeMender Runner System Specification](../../systems/codemender-runner/spec.md) and [Security and Trust Zones](../../systems/security-and-trust-zones/spec.md)
- [ADR-0002: Machine-Readable Output Contract](../../../../../adr/ADR-0002.md)
- [ADR-0005: Single Multi-Platform Repository with Independently Installable Packages](../../../../../adr/ADR-0005.md)
- [ADR-0003: Environment Variable Scrubbing When Running `cm`](../../../../../adr/ADR-0003.md)
- [Timeouts Component Specification](../timeouts/spec.md) — Layer 1 `verify` and `report` timeout budgets.

## Requirements

### REQ-0001: CLI Subcommand Registration & Minimal Argument Surface {#req-0001}

The `cm-runner` CLI MUST provide the `verify` subcommand (running automatic
`init` beforehand unless `--no-init` is passed). When `--out DIR` is supplied,
the output artifact filename MUST be `<stem>.sarif` (or `finding.sarif` when
`--finding -` reads from `stdin`).

`verify` MUST accept only the following command-specific flags:

- `--finding FILE`: **Required.** Path to a local SARIF 2.1.0 file holding
  exactly one finding, or `-` to read it from `stdin`—the same input flag and
  semantics as `cm-runner fix`.
- `--repo PATH`: Path to the Git repository to verify against (default: `.`).
- `--out DIR`: Optional directory where a new updated SARIF file
  (`DIR/<finding-name>.sarif`) is written.

All user-supplied filesystem paths (`--repo`, `--out`, and `--finding` when it
is not `-`) MUST be normalised to resolved absolute paths with user home expansion.

`verify` MUST NOT expose `--model`, `--context`, `--skip-exploit-verification`,
retry flags, or cloud storage (`gs://`) flags. The model comes from `cm`'s
default model catalog, and fetching findings from and syncing results to remote
storage is the responsibility of the outer orchestration layer.

#### Scenario: Verifying a Local Finding SARIF File in the Current Directory

- **GIVEN** a Git repository in the current working directory and a local
  finding SARIF file `findings/finding-00.sarif`
- **WHEN** `cm-runner verify --finding findings/finding-00.sarif` is invoked
- **THEN** `--repo` resolves to the current working directory, `--finding` resolves
  to the absolute path of `findings/finding-00.sarif`, `--out` is unset, and
  the output artifact filename is `finding-00.sarif`.

#### Scenario: Reading the Finding from `stdin` and Writing to `--out`

- **GIVEN** a Git repository at `/workspace`
- **WHEN** `cm-runner verify --finding - --repo /workspace --out /tmp/verified`
  is invoked
- **THEN** `--finding` reads from `stdin`, `--repo` resolves to
  `/workspace`, `--out` resolves to `/tmp/verified`, and the output artifact filename is
  `finding.sarif`.

______________________________________________________________________

### REQ-0002: Input Validation (Exit Code `2`) {#req-0002}

`cm-runner verify` MUST check the
command line before anything is run. On any validation failure it MUST log the
reason to `stderr`, write nothing to `stdout`, and return exit code `2`:

1. `--repo` does not exist or is not a directory.
1. `--finding` is not `-` and is not an existing, readable regular file.
1. `--out` points to an existing regular file.

The finding content MUST then be read and checked as SARIF 2.1.0,
also exiting `2` on failure:

4. The content is not valid JSON, or is not a SARIF document
   with a `runs` list.
1. The document does not hold **exactly one** result across all `runs`.

A SARIF file with zero or multiple results is rejected so one `verify` run
always corresponds to one finding.

#### Scenario: Rejecting a Missing Finding File

- **GIVEN** `missing.sarif` does not exist on disk
- **WHEN** `cm-runner verify --finding missing.sarif` is invoked
- **THEN** the command logs that `--finding` is not a readable file, emits zero
  bytes on `stdout`, and exits `2` without calling Git or `cm`.

#### Scenario: Rejecting a SARIF File with Two Findings

- **GIVEN** `report.sarif` holds two results in `runs[0].results`
- **WHEN** `cm-runner verify --finding report.sarif` is invoked
- **THEN** the command logs that `verify` takes exactly one finding, emits zero
  bytes on `stdout`, and exits `2` without calling Git or `cm`.

______________________________________________________________________

### REQ-0003: Repository Pre-Flight Checks (Exit Code `3`) {#req-0003}

Before calling `cm`, `verify` MUST check the repository state. On failure it
MUST log the reason to `stderr`, write nothing to `stdout`, and exit `3`:

1. `--repo` is not inside a Git working tree (shared with
   [Find-Diff](../find-diff/spec.md) and [Fix](../fix/spec.md)).
1. `--repo` has uncommitted changes: modified, staged, or untracked files.
   The files `cm` itself writes into a
   repository, **`.cm_project` and `.exploit/`, MUST be
   ignored** by this check.

The second check exists because **`cm verify` discards uncommitted work before
it starts** (`git checkout HEAD -- . && git clean -fd`). Refusing to run
protects work that would otherwise be lost without warning. Ignoring `cm`'s own
files lets `verify` run straight after `find-diff` or a previous `verify` run.

#### Scenario: Refusing to Run with Uncommitted Work

- **GIVEN** `app.py` has an uncommitted edit in `--repo`
- **WHEN** `cm-runner verify --finding f.sarif` is invoked
- **THEN** the command lists `app.py` on `stderr` noting `'cm verify' would
  discard it`, does not call `cm`, emits zero bytes on `stdout`, and exits `3`.
  `app.py` is unchanged.

#### Scenario: Running After `find-diff` or `verify` Left `.cm_project` and `.exploit/`

- **GIVEN** the only untracked entries in the repository are `.cm_project` and
  `.exploit/poc.sh`
- **WHEN** `cm-runner verify --finding f.sarif` is invoked
- **THEN** the pre-flight check passes and verification proceeds.

______________________________________________________________________

### REQ-0004: Import, Verify, Reset Working Tree, and Read Status {#req-0004}

In accordance with [ADR-0005](../../../../../adr/ADR-0005.md),
`cm-runner verify` MUST operate strictly against the local Git repository and
`cm` CLI without communicating with repository hosting APIs or cloud storage,
invoking `cm` with closed `stdin`, separate `stdout`/`stderr` capture, and
explicit timeouts.

`verify` MUST run these steps in order, stopping at the first execution failure:

1. **List existing findings:** `cm report --format json` in working directory `--repo`
   (under the Layer 1 `report` timeout in
   [Timeouts](../timeouts/spec.md#req-0001)) and record their `finding_id`s.
1. **Import the finding:**
   `cm report import -f <sarif_file> -p <repo>` in working directory `--repo`
   (under the Layer 1 `report` timeout in
   [Timeouts](../timeouts/spec.md#req-0001)),
   where `<sarif_file>` is the resolved `--finding` path, or a temporary file
   outside `--repo` when `--finding -` was given (deleted afterwards; if the temporary directory is inside `--repo`, `verify` MUST exit `3` without calling `cm`).
1. **Find the new ID:** run `cm report --format json` in working directory `--repo`
   (under the Layer 1 `report` timeout in
   [Timeouts](../timeouts/spec.md#req-0001)) again.
   There MUST be exactly one `finding_id` that was not there in step 1 (any
   `finding_id` embedded in the input SARIF properties MUST NOT be used
   directly).
1. **Verify:** `cm verify -y --bypass-warning <finding_id>` in working directory
   `--repo` (under the Layer 1 `verify` timeout in
   [Timeouts](../timeouts/spec.md#req-0001)). All of `cm`'s `stdout` and `stderr` MUST be
   logged to `cm-runner`'s `stderr`.
1. **Reset working tree (always executed after `cm verify`):**
   revert any tracked file modifications (`git checkout HEAD -- .`) and clean
   any untracked files (`git clean -fd`) outside `.cm_project` and `.exploit/`
   that the verification agent made in `--repo`.
1. **Read status:** run `cm report --format json` in working directory `--repo`
   (under the Layer 1 `report` timeout in
   [Timeouts](../timeouts/spec.md#req-0001)) and read
   the finding's `status` and `dismiss_reason`.

If `cm verify` fails to start, exits with a non-zero code, or times out,
or if resetting the working tree fails, `verify` MUST log the
failure to `stderr`, emit zero bytes on `stdout`, write nothing to `--out`, and
exit `3`. `verify` MUST NOT make more than one `cm verify` attempt.

#### Scenario: Successful Verification Run

- **GIVEN** a clean repository at `/workspace` and a finding at
  `/tmp/finding-00.sarif`
- **WHEN** `cm-runner verify --repo /workspace --finding /tmp/finding-00.sarif`
  executes
- **THEN** `cm` is invoked in working directory `"/workspace"` with, in order:
  `["report", "--format", "json"]`,
  `["report", "import", "-f", "/tmp/finding-00.sarif", "-p", "/workspace"]`,
  `["report", "--format", "json"]`,
  `["verify", "-y", "--bypass-warning", "<new id>"]` (under the Layer 1 `verify` timeout; each `report` / `report import` call bounded by the Layer 1 `report` timeout, [Timeouts](../timeouts/spec.md#req-0001)),
  and `["report", "--format", "json"]`; all with inherited environment.

#### Scenario: `cm verify` Times Out

- **GIVEN** `cm verify` runs past its Layer 1 `verify` timeout
  ([Timeouts](../timeouts/spec.md#req-0001))
- **WHEN** the `cm verify` invocation times out
- **THEN** the command logs the timeout, resets the repository working tree,
  writes nothing to `--out`, emits zero bytes on `stdout`, and exits
  `3`.

______________________________________________________________________

### REQ-0005: Mapping Verification Outcomes into the Output SARIF {#req-0005}

When `cm verify` succeeds and `cm report --format json` returns the finding's
post-verification status, `cm-runner verify` MUST update a
copy of the input SARIF 2.1.0 document in memory without modifying the input
`--finding` file in place:

1. **Demonstrated Not Exploitable (reported
   `status` in `cm report --format json` is `DISMISSED` or `FALSE_POSITIVE`):**
   - Set `result["properties"]["status"] = "DISMISSED"`.
   - Set `result["properties"]["dismiss_reason"]` to `cm`'s `dismiss_reason` if non-empty, or
     (`"Finding was demonstrated not exploitable by cm verify"`) if `cm` did not
     provide one.
   - Set `result["properties"]["updated_at"]` to the current ISO-8601 UTC
     timestamp (`YYYY-MM-DDTHH:MM:SSZ`).
   - Append a SARIF 2.1.0 external suppression entry to `result["suppressions"]`:
     ```json
     {
       "kind": "external",
       "status": "accepted",
       "justification": "<dismiss_reason>"
     }
     ```
1. **Confirmed Exploitable (reported
   `status == "VERIFIED"`):**
   - Set `result["properties"]["status"] = "VERIFIED"`.
   - Set `result["properties"]["updated_at"]` to the current ISO-8601 UTC
     timestamp.
1. **Inconclusive (any other status, e.g. `status == "OPEN"` or empty):**
   - Set `result["properties"]["status"]` to the reported status (or `"OPEN"` when empty; MUST NOT
     mark as `DISMISSED`, so the downstream orchestrator continues to
     `cm-runner fix`).
   - Set `result["properties"]["updated_at"]` to the current ISO-8601 UTC
     timestamp.

All other fields of the SARIF document (`$schema`, `version`, `runs`, `tool`,
`ruleId`, `message`, `locations`, and other keys in `properties` such as the
original `finding_id`) MUST be preserved unchanged.

#### Scenario: Refuted Finding Marked `DISMISSED`

- **GIVEN** `cm report --format json` reports `status == "FALSE_POSITIVE"` with no `dismiss_reason`
- **WHEN** `verify` builds the output SARIF
- **THEN** `properties` sets `status = "DISMISSED"`, fallback `dismiss_reason`, and `updated_at`, appends the `"external"`/`"accepted"` suppression, and leaves `--finding` untouched.

______________________________________________________________________

### REQ-0006: `stdout` SARIF Output and New `--out` File {#req-0006}

1. **`--out DIR`:** When `--out DIR` is given, `verify`
   MUST create `DIR` if needed and write compact UTF-8 JSON + `\n` to a new
   file `DIR/<name>.sarif` **before** writing to `stdout`, where `<name>` is the
   stem of `--finding` (or `finding` when `--finding -` was used). The input
   `--finding` file MUST NOT be overwritten unless the caller explicitly pointed
   `--out` at the same directory and filename. A write failure MUST exit `3`
   with zero bytes on `stdout`. When `--out` is omitted, `verify` MUST NOT write
   any local output file outside what `cm` itself writes.
1. **`stdout`:** After any `--out` write succeeds, `verify` MUST write the
   updated SARIF 2.1.0 document as a single compact JSON line
   (terminated by `\n`) to `stdout` and flush the stream, matching
   `cm-runner find-diff`.

#### Scenario: Writing a New Updated SARIF File to `--out`

- **GIVEN** `--finding /workspace/in/cwe-94.sarif --out /workspace/verified`
- **WHEN** `verify` finishes and refutes the finding
- **THEN** `/workspace/in/cwe-94.sarif` is untouched,
  `/workspace/verified/cwe-94.sarif` is created with
  `runs[0].results[0].properties.status == "DISMISSED"`, and `stdout` contains
  the same SARIF JSON on a single line.

______________________________________________________________________

### REQ-0007: Environment, Working Tree, and Exit Codes {#req-0007}

In accordance with [ADR-0003](../../../../../adr/ADR-0003.md),
`verify` MUST pass the caller's environment unmodified to `cm` without denylist
scrubbing or creating `.codemender_cache/`.

After `cm verify` runs (whether it succeeds or fails), `verify` MUST reset any
tracked file edits and remove any untracked files outside `.cm_project` and
`.exploit/` in `--repo`, and MUST delete any
temporary SARIF file created for `stdin`, so `cm-runner fix` can run immediately
afterwards on the same repository checkout.

Exit codes, per [ADR-0002](../../../../../adr/ADR-0002.md):

- `0`: `cm verify` ran to completion, the working tree was
  reset, and the updated SARIF document (with `status` set to `DISMISSED`,
  `VERIFIED`, or `OPEN`) was written to `--out` (if given) and `stdout`.
- `2`: bad flags or invalid SARIF input (REQ-0002).
- `3`: anything else, including a missing or broken `cm`,
  a failed repository pre-flight check, a failed `cm report import`, no single
  new finding ID, a `cm verify` process error or timeout, a failed working-tree
  reset, or a failed `--out` write.

On exit `2` or `3`, `verify` MUST NOT write any bytes to `stdout`.

#### Scenario: Working Tree Reset and Inherited Environment

- **GIVEN** `--finding -` and a `cm verify` run that edits a tracked file, creates an untracked helper, and writes `.exploit/poc.sh`
- **WHEN** `cm-runner verify --finding -` finishes
- **THEN** `cm` ran with the inherited environment (no `.codemender_cache/`), the tracked edit, helper file, and `stdin` temp file are cleaned up while `.cm_project` and `.exploit/poc.sh` remain, and `verify` exits `0`.
