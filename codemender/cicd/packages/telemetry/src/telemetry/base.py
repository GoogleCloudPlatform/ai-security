# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

# Governing: docs/openspec/specs/tech/components/telemetry/spec.md#req-0001
# Governing: docs/openspec/specs/tech/components/telemetry/spec.md#req-0004
"""Abstract base interface and default No-Op sink for CI/CD telemetry."""

from __future__ import annotations

import abc
from typing import Self

from telemetry import models


class TelemetrySink(abc.ABC):
  """Abstract sink for emitting code-free CI/CD telemetry records.

  Implementations run strictly on the trusted outer CI host (Zone 1), must be
  safe for concurrent `emit()` calls across parallel task threads, and must
  fail open on both `emit()` and idempotent `close()` without raising
  unhandled exceptions or writing to `stdout`.
  """

  def __enter__(self) -> Self:
    """Returns this sink for use in a `with` block."""
    return self

  def __exit__(self, *exc_info: object) -> None:
    """Closes the sink cleanly when exiting a `with` block."""
    del exc_info
    self.close()

  @abc.abstractmethod
  def emit(self, record: models.TelemetryRecord) -> None:
    """Emits one validated telemetry record, failing open on errors.

    Implementations must be thread-safe and must never raise unhandled
    exceptions or write to `stdout`.

    Args:
      record: Validated, zero-code `TelemetryRecord` to emit.
    """

  @abc.abstractmethod
  def close(self) -> None:
    """Releases underlying sink resources idempotently without raising."""


class NoOpTelemetrySink(TelemetrySink):
  """Default silent telemetry sink performing zero I/O, auth, or warnings."""

  def emit(self, record: models.TelemetryRecord) -> None:
    """Discards `record` silently without network calls or logging.

    Args:
      record: Telemetry record to discard.
    """
    del record

  def close(self) -> None:
    """Performs an idempotent no-op close."""
