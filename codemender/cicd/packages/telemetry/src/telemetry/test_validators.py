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
"""Unit tests for `telemetry.validators`."""

from __future__ import annotations

import datetime
import enum
import math
from pathlib import Path
from typing import Any
import unittest

from telemetry import validators
from telemetry.validators import ValidationError


class TestSafeIdentifierAndNumericPredicates(unittest.TestCase):
  """Tests bounded safe-ID and numeric predicate helpers."""

  def test_is_safe_identifier_accepts_valid_ids(self) -> None:
    valid_cases = [
        "0.27.0",
        "0.27.0-rc.1+abc123",
        "CM_TIMEOUT",
        "PREEMPTED_SIGTERM",
        "gemini-2.5-pro",
        "publishers/google/models/gemini-2.5-pro",
        "a" * validators.MAX_SAFE_ID_LEN,
    ]
    for candidate in valid_cases:
      with self.subTest(candidate=candidate):
        self.assertTrue(validators.is_safe_identifier(candidate))

  def test_is_safe_identifier_rejects_invalid_and_adversarial_inputs(
      self,
  ) -> None:
    class _UnhashableStr(str):
      __hash__ = None  # type: ignore[assignment]

    class _StrCode(enum.StrEnum):
      MODEL = "gemini-2.5-pro"

    invalid_cases = [
        None,
        123,
        True,
        "",
        "   ",
        "a" * (validators.MAX_SAFE_ID_LEN + 1),
        "def pwn():\n  return 1",
        "os.system('id')",
        "gemini\x00pro",
        "gemini\r\npro",
        "gemini\tpro",
        "https://token@evil.example/model",
        "model/../escape",
        "-leading-hyphen",
        "/etc/passwd",
        "has space",
        _UnhashableStr("gemini-2.5-pro"),
        _StrCode.MODEL,
    ]
    for candidate in invalid_cases:
      with self.subTest(candidate=candidate):
        self.assertFalse(validators.is_safe_identifier(candidate))

  def test_is_valid_non_negative_int64_bounds_and_types(self) -> None:
    for valid in (0, 1, 42, validators.INT64_MAX):
      with self.subTest(valid=valid):
        self.assertTrue(validators.is_valid_non_negative_int64(valid))

    class _IntCode(enum.IntEnum):
      FIVE = 5

    for invalid in (
        -1,
        validators.INT64_MAX + 1,
        True,
        False,
        _IntCode.FIVE,
        1.0,
        "10",
        None,
    ):
      with self.subTest(invalid=invalid):
        self.assertFalse(validators.is_valid_non_negative_int64(invalid))

  def test_is_valid_non_negative_float_bounds_and_types(self) -> None:
    for valid in (0, 0.0, 1.5, 1e6):
      with self.subTest(valid=valid):
        self.assertTrue(validators.is_valid_non_negative_float(valid))

    class _BadFloat(float):

      def __float__(self) -> float:
        raise ValueError("boom")

    for invalid in (
        -0.001,
        math.nan,
        math.inf,
        -math.inf,
        10**400,
        _BadFloat(1.0),
        True,
        False,
        "1.5",
        None,
    ):
      with self.subTest(invalid=invalid):
        self.assertFalse(validators.is_valid_non_negative_float(invalid))


