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
"""Unit tests for `telemetry.models`."""

from __future__ import annotations

import datetime
import json
import math
from pathlib import Path
import types
from typing import Any
import unittest

from telemetry import models
from telemetry import validators
from telemetry.models import BigQueryFieldSpec
from telemetry.models import CmStats
from telemetry.models import TaskStatus
from telemetry.models import TelemetryConfig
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

  def test_round_trip_dict_and_json(self) -> None:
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
    self.assertEqual(CmStats.from_dict(stats.to_dict()), stats)
    self.assertEqual(CmStats.from_json(stats.to_json()), stats)

  def test_from_untrusted_normalizes_single_and_plural_models(self) -> None:
    cases = [
        (
            "single model from cm stats --json",
            {
                "since": "2026-12-17T00:00:00Z",
                "model": "gemini-2.5-pro",
                "input_tokens": 100,
                "output_tokens": 50,
                "total_tokens": 150,
                "total_turns": 2,
                "tool_calls": 3,
                "duration_seconds": 4.5,
                "duration_formatted": "4.5s",
                "cache_hit_percent": 25.0,
                "buckets": [{"label": "find"}],
            },
            ("gemini-2.5-pro",),
        ),
        (
            "plural models deduplicated and sorted",
            {
                "models": [
                    "gemini-2.5-pro",
                    "gemini-2.5-flash",
                    "gemini-2.5-pro",
                ],
                "input_tokens": 0,
            },
            ("gemini-2.5-flash", "gemini-2.5-pro"),
        ),
        (
            "both singular and plural merged",
            {
                "model": "gemini-2.5-pro",
                "models": ["gemini-2.5-flash", "gemini-2.5-pro"],
            },
            ("gemini-2.5-flash", "gemini-2.5-pro"),
        ),
    ]
    for label, payload, expected_models in cases:
      with self.subTest(label=label):
        with self.assertNoLogs(models.logger, level="WARNING"):
          parsed = CmStats.from_untrusted(payload)
        self.assertIsNotNone(parsed)
        assert parsed is not None
        self.assertEqual(parsed.models, expected_models)
        self.assertNotIn("buckets", parsed.to_dict())
        self.assertNotIn("since", parsed.to_dict())

  def test_from_untrusted_adversarial_payload_degrades_without_leaking(
      self,
  ) -> None:
    snippet = "def exploit():\n  return SECRET_TOKEN"
    payload = {
        "input_tokens": -5,
        "cached_tokens": True,
        "output_tokens": 420,
        "thought_tokens": 3.5,
        "total_tokens": validators.INT64_MAX + 1,
        "total_turns": "4",
        "tool_calls": 7,
        "duration_seconds": math.nan,
        "models": ["gemini-2.5-pro", snippet, "https://tok@evil.example/m"],
        "raw_prompt": "SUPER_SECRET_SOURCE_CODE",
    }
    with self.assertLogs(models.logger, level="WARNING") as logs:
      parsed = CmStats.from_untrusted(payload)

    self.assertIsNotNone(parsed)
    assert parsed is not None
    self.assertIsNone(parsed.input_tokens)
    self.assertIsNone(parsed.cached_tokens)
    self.assertEqual(parsed.output_tokens, 420)
    self.assertIsNone(parsed.thought_tokens)
    self.assertIsNone(parsed.total_tokens)
    self.assertIsNone(parsed.total_turns)
    self.assertEqual(parsed.tool_calls, 7)
    self.assertIsNone(parsed.duration_seconds)
    self.assertEqual(parsed.models, ("gemini-2.5-pro",))

    serialized = json.dumps(parsed.to_dict())
    self.assertNotIn("raw_prompt", serialized)
    self.assertNotIn("SUPER_SECRET_SOURCE_CODE", serialized)
    self.assertNotIn("SECRET_TOKEN", serialized)
    combined_logs = "\n".join(logs.output)
    self.assertNotIn("SECRET_TOKEN", combined_logs)
    self.assertNotIn("SUPER_SECRET_SOURCE_CODE", combined_logs)
    self.assertNotIn("tok@evil.example", combined_logs)

  def test_from_untrusted_non_list_models_and_truncation(self) -> None:
    with self.assertLogs(models.logger, level="WARNING"):
      non_list = CmStats.from_untrusted({"models": "gemini-2.5-pro"})
    self.assertIsNotNone(non_list)
    assert non_list is not None
    self.assertEqual(non_list.models, ())

    many_models = [f"model-{idx:03d}" for idx in range(40)]
    with self.assertLogs(models.logger, level="WARNING"):
      truncated = CmStats.from_untrusted({"models": many_models})
    self.assertIsNotNone(truncated)
    assert truncated is not None
    self.assertEqual(len(truncated.models), validators.MAX_MODELS_COUNT)

  def test_from_untrusted_oversized_and_malformed_return_none(self) -> None:
    self.assertIsNone(CmStats.from_untrusted(None))

    oversized_bytes = b"{" + b" " * validators.MAX_CM_STATS_BYTES + b"}"
    oversized_str = "{" + " " * validators.MAX_CM_STATS_BYTES + "}"
    oversized_utf8 = "\u2603" * (validators.MAX_CM_STATS_BYTES // 2)
    oversized_dict = {"blob": "x" * (validators.MAX_CM_STATS_BYTES + 10)}
    deep_json = '{"a":' * 2000 + "1" + "}" * 2000
    surrogate_bytes = b'{"x": "\\ud800"}'
    surrogate_str = '{"x": "\ud800"}'
    surrogate_dict = {"x": "\ud800"}
    huge_int_digits_json = '{"input_tokens": ' + "9" * 5000 + "}"

    bad_payloads: list[Any] = [
        oversized_bytes,
        oversized_str,
        oversized_utf8,
        oversized_dict,
        deep_json,
        surrogate_bytes,
        surrogate_str,
        surrogate_dict,
        huge_int_digits_json,
        b"\xff\xfe",
        "{not-json",
        "[1, 2, 3]",
        123,
        True,
    ]
    for payload in bad_payloads:
      with self.subTest(payload_type=type(payload).__name__):
        with self.assertLogs(models.logger, level="WARNING"):
          self.assertIsNone(CmStats.from_untrusted(payload))

  def test_from_untrusted_huge_int_duration_and_negative_zero(self) -> None:
    huge_duration_json = (
        '{"duration_seconds": ' + "1" + "0" * 400 + ', "output_tokens": 5}'
    )
    with self.assertLogs(models.logger, level="WARNING"):
      parsed = CmStats.from_untrusted(huge_duration_json)
    self.assertIsNotNone(parsed)
    assert parsed is not None
    self.assertIsNone(parsed.duration_seconds)
    self.assertEqual(parsed.output_tokens, 5)

    with self.assertLogs(models.logger, level="WARNING"):
      bad_single_model = CmStats.from_untrusted(
          {"model": 123, "duration_seconds": -0.0}
      )
    self.assertIsNotNone(bad_single_model)
    assert bad_single_model is not None
    self.assertEqual(bad_single_model.models, ())
    self.assertEqual(
        math.copysign(1.0, bad_single_model.duration_seconds or 0.0), 1.0
    )

  def test_strict_validation_and_invalid_deserialization_errors(self) -> None:
    bad_model_inputs: list[Any] = [
        "gemini-2.5-pro",
        ["bad\nmodel"],
        [f"m-{i}" for i in range(40)],
    ]
    for bad_models in bad_model_inputs:
      with self.subTest(bad_models=bad_models):
        with self.assertRaises(ValidationError):
          CmStats(models=bad_models)  # type: ignore[arg-type]

    for bad_input in ("not-a-dict", 123, None):
      with self.subTest(bad_dict=bad_input):
        with self.assertRaises(ValidationError):
          CmStats.from_dict(bad_input)  # type: ignore[arg-type]

    for bad_json in ("{bad", '{"input_tokens": ' + "9" * 5000 + "}"):
      with self.subTest(bad_json=bad_json[:24]):
        with self.assertRaises(ValidationError):
          CmStats.from_json(bad_json)

  def test_from_untrusted_accepts_valid_json_bytes_and_str(self) -> None:
    raw = (
        '{"model": "gemini-2.5-pro", "input_tokens": 10,'
        ' "duration_seconds": 1}'
    )
    parsed_str = CmStats.from_untrusted(raw)
    parsed_bytes = CmStats.from_untrusted(raw.encode("utf-8"))
    self.assertEqual(parsed_str, parsed_bytes)
    assert parsed_str is not None
    self.assertEqual(parsed_str.models, ("gemini-2.5-pro",))
    self.assertEqual(parsed_str.input_tokens, 10)
    self.assertEqual(parsed_str.duration_seconds, 1.0)


class TestTelemetryRecord(unittest.TestCase):
  """Tests V1 schema, normalization, privacy boundary, and outcome rules."""

  def test_round_trip_dict_json_and_normalization(self) -> None:
    record = TelemetryRecord(
        **_base_record_kwargs(
            ci_run_id="GHA-12345",
            sandbox_execution_id="exec-AbC-99",
            host_provider="  GitHub ",
            host_domain="  GHE.Example.COM ",
            organization="  Acme ",
            repository="  Acme/Platform/App ",
            pr_number=42,
            head_sha=f"  {_SAMPLE_SHA.upper()}  ",
            event_type="  FIND-DIFF ",
            execution_mode="  Cloud_Run ",
            cm_runner_version="0.1.0",
            cm_version="0.27.0",
            worker_duration_seconds=9.5,
            cm_stats={"model": "gemini-2.5-pro", "total_tokens": 20300},
        )
    )
    self.assertEqual(record.run_id, "Run-999/Alpha")
    self.assertEqual(record.ci_run_id, "GHA-12345")
    self.assertEqual(record.sandbox_execution_id, "exec-AbC-99")
    self.assertEqual(record.host_provider, "github")
    self.assertEqual(record.host_domain, "ghe.example.com")
    self.assertEqual(record.organization, "acme")
    self.assertEqual(record.repository, "acme/platform/app")
    self.assertEqual(record.head_sha, _SAMPLE_SHA)
    self.assertEqual(record.event_type, "find-diff")
    self.assertEqual(record.execution_mode, "cloud_run")

    row = record.to_bigquery_row()
    self.assertEqual(row["recorded_at"], "2026-12-17T02:30:00Z")
    self.assertEqual(row["task_status"], "SUCCESS")
    self.assertEqual(row["cm_stats"]["models"], ["gemini-2.5-pro"])
    self.assertEqual(TelemetryRecord.from_dict(record.to_dict()), record)
    self.assertEqual(TelemetryRecord.from_json(record.to_json()), record)

  def test_from_dict_drops_extra_non_allowlisted_keys(self) -> None:
    payload = TelemetryRecord(**_base_record_kwargs()).to_dict()
    payload["raw_prompt"] = "secret prompt"
    payload["source_code"] = "int main() {}"
    payload["future_v2_field"] = "additive"

    parsed = TelemetryRecord.from_dict(payload)
    row = parsed.to_bigquery_row()
    self.assertNotIn("raw_prompt", row)
    self.assertNotIn("source_code", row)
    self.assertNotIn("future_v2_field", row)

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
    self.assertEqual(record.to_bigquery_row()["verify_verdict"], "DISMISSED")

  def test_untrusted_sandbox_fields_degrade_to_null_without_dropping_record(
      self,
  ) -> None:
    with self.assertLogs(models.logger, level="WARNING") as logs:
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

    combined = "\n".join(logs.output) + record.to_json()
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

  def test_invalid_status_verdict_and_deserialization_errors(self) -> None:
    for overrides in (
        {"task_status": "UNKNOWN"},
        {"task_status": 123},
        {
            "event_type": "verify",
            "finding_count": None,
            "verify_verdict": "BAD",
        },
        {"event_type": "verify", "finding_count": None, "verify_verdict": 123},
    ):
      with self.subTest(overrides=overrides):
        with self.assertRaises(ValidationError):
          TelemetryRecord(**_base_record_kwargs(**overrides))

    with self.assertRaises(ValidationError):
      TelemetryRecord.from_dict("not-a-mapping")  # type: ignore[arg-type]
    with self.assertRaises(ValidationError):
      TelemetryRecord.from_dict({"run_id": "missing-required"})
    for bad_json in ("{bad", '{"exit_code": ' + "9" * 5000 + "}"):
      with self.subTest(bad_json=bad_json[:24]):
        with self.assertRaises(ValidationError):
          TelemetryRecord.from_json(bad_json)

  def test_bigquery_schema_matches_v1_contract(self) -> None:
    schema = TelemetryRecord.bigquery_schema()
    expected_top_level = (
        ("schema_version", "INT64", "REQUIRED"),
        ("event_id", "STRING", "REQUIRED"),
        ("recorded_at", "TIMESTAMP", "REQUIRED"),
        ("run_id", "STRING", "REQUIRED"),
        ("task_id", "STRING", "REQUIRED"),
        ("ci_run_id", "STRING", "NULLABLE"),
        ("sandbox_execution_id", "STRING", "NULLABLE"),
        ("host_provider", "STRING", "REQUIRED"),
        ("host_domain", "STRING", "NULLABLE"),
        ("organization", "STRING", "REQUIRED"),
        ("repository", "STRING", "REQUIRED"),
        ("pr_number", "INT64", "NULLABLE"),
        ("head_sha", "STRING", "NULLABLE"),
        ("event_type", "STRING", "REQUIRED"),
        ("execution_mode", "STRING", "REQUIRED"),
        ("cm_runner_version", "STRING", "NULLABLE"),
        ("cm_version", "STRING", "NULLABLE"),
        ("task_status", "STRING", "REQUIRED"),
        ("exit_code", "INT64", "NULLABLE"),
        ("error_code", "STRING", "NULLABLE"),
        ("duration_seconds", "FLOAT64", "REQUIRED"),
        ("worker_duration_seconds", "FLOAT64", "NULLABLE"),
        ("finding_count", "INT64", "NULLABLE"),
        ("fix_produced", "BOOL", "NULLABLE"),
        ("verify_verdict", "STRING", "NULLABLE"),
        ("cm_stats", "RECORD", "NULLABLE"),
    )
    self.assertEqual(
        tuple((f.name, f.field_type, f.mode) for f in schema),
        expected_top_level,
    )
    cm_stats_spec = schema[-1]
    expected_nested = (
        BigQueryFieldSpec("models", "STRING", "REPEATED"),
        BigQueryFieldSpec("input_tokens", "INT64", "NULLABLE"),
        BigQueryFieldSpec("cached_tokens", "INT64", "NULLABLE"),
        BigQueryFieldSpec("output_tokens", "INT64", "NULLABLE"),
        BigQueryFieldSpec("thought_tokens", "INT64", "NULLABLE"),
        BigQueryFieldSpec("total_tokens", "INT64", "NULLABLE"),
        BigQueryFieldSpec("total_turns", "INT64", "NULLABLE"),
        BigQueryFieldSpec("tool_calls", "INT64", "NULLABLE"),
        BigQueryFieldSpec("duration_seconds", "FLOAT64", "NULLABLE"),
    )
    self.assertEqual(cm_stats_spec.fields, expected_nested)


class TestTelemetryConfig(unittest.TestCase):
  """Tests `TelemetryConfig` defaults, env parsing, and validation."""

  def test_defaults_and_disabled_state(self) -> None:
    cfg = TelemetryConfig(
        project_id=None, dataset=None, table=None, timeout_seconds=None
    )
    self.assertFalse(cfg.enabled)
    self.assertIsNone(cfg.table_id)
    self.assertEqual(cfg.dataset, models.DEFAULT_BQ_DATASET)
    self.assertEqual(cfg.table, models.DEFAULT_BQ_TABLE)
    self.assertEqual(cfg.timeout_seconds, models.DEFAULT_TIMEOUT_SECONDS)

  def test_from_env_ignores_unrelated_gcp_project_vars(self) -> None:
    readonly_env = types.MappingProxyType({
        "GOOGLE_CLOUD_PROJECT": "my-gcp-project",
        "GCP_PROJECT_ID": "my-gcp-project",
    })
    cfg = TelemetryConfig.from_env(readonly_env)
    self.assertFalse(cfg.enabled)
    self.assertIsNone(cfg.table_id)

  def test_from_env_applies_defaults_when_optional_vars_blank(self) -> None:
    readonly_env = types.MappingProxyType({
        models.ENV_BQ_PROJECT: "  acme-telemetry-prod  ",
        models.ENV_BQ_DATASET: "",
        models.ENV_BQ_TABLE: "   ",
        models.ENV_TIMEOUT_SECONDS: "",
        models.ENV_CREDENTIALS_PATH: "",
    })
    cfg = TelemetryConfig.from_env(readonly_env)
    self.assertTrue(cfg.enabled)
    self.assertEqual(
        cfg.table_id, "acme-telemetry-prod.codemender_telemetry.task_runs"
    )
    self.assertEqual(cfg.timeout_seconds, models.DEFAULT_TIMEOUT_SECONDS)
    self.assertIsNone(cfg.credentials_path)

  def test_from_env_custom_values_and_round_trip(self) -> None:
    env = {
        models.ENV_BQ_PROJECT: "acme-telemetry-prod",
        models.ENV_BQ_DATASET: "sec_metrics_v1",
        models.ENV_BQ_TABLE: "runner_tasks-prod",
        models.ENV_TIMEOUT_SECONDS: "15.5",
        models.ENV_CREDENTIALS_PATH: "/tmp/telemetry-sa.json",
    }
    cfg = TelemetryConfig.from_env(env)
    self.assertEqual(
        cfg.table_id, "acme-telemetry-prod.sec_metrics_v1.runner_tasks-prod"
    )
    self.assertEqual(cfg.timeout_seconds, 15.5)
    self.assertEqual(cfg.credentials_path, Path("/tmp/telemetry-sa.json"))
    self.assertEqual(TelemetryConfig.from_dict(cfg.to_dict()), cfg)
    self.assertEqual(TelemetryConfig.from_json(cfg.to_json()), cfg)

  def test_invalid_config_values_raise_validation_error(self) -> None:
    invalid_cases = [
        {"project_id": "bad.project"},
        {"project_id": "acme-telemetry-prod", "dataset": "bad-dataset"},
        {"project_id": "acme-telemetry-prod", "dataset": ""},
        {"project_id": "acme-telemetry-prod", "table": "bad.table"},
        {"project_id": "acme-telemetry-prod", "timeout_seconds": 0.0},
        {"project_id": "acme-telemetry-prod", "timeout_seconds": -5.0},
        {"project_id": "acme-telemetry-prod", "timeout_seconds": math.inf},
        {"project_id": "acme-telemetry-prod", "timeout_seconds": True},
        {"project_id": "acme-telemetry-prod", "credentials_path": ""},
    ]
    for kwargs in invalid_cases:
      with self.subTest(kwargs=kwargs):
        with self.assertRaises(ValidationError):
          TelemetryConfig(**kwargs)

    with self.assertRaises(ValidationError):
      TelemetryConfig.from_env({
          models.ENV_BQ_PROJECT: "acme-telemetry-prod",
          models.ENV_TIMEOUT_SECONDS: "not-a-number",
      })
    with self.assertRaises(ValidationError):
      TelemetryConfig.from_dict("not-a-mapping")  # type: ignore[arg-type]
    with self.assertRaises(ValidationError):
      TelemetryConfig.from_dict({"unknown_field": "x"})
    for bad_json in ("{bad", '{"timeout_seconds": ' + "9" * 5000 + "}"):
      with self.subTest(bad_json=bad_json[:24]):
        with self.assertRaises(ValidationError):
          TelemetryConfig.from_json(bad_json)


if __name__ == "__main__":
  unittest.main()
