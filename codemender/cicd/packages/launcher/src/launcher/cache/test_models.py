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

# Governing: docs/openspec/specs/tech/components/artifact-cache/spec.md#req-0006
# Governing: docs/openspec/specs/tech/components/worker/spec.md#req-0002
# Governing: docs/openspec/specs/tech/components/worker/spec.md#req-0003
# Governing: docs/openspec/specs/tech/components/worker/spec.md#req-0006
"""Unit tests for ArtifactCache wire models."""

import json
import unittest

import attrs
from launcher.cache.models import (
    ExecutionReceipt,
    RunManifest,
    ScanMetadata,
    ValidationError,
)



class TestRunManifest(unittest.TestCase):
  """Invariant and round-trip tests for RunManifest."""

  def test_roundtrip_dict_and_json(self):
    cases = [
        RunManifest(command="init", task_id="init-1"),
        RunManifest(
            command="find-diff",
            task_id="find",
            base_ref="origin/main",
            diff_workers="4",  # type: ignore[arg-type]
            log_level="debug",
            extra_args=["--foo", "bar"],  # type: ignore[arg-type]
        ),
        RunManifest(
            command="fix",
            task_id="fix-finding-001",
            finding_key="findings/finding-001.sarif",
        ),
        RunManifest(
            command="verify",
            task_id="verify-finding-001",
            finding_key="findings/finding-001.sarif",
        ),
    ]
    for manifest in cases:
      with self.subTest(command=manifest.command):
        self.assertEqual(RunManifest.from_dict(manifest.to_dict()), manifest)
        self.assertEqual(RunManifest.from_json(manifest.to_json()), manifest)

  def test_frozen_immutability(self):
    manifest = RunManifest(command="init", task_id="init")
    with self.assertRaises(attrs.exceptions.FrozenInstanceError):
      manifest.command = "fix"  # type: ignore[misc]

  def test_validation_invariants(self):
    invalid_inputs = [
        {"command": "unknown", "task_id": "t1"},
        {"command": "find", "task_id": "t1", "base_ref": "main"},
        {"command": "init", "task_id": ""},
        {"command": "init", "task_id": "../escape"},
        {"command": "init", "task_id": "sub/task"},
        {"command": "init", "task_id": "."},
        {"command": "init", "task_id": ".tmp.task"},
        {"command": "init", "task_id": "C:task"},
        {"command": "find-diff", "task_id": "find"},
        {"command": "fix", "task_id": "fix-1"},
        {"command": "verify", "task_id": "verify-1"},
        {
            "command": "fix",
            "task_id": "fix-1",
            "finding_key": "../escape.sarif",
        },
        {
            "command": "fix",
            "task_id": "fix-1",
            "finding_key": "/abs/finding.sarif",
        },
        {
            "command": "fix",
            "task_id": "fix-1",
            "finding_key": "findings/.tmp.f1.sarif",
        },
        {
            "command": "fix",
            "task_id": "fix-1",
            "finding_key": "C:findings/f1.sarif",
        },
        {
            "command": "fix",
            "task_id": "fix-1",
            "finding_key": "shared/code.tar.gz",
        },
        {
            "command": "fix",
            "task_id": "fix-1",
            "finding_key": "findings/finding-001.json",
        },
        {
            "command": "fix",
            "task_id": "fix-1",
            "finding_key": "finding-001",
        },
        {
            "command": "find-diff",
            "task_id": "find",
            "base_ref": "main",
            "diff_workers": 0,
        },
        {
            "command": "find-diff",
            "task_id": "find",
            "base_ref": "main",
            "diff_workers": 17,
        },
        {
            "command": "find-diff",
            "task_id": "find",
            "base_ref": "main",
            "diff_workers": True,
        },
        {
            "command": "find-diff",
            "task_id": "find",
            "base_ref": "main",
            "diff_workers": 2.5,
        },
        {
            "command": "find-diff",
            "task_id": "find",
            "base_ref": "main",
            "diff_workers": "not-an-int",
        },
        {"command": "init", "task_id": "init", "extra_args": "--bare-str"},
        {
            "command": "init",
            "task_id": "init",
            "extra_args": {"--flag": "val"},
        },
        {
            "command": "find-diff",
            "task_id": "find",
            "base_ref": "-main",
        },
        {
            "command": "find-diff",
            "task_id": "find",
            "base_ref": "--upload-pack",
        },
        {
            "command": "find-diff",
            "task_id": "find",
            "base_ref": "main\x00",
        },
        {
            "command": "find-diff",
            "task_id": "find",
            "base_ref": "main spaced",
        },
        {"command": "init", "task_id": "init", "log_level": "critical"},
        {"command": "init", "task_id": "init", "log_level": "DEBUG"},
        {"command": "init", "task_id": "init", "log_level": "trace"},
        {"command": "init", "task_id": "init", "log_level": ""},
        {"command": "init", "task_id": "init", "log_level": "   "},
        {"command": "init", "task_id": "init", "log_level": "info\x00"},
        {"command": "init", "task_id": "init", "log_level": 123},
    ]
    for payload in invalid_inputs:
      with self.subTest(payload=payload):
        with self.assertRaises(ValidationError):
          RunManifest.from_dict(payload)

  # Governing: docs/openspec/specs/tech/components/artifact-cache/spec.md#req-0006
  def test_log_level_allowlist_and_none_omission(self):
    default_manifest = RunManifest(command="init", task_id="init")
    self.assertIsNone(default_manifest.log_level)
    self.assertNotIn("log_level", default_manifest.to_dict())

    explicit_none = RunManifest(command="init", task_id="init", log_level=None)
    self.assertNotIn("log_level", explicit_none.to_dict())

    for level in ("debug", "info", "warning", "error"):
      with self.subTest(log_level=level):
        manifest = RunManifest(command="init", task_id="init", log_level=level)
        self.assertEqual(manifest.log_level, level)
        serialized = manifest.to_dict()
        self.assertEqual(serialized["log_level"], level)
        self.assertEqual(RunManifest.from_dict(serialized), manifest)


