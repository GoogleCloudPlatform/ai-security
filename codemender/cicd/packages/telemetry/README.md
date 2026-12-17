# `telemetry` Package (Opt-In Zero-Code CI/CD Telemetry)

## Overview

`packages/telemetry` (`codemender-telemetry`) defines the V1 opt-in CI/CD
telemetry contract for `codemender-runner`:

- **`telemetry.models` (`TelemetryRecord`, `CmStats`, `TaskStatus`, `VerifyVerdict`):**
  Owns the sink-agnostic V1 Python record models, zero-code field allowlist,
  and cross-field outcome invariants.
- **`telemetry.config` (`TelemetryConfig`):**
  Owns opt-in destination defaults and read-only `CODEMENDER_TELEMETRY_*`
  environment parsing without touching generic GCP project variables.
- **`telemetry.sanitizers`:**
  Sanitizes untrusted Zone 2 payloads (`cm_version`, `error_code`, and
  `cm stats --json` payloads with byte/depth bounds, single-`model` and
  multi-`models` normalization, and per-field fail-open degradation).
- **`telemetry.validators` (`ValidationError`):**
  Provides reusable redacted `attrs` converters and validators for opaque
  correlation IDs, host-relative repository slugs, bounded safe identifiers,
  finite non-negative durations, and `INT64` bounds.
- **`telemetry.base` (`TelemetrySink`, `NoOpTelemetrySink`):**
  Defines the thread-safe, fail-open sink interface and silent default No-Op
  sink with zero cloud SDK or repository-host dependencies.

Telemetry stays off by default and emits strictly from the trusted outer CI
host (Zone 1). Base installs require only `attrs`, keeping cloud SDKs isolated
behind the optional `codemender-telemetry[bigquery]` extra and out of the
sandbox container image.

## Development & Testing

```bash
# Run package tests via Makefile (sets PYTHONPATH automatically):
make test-package

# Or after an editable base install (without BigQuery):
pip install -e ./packages/telemetry pytest
pytest packages/telemetry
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
