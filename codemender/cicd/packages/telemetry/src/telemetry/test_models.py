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
# Governing: docs/openspec/specs/tech/components/telemetry/spec.md#req-0002
# Governing: docs/openspec/specs/tech/components/telemetry/spec.md#req-0003
# Governing: docs/openspec/specs/tech/components/telemetry/spec.md#req-0007
"""Behavioral unit tests for `telemetry.models`."""

import enum
import json
import math
import unittest

from telemetry import CmStats
from telemetry import SCHEMA_VERSION
from telemetry import TaskStatus
from telemetry import TelemetryRecord
from telemetry import VerifyVerdict


class _ErrorCode(enum.StrEnum):
  TIMEOUT = "CM_TIMEOUT"


def _base_kwargs(**overrides: object) -> dict[str, object]:
  data: dict[str, object] = {
      "run_id": "Run#42/Outer",
      "task_id": "Task-Find-01",
      "host_provider": " GitHub ",
      "host_domain": " GitHub.COM ",
      "organization": " Acme ",
      "repository": " Acme/Payments ",
      "event_type": " FIND-DIFF ",
      "execution_mode": " Cloud_Run ",
      "task_status": "success",
      "exit_code": 0,
      "duration_seconds": 12.5,
      "finding_count": 3,
  }
  data.update(overrides)
  return data


