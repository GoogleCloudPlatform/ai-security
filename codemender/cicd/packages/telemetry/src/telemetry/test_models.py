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

# Governing: docs/openspec/specs/tech/components/telemetry/spec.md#req-0002
# Governing: docs/openspec/specs/tech/components/telemetry/spec.md#req-0003
# Governing: docs/openspec/specs/tech/components/telemetry/spec.md#req-0007
"""Unit tests for `telemetry.models`."""

from __future__ import annotations

import datetime
import json
from typing import Any
import unittest

from telemetry import models
from telemetry import sanitizers
from telemetry.models import CmStats
from telemetry.models import TaskStatus
from telemetry.models import TelemetryRecord
from telemetry.models import VerifyVerdict
from telemetry.validators import ValidationError


_FIXED_TS = datetime.datetime(
    2026, 12, 17, 2, 30, 0, tzinfo=datetime.timezone.utc
)
_SAMPLE_SHA = "a1b2c3d4" * 5


def _base_record_kwargs(**overrides: Any) -> dict[str, Any]:
  kwargs: dict[str, Any] = {
      "event_id": "evt-001",
      "recorded_at": _FIXED_TS,
      "run_id": "Run-999/Alpha",
      "task_id": "find",
      "host_provider": "GitHub",
      "organization": "Acme",
      "repository": "Acme/Payments",
      "event_type": "find-diff",
      "execution_mode": "cloud_run",
      "task_status": TaskStatus.SUCCESS,
      "exit_code": 0,
      "duration_seconds": 12.5,
      "finding_count": 2,
  }
  kwargs.update(overrides)
  return kwargs


class TestCmStats(unittest.TestCase):
  """Tests strict and untrusted `CmStats` parsing and serialization."""

  def test_round_trip_to_dict(self) -> None:
    stats = CmStats(
        models=("gemini-2.5-pro", "gemini-2.5-flash"),
        input_tokens=1000,
        cached_tokens=200,
        output_tokens=300,
        thought_tokens=50,
        total_tokens=1350,
        total_turns=4,
        tool_calls=6,
        duration_seconds=8.25,
    )
    self.assertEqual(stats.models, ("gemini-2.5-flash", "gemini-2.5-pro"))
    self.assertEqual(CmStats.from_untrusted(stats.to_dict()), stats)
    self.assertEqual(CmStats(models=None).models, ())  # type: ignore[arg-type]

  def test_from_untrusted_delegates_to_sandbox_sanitizer(self) -> None:
    raw = (
        '{"model": "gemini-2.5-pro", "input_tokens": 10,'
        ' "duration_seconds": 1, "raw_prompt": "secret"}'
    )
    parsed_str = CmStats.from_untrusted(raw)
    parsed_bytes = CmStats.from_untrusted(raw.encode("utf-8"))
    self.assertEqual(parsed_str, parsed_bytes)
    assert parsed_str is not None
    self.assertEqual(parsed_str.models, ("gemini-2.5-pro",))
    self.assertEqual(parsed_str.input_tokens, 10)
    self.assertEqual(parsed_str.duration_seconds, 1.0)
    self.assertNotIn("raw_prompt", parsed_str.to_dict())
    self.assertIsNone(CmStats.from_untrusted(None))

  def test_strict_models_validation_errors(self) -> None:
    bad_model_inputs: list[Any] = [
        "gemini-2.5-pro",
        b"gemini-2.5-pro",
        bytearray(),
        memoryview(b""),
        ["bad\nmodel"],
        [f"m-{i}" for i in range(40)],
    ]
    for bad_models in bad_model_inputs:
      with self.subTest(bad_models=bad_models):
        with self.assertRaises(ValidationError):
          CmStats(models=bad_models)  # type: ignore[arg-type]


