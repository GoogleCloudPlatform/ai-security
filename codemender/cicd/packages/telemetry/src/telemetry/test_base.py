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
"""Unit tests for `telemetry.base` and base-install dependency isolation."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import contextlib
import importlib
import io
import sys
import unittest
from unittest import mock

from telemetry import NoOpTelemetrySink
from telemetry import TaskStatus
from telemetry import TelemetryRecord
from telemetry import TelemetrySink


def _sample_record(task_id: str = "find") -> TelemetryRecord:
  return TelemetryRecord(
      run_id="run-1",
      task_id=task_id,
      host_provider="github",
      organization="acme",
      repository="acme/payments",
      event_type="find-diff",
      execution_mode="cloud_run",
      task_status=TaskStatus.SUCCESS,
      exit_code=0,
      duration_seconds=1.25,
      finding_count=0,
  )


class TestNoOpTelemetrySink(unittest.TestCase):
  """Tests `TelemetrySink` ABC and silent thread-safe `NoOpTelemetrySink`."""

  def test_telemetry_sink_is_abstract(self) -> None:
    with self.assertRaises(TypeError):
      TelemetrySink()  # type: ignore[abstract]

  def test_noop_sink_emits_silently_with_zero_output(self) -> None:
    stdout_buf = io.StringIO()
    stderr_buf = io.StringIO()
    sink = NoOpTelemetrySink()

    with (
        contextlib.redirect_stdout(stdout_buf),
        contextlib.redirect_stderr(stderr_buf),
        self.assertNoLogs("telemetry", level="WARNING"),
    ):
      with sink as active_sink:
        self.assertIs(active_sink, sink)
        active_sink.emit(_sample_record())
      sink.close()
      sink.close()

    self.assertEqual(stdout_buf.getvalue(), "")
    self.assertEqual(stderr_buf.getvalue(), "")

  def test_noop_sink_supports_concurrent_emit_and_idempotent_close(
      self,
  ) -> None:
    sink = NoOpTelemetrySink()
    records = [_sample_record(task_id=f"find-{idx}") for idx in range(20)]

    with ThreadPoolExecutor(max_workers=8) as pool:
      futures = [pool.submit(sink.emit, rec) for rec in records]
      for fut in futures:
        fut.result()

    sink.close()
    sink.close()

  def test_base_package_imports_without_google_cloud_bigquery(self) -> None:
    telemetry_mods = [
        name
        for name in sys.modules
        if name == "telemetry" or name.startswith("telemetry.")
    ]
    saved = {name: sys.modules.pop(name) for name in telemetry_mods}
    try:
      with mock.patch.dict(
          sys.modules,
          {"google.cloud": None, "google.cloud.bigquery": None},
      ):
        fresh = importlib.import_module("telemetry")
        sink = fresh.NoOpTelemetrySink()
        sink.emit(
            fresh.TelemetryRecord(
                run_id="run-1",
                task_id="find",
                host_provider="github",
                organization="acme",
                repository="acme/payments",
                event_type="find-diff",
                execution_mode="cloud_run",
                task_status=fresh.TaskStatus.SUCCESS,
                exit_code=0,
                duration_seconds=1.0,
                finding_count=0,
            )
        )
        sink.close()
    finally:
      for name in list(sys.modules):
        if name == "telemetry" or name.startswith("telemetry."):
          del sys.modules[name]
      sys.modules.update(saved)


if __name__ == "__main__":
  unittest.main()
