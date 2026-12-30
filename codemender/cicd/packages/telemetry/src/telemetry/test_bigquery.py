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
"""Tests for the optional BigQuery sink without cloud access."""

from concurrent import futures
import contextlib
import io
import json
import os
import threading
import time
import unittest
from unittest import mock

import pytest
import telemetry

bigquery = pytest.importorskip("google.cloud.bigquery")
from google.api_core import exceptions
from google.auth import credentials
from google.auth import exceptions as auth_errors
from google.auth import identity_pool
import requests


_CREDENTIALS_PATH = "CODEMENDER_TELEMETRY_CREDENTIALS_PATH"


def _record(task_id="find"):
  return telemetry.TelemetryRecord(
      run_id="run-1",
      task_id=task_id,
      host_provider="github",
      organization="acme",
      repository="acme/payments",
      event_type="find-diff",
      execution_mode="cloud_run",
      task_status="success",
      duration_seconds=1.0,
  )


class TestBigQueryFactory(unittest.TestCase):

  def test_unconfigured_ignores_ambient_gcp_env(self):
    ambient = {
        "GOOGLE_CLOUD_PROJECT": "ambient-project",
        "GOOGLE_APPLICATION_CREDENTIALS": "ambient.json",
    }
    with (
        mock.patch.dict(os.environ, ambient),
        mock.patch.object(bigquery, "Client", autospec=True) as client,
        self.assertNoLogs("telemetry", level="WARNING"),
    ):
      sink = telemetry.create_telemetry_sink()
    self.assertIsInstance(sink, telemetry.NoOpTelemetrySink)
    client.assert_not_called()

  def test_local_uses_scoped_credentials_and_preserves_table_case(self):
    with (
        mock.patch.dict(os.environ, {_CREDENTIALS_PATH: "local.json"}),
        mock.patch.object(identity_pool.Credentials, "from_file") as load,
        mock.patch.object(bigquery, "Client", autospec=True) as client,
    ):
      client.return_value.project = "my-project"
      client.return_value.insert_rows_json.return_value = []
      sink = telemetry.create_telemetry_sink(
          project_id="my-project",
          execution_mode="local",
          dataset="MyDataset",
          table="My Table",
          timeout_seconds=0.5,
      )
      sink.emit(_record())
    load.assert_called_once_with(
        "local.json",
        scopes=["https://www.googleapis.com/auth/bigquery.insertdata"],
    )
    client.assert_called_once_with(
        project="my-project", credentials=load.return_value
    )
    call = client.return_value.insert_rows_json.call_args
    self.assertEqual(str(call.args[0]), "my-project.MyDataset.My Table")
    self.assertEqual(call.kwargs["timeout"], 0.5)
    self.assertEqual(call.kwargs["retry"].timeout, 0.5)

  def test_no_local_credentials_never_falls_back_to_adc(self):
    with (
        mock.patch.dict(os.environ, {_CREDENTIALS_PATH: ""}),
        mock.patch.object(bigquery, "Client") as client,
        self.assertLogs("telemetry", level="WARNING") as logs,
    ):
      sink = telemetry.create_telemetry_sink(
          project_id="my-project", execution_mode="local"
      )
    self.assertIsInstance(sink, telemetry.NoOpTelemetrySink)
    self.assertEqual(len(logs.output), 1)
    client.assert_not_called()

  def test_failed_adc_load_falls_back_without_exposing_details(self):
    with (
        mock.patch.object(
            bigquery,
            "Client",
            side_effect=auth_errors.DefaultCredentialsError("secret"),
        ),
        self.assertLogs("telemetry", level="WARNING") as logs,
    ):
      sink = telemetry.create_telemetry_sink(
          project_id="my-project", execution_mode="cloud_run"
      )
    self.assertIsInstance(sink, telemetry.NoOpTelemetrySink)
    self.assertEqual(len(logs.output), 1)
    self.assertNotIn("secret", logs.output[0])

  def test_sdk_refreshes_and_replays_within_one_insert(self):
    class FakeCredentials(credentials.Credentials):

      def refresh(self, request):
        self.token = "refreshed"

    creds = FakeCredentials()
    creds.token = "expired"
    client = bigquery.Client(project="my-project", credentials=creds)
    with mock.patch.object(bigquery, "Client", return_value=client):
      sink = telemetry.create_telemetry_sink(
          project_id="my-project", execution_mode="cloud_run"
      )
    self.addCleanup(sink.close)
    unauthorized = requests.Response()
    unauthorized.status_code = 401
    success = requests.Response()
    success.status_code = 200
    success.raw = io.BytesIO(b"{}")
    with (
        mock.patch.object(
            requests.Session, "send", side_effect=[unauthorized, success]
        ) as send,
        mock.patch.object(
            client, "insert_rows_json", wraps=client.insert_rows_json
        ) as insert,
        self.assertNoLogs("telemetry", level="WARNING"),
    ):
      sink.emit(_record())
    self.assertEqual(insert.call_count, 1)
    self.assertEqual(send.call_count, 2)
    self.assertEqual(creds.token, "refreshed")

  def test_sdk_retries_with_same_row_id_and_full_request_timeout(self):
    client = bigquery.Client(
        project="my-project", credentials=credentials.AnonymousCredentials()
    )
    with mock.patch.object(bigquery, "Client", return_value=client):
      sink = telemetry.create_telemetry_sink(
          project_id="my-project", execution_mode="cloud_run"
      )
    self.addCleanup(sink.close)
    record = _record()
    success = requests.Response()
    success.status_code = 200
    success.raw = io.BytesIO(b"{}")
    with (
        mock.patch.object(
            requests.Session,
            "send",
            side_effect=[requests.exceptions.ChunkedEncodingError(), success],
        ) as send,
        mock.patch.object(time, "sleep"),
        self.assertNoLogs("telemetry", level="WARNING"),
    ):
      sink.emit(record)
    self.assertEqual(send.call_count, 2)
    for call in send.call_args_list:
      self.assertEqual(call.kwargs["timeout"], 10.0)
      self.assertEqual(
          json.loads(call.args[0].body)["rows"],
          [{"insertId": record.event_id, "json": record.to_dict()}],
      )

  def test_ssl_error_fails_fast_without_retry(self):
    client = bigquery.Client(
        project="my-project", credentials=credentials.AnonymousCredentials()
    )
    with mock.patch.object(bigquery, "Client", return_value=client):
      sink = telemetry.create_telemetry_sink(
          project_id="my-project", execution_mode="cloud_run"
      )
    self.addCleanup(sink.close)
    with (
        mock.patch.object(
            requests.Session,
            "send",
            side_effect=requests.exceptions.SSLError("secret-tls"),
        ) as send,
        mock.patch.object(time, "sleep") as sleep,
        self.assertLogs("telemetry", level="WARNING") as logs,
    ):
      sink.emit(_record())
    self.assertEqual(send.call_count, 1)
    sleep.assert_not_called()
    self.assertEqual(len(logs.output), 1)
    self.assertIn("SSLError", logs.output[0])
    self.assertNotIn("secret-tls", logs.output[0])


