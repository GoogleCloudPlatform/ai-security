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
"""Unit tests for `telemetry.base`."""

import builtins
import contextlib
import io
import unittest
from unittest import mock

from telemetry import create_telemetry_sink
from telemetry import NoOpTelemetrySink
from telemetry import TaskStatus
from telemetry import TelemetryRecord


class TestCreateTelemetrySink(unittest.TestCase):

  def test_unconfigured_ignores_unrelated_settings(self):
    with self.assertNoLogs("telemetry", level="WARNING"):
      for project in (None, "", "  "):
        sink = create_telemetry_sink(
            project_id=project, execution_mode="local", timeout_seconds=0
        )
        self.assertIsInstance(sink, NoOpTelemetrySink)

  def test_invalid_configuration_warns_once_without_echoing_input(self):
    for overrides in (
        {"dataset": "  "},
        {"table": "extra.segment"},
        {"table": "task\nruns"},
        {"project_id": "secret/project"},
        {"execution_mode": "unsupported"},
        {"timeout_seconds": 0},
        {"timeout_seconds": True},
        {"timeout_seconds": float("nan")},
    ):
      config = {"project_id": "my-project", "execution_mode": "local"}
      with self.subTest(overrides=overrides), self.assertLogs(
          "telemetry", level="WARNING"
      ) as logs:
        sink = create_telemetry_sink(**(config | overrides))
      self.assertIsInstance(sink, NoOpTelemetrySink)
      self.assertEqual(len(logs.output), 1)
      self.assertIn("ValidationError", logs.output[0])
      self.assertNotIn("secret", logs.output[0])

  def test_missing_bigquery_extra_warns_and_falls_back(self):
    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
      fromlist = kwargs.get("fromlist")
      if fromlist is None and len(args) > 2:
        fromlist = args[2]
      if name == "telemetry" and fromlist and "bigquery" in fromlist:
        raise ModuleNotFoundError("No module named 'google'")
      return real_import(name, *args, **kwargs)

    stdout_buf = io.StringIO()
    with (
        contextlib.redirect_stdout(stdout_buf),
        mock.patch.object(builtins, "__import__", side_effect=fake_import),
        self.assertLogs("telemetry", level="WARNING") as logs,
    ):
      sink = create_telemetry_sink(
          project_id="my-project", execution_mode="cloud_run"
      )
    self.assertIsInstance(sink, NoOpTelemetrySink)
    self.assertEqual(stdout_buf.getvalue(), "")
    self.assertEqual(len(logs.output), 1)
    self.assertIn("codemender-telemetry[bigquery]", logs.output[0])


class TestNoOpTelemetrySink(unittest.TestCase):
  """Tests silent `NoOpTelemetrySink`."""

  def test_noop_sink_emits_silently_with_zero_output(self) -> None:
    stdout_buf = io.StringIO()
    stderr_buf = io.StringIO()
    record = TelemetryRecord(
        run_id="run-1",
        task_id="find",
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
    sink = NoOpTelemetrySink()

    with (
        contextlib.redirect_stdout(stdout_buf),
        contextlib.redirect_stderr(stderr_buf),
        self.assertNoLogs("telemetry", level="WARNING"),
    ):
      sink.emit(record)
      sink.close()
      sink.close()

    self.assertEqual(stdout_buf.getvalue(), "")
    self.assertEqual(stderr_buf.getvalue(), "")


if __name__ == "__main__":
  unittest.main()
