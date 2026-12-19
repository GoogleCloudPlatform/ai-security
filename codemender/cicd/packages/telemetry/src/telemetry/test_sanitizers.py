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
"""Unit tests for `telemetry.sanitizers` untrusted input sanitization."""

from __future__ import annotations

import json
import math
import types
from typing import Any
import unittest

from telemetry import sanitizers
from telemetry import validators


class TestSanitizers(unittest.TestCase):
  """Tests fail-open sanitization of untrusted Zone 2 telemetry payloads."""

  def test_sanitize_identifier_passes_valid_and_degrades_invalid(self) -> None:
    self.assertIsNone(
        sanitizers.sanitize_identifier(None, field_name="cm_version")
    )
    self.assertEqual(
        sanitizers.sanitize_identifier("0.27.0", field_name="cm_version"),
        "0.27.0",
    )
    with self.assertLogs(sanitizers.logger, level="WARNING") as logs:
      degraded = sanitizers.sanitize_identifier(
          "Traceback:\nSECRET_STACK", field_name="error_code"
      )
    self.assertIsNone(degraded)
    self.assertNotIn("SECRET_STACK", "\n".join(logs.output))

  def test_sanitize_cm_stats_normalizes_single_and_plural_models(self) -> None:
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
        (
            "read-only MappingProxyType",
            types.MappingProxyType(
                {"model": "gemini-2.5-pro", "output_tokens": 42}
            ),
            ("gemini-2.5-pro",),
        ),
    ]
    for label, payload, expected_models in cases:
      with self.subTest(label=label):
        with self.assertNoLogs(sanitizers.logger, level="WARNING"):
          parsed = sanitizers.sanitize_cm_stats(payload)
        self.assertIsNotNone(parsed)
        assert parsed is not None
        self.assertEqual(parsed["models"], expected_models)
        self.assertNotIn("buckets", parsed)
        self.assertNotIn("since", parsed)

  def test_sanitize_cm_stats_degrades_adversarial_fields_without_leaks(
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
    with self.assertLogs(sanitizers.logger, level="WARNING") as logs:
      parsed = sanitizers.sanitize_cm_stats(payload)

    self.assertIsNotNone(parsed)
    assert parsed is not None
    self.assertIsNone(parsed["input_tokens"])
    self.assertIsNone(parsed["cached_tokens"])
    self.assertEqual(parsed["output_tokens"], 420)
    self.assertIsNone(parsed["thought_tokens"])
    self.assertIsNone(parsed["total_tokens"])
    self.assertIsNone(parsed["total_turns"])
    self.assertEqual(parsed["tool_calls"], 7)
    self.assertIsNone(parsed["duration_seconds"])
    self.assertEqual(parsed["models"], ("gemini-2.5-pro",))

    combined = json.dumps(parsed) + "\n".join(logs.output)
    self.assertNotIn("raw_prompt", combined)
    self.assertNotIn("SUPER_SECRET_SOURCE_CODE", combined)
    self.assertNotIn("SECRET_TOKEN", combined)
    self.assertNotIn("tok@evil.example", combined)

  def test_sanitize_cm_stats_non_list_models_truncation_and_overflow(
      self,
  ) -> None:
    with self.assertLogs(sanitizers.logger, level="WARNING"):
      non_list = sanitizers.sanitize_cm_stats({"models": "gemini-2.5-pro"})
    self.assertIsNotNone(non_list)
    assert non_list is not None
    self.assertEqual(non_list["models"], ())

    many_models = [f"model-{idx:03d}" for idx in range(40)]
    with self.assertLogs(sanitizers.logger, level="WARNING"):
      truncated = sanitizers.sanitize_cm_stats({"models": many_models})
    self.assertIsNotNone(truncated)
    assert truncated is not None
    self.assertEqual(len(truncated["models"]), validators.MAX_MODELS_COUNT)

    huge_duration_json = (
        '{"duration_seconds": ' + "1" + "0" * 400 + ', "output_tokens": 5}'
    )
    with self.assertLogs(sanitizers.logger, level="WARNING"):
      huge_parsed = sanitizers.sanitize_cm_stats(huge_duration_json)
    self.assertIsNotNone(huge_parsed)
    assert huge_parsed is not None
    self.assertIsNone(huge_parsed["duration_seconds"])
    self.assertEqual(huge_parsed["output_tokens"], 5)

    with self.assertLogs(sanitizers.logger, level="WARNING"):
      neg_zero = sanitizers.sanitize_cm_stats(
          {"model": 123, "duration_seconds": -0.0}
      )
    self.assertIsNotNone(neg_zero)
    assert neg_zero is not None
    self.assertEqual(neg_zero["models"], ())
    self.assertEqual(math.copysign(1.0, neg_zero["duration_seconds"]), 1.0)

  def test_sanitize_cm_stats_rejects_oversized_malformed_and_cyclic_payloads(
      self,
  ) -> None:
    self.assertIsNone(sanitizers.sanitize_cm_stats(None))

    cyclic: dict[str, Any] = {}
    cyclic["self"] = cyclic

    bad_payloads: list[Any] = [
        b"{" + b" " * validators.MAX_CM_STATS_BYTES + b"}",
        "{" + " " * validators.MAX_CM_STATS_BYTES + "}",
        "\u2603" * (validators.MAX_CM_STATS_BYTES // 2),
        {"blob": "x" * (validators.MAX_CM_STATS_BYTES + 10)},
        {"blob": "\u2603" * (validators.MAX_CM_STATS_BYTES // 2)},
        {"output_tokens": 5, "blob": b"A" * 1024},
        types.MappingProxyType(
            {"blob": "x" * (validators.MAX_CM_STATS_BYTES + 10)}
        ),
        cyclic,
        '{"a":' * 2000 + "1" + "}" * 2000,
        b'{"x": "\\ud800"}',
        '{"x": "\ud800"}',
        {"x": "\ud800"},
        '{"input_tokens": ' + "9" * 5000 + "}",
        b"\xff\xfe",
        "{not-json",
        "[1, 2, 3]",
        123,
        True,
    ]
    for payload in bad_payloads:
      with self.subTest(payload_type=type(payload).__name__):
        with self.assertLogs(sanitizers.logger, level="WARNING"):
          self.assertIsNone(sanitizers.sanitize_cm_stats(payload))


if __name__ == "__main__":
  unittest.main()
