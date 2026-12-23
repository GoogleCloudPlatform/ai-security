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

import contextlib
import io
import unittest

from telemetry import NoOpTelemetrySink
from telemetry import TaskStatus
from telemetry import TelemetryRecord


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
