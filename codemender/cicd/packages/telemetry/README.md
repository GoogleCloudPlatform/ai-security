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
and sandbox packages. It includes no BigQuery SDK or writer.

## Development & Testing

```bash
# Run package tests via Makefile (sets PYTHONPATH automatically):
make test-package

# Run just the telemetry source tests:
PYTHONPATH=packages/telemetry/src pytest packages/telemetry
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
