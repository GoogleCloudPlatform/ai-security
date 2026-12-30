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
import logging

from telemetry import models
from telemetry import validators


logger = logging.getLogger(__name__)
_DESTINATION_DELIMITERS = frozenset(r"./\?#%:@$")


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


def create_telemetry_sink(
    *,
    project_id: str | None = None,
    execution_mode: str | None = None,
    dataset: str = "codemender_telemetry",
    table: str = "task_runs",
    timeout_seconds: float = 10.0,
) -> TelemetrySink:
  """Creates an optional telemetry sink for the outer CI host.

  Args:
    project_id: Destination project. Missing or blank disables telemetry.
    execution_mode: Required when enabled: `local` or `cloud_run`.
    dataset: Destination dataset name.
    table: Destination table name.
    timeout_seconds: Positive timeout for each request and the retry window.

  Returns:
    A BigQuery sink, or a NoOpTelemetrySink if disabled or setup fails.
  """
  try:
    if project_id is None or not project_id.strip():
      return NoOpTelemetrySink()
    timeout = validators.check_finite_float(timeout_seconds, "timeout_seconds")
    if not timeout or execution_mode not in ("local", "cloud_run"):
      raise validators.ValidationError("Invalid telemetry settings.")
    _validate_destination(project_id, dataset, table)
    from telemetry import bigquery

    client = bigquery.create_client(project_id, execution_mode)
    return bigquery.BigQueryTelemetrySink(client, dataset, table, timeout)
  except ImportError:
    logger.warning("Telemetry needs codemender-telemetry[bigquery].")
  except Exception as error:  # Setup failures must not prevent CI startup.
    logger.warning("Telemetry setup failed (%s).", type(error).__name__)
  return NoOpTelemetrySink()


def _validate_destination(project_id: str, dataset: str, table: str) -> None:
  """Keep names distinct and safe for request paths and warning logs."""
  for name in (project_id, dataset, table):
    if (
        not name.strip()
        or not name.isprintable()
        or not _DESTINATION_DELIMITERS.isdisjoint(name)
    ):
      raise validators.ValidationError("Invalid BigQuery destination.")