class TestExecutionReceipt(unittest.TestCase):
  """Invariant and round-trip tests for ExecutionReceipt."""

  def _base_payload(self, **overrides):
    data = {
        "status": "SUCCESS",
        "exit_code": 0,
        "command": "find-diff",
        "task_id": "find",
        "started_at": "2026-10-20T21:00:00Z",
        "completed_at": "2026-10-20T21:00:42Z",
        "duration_seconds": 42.125,
        "finding_count": 2,
        "artifacts": {
            "log": "tasks/find/output/runner.log",
            "sarif": "tasks/find/output/report.sarif",
        },
        "error": None,
    }
    data.update(overrides)
    return data

  def test_roundtrip_dict_and_json(self):
    cases = [
        ExecutionReceipt.from_dict(self._base_payload()),
        ExecutionReceipt.from_dict(
            self._base_payload(status="FAILURE", exit_code=3, error=None)
        ),
        ExecutionReceipt.from_dict(
            self._base_payload(
                status="FAILURE",
                exit_code=3,
                error=None,
                error_code="LAYER1_TIMEOUT",
            )
        ),
        ExecutionReceipt.from_dict(
            self._base_payload(
                status="FAILURE",
                exit_code=2,
                error="Validation failed",
                error_code="VALIDATION_ERROR",
            )
        ),
    ]
    for receipt in cases:
      with self.subTest(
          status=receipt.status,
          exit_code=receipt.exit_code,
          error_code=receipt.error_code,
      ):
        self.assertEqual(
            ExecutionReceipt.from_dict(receipt.to_dict()), receipt
        )
        self.assertEqual(
            ExecutionReceipt.from_json(receipt.to_json()), receipt
        )

  def test_receipt_preserves_usage_through_json(self):
    payload = self._base_payload(
        cm_version="0.27.0", cm_stats={"models": ["m"], "total_tokens": 9}
    )
    receipt = ExecutionReceipt.from_dict(payload)
    self.assertEqual(receipt.to_dict(), payload)
    self.assertEqual(ExecutionReceipt.from_json(receipt.to_json()), receipt)

  def test_malformed_sandbox_usage_fields_fail_open_and_stay_hashable(self):
    for bad_version in ("", "   ", [], {}, 42):
      with self.subTest(cm_version=bad_version):
        receipt = ExecutionReceipt.from_dict(
            self._base_payload(cm_version=bad_version)
        )
        self.assertIsNone(receipt.cm_version)
        self.assertNotIn("cm_version", receipt.to_dict())
        self.assertIsInstance(hash(receipt), int)

    for bad_stats in ("not-a-mapping", ["m"], 42):
      with self.subTest(cm_stats=bad_stats):
        receipt = ExecutionReceipt.from_dict(
            self._base_payload(cm_stats=bad_stats)
        )
        self.assertIsNone(receipt.cm_stats)
        self.assertNotIn("cm_stats", receipt.to_dict())
        self.assertIsInstance(hash(receipt), int)

  def test_to_dict_omits_unset_telemetry_fields(self):
    unset = ExecutionReceipt.from_dict(self._base_payload()).to_dict()
    self.assertIn("error", unset)
    self.assertNotIn("error_code", unset)
    self.assertNotIn("cm_version", unset)
    self.assertNotIn("cm_stats", unset)

    with_code = ExecutionReceipt.from_dict(
        self._base_payload(
            status="FAILURE", exit_code=3, error_code="LAYER1_TIMEOUT"
        )
    ).to_dict()
    self.assertEqual(with_code["error_code"], "LAYER1_TIMEOUT")

  def test_from_dict_and_from_json_ignore_unknown_keys(self):
    cases = [
        ("scalar_unknown", {"future_schema_version": 2}),
        (
            "future_telemetry_fields",
            {
                "future_version": "",
                "future_stats": {"input_tokens": 500},
                "unused": None,
            },
        ),
    ]
    for name, extras in cases:
      with self.subTest(case=name):
        payload = self._base_payload(**extras)
        from_dict = ExecutionReceipt.from_dict(payload)
        from_json = ExecutionReceipt.from_json(json.dumps(payload))
        self.assertEqual(from_dict, from_json)
        self.assertEqual(from_dict.to_dict(), self._base_payload())

    with self.subTest(case="non_string_unknown_key"):
      payload = dict(self._base_payload())
      payload[123] = "ignored"  # type: ignore[index]
      self.assertEqual(ExecutionReceipt.from_dict(payload).task_id, "find")

    with self.subTest(case="manifest_and_scan_meta_remain_strict"):
      with self.assertRaises(ValidationError):
        RunManifest.from_dict(
            {"command": "init", "task_id": "init-1", "unknown_key": 1}
        )
      with self.assertRaises(ValidationError):
        ScanMetadata.from_dict(
            {"base_ref": "main", "head_sha": "abc123", "unknown_key": 1}
        )

  def test_validation_invariants(self):
    invalid_overrides = [
        {"status": "FAILURE", "exit_code": 0, "error": None},
        {"status": "SUCCESS", "exit_code": 2, "error": "err"},
        {"status": "SUCCESS", "exit_code": 0, "error": "unexpected"},
        {"status": "SUCCESS", "exit_code": 0, "error_code": "UNEXPECTED"},
        {"status": "FAILURE", "exit_code": 2, "error": None},
        {"status": "FAILURE", "exit_code": 143, "error": ""},
        {"status": "UNKNOWN"},
        {"command": ""},
        {"task_id": "../escape"},
        {"task_id": ".tmp.find"},
        {"task_id": "C:find"},
        {"exit_code": 1.5, "status": "FAILURE", "error": "err"},
        {"duration_seconds": -1.0},
        {"finding_count": -1},
        {"finding_count": 1.5},
        {"artifacts": {"log": "../escape.log"}},
        {"artifacts": {"log": "tasks/find/output/.tmp.runner.log"}},
        {"status": "FAILURE", "exit_code": 3, "error_code": ""},
        {"status": "FAILURE", "exit_code": 3, "error_code": "   "},
        {"status": "FAILURE", "exit_code": 3, "error_code": "ERR\x00"},
        {"status": "FAILURE", "exit_code": 3, "error_code": 42},
    ]
    for overrides in invalid_overrides:
      with self.subTest(overrides=overrides):
        with self.assertRaises(ValidationError):
          ExecutionReceipt.from_dict(self._base_payload(**overrides))

    for non_mapping in (None, ["not", "a", "mapping"], "raw"):
      with self.subTest(non_mapping=non_mapping):
        with self.assertRaises(ValidationError):
          ExecutionReceipt.from_dict(non_mapping)  # type: ignore[arg-type]

  def test_receipts_with_artifacts_and_usage_are_hashable(self):
    payload = self._base_payload(cm_stats={"models": ["m"], "total_tokens": 9})
    first = ExecutionReceipt.from_dict(payload)
    second = ExecutionReceipt.from_dict(payload)
    self.assertEqual(hash(first), hash(second))
    self.assertEqual(len({first, second}), 1)

  def test_ok_property(self):
    success = ExecutionReceipt.from_dict(
        self._base_payload(status="SUCCESS", exit_code=0)
    )
    self.assertTrue(success.ok)
    failure_exit = ExecutionReceipt.from_dict(
        self._base_payload(status="FAILURE", exit_code=3, error=None)
    )
    self.assertFalse(failure_exit.ok)
    failure_err = ExecutionReceipt.from_dict(
        self._base_payload(
            status="FAILURE", exit_code=1, error="Execution failed"
        )
    )
    self.assertFalse(failure_err.ok)

  def test_is_clean_exit_3_property(self):
    cases = [
        ("success", {"status": "SUCCESS", "exit_code": 0}, False),
        ("clean_exit_3", {"status": "FAILURE", "exit_code": 3}, True),
        (
            "exit_3_error_only",
            {"status": "FAILURE", "exit_code": 3, "error": "Storage failure"},
            False,
        ),
        (
            "exit_3_error_code_only",
            {
                "status": "FAILURE",
                "exit_code": 3,
                "error_code": "CM_EXECUTION_ERROR",
            },
            False,
        ),
        (
            "exit_3_both_errors",
            {
                "status": "FAILURE",
                "exit_code": 3,
                "error": "Layer 1 timeout",
                "error_code": "LAYER1_TIMEOUT",
            },
            False,
        ),
    ]
    for name, overrides, expected in cases:
      with self.subTest(case=name):
        receipt = ExecutionReceipt.from_dict(self._base_payload(**overrides))
        self.assertEqual(receipt.is_clean_exit_3, expected)