class TestBigQueryTelemetrySink(unittest.TestCase):

  def setUp(self):
    self.client = mock.create_autospec(bigquery.Client, instance=True)
    self.client.project = "my-project"
    self.insert = self.client.insert_rows_json
    self.insert.return_value = []
    with mock.patch.object(bigquery, "Client", return_value=self.client) as new:
      self.sink = telemetry.create_telemetry_sink(
          project_id="my-project", execution_mode="cloud_run"
      )
    new.assert_called_once_with(project="my-project")
    self.record = _record()

  def test_direct_insert_uses_existing_row_and_id(self):
    with self.assertNoLogs("telemetry", level="WARNING"):
      self.sink.emit(self.record)
    self.insert.assert_called_once_with(
        bigquery.TableReference.from_string(
            "my-project.codemender_telemetry.task_runs"
        ),
        [self.record.to_dict()],
        row_ids=[self.record.event_id],
        ignore_unknown_values=True,
        skip_invalid_rows=False,
        retry=mock.ANY,
        timeout=10.0,
    )
    self.assertEqual(self.insert.call_args.kwargs["retry"].timeout, 10.0)
    self.client.get_table.assert_not_called()

  def test_terminal_errors_warn_once_without_leaking_details(self):
    for failure in (
        exceptions.Unauthorized("secret"),
        exceptions.Forbidden("secret", errors=[{"reason": "quotaExceeded"}]),
        exceptions.NotFound("secret"),
        auth_errors.RefreshError("secret"),
        [{"index": 0, "errors": [{"message": "secret"}]}],
    ):
      self.insert.reset_mock()
      self.insert.side_effect = [failure, []]
      with (
          self.subTest(failure=failure),
          contextlib.redirect_stdout(io.StringIO()) as stdout,
          self.assertLogs("telemetry", level="WARNING") as logs,
      ):
        self.sink.emit(self.record)
      self.assertEqual(stdout.getvalue(), "")
      self.assertEqual(self.insert.call_count, 1)
      self.assertEqual(len(logs.output), 1)
      message = logs.output[0]
      self.assertNotIn("secret", message)
      self.assertIn("my-project.codemender_telemetry.task_runs", message)
      self.assertIn(self.record.run_id, message)
      self.assertIn(self.record.event_id, message)

  def test_sdk_retry_exhaustion_warns_once_without_restarting(self):
    self.insert.side_effect = exceptions.RetryError(
        "retry window elapsed", exceptions.ServiceUnavailable("secret")
    )
    with self.assertLogs("telemetry", level="WARNING") as logs:
      self.sink.emit(self.record)
    self.assertEqual(self.insert.call_count, 1)
    self.assertEqual(len(logs.output), 1)
    self.assertIn("ServiceUnavailable", logs.output[0])
    self.assertNotIn("secret", logs.output[0])

  def test_concurrent_emits_use_independent_rows(self):
    barrier = threading.Barrier(2, timeout=3)

    def insert(*args, **kwargs):
      barrier.wait()
      return []

    self.insert.side_effect = insert
    records = [_record("a"), _record("b")]
    with self.assertNoLogs("telemetry", level="WARNING"):
      with futures.ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(self.sink.emit, records))
    self.assertCountEqual(
        [call.args[1][0] for call in self.insert.call_args_list],
        [record.to_dict() for record in records],
    )

  def test_close_during_insert_releases_client_after_write(self):
    events = []

    def insert(*args, **kwargs):
      self.sink.close()
      events.append("write finished")
      return []

    self.insert.side_effect = insert
    self.client.close.side_effect = lambda: events.append("closed")
    self.sink.emit(self.record)
    self.sink.emit(self.record)
    self.assertEqual(events, ["write finished", "closed"])

  def test_close_fails_open_once(self):
    self.client.close.side_effect = OSError("secret")
    with self.assertLogs("telemetry", level="WARNING") as logs:
      self.sink.close()
      self.sink.close()
    self.client.close.assert_called_once_with()
    self.assertEqual(len(logs.output), 1)
    self.assertNotIn("secret", logs.output[0])
