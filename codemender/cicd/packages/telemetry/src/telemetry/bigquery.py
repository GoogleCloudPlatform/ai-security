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
# Governing: docs/openspec/specs/tech/components/telemetry/spec.md#req-0005
# Governing: docs/openspec/specs/tech/components/telemetry/spec.md#req-0006
# Governing: docs/openspec/specs/tech/components/telemetry/spec.md#req-0007
"""Optional BigQuery streaming writer for the trusted CI host."""

import logging
import os
import threading

from google.api_core import exceptions
from google.auth import identity_pool
from google.cloud import bigquery

from telemetry import base
from telemetry import models


logger = logging.getLogger(__name__)


def create_client(project_id: str, execution_mode: str) -> bigquery.Client:
  """Creates the outer host's BigQuery client.

  Args:
    project_id: Explicit telemetry destination project.
    execution_mode: `cloud_run` uses ADC; `local` requires separate WIF.

  Returns:
    A client configured for the requested project.

  Raises:
    ValueError: The local credentials path is missing or invalid.
    OSError: The credentials file cannot be read.
  """
  if execution_mode == "cloud_run":
    return bigquery.Client(project=project_id)
  path = os.environ.get("CODEMENDER_TELEMETRY_CREDENTIALS_PATH", "")
  if not path.strip():
    raise ValueError("Local telemetry requires a dedicated credentials file.")
  credentials = identity_pool.Credentials.from_file(
      path, scopes=["https://www.googleapis.com/auth/bigquery.insertdata"]
  )
  return bigquery.Client(project=project_id, credentials=credentials)


class BigQueryTelemetrySink(base.TelemetrySink):
  """Writes one row per task attempt to a pre-provisioned table."""

  def __init__(
      self, client: bigquery.Client, dataset: str, table: str, timeout: float
  ):
    self._client = client
    dataset_ref = bigquery.DatasetReference(client.project, dataset)
    self._table = dataset_ref.table(table)
    self._timeout = timeout
    self._lock = threading.Lock()
    self._closed = False
    self._active = 0

  def emit(self, record: models.TelemetryRecord) -> None:
    """Writes a record without propagating failures to the CI job."""
    with self._lock:
      if self._closed:
        return
      self._active += 1
    try:
      if self._write(record):
        return
      cause = "insertErrors"
    except Exception as error:  # Never log raw SDK errors or rejected rows.
      if isinstance(error, exceptions.RetryError):
        error = error.cause
      cause = type(error).__name__
    finally:
      with self._lock:
        self._active -= 1
        release = self._closed and not self._active
      if release:
        self._close_client()
    logger.warning(
        "Telemetry write failed: table=%s run_id=%s event_id=%s cause=%s",
        self._table, record.run_id, record.event_id, cause,
    )

  def close(self) -> None:
    """Closes once, deferring cleanup until any active writes finish."""
    with self._lock:
      if self._closed:
        return
      self._closed = True
      if self._active:
        return
    self._close_client()

  def _write(self, record: models.TelemetryRecord) -> bool:
    """Returns True on success, False for a row-level rejection."""
    errors = self._client.insert_rows_json(
        self._table,
        [record.to_dict()],
        row_ids=[record.event_id],
        ignore_unknown_values=True,
        skip_invalid_rows=False,
        retry=bigquery.DEFAULT_INSERT_ROWS_RETRY.with_timeout(self._timeout),
        timeout=self._timeout,
    )
    return not errors

  def _close_client(self) -> None:
    try:
      self._client.close()
    except Exception as error:
      logger.warning("Telemetry close failed (%s).", type(error).__name__)