class TestTelemetryRecord(unittest.TestCase):
  """Tests outer-host normalization, allowlist serialization, and invariants."""

  def test_normalizes_host_fields_preserves_opaque_ids_and_serializes(
      self,
  ) -> None:
    record = TelemetryRecord(
        **_base_kwargs(
            ci_run_id=" CI:999 ",
            sandbox_execution_id="exec/abc-1",
            pr_number=7,
            head_sha="A" * 40,
            cm_runner_version=" 0.4.2-rc1 ",
            worker_duration_seconds=-0.0,
        )
    )
    row = record.to_dict()
    encoded = json.dumps(row, allow_nan=False)
    self.assertEqual(len(row), 26)
    self.assertEqual(row["schema_version"], SCHEMA_VERSION)
    self.assertTrue(row["recorded_at"].endswith("Z"))
    self.assertEqual(row["run_id"], "Run#42/Outer")
    self.assertEqual(row["ci_run_id"], " CI:999 ")
    self.assertEqual(row["host_provider"], "github")
    self.assertEqual(row["host_domain"], "github.com")
    self.assertEqual(row["repository"], "acme/payments")
    self.assertEqual(row["head_sha"], "a" * 40)
    self.assertEqual(row["task_status"], "SUCCESS")
    self.assertEqual(row["worker_duration_seconds"], 0.0)
    self.assertFalse(math.copysign(1.0, row["worker_duration_seconds"]) < 0)
    self.assertIn('"schema_version": 1', encoded)
    self.assertNotEqual(
        record.event_id, TelemetryRecord(**_base_kwargs()).event_id
    )

  def test_preserves_long_opaque_correlation_ids(self) -> None:
    opaque_id = " \u200d\ue000" + "a" * 513 + " "
    fields = ("run_id", "task_id", "ci_run_id", "sandbox_execution_id")
    record = TelemetryRecord(**_base_kwargs(**dict.fromkeys(fields, opaque_id)))
    row = record.to_dict()
    for field in fields:
      with self.subTest(field=field):
        self.assertEqual(row[field], opaque_id)

  def test_blank_optional_host_strings_are_absent(self) -> None:
    blanks = {
        "head_sha": "",
        "ci_run_id": "",
        "sandbox_execution_id": "  ",
        "host_domain": "  ",
        "cm_runner_version": " ",
    }
    with self.assertNoLogs("telemetry", level="WARNING"):
      row = TelemetryRecord(**_base_kwargs(**blanks)).to_dict()
    for field in blanks:
      with self.subTest(field=field):
        self.assertIsNone(row[field])

  def test_generated_fields_are_not_init_arguments(self) -> None:
    for field_name, value in (
        ("schema_version", 999),
        ("event_id", "spoofed"),
        ("recorded_at", "2026-01-01T00:00:00Z"),
    ):
      with self.subTest(field=field_name):
        with self.assertRaises(TypeError):
          TelemetryRecord(**_base_kwargs(**{field_name: value}))
        with self.assertLogs("telemetry", level="WARNING"):
          self.assertIsNone(
              TelemetryRecord.try_create(**_base_kwargs(**{field_name: value}))
          )

  def test_fix_outcomes_and_false_positive_verdict_normalization(self) -> None:
    no_fix = TelemetryRecord(
        **_base_kwargs(
            event_type="fix",
            task_status=TaskStatus.NO_FIX,
            exit_code=3,
            finding_count=None,
        )
    )
    self.assertIs(no_fix.fix_produced, False)

    timed_out_fix = TelemetryRecord(
        **_base_kwargs(
            event_type="fix",
            task_status=TaskStatus.TIMEOUT,
            exit_code=None,
            finding_count=None,
            error_code=_ErrorCode.TIMEOUT,
        )
    )
    self.assertIs(timed_out_fix.fix_produced, False)
    self.assertIsNone(timed_out_fix.exit_code)
    self.assertEqual(timed_out_fix.error_code, "CM_TIMEOUT")
    self.assertIs(type(timed_out_fix.error_code), str)

    verify = TelemetryRecord(
        **_base_kwargs(
            event_type="verify",
            finding_count=None,
            verify_verdict="FALSE_POSITIVE",
        )
    )
    self.assertEqual(verify.verify_verdict, VerifyVerdict.DISMISSED)
    self.assertEqual(verify.to_dict()["verify_verdict"], "DISMISSED")

  def test_untrusted_error_code_on_success_or_no_fix_clears_without_drop(
      self,
  ) -> None:
    cases = [
        _base_kwargs(task_status=TaskStatus.SUCCESS, error_code="CM_CRASH"),
        _base_kwargs(
            event_type="fix",
            task_status=TaskStatus.NO_FIX,
            exit_code=3,
            finding_count=None,
            error_code="CM_CRASH",
        ),
    ]
    for kwargs in cases:
      with self.subTest(status=kwargs["task_status"]):
        with self.assertLogs("telemetry", level="WARNING") as logs:
          record = TelemetryRecord.try_create(**kwargs)
        self.assertIsNotNone(record)
        assert record is not None
        self.assertIsNone(record.error_code)
        self.assertNotIn("CM_CRASH", "\n".join(logs.output))

  def test_outer_host_validation_rejects_and_redacts_secrets(self) -> None:
    secret = "SUPER_SECRET_TOKEN_XYZ"
    bad_cases = [
        ("repository", f"https://user:{secret}@github.com/acme/repo"),
        ("repository", f"acme/repo?token={secret}"),
        ("repository", f"/etc/{secret}"),
        ("repository", f"acme/../{secret}"),
        ("host_domain", f"ghe.example.com?tok={secret}"),
        ("organization", f"https://{secret}@org"),
        ("run_id", f"run\n{secret}"),
        ("run_id", f"run\u2028{secret}"),
        ("run_id", "   "),
        ("task_id", ""),
        ("task_id", "task\ud800"),
        ("ci_run_id", "ci\u2029id"),
        ("sandbox_execution_id", "exec\x00"),
        ("repository", ""),
        ("pr_number", ""),
        ("head_sha", secret),
        ("cm_runner_version", f"src/{secret}.py"),
        ("cm_runner_version", "1.0.0\n"),
        ("duration_seconds", -1.0),
        ("duration_seconds", float("nan")),
        ("duration_seconds", True),
        ("exit_code", False),
        ("pr_number", 0),
        ("task_status", TaskStatus.NO_FIX),
        ("finding_count", -1),
        ("fix_produced", 1),
        ("verify_verdict", secret),
    ]
    for field_name, bad_val in bad_cases:
      with self.subTest(field=field_name):
        with self.assertLogs("telemetry", level="WARNING") as logs:
          record = TelemetryRecord.try_create(
              **_base_kwargs(**{field_name: bad_val})
          )
        self.assertIsNone(record)
        self.assertNotIn(secret, "\n".join(logs.output))

  def test_inapplicable_outcomes_warn_and_preserve_usage(self) -> None:
    cases = [
        ("find-diff", "FAILURE", "finding_count", 731, None),
        ("fix", "SUCCESS", "finding_count", 731, None),
        ("verify", "FAILURE", "verify_verdict", "VERIFIED", None),
        ("find-diff", "SUCCESS", "verify_verdict", "VERIFIED", None),
        ("fix", "FAILURE", "fix_produced", True, False),
        ("verify", "SUCCESS", "fix_produced", True, None),
    ]
    for task, status, field, value, expected in cases:
      with self.subTest(task=task, status=status, field=field):
        kwargs = _base_kwargs(
            event_type=task,
            task_status=status,
            task_id="x" * 513,
            head_sha="",
            finding_count=None,
            cm_stats={"total_tokens": 50_000},
        )
        kwargs[field] = value
        with self.assertLogs("telemetry", level="WARNING") as logs:
          record = TelemetryRecord.try_create(**kwargs)
        assert record is not None
        row = record.to_dict()
        self.assertIs(row[field], expected)
        self.assertEqual(row["cm_stats"]["total_tokens"], 50_000)
        self.assertEqual(row["task_id"], kwargs["task_id"])
        self.assertIsNone(row["head_sha"])
        self.assertNotIn(str(value), "\n".join(logs.output))


