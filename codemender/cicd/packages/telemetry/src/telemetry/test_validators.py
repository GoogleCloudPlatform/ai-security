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

# Governing: docs/openspec/specs/tech/components/telemetry/spec.md#req-0003
"""Usage validation through the public telemetry model."""

import json
import unittest

from telemetry import CmStats


class TestUsageValidation(unittest.TestCase):

  def test_decodes_utf8_before_validating_individual_counts(self) -> None:
    payload = json.dumps({"input_tokens": 0, "output_tokens": 2**63 - 1})
    for raw in (payload, payload.encode(), bytearray(payload.encode())):
      with self.subTest(kind=type(raw).__name__):
        stats = CmStats.from_untrusted(raw)
        assert stats is not None
        self.assertEqual(stats.input_tokens, 0)
        self.assertEqual(stats.output_tokens, 2**63 - 1)

  def test_pre_parse_utf8_byte_cap_and_malformed_json_drop_only_stats(
      self,
  ) -> None:
    exact = '{"output_tokens":1}'.ljust(65_536)
    parsed = CmStats.from_untrusted(exact)
    assert parsed is not None
    self.assertEqual(parsed.output_tokens, 1)
    bad_payloads = [
        exact.encode("utf-8") + b" ",
        bytearray(exact.encode("utf-8") + b" "),
        json.dumps({"pad": "é" * 33_000}, ensure_ascii=False),
        b"\xff",
        "[]",
        "[" * 2000 + "]" * 2000,
    ]
    for bad in bad_payloads:
      with (
          self.subTest(kind=type(bad).__name__, size=len(bad)),
          self.assertLogs("telemetry", level="WARNING"),
      ):
        self.assertIsNone(CmStats.from_untrusted(bad))

  def test_direct_cm_stats_sanitizes_and_caps_model_count(self) -> None:
    many = [f"model-{idx:03d}" for idx in reversed(range(50))]
    with self.assertLogs("telemetry", level="WARNING"):
      stats = CmStats(
          models=many,  # type: ignore[arg-type]
          input_tokens=True,  # type: ignore[arg-type]
          duration_seconds=10**400,  # type: ignore[arg-type]
      )
    self.assertEqual(stats.models, tuple(sorted(many)[:32]))
    self.assertIsNone(stats.input_tokens)
    self.assertIsNone(stats.duration_seconds)

  def test_singular_and_plural_models_share_one_scan_limit(self) -> None:
    payload = {"model": "first", "models": ["next"] * 4095 + ["last"]}
    with self.assertLogs("telemetry", level="WARNING") as logs:
      stats = CmStats.from_untrusted(payload)
    assert stats is not None
    self.assertEqual(stats.models, ("first", "next"))
    self.assertEqual(len(logs.output), 1)

  def test_invalid_model_does_not_discard_other_models(self) -> None:
    class _UnhashableStr(str):
      __hash__ = None  # type: ignore[assignment]

    with self.assertLogs("telemetry", level="WARNING"):
      stats = CmStats.from_untrusted({"models": [_UnhashableStr("bad"), "ok"]})
    assert stats is not None
    self.assertEqual(stats.models, ("ok",))
