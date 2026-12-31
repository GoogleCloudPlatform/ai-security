# `telemetry` Package (Opt-In Zero-Code CI/CD Telemetry)

## Overview

`packages/telemetry` (`codemender-telemetry`) defines the V1 opt-in CI/CD
telemetry contract for `codemender-runner`:

- `telemetry.models` defines the V1 record fields.
  `TelemetryRecord` serializes only allowlisted fields and reports validation
  errors without echoing rejected values. `CmStats` rejects raw usage payloads
  over 64 KiB before parsing, normalizes `model` and `models`, and preserves
  valid fields when other values are invalid.
- `TelemetryRecord.try_create` treats blank optional host strings as absent
  and preserves correlation IDs without truncation. It skips malformed host
  records. If a valid outcome conflicts with the task or status, it warns and
  corrects that outcome without discarding token usage.
- `telemetry.base` defines the thread-safe, fail-open `TelemetrySink` interface
  for the trusted outer CI host (Zone 1). The default `NoOpTelemetrySink`
  silently discards records.

The base package requires only `attrs` and is independent of repository-host
and sandbox packages. Install `codemender-telemetry[bigquery]` on the outer CI
host to enable the optional writer. Installing the extra alone does not enable
telemetry.

## Writing to BigQuery

Pass an explicit destination project and execution mode to the factory. The
following example uses the outer host's application default credentials and a
pre-provisioned `codemender_telemetry.task_runs` table:

```python
from telemetry import create_telemetry_sink

sink = create_telemetry_sink(project_id="my-project", execution_mode="cloud_run")
try:
    sink.emit(record)  # A validated TelemetryRecord.
finally:
    sink.close()
```

Pass `dataset` and `table` as separate names, not a dotted path. The sink
preserves case and spaces in table names. BigQuery checks service-specific
naming rules on insert.

In `local` mode, set `CODEMENDER_TELEMETRY_CREDENTIALS_PATH` to the outer host's
separate Workload Identity Federation configuration file. Never mount it in
the sandbox. Local mode does not fall back to application default credentials.

A missing or blank project selects the silent No-Op sink. Invalid configuration,
missing dependencies, or credential setup failures produce a warning and a
No-Op sink. Write failures warn on `stderr` without failing CI.

`timeout_seconds` (default 10) sets both the SDK's retry window and the
request timeout. Each retry gets the full request timeout, so writing one
record can take longer than 10 seconds. The BigQuery SDK handles retries and
backoff, reusing the same row and event ID for best-effort deduplication.

## Development & Testing

```bash
# Run package tests via Makefile (sets PYTHONPATH automatically):
make test-package

# Run just the telemetry source tests:
PYTHONPATH=packages/telemetry/src pytest packages/telemetry

# Test the installed wheel in a clean environment without cloud credentials:
python -m pip install './packages/telemetry[bigquery]' pytest
test_dir=$(mktemp -d)
cp packages/telemetry/src/telemetry/test_bigquery.py "$test_dir/"
python -I -m pytest "$test_dir/test_bigquery.py"
```

## Architecture Decisions & System Specifications

- [CodeMender Runner System Specification](../../docs/openspec/specs/tech/systems/codemender-runner/spec.md):
  Core system architecture and package boundaries.
- [Security and Trust Zones System Specification](../../docs/openspec/specs/tech/systems/security-and-trust-zones/spec.md):
  Zone 1 outer-host vs. Zone 2 untrusted sandbox isolation.
- [ADR-0001](../../docs/adr/ADR-0001.md):
  Python 3.11+ stack, PEP 621 workspace layout, scoped extras, and co-located tests.
- [ADR-0002](../../docs/adr/ADR-0002.md):
  Clean machine-readable `stdout` and human diagnostics on `stderr`.
- [ADR-0005](../../docs/adr/ADR-0005.md):
  Independently installable workspace packages keeping outer-host SDKs out of the sandbox.
