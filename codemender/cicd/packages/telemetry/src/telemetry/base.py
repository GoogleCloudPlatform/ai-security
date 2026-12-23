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
"""CI/CD telemetry sink interface and silent default sink."""

import abc

from telemetry import models


class TelemetrySink(abc.ABC):
  """Sink for code-free records on the trusted outer CI host (Zone 1).

  Implementations must support concurrent `emit()` calls. Both `emit()` and
  `close()` must fail open without raising or writing to `stdout`.
  """

  @abc.abstractmethod
  def emit(self, record: models.TelemetryRecord) -> None:
    """Emits a record for one task attempt.

    Args:
      record: Validated, code-free telemetry.
    """

  @abc.abstractmethod
  def close(self) -> None:
    """Releases resources. Repeated calls have no effect."""


class NoOpTelemetrySink(TelemetrySink):
  """Discards records without I/O, credential lookups, or warnings."""

  def emit(self, record: models.TelemetryRecord) -> None:
    del record

  def close(self) -> None:
    """Does nothing."""