class TestTelemetryRecord(unittest.TestCase):
  """Tests V1 record normalization, privacy boundary, and outcome rules."""

  def test_normalization_and_to_dict_allowlist(self) -> None:
    stats = CmStats(models=("gemini-2.5-pro",), total_tokens=20300)
    record = TelemetryRecord(
        **_base_record_kwargs(
            ci_run_id="GHA-12345",
            sandbox_execution_id="exec-AbC-99",
            host_provider="  GitHub ",
            host_domain="  GHE.Example.COM:8443 ",
            organization="  Acme ",
            repository="  Acme/Platform/App ",
            pr_number=42,
            head_sha=f"  {_SAMPLE_SHA.upper()}  ",
            event_type="  FIND-DIFF ",
            execution_mode="  Cloud_Run ",
            cm_runner_version="0.1.0",
            cm_version="0.27.0",
            worker_duration_seconds=9.5,
            cm_stats=stats,
        )
    )
    self.assertEqual(record.run_id, "Run-999/Alpha")
    self.assertEqual(record.ci_run_id, "GHA-12345")
    self.assertEqual(record.sandbox_execution_id, "exec-AbC-99")
    self.assertEqual(record.host_provider, "github")
    self.assertEqual(record.host_domain, "ghe.example.com:8443")
    self.assertEqual(record.organization, "acme")
    self.assertEqual(record.repository, "acme/platform/app")
    self.assertEqual(record.head_sha, _SAMPLE_SHA)
    self.assertEqual(record.event_type, "find-diff")
    self.assertEqual(record.execution_mode, "cloud_run")
    self.assertEqual(record.cm_stats, stats)

    row = record.to_dict()
    self.assertEqual(len(row), 26)
    self.assertEqual(row["recorded_at"], "2026-12-17T02:30:00Z")
    self.assertEqual(row["task_status"], "SUCCESS")
    self.assertEqual(row["cm_stats"]["models"], ["gemini-2.5-pro"])
    self.assertEqual(row["cm_stats"]["total_tokens"], 20300)

  def test_default_event_id_is_fresh_per_attempt(self) -> None:
    kwargs = _base_record_kwargs()
    del kwargs["event_id"]
    first = TelemetryRecord(**kwargs)
    second = TelemetryRecord(**kwargs)
    self.assertNotEqual(first.event_id, second.event_id)

  def test_clean_no_fix_vs_crashed_fix_exit_3(self) -> None:
    clean_no_fix = TelemetryRecord(
        **_base_record_kwargs(
            task_id="fix-1",
            event_type="fix",
            task_status=TaskStatus.NO_FIX,
            exit_code=3,
            error_code=None,
            finding_count=None,
            fix_produced=False,
        )
    )
    crashed_fix = TelemetryRecord(
        **_base_record_kwargs(
            task_id="fix-2",
            event_type="fix",
            task_status=TaskStatus.FAILURE,
            exit_code=3,
            error_code="CM_CRASH",
            finding_count=None,
            fix_produced=False,
        )
    )
    self.assertEqual(clean_no_fix.task_status, TaskStatus.NO_FIX)
    self.assertEqual(clean_no_fix.exit_code, 3)
    self.assertIsNone(clean_no_fix.error_code)
    self.assertIs(clean_no_fix.fix_produced, False)

    self.assertEqual(crashed_fix.task_status, TaskStatus.FAILURE)
    self.assertEqual(crashed_fix.exit_code, 3)
    self.assertEqual(crashed_fix.error_code, "CM_CRASH")
    self.assertIs(crashed_fix.fix_produced, False)

  def test_verify_verdict_maps_false_positive_to_dismissed(self) -> None:
    record = TelemetryRecord(
        **_base_record_kwargs(
            task_id="verify-1",
            event_type="verify",
            finding_count=None,
            verify_verdict="FALSE_POSITIVE",
        )
    )
    self.assertEqual(record.verify_verdict, VerifyVerdict.DISMISSED)
    self.assertEqual(record.to_dict()["verify_verdict"], "DISMISSED")

  def test_untrusted_sandbox_fields_degrade_to_null_without_dropping_record(
      self,
  ) -> None:
    with self.assertLogs(sanitizers.logger, level="WARNING") as logs:
      record = TelemetryRecord(
          **_base_record_kwargs(
              task_status=TaskStatus.FAILURE,
              exit_code=2,
              finding_count=None,
              cm_version="0.27.0\nINJECTED_CODE",
              error_code="Traceback:\nsecret stack trace",
              cm_stats={
                  "input_tokens": -10,
                  "output_tokens": 250,
                  "models": ["gemini-2.5-pro", "def evil():\n  pass"],
                  "raw_prompt": "LEAKED_CODE",
              },
          )
      )

    self.assertIsNone(record.cm_version)
    self.assertIsNone(record.error_code)
    self.assertIsNotNone(record.cm_stats)
    assert record.cm_stats is not None
    self.assertIsNone(record.cm_stats.input_tokens)
    self.assertEqual(record.cm_stats.output_tokens, 250)
    self.assertEqual(record.cm_stats.models, ("gemini-2.5-pro",))

    combined = "\n".join(logs.output) + json.dumps(record.to_dict())
    self.assertNotIn("INJECTED_CODE", combined)
    self.assertNotIn("secret stack trace", combined)
    self.assertNotIn("LEAKED_CODE", combined)

  def test_outcome_and_error_code_contradictions_raise_validation_error(
      self,
  ) -> None:
    invalid_cases = [
        (
            "error_code on SUCCESS",
            {"task_status": TaskStatus.SUCCESS, "error_code": "CM_CRASH"},
        ),
        (
            "error_code on NO_FIX",
            {
                "event_type": "fix",
                "task_status": TaskStatus.NO_FIX,
                "error_code": "CM_CRASH",
                "finding_count": None,
                "fix_produced": False,
            },
        ),
        (
            "finding_count on fix",
            {
                "event_type": "fix",
                "finding_count": 1,
                "fix_produced": True,
            },
        ),
        (
            "finding_count on failed find-diff",
            {
                "event_type": "find-diff",
                "task_status": TaskStatus.FAILURE,
                "finding_count": 1,
            },
        ),
        (
            "fix_produced on find-diff",
            {"event_type": "find-diff", "fix_produced": False},
        ),
        (
            "fix_produced True on NO_FIX",
            {
                "event_type": "fix",
                "task_status": TaskStatus.NO_FIX,
                "finding_count": None,
                "fix_produced": True,
            },
        ),
        (
            "fix_produced None on TIMEOUT fix",
            {
                "event_type": "fix",
                "task_status": TaskStatus.TIMEOUT,
                "finding_count": None,
                "fix_produced": None,
            },
        ),
        (
            "verify_verdict on find-diff",
            {"event_type": "find-diff", "verify_verdict": "OPEN"},
        ),
        (
            "verify_verdict on failed verify",
            {
                "event_type": "verify",
                "task_status": TaskStatus.FAILURE,
                "finding_count": None,
                "verify_verdict": "VERIFIED",
            },
        ),
    ]
    for label, overrides in invalid_cases:
      with self.subTest(label=label):
        with self.assertRaises(ValidationError):
          TelemetryRecord(**_base_record_kwargs(**overrides))

  def test_try_create_skips_invalid_outer_host_field_with_redacted_warning(
      self,
  ) -> None:
    secret_repo = "https://ghp_secret_value@github.com/acme/payments"
    with self.assertLogs(models.logger, level="WARNING") as logs:
      skipped = TelemetryRecord.try_create(
          **_base_record_kwargs(repository=secret_repo)
      )
    self.assertIsNone(skipped)
    combined = "\n".join(logs.output)
    self.assertNotIn("ghp_secret_value", combined)
    self.assertNotIn("https://", combined)

    with self.assertLogs(models.logger, level="WARNING"):
      self.assertIsNone(TelemetryRecord.try_create(run_id="only-run-id"))

  def test_invalid_status_verdict_and_host_domain_errors(self) -> None:
    for overrides in (
        {"task_status": "UNKNOWN"},
        {"task_status": 123},
        {"host_domain": "https://ghe.example.com"},
        {"host_domain": "user@ghe.example.com"},
        {
            "event_type": "verify",
            "finding_count": None,
            "verify_verdict": "BAD",
        },
        {
            "event_type": "verify",
            "finding_count": None,
            "verify_verdict": 123,
        },
    ):
      with self.subTest(overrides=overrides):
        with self.assertRaises(ValidationError):
          TelemetryRecord(**_base_record_kwargs(**overrides))


if __name__ == "__main__":
  unittest.main()