class TestSandboxSanitization(unittest.TestCase):
  """Tests Zone 2 fail-open sanitization and byte-bounded JSON decoding."""

  def test_model_ids_are_filtered_and_deduplicated(self) -> None:
    secret = "SECRET_PROMPT_LEAK_99"
    payload = json.dumps({
        "model": "publishers/google/models/gemini-2.5-pro",
        "models": [
            "claude-sonnet-4@20250514",
            f"def pwn():\n  return '{secret}'",
            f"https://user:{secret}@evil.example/model",
            f"{secret}@evil.example/path",
            "alice@example.com",
            "publishers/google/models/@20250514",
            "publishers/google/models/./gemini-2.5-pro",
            "publishers/google/models/gemini-2.5-pro",
        ],
    })
    with self.assertLogs("telemetry", level="WARNING") as logs:
      usage = CmStats.from_untrusted(payload)
    assert usage is not None
    self.assertNotIn(secret, "\n".join(logs.output))
    self.assertEqual(
        usage.to_dict()["models"],
        [
            "claude-sonnet-4@20250514",
            "publishers/google/models/gemini-2.5-pro",
        ],
    )

  def test_invalid_usage_fields_preserve_valid_measurements(self) -> None:
    secret = "SECRET_PROMPT_LEAK_99"
    payload = json.dumps({
        "input_tokens": -5,
        "cached_tokens": True,
        "output_tokens": 42,
        "thought_tokens": 2**63,
        "total_tokens": 100,
        "total_turns": 3.5,
        "tool_calls": 0,
        "duration_seconds": -0.0,
        "raw_prompt": secret,
    })
    with self.assertLogs("telemetry", level="WARNING") as logs:
      record = TelemetryRecord.try_create(
          **_base_kwargs(
              cm_stats=payload,
              cm_version=f"src/app/{secret}.py",
              error_code=f"bad\n{secret}",
          )
      )
    assert record is not None
    self.assertIsNone(record.cm_version)
    self.assertIsNone(record.error_code)
    assert record.cm_stats is not None
    stats = record.to_dict()["cm_stats"]
    self.assertIsNone(stats["input_tokens"])
    self.assertIsNone(stats["cached_tokens"])
    self.assertEqual(stats["output_tokens"], 42)
    self.assertIsNone(stats["thought_tokens"])
    self.assertEqual(stats["total_tokens"], 100)
    self.assertIsNone(stats["total_turns"])
    self.assertEqual(stats["tool_calls"], 0)
    self.assertEqual(stats["duration_seconds"], 0.0)
    self.assertFalse(math.copysign(1.0, stats["duration_seconds"]) < 0)
    self.assertNotIn("raw_prompt", stats)
    self.assertNotIn(secret, "\n".join(logs.output) + json.dumps(stats))

  def test_singular_model_preserved_when_plural_models_invalid(self) -> None:
    with self.assertLogs("telemetry", level="WARNING"):
      stats = CmStats.from_untrusted({
          "model": "gemini-2.5-pro",
          "models": "not-a-list",
          "output_tokens": 7,
      })
    assert stats is not None
    self.assertEqual(stats.models, ("gemini-2.5-pro",))
    self.assertEqual(stats.output_tokens, 7)

  def test_ignored_surrogate_preserves_valid_tokens(self) -> None:
    for raw in (
        r'{"ignored": "\ud800", "output_tokens": 5}',
        {"ignored": "\ud800", "output_tokens": 5},
    ):
      with self.subTest(kind=type(raw).__name__):
        stats = CmStats.from_untrusted(raw)
        assert stats is not None
        self.assertEqual(stats.output_tokens, 5)


if __name__ == "__main__":
  unittest.main()