class TestScanMetadata(unittest.TestCase):
  """Invariant and round-trip tests for ScanMetadata."""

  def _base_payload(self, **overrides):
    data = {
        "base_ref": "main",
        "head_sha": "a1b2c3d4e5f6",
        "finding_ids": ["finding-002", "finding-001"],
        "fingerprints": {"finding-001": "fp1", "finding-002": "fp2"},
    }
    data.update(overrides)
    return data

  def test_roundtrip_dict_and_json(self):
    cases = [
        ScanMetadata(base_ref="origin/main", head_sha="sha123"),
        ScanMetadata(
            base_ref="main",
            head_sha="sha456",
            finding_ids=("finding-002", "finding-001"),
            fingerprints={"finding-001": "fp1"},
        ),
        ScanMetadata.from_dict(self._base_payload()),
    ]
    for meta in cases:
      with self.subTest(base_ref=meta.base_ref):
        self.assertEqual(ScanMetadata.from_dict(meta.to_dict()), meta)
        self.assertEqual(ScanMetadata.from_json(meta.to_json()), meta)

  def test_deterministic_finding_id_sorting(self):
    meta = ScanMetadata(
        base_ref="main",
        head_sha="sha1",
        finding_ids=("z-find", "a-find", "m-find"),
    )
    self.assertEqual(meta.finding_ids, ("a-find", "m-find", "z-find"))

  def test_frozen_immutability(self):
    meta = ScanMetadata(base_ref="main", head_sha="sha1")
    with self.assertRaises(attrs.exceptions.FrozenInstanceError):
      meta.base_ref = "other"  # type: ignore[misc]

  def test_validation_invariants(self):
    invalid_cases = [
        # base_ref invalid
        {"base_ref": ""},
        {"base_ref": "   "},
        {"base_ref": "-leading-hyphen"},
        {"base_ref": "--upload-pack"},
        {"base_ref": "main\x00"},
        {"base_ref": "main\nref"},
        {"base_ref": "main spaced"},
        {"base_ref": None},
        # head_sha invalid
        {"head_sha": ""},
        {"head_sha": "   "},
        {"head_sha": "sha\x00nul"},
        {"head_sha": "-leading-hyphen"},
        {"head_sha": "--upload-pack"},
        {"head_sha": "sha/slash"},
        {"head_sha": "origin/main"},
        {"head_sha": "../escape"},
        {"head_sha": "sha\\backslash"},
        {"head_sha": "C:sha"},
        {"head_sha": ".tmp.sha"},
        {"head_sha": "sha spaced"},
        {"head_sha": "sha\x01ctrl"},
        {"head_sha": "sha\x1fctrl"},
        {"head_sha": "sha\x7fdel"},
        {"head_sha": None},
        # finding_ids invalid
        {"finding_ids": "not-a-sequence"},
        {"finding_ids": {"finding-001": "fp1"}},
        {"finding_ids": ["duplicate", "duplicate"]},
        {"finding_ids": ["finding/slash"]},
        {"finding_ids": ["finding:colon"]},
        {"finding_ids": [".tmp.finding"]},
        {"finding_ids": ["finding.sarif"]},
        {"finding_ids": ["finding spaced"]},
        {"finding_ids": ["finding@special"]},
        {"finding_ids": [""]},
        # fingerprints invalid
        {"fingerprints": "not-a-mapping"},
        {"fingerprints": {"unknown-finding": "fp"}},
        {"fingerprints": {"finding/slash": "fp"}},
        {"fingerprints": {".tmp.finding": "fp"}},
        {"fingerprints": {"finding-001": ""}},
        {"fingerprints": {"finding-001": "   "}},
        {"fingerprints": {"finding-001": "fp\x00nul"}},
        {"fingerprints": {"finding-001": None}},
    ]
    for overrides in invalid_cases:
      with self.subTest(overrides=overrides):
        with self.assertRaises(ValidationError):
          ScanMetadata.from_dict(self._base_payload(**overrides))


if __name__ == "__main__":
  unittest.main()