class TestOuterHostValidators(unittest.TestCase):
  """Tests outer-host string, slug, SHA, timestamp, and config validators."""

  def test_check_opaque_id_preserves_exact_string(self) -> None:
    cases = [
        "Run-ID_2026#42",
        "projects/My-Proj/locations/us-central1/jobs/cm/executions/exec-1",
        "  padded-id  ",
    ]
    for raw in cases:
      with self.subTest(raw=raw):
        self.assertEqual(
            validators.check_opaque_id(raw, field_name="run_id"), raw
        )

  def test_check_opaque_id_rejects_invalid_values(self) -> None:
    cases = [
        None,
        123,
        "",
        "   ",
        "bad\nid",
        "bad\x00id",
        "x" * (validators.MAX_CORRELATION_ID_LEN + 1),
    ]
    for raw in cases:
      with self.subTest(raw=raw):
        with self.assertRaises(ValidationError):
          validators.check_opaque_id(raw, field_name="run_id")

  def test_check_open_lowercase_str_cases(self) -> None:
    for valid in ("github", "gitlab", "cli", "find-diff", "cloud_run"):
      with self.subTest(valid=valid):
        self.assertEqual(
            validators.check_open_lowercase_str(valid, field_name="field"),
            valid,
        )

    invalid_cases = [
        None,
        123,
        "",
        "GitHub",
        "a" * (validators.MAX_OPEN_STR_LEN + 1),
        "has space",
        "has\nnewline",
        "https://github.com",
        "user@host",
        "acme?token=secret",
        "acme#fragment",
    ]
    for invalid in invalid_cases:
      with self.subTest(invalid=invalid):
        with self.assertRaises(ValidationError):
          validators.check_open_lowercase_str(invalid, field_name="field")

  def test_check_repository_slug_accepts_nested_groups(self) -> None:
    for valid in ("acme/payments", "acme/platform/core/app", "org_1/repo.py"):
      with self.subTest(valid=valid):
        self.assertEqual(validators.check_repository_slug(valid), valid)

  def test_check_repository_slug_rejects_urls_credentials_and_paths(
      self,
  ) -> None:
    secret_url = "https://ghp_supersecret@github.com/acme/payments"
    invalid_cases = [
        None,
        123,
        "",
        "Acme/Payments",
        "a" * (validators.MAX_OPEN_STR_LEN + 1),
        "bare-repo",
        secret_url,
        "http://github.com/acme/payments",
        "file:///tmp/acme/payments",
        "git@github.com:acme/payments.git",
        "user@acme/payments",
        "/abs/path/repo",
        "acme/payments/",
        "acme//payments",
        "acme/./payments",
        "acme/../payments",
        "~/payments",
        "acme/~home",
        "C:\\Users\\dev\\repo",
        "acme\\payments",
        "acme/pay ments",
        "acme/pay\nments",
        "acme/payments?private_token=ghp_supersecret",
        "acme/payments#frag",
    ]
    for invalid in invalid_cases:
      with self.subTest(invalid=invalid):
        with self.assertRaises(ValidationError) as ctx:
          validators.check_repository_slug(invalid)
        self.assertNotIn("ghp_supersecret", str(ctx.exception))

  def test_commit_sha_gcp_project_and_charset_validators(self) -> None:
    sha1 = "a" * 40
    sha256 = "0123456789abcdef" * 4
    self.assertEqual(validators.check_commit_sha(sha1), sha1)
    self.assertEqual(validators.check_commit_sha(sha256), sha256)
    for invalid in (None, "", "abc123", "g" * 40, "A" * 40, "a" * 41):
      with self.subTest(invalid_sha=invalid):
        with self.assertRaises(ValidationError):
          validators.check_commit_sha(invalid)

    self.assertEqual(
        validators.check_gcp_project_id("my-gcp-proj-1"), "my-gcp-proj-1"
    )
    for bad_project in (
        None,
        "",
        "short",
        "1starts-digit",
        "My-Upper-Proj",
        "ends-hyphen-",
        "example.org:legacy-proj",
        "a" * 31,
    ):
      with self.subTest(bad_project=bad_project):
        with self.assertRaises(ValidationError):
          validators.check_gcp_project_id(bad_project)

    self.assertEqual(
        validators.check_charset(
            "valid_ds_1",
            field_name="dataset",
            allowed=validators.DATASET_CHARS,
            max_len=16,
            description="a dataset",
        ),
        "valid_ds_1",
    )
    for bad_ds in (None, "", "bad-ds", "a" * 17):
      with self.subTest(bad_ds=bad_ds):
        with self.assertRaises(ValidationError):
          validators.check_charset(
              bad_ds,
              field_name="dataset",
              allowed=validators.DATASET_CHARS,
              max_len=16,
              description="a dataset",
          )

  def test_convert_int64_and_finite_float_converters(self) -> None:
    int_conv = validators.convert_int64("count", min_value=0, max_value=10)
    self.assertEqual(int_conv(0), 0)
    self.assertEqual(int_conv(10), 10)
    for invalid in (True, False, 1.0, "5", -1, 11, None):
      with self.subTest(invalid_int=invalid):
        with self.assertRaises(ValidationError):
          int_conv(invalid)

    float_conv = validators.convert_finite_float(
        "timeout", min_value=0.0, strict_min=True
    )
    self.assertEqual(float_conv(1), 1.0)
    self.assertEqual(float_conv(0.25), 0.25)
    non_neg_float = validators.convert_finite_float("duration", min_value=0.0)
    self.assertEqual(math.copysign(1.0, non_neg_float(-0.0)), 1.0)
    for invalid in (
        True,
        False,
        "1.0",
        0.0,
        -1.0,
        10**400,
        math.nan,
        math.inf,
        None,
    ):
      with self.subTest(invalid_float=invalid):
        with self.assertRaises(ValidationError):
          float_conv(invalid)

  def test_convert_optional_bool_cases(self) -> None:
    conv = validators.convert_optional_bool("flag")
    self.assertIsNone(conv(None))
    self.assertIs(conv(True), True)
    self.assertIs(conv(False), False)
    for invalid in (0, 1, "true", "false"):
      with self.subTest(invalid=invalid):
        with self.assertRaises(ValidationError):
          conv(invalid)

  def test_convert_utc_timestamp_normalizes_and_rejects_naive(self) -> None:
    offset_tz = datetime.timezone(datetime.timedelta(hours=-5))
    aware_dt = datetime.datetime(2026, 12, 17, 1, 0, 0, tzinfo=offset_tz)
    converted = validators.convert_utc_timestamp(aware_dt)
    self.assertEqual(
        converted,
        datetime.datetime(2026, 12, 17, 6, 0, 0, tzinfo=datetime.timezone.utc),
    )

    class _NoneOffsetTz(datetime.tzinfo):

      def utcoffset(self, dt: Any) -> None:
        del dt
        return None

    class _BadOffsetTz(datetime.tzinfo):

      def utcoffset(self, dt: Any) -> Any:
        del dt
        return datetime.timedelta(days=2)

    invalid_cases = [
        datetime.datetime(2026, 12, 17, 2, 30, 0),
        datetime.datetime(2026, 12, 17, 2, 30, 0, tzinfo=_NoneOffsetTz()),
        datetime.datetime(2026, 12, 17, 2, 30, 0, tzinfo=_BadOffsetTz()),
        datetime.datetime(
            1,
            1,
            1,
            0,
            0,
            0,
            tzinfo=datetime.timezone(datetime.timedelta(hours=5)),
        ),
        "2026-12-17T02:30:00Z",
        12345,
        None,
    ]
    for invalid in invalid_cases:
      with self.subTest(invalid=invalid):
        with self.assertRaises(ValidationError):
          validators.convert_utc_timestamp(invalid)

  def test_convert_optional_path_cases(self) -> None:
    self.assertIsNone(validators.convert_optional_path(None))
    self.assertEqual(
        validators.convert_optional_path("/var/run/creds.json"),
        Path("/var/run/creds.json"),
    )
    self.assertEqual(
        validators.convert_optional_path(Path("/var/run/creds.json")),
        Path("/var/run/creds.json"),
    )
    for bad_path in (
        "",
        "   ",
        Path("   "),
        "/tmp/bad\x00path",
        "/tmp/bad\npath",
        123,
    ):
      with self.subTest(bad_path=bad_path):
        with self.assertRaises(ValidationError):
          validators.convert_optional_path(bad_path)


if __name__ == "__main__":
  unittest.main()
