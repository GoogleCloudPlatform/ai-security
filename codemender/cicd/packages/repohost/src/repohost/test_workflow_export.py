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

# Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0012
# Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0013

"""Unit tests for unified artifact export, `cm-logs/`, and workflow logging."""

import hashlib
import json
from pathlib import Path
import re
import sys
import tempfile
import types
import unittest
from unittest.mock import MagicMock, patch

from artifactstore.testing import InMemoryArtifactStore
from codemender.log_format import DEFAULT_LOG_LEVEL
from launcher.base import Launcher, LauncherError, VerifyOutcome
from launcher.cache import (
    ArtifactCacheError,
    ExecutionReceipt,
    LocalArtifactCache,
    ScanMetadata,
)
from repohost.models import RepoHostError
from repohost.test_workflow_helpers import (
    SARIF_CLEAN,
    VALID_BASE_SHA,
    VALID_HEAD_SHA,
    WorkflowCaseBase,
    make_change_context,
    make_find_outcome,
    make_fix_outcome,
    make_receipt,
    make_sarif,
    make_verify_outcome,
    single_finding_sarif,
    single_hunk_diff,
)
from repohost.testing import InMemoryRepoHost
from repohost import export as export_mod
from repohost import workflow as wf_mod
from repohost.export import (
    AttemptedTask,
    LOG_BUNDLE_DIR,
    LOG_BUNDLE_MAX_ERROR_CHARS,
    LOG_BUNDLE_MAX_FILES,
    LOG_BUNDLE_MAX_LOG_BYTES,
    LOG_BUNDLE_MAX_RECEIPT_BYTES,
    LOG_BUNDLE_MAX_SUMMARY_BYTES,
    LOG_BUNDLE_MAX_TOTAL_BYTES,
    LOG_BUNDLE_SUMMARY_FILE,
    export_artifacts,
    verify_cache_id,
)
from repohost.workflow import (
    TriggerEvent,
    Workflow,
    WorkflowConfig,
)

_UTC_Z_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z\Z")


def _bundle_files(out_dir: Path) -> list[Path]:
  bundle_dir = out_dir / LOG_BUNDLE_DIR
  if not bundle_dir.is_dir():
    return []
  return sorted(p for p in bundle_dir.rglob("*") if p.is_file())


def _task_bundle_files(out_dir: Path) -> list[Path]:
  tasks_dir = out_dir / LOG_BUNDLE_DIR / "tasks"
  if not tasks_dir.is_dir():
    return []
  return sorted(p for p in tasks_dir.rglob("*") if p.is_file())


def _read_summary(out_dir: Path) -> dict:
  summary_path = out_dir / LOG_BUNDLE_DIR / LOG_BUNDLE_SUMMARY_FILE
  return json.loads(summary_path.read_text(encoding="utf-8"))


def _receipt_bytes(
    *,
    task_id: str,
    command: str = "fix",
    status: str = "SUCCESS",
    exit_code: int = 0,
    duration_seconds: float = 1.25,
    error: str | None = None,
    artifacts: dict[str, object] | None = None,
    extra: dict[str, object] | None = None,
) -> bytes:
  payload: dict[str, object] = {
      "status": status,
      "exit_code": exit_code,
      "command": command,
      "task_id": task_id,
      "started_at": "2026-12-18T00:00:00Z",
      "completed_at": "2026-12-18T00:00:01Z",
      "duration_seconds": duration_seconds,
      "artifacts": artifacts or {},
      "error": error,
  }
  if extra:
    payload.update(extra)
  return json.dumps(payload, sort_keys=True).encode("utf-8")


class WorkflowLoggingAndHelpersTest(unittest.TestCase):
  """Tests logger naming, default log level, constants, and cache IDs."""

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0013
  def test_module_logger_name_and_cloudrun_default_log_level(self) -> None:
    self.assertEqual(wf_mod.logger.name, "repohost.workflow")
    self.assertEqual(export_mod.logger.name, "repohost.export")
    self.assertFalse(hasattr(wf_mod, "export_scan_artifacts"))
    for sym in (
        "LOG_BUNDLE_DIR",
        "LOG_BUNDLE_SUMMARY_FILE",
        "LOG_BUNDLE_MAX_LOG_BYTES",
        "LOG_BUNDLE_MAX_RECEIPT_BYTES",
        "LOG_BUNDLE_MAX_SUMMARY_BYTES",
        "LOG_BUNDLE_MAX_TOTAL_BYTES",
        "LOG_BUNDLE_MAX_FILES",
        "LOG_BUNDLE_MAX_ERROR_CHARS",
        "write_artifact_bytes",
    ):
      self.assertFalse(hasattr(wf_mod, sym))

    fake_mod = types.ModuleType("launcher.cloudrun")
    fake_mod.CloudRunConfig = lambda **kw: types.SimpleNamespace(**kw)
    fake_mod.CloudRunClient = MagicMock(name="CloudRunClient")
    fake_mod.CloudRunLauncher = lambda **kw: types.SimpleNamespace(**kw)
    with tempfile.TemporaryDirectory() as tmp_str:
      cache = LocalArtifactCache(Path(tmp_str) / "cache")
      with patch.dict(sys.modules, {"launcher.cloudrun": fake_mod}):
        built = wf_mod.create_cloudrun_launcher(
            project="demo-proj-01",
            bucket="demo-bucket",
            job_name="cm-job",
            region="us-central1",
            cache=cache,
        )
    self.assertEqual(built.log_level, DEFAULT_LOG_LEVEL)

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0012
  def test_exported_bundle_constants(self) -> None:
    self.assertEqual(LOG_BUNDLE_DIR, "cm-logs")
    self.assertEqual(LOG_BUNDLE_SUMMARY_FILE, "summary.json")
    self.assertEqual(LOG_BUNDLE_MAX_LOG_BYTES, 5 * 1024 * 1024)
    self.assertEqual(LOG_BUNDLE_MAX_RECEIPT_BYTES, 1 * 1024 * 1024)
    self.assertEqual(LOG_BUNDLE_MAX_SUMMARY_BYTES, 1 * 1024 * 1024)
    self.assertEqual(LOG_BUNDLE_MAX_TOTAL_BYTES, 50 * 1024 * 1024)
    self.assertEqual(LOG_BUNDLE_MAX_FILES, 100)
    self.assertEqual(LOG_BUNDLE_MAX_ERROR_CHARS, 4096)

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0012
  def test_verify_cache_id_parity_for_safe_and_unsafe_ids(self) -> None:
    self.assertEqual(verify_cache_id("finding-001"), "finding-001")
    self.assertEqual(verify_cache_id("ABC_123-xyz"), "ABC_123-xyz")
    for raw_id in ("src/app.py:42", "rule.id:10", "../escape", "has space"):
      expected = (
          "verify_"
          + hashlib.sha256(raw_id.encode("utf-8")).hexdigest()[:16]
      )
      self.assertEqual(verify_cache_id(raw_id), expected)

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0012
  def test_export_artifacts_validates_mode_and_noop_inputs(self) -> None:
    with self.assertRaises(ValueError):
      export_artifacts(None, None, mode="invalid")

    with tempfile.TemporaryDirectory() as tmp_str:
      root = Path(tmp_str)
      cache = LocalArtifactCache(root / "cache")
      missing_out = root / "not-created"
      export_artifacts(None, missing_out)
      export_artifacts(cache, None)
      export_artifacts(cache, "   ")
      self.assertFalse(missing_out.exists())


class WorkflowExportTrackingTest(WorkflowCaseBase):
  """Tests invocation-scoped tracking and `Workflow.export_artifacts()`."""

  def setUp(self) -> None:
    super().setUp()
    self.cache = LocalArtifactCache(self.workspace / ".cache")
    self.launcher = MagicMock(spec=Launcher)
    self.launcher.cache = self.cache
    self.out_dir = self.workspace / "artifacts-out"

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0012
  def test_noop_before_run_find_or_run_verify(self) -> None:
    wf = Workflow(self.host, self.launcher, self.config)
    wf.export_artifacts(self.out_dir)
    self.assertFalse(self.out_dir.exists())

    wf.run_preflight(
        TriggerEvent(
            event_type="issue_comment",
            change_id="123",
            actor="alice",
            actor_association="MEMBER",
            comment_body="@codemender verify",
        )
    )
    wf.cancel()
    wf.export_artifacts(self.out_dir)
    self.assertFalse(self.out_dir.exists())

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0012
  def test_scan_exports_mode_artifacts_and_fingerprints_and_ignores_stale(
      self,
  ) -> None:
    self.cache.put_bytes("tasks/find/output/report.sarif", b'{"runs":[{}]}')
    self.cache.put_bytes("tasks/find/output/report.md", b"# Report\n")
    self.cache.put_scan_meta(
        ScanMetadata(
            base_ref=VALID_BASE_SHA,
            head_sha=VALID_HEAD_SHA,
            finding_ids=("finding-001", "finding-002"),
            fingerprints={"finding-001": "fp-one", "finding-002": "fp-two"},
        )
    )
    self.cache.put_bytes("findings/finding-001.sarif", b'{"id":1}')
    self.cache.put_bytes("findings/finding-002.sarif", b'{"id":2}')
    self.cache.put_bytes(
        "tasks/fix-finding-001/output/finding-001.diff", b"+safe\n"
    )
    self.cache.put_bytes(
        "tasks/fix-finding-002/output/finding-002.diff", b"  \n\t "
    )
    self.cache.put_bytes(
        "tasks/find/output/receipt.json",
        _receipt_bytes(task_id="find", command="find-diff"),
    )
    self.cache.put_bytes("tasks/find/output/runner.log", b"find ok\n")
    self.cache.put_bytes(
        "tasks/fix-finding-001/output/receipt.json",
        _receipt_bytes(task_id="fix-finding-001", command="fix"),
    )
    self.cache.put_bytes("tasks/fix-finding-001/output/runner.log", b"fix1\n")
    self.cache.put_bytes(
        "tasks/fix-finding-002/output/receipt.json",
        _receipt_bytes(task_id="fix-finding-002", command="fix"),
    )
    self.cache.put_bytes("tasks/fix-finding-002/output/runner.log", b"fix2\n")
    # Unattempted stale and rogue outputs on the same shared cache prefix.
    self.cache.put_bytes(
        "tasks/fix-stale-999/output/receipt.json",
        _receipt_bytes(task_id="fix-stale-999"),
    )
    self.cache.put_bytes("tasks/fix-stale-999/output/runner.log", b"stale\n")
    self.cache.put_bytes("tasks/rogue/output/runner.log", b"rogue\n")

    sarif = make_sarif([
        {
            "finding_id": "finding-001",
            "fingerprint": "fp-one",
            "path": "src/app.py",
        },
        {
            "finding_id": "finding-002",
            "fingerprint": "fp-two",
            "path": "src/db.py",
        },
    ])
    self.launcher.find.return_value = make_find_outcome(
        sarif_report=sarif,
        finding_ids=("finding-001", "finding-002"),
        fingerprints={"finding-001": "fp-one", "finding-002": "fp-two"},
    )
    self.launcher.fix.return_value = iter([
        make_fix_outcome("finding-001", single_hunk_diff("src/app.py", 10)),
        make_fix_outcome("finding-002", ""),
    ])

    wf = Workflow(self.host, self.launcher, self.config)
    outcome = wf.run_find()
    self.assertTrue(outcome.ok)
    # Cancelling after completion must not overwrite recorded terminal status.
    wf.cancel()
    wf.export_artifacts(self.out_dir)

    self.assertEqual(
        (self.out_dir / "report.sarif").read_bytes(), b'{"runs":[{}]}'
    )
    self.assertEqual((self.out_dir / "report.md").read_bytes(), b"# Report\n")
    self.assertEqual(
        (self.out_dir / "findings/finding-001.sarif").read_bytes(), b'{"id":1}'
    )
    self.assertEqual(
        (self.out_dir / "fixes/finding-001.diff").read_bytes(), b"+safe\n"
    )
    self.assertFalse((self.out_dir / "fixes/finding-002.diff").exists())
    self.assertFalse((self.out_dir / "cm-logs/tasks/fix-stale-999").exists())
    self.assertFalse((self.out_dir / "cm-logs/tasks/rogue").exists())

    summary_path = self.out_dir / "cm-logs/summary.json"
    raw_summary = summary_path.read_text(encoding="utf-8")
    summary = json.loads(raw_summary)
    self.assertEqual(
        raw_summary, json.dumps(summary, indent=2, sort_keys=True) + "\n"
    )
    self.assertEqual(summary["schema_version"], 1)
    self.assertEqual(summary["mode"], "scan")
    self.assertRegex(summary["generated_at"], _UTC_Z_RE)
    self.assertEqual(summary["status"], "ACTIONABLE")
    self.assertIsNone(summary["error"])
    self.assertFalse(summary["truncated"])
    self.assertEqual(
        summary["limits"],
        {
            "max_error_chars": LOG_BUNDLE_MAX_ERROR_CHARS,
            "max_files": LOG_BUNDLE_MAX_FILES,
            "max_log_bytes": LOG_BUNDLE_MAX_LOG_BYTES,
            "max_receipt_bytes": LOG_BUNDLE_MAX_RECEIPT_BYTES,
            "max_summary_bytes": LOG_BUNDLE_MAX_SUMMARY_BYTES,
            "max_total_bytes": LOG_BUNDLE_MAX_TOTAL_BYTES,
        },
    )
    self.assertEqual(summary["task_count"], 3)
    self.assertEqual(summary["omitted_tasks"], 0)
    task_files_on_disk = _task_bundle_files(self.out_dir)
    self.assertEqual(len(_bundle_files(self.out_dir)), len(task_files_on_disk) + 1)
    self.assertEqual(summary["exported_files"], len(task_files_on_disk))
    self.assertEqual(
        summary["exported_bytes"],
        sum(p.stat().st_size for p in task_files_on_disk),
    )
    self.assertEqual(
        [t["task_id"] for t in summary["tasks"]],
        ["find", "fix-finding-001", "fix-finding-002"],
    )
    by_id = {t["task_id"]: t for t in summary["tasks"]}
    self.assertEqual(by_id["find"]["command"], "find-diff")
    self.assertIsNone(by_id["find"]["finding_id"])
    self.assertIsNone(by_id["find"]["fingerprint"])
    self.assertEqual(by_id["fix-finding-001"]["finding_id"], "finding-001")
    self.assertEqual(by_id["fix-finding-001"]["fingerprint"], "fp-one")
    self.assertEqual(by_id["fix-finding-002"]["finding_id"], "finding-002")
    self.assertEqual(by_id["fix-finding-002"]["fingerprint"], "fp-two")

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0012
  def test_failed_scan_without_scan_meta_exports_find_logs_and_summary(
      self,
  ) -> None:
    self.cache.put_bytes(
        "tasks/find/output/receipt.json",
        _receipt_bytes(
            task_id="find",
            command="find-diff",
            status="FAILURE",
            exit_code=2,
            error="scanner crashed",
        ),
    )
    self.cache.put_bytes("tasks/find/output/runner.log", b"boom trace\n")
    self.launcher.find.side_effect = LauncherError("find failed")

    wf = Workflow(self.host, self.launcher, self.config)
    with self.assertLogs("repohost.workflow", level="ERROR"):
      outcome = wf.run_find()
    self.assertFalse(outcome.ok)
    wf.export_artifacts(self.out_dir)

    self.assertEqual(
        (self.out_dir / "cm-logs/tasks/find/runner.log").read_bytes(),
        b"boom trace\n",
    )
    summary = _read_summary(self.out_dir)
    self.assertEqual(summary["status"], "ERROR")
    self.assertEqual(summary["error"], "find failed")
    self.assertEqual(len(summary["tasks"]), 1)
    task = summary["tasks"][0]
    self.assertEqual(task["task_id"], "find")
    self.assertEqual(task["status"], "FAILURE")
    self.assertEqual(task["exit_code"], 2)
    self.assertEqual(task["error"], "scanner crashed")

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0012
  def test_scan_meta_cache_error_still_exports_cm_logs(self) -> None:
    self.cache.put_bytes("tasks/find/output/runner.log", b"partial\n")
    with (
        patch.object(
            self.cache,
            "get_scan_meta",
            side_effect=ArtifactCacheError("corrupt meta"),
        ),
        self.assertLogs("repohost.export", level="WARNING"),
    ):
      export_artifacts(
          self.cache,
          self.out_dir,
          mode="scan",
          attempted_tasks=(AttemptedTask("find", "find-diff"),),
      )
    self.assertEqual(
        (self.out_dir / "cm-logs/tasks/find/runner.log").read_bytes(),
        b"partial\n",
    )
    summary = _read_summary(self.out_dir)
    self.assertEqual(summary["tasks"][0]["command"], "find-diff")
    self.assertEqual(summary["tasks"][0]["receipt"]["status"], "missing")

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0012
  def test_cancelled_and_raising_scans_record_status_and_error(self) -> None:
    self.cache.put_bytes("tasks/find/output/runner.log", b"running\n")

    # KeyboardInterrupt inside launcher.find calls cancel() and returns outcome.
    self.launcher.find.side_effect = KeyboardInterrupt()
    wf_int = Workflow(self.host, self.launcher, self.config)
    wf_int.run_find()
    out_int = self.workspace / "out-int"
    wf_int.export_artifacts(out_int)
    summary_int = _read_summary(out_int)
    self.assertEqual(summary_int["status"], "CANCELLED")
    self.assertEqual(summary_int["error"], "Run was cancelled or interrupted.")
    self.assertEqual([t["task_id"] for t in summary_int["tasks"]], ["find"])

    # Uncaught KeyboardInterrupt from host.get_change_context propagates.
    host_ki = InMemoryRepoHost(change_context=self.change_ctx)
    wf_ki = Workflow(host_ki, self.launcher, self.config)
    with (
        patch.object(
            host_ki, "get_change_context", side_effect=KeyboardInterrupt()
        ),
        self.assertRaises(KeyboardInterrupt),
    ):
      wf_ki.run_find()
    out_ki = self.workspace / "out-ki"
    wf_ki.export_artifacts(out_ki)
    summary_ki = _read_summary(out_ki)
    self.assertEqual(summary_ki["status"], "CANCELLED")
    self.assertEqual(summary_ki["error"], "Run was cancelled or interrupted.")
    self.assertEqual(summary_ki["tasks"], [])

    # Uncaught BaseException with message and without message.
    for exc, expected_err, suffix in (
        (RepoHostError("api down"), "api down", "msg"),
        (RuntimeError(), "RuntimeError", "empty"),
    ):
      host_err = InMemoryRepoHost(change_context=self.change_ctx)
      wf_err = Workflow(host_err, self.launcher, self.config)
      with (
          patch.object(host_err, "get_change_context", side_effect=exc),
          self.assertRaises(type(exc)),
      ):
        wf_err.run_find()
      out_err = self.workspace / f"out-{suffix}"
      wf_err.export_artifacts(out_err)
      summary_err = _read_summary(out_err)
      self.assertEqual(summary_err["status"], "ERROR")
      self.assertEqual(summary_err["error"], expected_err)
      self.assertEqual(summary_err["tasks"], [])

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0012
  def test_zero_task_runs_write_empty_tasks_summary(self) -> None:
    bad_host = InMemoryRepoHost(
        change_context=make_change_context(
            change_id="1", base_sha="not-a-sha", head_sha=""
        )
    )
    wf_find = Workflow(bad_host, self.launcher, self.config)
    with self.assertLogs("repohost.workflow", level="ERROR"):
      wf_find.run_find()
    out_find = self.workspace / "zero-find"
    wf_find.export_artifacts(out_find)
    summary_find = _read_summary(out_find)
    self.assertEqual(summary_find["mode"], "scan")
    self.assertEqual(summary_find["status"], "ERROR")
    self.assertEqual(summary_find["tasks"], [])

    wf_verify = Workflow(self.host, self.launcher, self.config)
    wf_verify.run_verify("c1", "../bad")
    out_verify = self.workspace / "zero-verify"
    wf_verify.export_artifacts(out_verify)
    summary_verify = _read_summary(out_verify)
    self.assertEqual(summary_verify["mode"], "verify")
    self.assertEqual(summary_verify["status"], "ERROR")
    self.assertEqual(summary_verify["tasks"], [])
    self.assertFalse((out_verify / "verified").exists())

    # Uncaught error during verify hydration records ERROR with empty tasks.
    bad_store = MagicMock()
    bad_store.get_finding_sarif.side_effect = RuntimeError("store boom")
    wf_verify_err = Workflow(
        self.host, self.launcher, self.config, artifact_store=bad_store
    )
    with (
        self.assertLogs("repohost.workflow", level="ERROR"),
        self.assertRaises(RuntimeError),
    ):
      wf_verify_err.run_verify("c1", "finding-001")
    out_verify_err = self.workspace / "zero-verify-err"
    wf_verify_err.export_artifacts(out_verify_err)
    summary_ve = _read_summary(out_verify_err)
    self.assertEqual(summary_ve["mode"], "verify")
    self.assertEqual(summary_ve["status"], "ERROR")
    self.assertEqual(summary_ve["error"], "store boom")
    self.assertEqual(summary_ve["tasks"], [])

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0012
  def test_cancelled_verify_runs_record_cancelled_status(self) -> None:
    # Seed a stale verified SARIF from a prior run on the shared cache prefix.
    # Pre-dispatch cancelled verifies MUST NOT export it.
    self.cache.put_bytes(
        "tasks/verify-finding-001/output/finding-001.sarif",
        b'{"stale":"prior-run"}',
    )

    # 1. KeyboardInterrupt during SARIF hydration returns ERROR outcome but
    # records CANCELLED in cm-logs/summary.json with no tasks dispatched.
    bad_store = MagicMock()
    bad_store.get_finding_sarif.side_effect = KeyboardInterrupt()
    wf_hydrate = Workflow(
        self.host, self.launcher, self.config, artifact_store=bad_store
    )
    outcome_hydrate = wf_hydrate.run_verify("c1", "finding-001")
    self.assertEqual(outcome_hydrate.status.value, "ERROR")
    out_hydrate = self.workspace / "verify-cancel-hydrate"
    wf_hydrate.export_artifacts(out_hydrate)
    summary_hydrate = _read_summary(out_hydrate)
    self.assertEqual(summary_hydrate["mode"], "verify")
    self.assertEqual(summary_hydrate["status"], "CANCELLED")
    self.assertEqual(summary_hydrate["error"], "Verification cancelled.")
    self.assertEqual(summary_hydrate["tasks"], [])
    self.assertFalse((out_hydrate / "verified").exists())

    # 2. KeyboardInterrupt during launcher.verify() records CANCELLED and
    # exports the attempted verify task's partial log.
    self.cache.put_bytes(
        "tasks/verify-finding-001/output/runner.log", b"verifying\n"
    )
    store = InMemoryArtifactStore(
        {"finding-001": single_finding_sarif("finding-001")}
    )
    self.launcher.verify.side_effect = KeyboardInterrupt()
    wf_verify = Workflow(
        self.host, self.launcher, self.config, artifact_store=store
    )
    outcome_verify = wf_verify.run_verify("c1", "finding-001")
    self.assertEqual(outcome_verify.status.value, "ERROR")
    out_verify = self.workspace / "verify-cancel-launcher"
    wf_verify.export_artifacts(out_verify)
    summary_verify = _read_summary(out_verify)
    self.assertEqual(summary_verify["mode"], "verify")
    self.assertEqual(summary_verify["status"], "CANCELLED")
    self.assertEqual(summary_verify["error"], "Verification cancelled.")
    self.assertEqual(
        [t["task_id"] for t in summary_verify["tasks"]], ["verify-finding-001"]
    )
    self.assertEqual(
        (
            out_verify / "cm-logs/tasks/verify-finding-001/runner.log"
        ).read_bytes(),
        b"verifying\n",
    )

    # 3. Uncaught KeyboardInterrupt before hydration propagates and records
    # CANCELLED with empty tasks and no stale verified SARIF export.
    host_ki = InMemoryRepoHost(change_context=self.change_ctx)
    wf_ki = Workflow(host_ki, self.launcher, self.config, artifact_store=store)
    with (
        patch.object(
            host_ki, "reply_to_comment", side_effect=KeyboardInterrupt()
        ),
        self.assertRaises(KeyboardInterrupt),
    ):
      wf_ki.run_verify("c1", "finding-001")
    out_ki = self.workspace / "verify-cancel-uncaught"
    wf_ki.export_artifacts(out_ki)
    summary_ki = _read_summary(out_ki)
    self.assertEqual(summary_ki["mode"], "verify")
    self.assertEqual(summary_ki["status"], "CANCELLED")
    self.assertEqual(summary_ki["error"], "Run was cancelled or interrupted.")
    self.assertEqual(summary_ki["tasks"], [])
    self.assertFalse((out_ki / "verified").exists())

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0012
  def test_scan_mode_gates_reports_and_fix_diffs_on_attempted_tasks(
      self,
  ) -> None:
    # Seed stale reports, findings, and fix diffs on the shared cache prefix.
    self.cache.put_bytes("tasks/find/output/report.sarif", b'{"runs":[{}]}')
    self.cache.put_bytes("tasks/find/output/report.md", b"# Stale\n")
    self.cache.put_scan_meta(
        ScanMetadata(
            base_ref=VALID_BASE_SHA,
            head_sha=VALID_HEAD_SHA,
            finding_ids=("finding-001", "finding-002"),
            fingerprints={"finding-001": "fp-one", "finding-002": "fp-two"},
        )
    )
    self.cache.put_bytes("findings/finding-001.sarif", b'{"id":1}')
    self.cache.put_bytes("findings/finding-002.sarif", b'{"id":2}')
    self.cache.put_bytes(
        "tasks/fix-finding-001/output/finding-001.diff", b"+stale-1\n"
    )
    self.cache.put_bytes(
        "tasks/fix-finding-002/output/finding-002.diff", b"+fresh-2\n"
    )

    # 1. Scan failing before `find` is dispatched exports no mode artifacts.
    bad_host = InMemoryRepoHost(
        change_context=make_change_context(
            change_id="1", base_sha="not-a-sha", head_sha=""
        )
    )
    wf_pre = Workflow(bad_host, self.launcher, self.config)
    with self.assertLogs("repohost.workflow", level="ERROR"):
      wf_pre.run_find()
    out_pre = self.workspace / "out-pre-find"
    wf_pre.export_artifacts(out_pre)
    self.assertFalse((out_pre / "report.sarif").exists())
    self.assertFalse((out_pre / "report.md").exists())
    self.assertFalse((out_pre / "findings").exists())
    self.assertFalse((out_pre / "fixes").exists())

    # 2. Scan with fix_enabled=False exports reports + findings but no diffs.
    sarif = make_sarif([
        {
            "finding_id": "finding-001",
            "fingerprint": "fp-one",
            "path": "src/app.py",
        },
        {
            "finding_id": "finding-002",
            "fingerprint": "fp-two",
            "path": "src/db.py",
        },
    ])
    self.launcher.find.return_value = make_find_outcome(
        sarif_report=sarif,
        finding_ids=("finding-001", "finding-002"),
        fingerprints={"finding-001": "fp-one", "finding-002": "fp-two"},
    )
    no_fix_cfg = WorkflowConfig(
        workspace_dir=self.workspace, fix_enabled=False
    )
    wf_nofix = Workflow(self.host, self.launcher, no_fix_cfg)
    wf_nofix.run_find()
    out_nofix = self.workspace / "out-nofix"
    wf_nofix.export_artifacts(out_nofix)
    self.assertTrue((out_nofix / "report.sarif").is_file())
    self.assertTrue((out_nofix / "report.md").is_file())
    self.assertTrue((out_nofix / "findings/finding-001.sarif").is_file())
    self.assertTrue((out_nofix / "findings/finding-002.sarif").is_file())
    self.assertFalse((out_nofix / "fixes").exists())

    # 3. Direct export with only fix-finding-002 attempted skips stale fix-1.
    out_partial = self.workspace / "out-partial-fix"
    export_artifacts(
        self.cache,
        out_partial,
        mode="scan",
        attempted_tasks=(
            AttemptedTask("find", "find-diff"),
            AttemptedTask(
                "fix-finding-002",
                "fix",
                finding_id="finding-002",
                fingerprint="fp-two",
            ),
        ),
    )
    self.assertTrue((out_partial / "report.sarif").is_file())
    self.assertFalse((out_partial / "fixes/finding-001.diff").exists())
    self.assertEqual(
        (out_partial / "fixes/finding-002.diff").read_bytes(), b"+fresh-2\n"
    )

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0012
  def test_verify_resolves_cached_receipt_sarif_even_when_receipt_oversized(
      self,
  ) -> None:
    custom_key = "tasks/verify-finding-001/output/custom-verified.sarif"
    self.cache.put_bytes(custom_key, b'{"verified":"from-receipt"}')
    # Write a valid oversized (>1 MiB) receipt in cache so cm-logs marks it
    # oversized while cache.get_receipt still resolves artifacts["sarif"].
    oversized_receipt = _receipt_bytes(
        task_id="verify-finding-001",
        command="verify",
        status="FAILURE",
        exit_code=1,
        artifacts={"sarif": custom_key},
        error="x" * (LOG_BUNDLE_MAX_RECEIPT_BYTES + 1024),
    )
    self.cache.put_bytes(
        "tasks/verify-finding-001/output/receipt.json", oversized_receipt
    )
    self.cache.put_bytes("tasks/verify-finding-001/output/runner.log", b"ok\n")

    store = InMemoryArtifactStore(
        {"finding-001": single_finding_sarif("finding-001")}
    )
    verify_receipt = ExecutionReceipt(
        status="SUCCESS",
        exit_code=0,
        command="verify",
        task_id="verify-finding-001",
        started_at="2026-12-18T00:00:00Z",
        completed_at="2026-12-18T00:00:01Z",
        artifacts={"sarif": custom_key},
    )
    self.launcher.verify.return_value = iter([
        VerifyOutcome(
            finding_id="finding-001",
            status="DISMISSED",
            verified_sarif={"runs": []},
            receipt=verify_receipt,
        )
    ])

    wf = Workflow(self.host, self.launcher, self.config, artifact_store=store)
    outcome = wf.run_verify("c1", "finding-001")
    self.assertTrue(outcome.ok)

    with patch.object(
        self.cache, "get_receipt", wraps=self.cache.get_receipt
    ) as spy_get_receipt:
      wf.export_artifacts(self.out_dir)

    spy_get_receipt.assert_called_once_with("verify-finding-001")
    self.assertEqual(
        (self.out_dir / "verified/finding-finding-001.sarif").read_bytes(),
        b'{"verified":"from-receipt"}',
    )
    summary = _read_summary(self.out_dir)
    self.assertTrue(summary["truncated"])
    self.assertEqual(summary["tasks"][0]["receipt"]["status"], "oversized")

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0012
  def test_workflow_reuse_resets_tracked_state(self) -> None:
    self.cache.put_bytes("tasks/find/output/runner.log", b"find\n")
    self.cache.put_bytes(
        "tasks/verify-finding-001/output/runner.log", b"verify\n"
    )
    self.cache.put_bytes(
        "tasks/verify-finding-001/output/finding-001.sarif", b'{"v":1}'
    )
    store = InMemoryArtifactStore(
        {"finding-001": single_finding_sarif("finding-001")}
    )
    self.launcher.find.return_value = make_find_outcome(SARIF_CLEAN, ())
    self.launcher.verify.return_value = iter(
        [make_verify_outcome("finding-001", "DISMISSED")]
    )

    wf = Workflow(self.host, self.launcher, self.config, artifact_store=store)
    wf.run_find()
    wf.run_verify("c1", "finding-001")
    out_verify = self.workspace / "reuse-verify"
    wf.export_artifacts(out_verify)
    summary_v = _read_summary(out_verify)
    self.assertEqual(summary_v["mode"], "verify")
    self.assertEqual(summary_v["status"], "DISMISSED")
    self.assertEqual(
        [t["task_id"] for t in summary_v["tasks"]], ["verify-finding-001"]
    )
    self.assertFalse((out_verify / "cm-logs/tasks/find").exists())

    # Second run_find must not retain verify tasks.
    self.launcher.find.return_value = make_find_outcome(
        SARIF_CLEAN,
        (),
        receipt=make_receipt(status="SUCCESS", exit_code=0, task_id="find"),
    )
    wf.run_find()
    out_scan = self.workspace / "reuse-scan"
    wf.export_artifacts(out_scan)
    summary_s = _read_summary(out_scan)
    self.assertEqual(summary_s["mode"], "scan")
    self.assertEqual(summary_s["status"], "CLEAN")
    self.assertEqual([t["task_id"] for t in summary_s["tasks"]], ["find"])
    self.assertFalse((out_scan / "verified").exists())
    self.assertFalse((out_scan / "cm-logs/tasks/verify-finding-001").exists())


class StatelessExportArtifactsTest(unittest.TestCase):
  """Tests verify mode, raw receipts, truncation, priority, and symlinks."""

  def setUp(self) -> None:
    self.temp_dir = tempfile.TemporaryDirectory()
    self.root = Path(self.temp_dir.name)
    self.cache = LocalArtifactCache(self.root / "cache")
    self.out_dir = self.root / "out"

  def tearDown(self) -> None:
    self.temp_dir.cleanup()

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0012
  def test_attempted_tasks_recorded_metadata_used_directly_and_deduplicated(
      self,
  ) -> None:
    self.cache.put_scan_meta(
        ScanMetadata(
            base_ref=VALID_BASE_SHA,
            head_sha=VALID_HEAD_SHA,
            finding_ids=("finding-007",),
            fingerprints={"finding-007": "fp-meta-007"},
        )
    )
    self.cache.put_bytes(
        "tasks/fix-finding-007/output/receipt.json",
        _receipt_bytes(task_id="fix-finding-007", command="fix"),
    )
    export_artifacts(
        self.cache,
        self.out_dir,
        mode="scan",
        attempted_tasks=(
            AttemptedTask(
                "fix-finding-007",
                "fix",
                finding_id="finding-007",
                fingerprint="fp-recorded-007",
            ),
            AttemptedTask(
                "fix-finding-007",
                "fix",
                finding_id="finding-999",
                fingerprint="fp-dup-ignored",
            ),
            AttemptedTask("fix-no-meta", "fix"),
        ),
    )
    summary = _read_summary(self.out_dir)
    self.assertEqual(summary["task_count"], 2)
    self.assertEqual(summary["omitted_tasks"], 0)
    by_id = {t["task_id"]: t for t in summary["tasks"]}
    self.assertEqual(by_id["fix-finding-007"]["finding_id"], "finding-007")
    self.assertEqual(
        by_id["fix-finding-007"]["fingerprint"], "fp-recorded-007"
    )
    # Must NOT reconstruct finding_id or fingerprint from task name/scan_meta.
    self.assertIsNone(by_id["fix-no-meta"]["finding_id"])
    self.assertIsNone(by_id["fix-no-meta"]["fingerprint"])
    self.assertEqual(by_id["fix-no-meta"]["command"], "fix")

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0012
  def test_verify_exports_safe_and_hashed_ids_and_sarif_key_fallbacks(
      self,
  ) -> None:
    # 1. Valid custom artifacts["sarif"] in cached receipt resolves via
    # cache.get_receipt(v_task).
    custom_key = "tasks/verify-finding-001/output/custom-verified.sarif"
    self.cache.put_bytes(custom_key, b'{"verified":"custom"}')
    self.cache.put_bytes(
        "tasks/verify-finding-001/output/receipt.json",
        _receipt_bytes(
            task_id="verify-finding-001",
            command="verify",
            artifacts={"sarif": custom_key},
        ),
    )
    self.cache.put_bytes("tasks/verify-finding-001/output/runner.log", b"ok\n")
    with patch.object(
        self.cache, "get_receipt", wraps=self.cache.get_receipt
    ) as spy_receipt:
      export_artifacts(
          self.cache,
          self.out_dir,
          mode="verify",
          attempted_tasks=(
              AttemptedTask(
                  "verify-finding-001",
                  "verify",
                  finding_id="finding-001",
                  fingerprint="finding-001",
              ),
          ),
          run_status="DISMISSED",
      )
    spy_receipt.assert_called_once_with("verify-finding-001")
    self.assertEqual(
        (self.out_dir / "verified/finding-finding-001.sarif").read_bytes(),
        b'{"verified":"custom"}',
    )
    self.assertTrue(
        (
            self.out_dir / "cm-logs/tasks/verify-finding-001/receipt.json"
        ).is_file()
    )

    # 2. Cached receipt still resolves custom SARIF key via cache.get_receipt
    # even when cm-logs skips it as oversized.
    out_cache_fallback = self.root / "out-cache-fallback"
    with patch.object(export_mod, "LOG_BUNDLE_MAX_RECEIPT_BYTES", 20):
      export_artifacts(
          self.cache,
          out_cache_fallback,
          mode="verify",
          attempted_tasks=(
              AttemptedTask(
                  "verify-finding-001",
                  "verify",
                  finding_id="finding-001",
                  fingerprint="finding-001",
              ),
          ),
      )
    self.assertEqual(
        (
            out_cache_fallback / "verified/finding-finding-001.sarif"
        ).read_bytes(),
        b'{"verified":"custom"}',
    )
    self.assertEqual(
        _read_summary(out_cache_fallback)["tasks"][0]["receipt"]["status"],
        "oversized",
    )

    # 3. Hashed ID with unsafe artifacts["sarif"] in cached receipt falls back
    # to default output SARIF path with a warning.
    raw_id = "rule.cwe:42"
    cache_id = verify_cache_id(raw_id)
    v_task = f"verify-{cache_id}"
    self.cache.put_bytes(
        f"tasks/{v_task}/output/receipt.json",
        _receipt_bytes(
            task_id=v_task,
            command="verify",
            artifacts={"sarif": "../escape.sarif"},
        ),
    )
    self.cache.put_bytes(
        f"tasks/{v_task}/output/{cache_id}.sarif", b'{"verified":"hashed"}'
    )
    out_hashed = self.root / "out-hashed"
    with self.assertLogs("repohost.export", level="WARNING"):
      export_artifacts(
          self.cache,
          out_hashed,
          mode="verify",
          attempted_tasks=(
              AttemptedTask(
                  v_task, "verify", finding_id=raw_id, fingerprint=raw_id
              ),
          ),
      )
    self.assertEqual(
        (out_hashed / f"verified/finding-{cache_id}.sarif").read_bytes(),
        b'{"verified":"hashed"}',
    )
    self.assertTrue(
        (out_hashed / f"cm-logs/tasks/{v_task}/receipt.json").is_file()
    )

    # 4. Unattempted verify task does NOT export stale verified SARIF.
    out_unattempted = self.root / "out-verify-unattempted"
    export_artifacts(
        self.cache,
        out_unattempted,
        mode="verify",
        attempted_tasks=(),
    )
    self.assertFalse((out_unattempted / "verified").exists())

    # 5. Batch verify exports every attempted verify task (safe and hashed)
    # while skipping unattempted stale verify outputs, non-verify tasks,
    # missing/blank finding_id, and mismatched task_id/finding_id pairs.
    blank_cache_id = verify_cache_id("   ")
    self.cache.put_bytes(
        "tasks/verify-unattempted-888/output/unattempted-888.sarif",
        b'{"verified":"unattempted"}',
    )
    self.cache.put_bytes(
        "tasks/verify-stale-999/output/stale-999.sarif",
        b'{"verified":"wrong-command"}',
    )
    self.cache.put_bytes(
        f"tasks/verify-{blank_cache_id}/output/{blank_cache_id}.sarif",
        b'{"verified":"blank-fid"}',
    )
    self.cache.put_bytes(
        "tasks/verify-mismatched/output/finding-002.sarif",
        b'{"verified":"wrong-task"}',
    )
    out_batch = self.root / "out-verify-batch"
    with self.assertLogs("repohost.export", level="WARNING") as batch_logs:
      export_artifacts(
          self.cache,
          out_batch,
          mode="verify",
          attempted_tasks=(
              AttemptedTask(
                  "verify-finding-001",
                  "verify",
                  finding_id="finding-001",
                  fingerprint="finding-001",
              ),
              AttemptedTask(
                  v_task, "verify", finding_id=raw_id, fingerprint=raw_id
              ),
              AttemptedTask("find", "find-diff"),
              AttemptedTask(
                  "verify-stale-999",
                  "fix",
                  finding_id="stale-999",
              ),
              AttemptedTask("verify-no-fid", "verify"),
              AttemptedTask(
                  f"verify-{blank_cache_id}", "verify", finding_id="   "
              ),
              AttemptedTask(
                  "verify-mismatched",
                  "verify",
                  finding_id="finding-002",
              ),
          ),
      )
    self.assertEqual(
        (out_batch / "verified/finding-finding-001.sarif").read_bytes(),
        b'{"verified":"custom"}',
    )
    self.assertEqual(
        (out_batch / f"verified/finding-{cache_id}.sarif").read_bytes(),
        b'{"verified":"hashed"}',
    )
    self.assertFalse(
        (out_batch / "verified/finding-unattempted-888.sarif").exists()
    )
    self.assertFalse(
        (out_batch / "verified/finding-stale-999.sarif").exists()
    )
    self.assertFalse(
        (out_batch / f"verified/finding-{blank_cache_id}.sarif").exists()
    )
    self.assertFalse(
        (out_batch / "verified/finding-finding-002.sarif").exists()
    )
    self.assertEqual(
        sorted(p.name for p in (out_batch / "verified").iterdir()),
        sorted([f"finding-{cache_id}.sarif", "finding-finding-001.sarif"]),
    )
    self.assertTrue(
        any("verify-mismatched" in msg for msg in batch_logs.output)
    )

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0012
  def test_invalid_task_ids_are_skipped_with_warning(self) -> None:
    self.cache.put_bytes("tasks/find/output/runner.log", b"ok\n")
    with self.assertLogs("repohost.export", level="WARNING"):
      export_artifacts(
          self.cache,
          self.out_dir,
          mode="scan",
          attempted_tasks=(
              AttemptedTask("../evil", "fix"),
              AttemptedTask("a/b", "fix"),
              AttemptedTask(".tmp.x", "fix"),
              AttemptedTask("find", "find-diff"),
          ),
      )
    summary = _read_summary(self.out_dir)
    self.assertEqual([t["task_id"] for t in summary["tasks"]], ["find"])

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0012
  def test_raw_receipt_preserved_for_malformed_and_additive_fields(self) -> None:
    malformed = b"{not-valid-json\xff\n"
    non_object = b"[1, 2, 3]\n"
    empty_receipt = b""
    additive = (
        b'{"task_id": "fix-add", "status": "SUCCESS", "exit_code": true,'
        b' "command": "fix", "duration_seconds": NaN,'
        b' "future_field": {"nested": 42}}\n'
    )
    self.cache.put_bytes("tasks/fix-bad/output/receipt.json", malformed)
    self.cache.put_bytes("tasks/fix-list/output/receipt.json", non_object)
    self.cache.put_bytes("tasks/fix-empty/output/receipt.json", empty_receipt)
    self.cache.put_bytes("tasks/fix-add/output/receipt.json", additive)

    export_artifacts(
        self.cache,
        self.out_dir,
        mode="scan",
        attempted_tasks=(
            AttemptedTask("fix-bad", "fix"),
            AttemptedTask("fix-list", "fix"),
            AttemptedTask("fix-empty", "fix"),
            AttemptedTask("fix-add", "fix"),
        ),
    )
    self.assertEqual(
        (self.out_dir / "cm-logs/tasks/fix-bad/receipt.json").read_bytes(),
        malformed,
    )
    self.assertEqual(
        (self.out_dir / "cm-logs/tasks/fix-list/receipt.json").read_bytes(),
        non_object,
    )
    self.assertEqual(
        (self.out_dir / "cm-logs/tasks/fix-empty/receipt.json").read_bytes(),
        empty_receipt,
    )
    self.assertEqual(
        (self.out_dir / "cm-logs/tasks/fix-add/receipt.json").read_bytes(),
        additive,
    )
    by_id = {t["task_id"]: t for t in _read_summary(self.out_dir)["tasks"]}
    self.assertTrue(by_id["fix-bad"]["receipt"]["parse_error"])
    self.assertEqual(by_id["fix-bad"]["receipt"]["status"], "exported")
    self.assertTrue(by_id["fix-list"]["receipt"]["parse_error"])
    self.assertTrue(by_id["fix-empty"]["receipt"]["parse_error"])
    self.assertEqual(by_id["fix-empty"]["receipt"]["bytes"], 0)
    self.assertFalse(by_id["fix-add"]["receipt"]["parse_error"])
    self.assertIsNone(by_id["fix-add"]["exit_code"])
    self.assertIsNone(by_id["fix-add"]["duration_seconds"])
    self.assertEqual(by_id["fix-add"]["status"], "SUCCESS")

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0012
  def test_receipt_task_id_mismatch_preserved_raw_and_untrusted(self) -> None:
    mismatched = _receipt_bytes(
        task_id="fix-other",
        command="forged-cmd",
        status="SUCCESS",
        exit_code=0,
        duration_seconds=9.5,
        error="forged-error",
        artifacts={"sarif": "tasks/forged/output/secret.sarif"},
    )
    missing_tid = b'{"status": "SUCCESS", "exit_code": 0, "command": "fix"}\n'
    self.cache.put_bytes("tasks/fix-mismatch/output/receipt.json", mismatched)
    self.cache.put_bytes("tasks/fix-mismatch/output/runner.log", b"mis-log\n")
    self.cache.put_bytes("tasks/fix-notid/output/receipt.json", missing_tid)
    self.cache.put_bytes(
        "tasks/find/output/receipt.json",
        _receipt_bytes(task_id="find", command="find-diff"),
    )
    self.cache.put_bytes("tasks/find/output/runner.log", b"find-log\n")
    self.cache.put_bytes(
        "tasks/fix-pass/output/receipt.json",
        _receipt_bytes(task_id="fix-pass", command="fix"),
    )
    self.cache.put_bytes("tasks/fix-pass/output/runner.log", b"pass-log\n")

    # Tight max_files=4: summary.json (1) + fix-mismatch receipt & log (2) +
    # fix-notid receipt (1) -> mismatched/missing-tid receipts beat `find`
    # and passing tasks!
    with patch.object(export_mod, "LOG_BUNDLE_MAX_FILES", 4):
      export_artifacts(
          self.cache,
          self.out_dir,
          mode="scan",
          attempted_tasks=(
              AttemptedTask("fix-pass", "fix", finding_id="pass"),
              AttemptedTask("find", "find-diff"),
              AttemptedTask("fix-mismatch", "fix", finding_id="mismatch"),
              AttemptedTask("fix-notid", "fix", finding_id="notid"),
          ),
      )
    # Raw mismatched receipt preserved verbatim for troubleshooting.
    self.assertEqual(
        (self.out_dir / "cm-logs/tasks/fix-mismatch/receipt.json").read_bytes(),
        mismatched,
    )
    self.assertEqual(
        (self.out_dir / "cm-logs/tasks/fix-mismatch/runner.log").read_bytes(),
        b"mis-log\n",
    )
    self.assertEqual(
        (self.out_dir / "cm-logs/tasks/fix-notid/receipt.json").read_bytes(),
        missing_tid,
    )
    self.assertFalse((self.out_dir / "cm-logs/tasks/find/receipt.json").exists())
    self.assertFalse(
        (self.out_dir / "cm-logs/tasks/fix-pass/receipt.json").exists()
    )

    summary = _read_summary(self.out_dir)
    by_id = {t["task_id"]: t for t in summary["tasks"]}
    mis = by_id["fix-mismatch"]
    self.assertTrue(mis["receipt"]["parse_error"])
    self.assertEqual(mis["receipt"]["status"], "exported")
    # Command comes from AttemptedTask, not the forged receipt; fields untrusted.
    self.assertEqual(mis["command"], "fix")
    self.assertIsNone(mis["status"])
    self.assertIsNone(mis["exit_code"])
    self.assertIsNone(mis["duration_seconds"])
    self.assertIsNone(mis["error"])
    self.assertTrue(by_id["fix-notid"]["receipt"]["parse_error"])
    self.assertIsNone(by_id["fix-notid"]["status"])

    # In verify mode, a mismatched task_id receipt must not attribute artifact keys.
    forged_key = "tasks/forged/output/secret.sarif"
    self.cache.put_bytes(forged_key, b'{"forged":true}')
    self.cache.put_bytes(
        "tasks/verify-f1/output/f1.sarif", b'{"default":"safe"}'
    )
    self.cache.put_bytes(
        "tasks/verify-f1/output/receipt.json",
        _receipt_bytes(
            task_id="verify-other",
            command="verify",
            artifacts={"sarif": forged_key},
        ),
    )
    out_verify = self.root / "out-verify-mismatch"
    with self.assertLogs("repohost.export", level="WARNING"):
      export_artifacts(
          self.cache,
          out_verify,
          mode="verify",
          attempted_tasks=(
              AttemptedTask(
                  "verify-f1", "verify", finding_id="f1", fingerprint="f1"
              ),
          ),
      )
    self.assertEqual(
        (out_verify / "verified/finding-f1.sarif").read_bytes(),
        b'{"default":"safe"}',
    )
    self.assertTrue(
        _read_summary(out_verify)["tasks"][0]["receipt"]["parse_error"]
    )

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0012
  def test_oversized_receipt_skipped_and_marks_truncated(self) -> None:
    exact = b"{" + b" " * 18 + b"}"  # 20 bytes
    too_big = b"{" + b" " * 19 + b"}"  # 21 bytes
    self.cache.put_bytes("tasks/fix-ok/output/receipt.json", exact)
    self.cache.put_bytes("tasks/fix-big/output/receipt.json", too_big)

    with patch.object(export_mod, "LOG_BUNDLE_MAX_RECEIPT_BYTES", 20):
      export_artifacts(
          self.cache,
          self.out_dir,
          mode="scan",
          attempted_tasks=(
              AttemptedTask("fix-ok", "fix"),
              AttemptedTask("fix-big", "fix"),
          ),
      )
    self.assertEqual(
        (self.out_dir / "cm-logs/tasks/fix-ok/receipt.json").read_bytes(), exact
    )
    self.assertFalse(
        (self.out_dir / "cm-logs/tasks/fix-big/receipt.json").exists()
    )
    summary = _read_summary(self.out_dir)
    self.assertTrue(summary["truncated"])
    by_id = {t["task_id"]: t for t in summary["tasks"]}
    self.assertEqual(by_id["fix-big"]["receipt"]["status"], "oversized")
    self.assertEqual(by_id["fix-big"]["receipt"]["total_bytes"], 21)
    self.assertEqual(by_id["fix-big"]["receipt"]["bytes"], 0)
    self.assertIsNone(by_id["fix-big"]["receipt"]["path"])

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0012
  def test_empty_log_exported_distinct_from_missing_and_cache_errors(
      self,
  ) -> None:
    self.cache.put_bytes("tasks/fix-empty/output/runner.log", b"")
    orig_get_tail = self.cache.get_tail_bytes

    def _flaky_tail(key: str, max_bytes: int) -> tuple[bytes, int]:
      if key.startswith("tasks/fix-err/"):
        raise ArtifactCacheError("io error")
      return orig_get_tail(key, max_bytes)

    with (
        patch.object(self.cache, "get_tail_bytes", side_effect=_flaky_tail),
        self.assertLogs("repohost.export", level="WARNING"),
    ):
      export_artifacts(
          self.cache,
          self.out_dir,
          mode="scan",
          attempted_tasks=(
              AttemptedTask("fix-empty", "fix"),
              AttemptedTask("fix-missing", "fix"),
              AttemptedTask("fix-err", "fix"),
          ),
      )
    empty_path = self.out_dir / "cm-logs/tasks/fix-empty/runner.log"
    self.assertTrue(empty_path.is_file())
    self.assertEqual(empty_path.read_bytes(), b"")
    self.assertFalse(
        (self.out_dir / "cm-logs/tasks/fix-missing/runner.log").exists()
    )
    summary = _read_summary(self.out_dir)
    self.assertFalse(summary["truncated"])
    by_id = {t["task_id"]: t for t in summary["tasks"]}
    self.assertEqual(
        by_id["fix-empty"]["log"],
        {
            "path": "tasks/fix-empty/runner.log",
            "bytes": 0,
            "total_bytes": 0,
            "truncated": False,
            "status": "exported",
        },
    )
    self.assertEqual(
        by_id["fix-missing"]["log"],
        {
            "path": None,
            "bytes": 0,
            "total_bytes": None,
            "truncated": False,
            "status": "missing",
        },
    )
    self.assertEqual(by_id["fix-err"]["receipt"]["status"], "error")
    self.assertEqual(by_id["fix-err"]["log"]["status"], "error")

    # Even with max_log_bytes=0, an empty log exports while missing stays so.
    out_zero_cap = self.root / "out-zero-cap"
    with patch.object(export_mod, "LOG_BUNDLE_MAX_LOG_BYTES", 0):
      export_artifacts(
          self.cache,
          out_zero_cap,
          mode="scan",
          attempted_tasks=(
              AttemptedTask("fix-empty", "fix"),
              AttemptedTask("fix-missing", "fix"),
          ),
      )
    self.assertTrue(
        (out_zero_cap / "cm-logs/tasks/fix-empty/runner.log").is_file()
    )
    zero_cap_summary = _read_summary(out_zero_cap)
    self.assertFalse(zero_cap_summary["truncated"])

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0012
  def test_log_truncation_newline_alignment_utf8_and_tiny_cap(self) -> None:
    lines = b"".join(f"line-{i:03d}-payload\n".encode("ascii") for i in range(40))
    self.cache.put_bytes("tasks/fix-lines/output/runner.log", lines)
    # Single line of 2-byte UTF-8 characters (no newline) to force mid-char cut.
    utf8_line = ("é" * 200).encode("utf-8")
    self.cache.put_bytes("tasks/fix-utf8/output/runner.log", utf8_line)
    # Single line ending with a single trailing newline must not be dropped.
    trailing_nl = (b"x" * 200) + b"\n"
    self.cache.put_bytes("tasks/fix-nl/output/runner.log", trailing_nl)

    cap = 140
    with patch.object(export_mod, "LOG_BUNDLE_MAX_LOG_BYTES", cap):
      export_artifacts(
          self.cache,
          self.out_dir,
          mode="scan",
          attempted_tasks=(
              AttemptedTask("fix-lines", "fix"),
              AttemptedTask("fix-utf8", "fix"),
              AttemptedTask("fix-nl", "fix"),
          ),
      )
    summary = _read_summary(self.out_dir)
    self.assertTrue(summary["truncated"])
    by_id = {t["task_id"]: t for t in summary["tasks"]}

    lines_out = (self.out_dir / "cm-logs/tasks/fix-lines/runner.log").read_bytes()
    self.assertLessEqual(len(lines_out), cap)
    banner, body = lines_out.split(b"\n", 1)
    self.assertEqual(
        banner.decode("ascii"),
        f"[cm-logs] truncated: kept last {len(body)} of {len(lines)} bytes"
        " (dropped leading bytes)",
    )
    self.assertTrue(body.startswith(b"line-"))
    self.assertTrue(lines.endswith(body))
    self.assertTrue(by_id["fix-lines"]["log"]["truncated"])
    self.assertEqual(by_id["fix-lines"]["log"]["bytes"], len(lines_out))
    self.assertEqual(by_id["fix-lines"]["log"]["total_bytes"], len(lines))

    utf8_out = (self.out_dir / "cm-logs/tasks/fix-utf8/runner.log").read_bytes()
    self.assertLessEqual(len(utf8_out), cap)
    _, utf8_body = utf8_out.split(b"\n", 1)
    decoded = utf8_body.decode("utf-8")
    self.assertTrue(decoded and set(decoded) == {"é"})
    self.assertEqual(
        utf8_out,
        f"[cm-logs] truncated: kept last {len(utf8_body)} of {len(utf8_line)}"
        " bytes (dropped leading bytes)\n".encode("ascii")
        + utf8_body,
    )

    nl_out = (self.out_dir / "cm-logs/tasks/fix-nl/runner.log").read_bytes()
    self.assertLessEqual(len(nl_out), cap)
    _, nl_body = nl_out.split(b"\n", 1)
    self.assertTrue(nl_body.endswith(b"\n") and len(nl_body) > 1)

    # Cap at or below worst-case banner length omits the log.
    out_tiny = self.root / "out-tiny"
    with patch.object(export_mod, "LOG_BUNDLE_MAX_LOG_BYTES", 40):
      export_artifacts(
          self.cache,
          out_tiny,
          mode="scan",
          attempted_tasks=(AttemptedTask("fix-lines", "fix"),),
      )
    self.assertFalse(
        (out_tiny / "cm-logs/tasks/fix-lines/runner.log").exists()
    )
    tiny_summary = _read_summary(out_tiny)
    self.assertTrue(tiny_summary["truncated"])
    self.assertEqual(tiny_summary["tasks"][0]["log"]["status"], "omitted")
    self.assertEqual(tiny_summary["tasks"][0]["log"]["total_bytes"], len(lines))
    self.assertTrue(tiny_summary["tasks"][0]["log"]["truncated"])

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0012
  def test_priority_order_under_tight_max_files(self) -> None:
    self.cache.put_bytes(
        "tasks/fix-pass-b/output/receipt.json",
        _receipt_bytes(task_id="fix-pass-b"),
    )
    self.cache.put_bytes("tasks/fix-pass-b/output/runner.log", b"pass-b\n")
    self.cache.put_bytes(
        "tasks/fix-pass-a/output/receipt.json",
        _receipt_bytes(task_id="fix-pass-a"),
    )
    self.cache.put_bytes("tasks/fix-pass-a/output/runner.log", b"pass-a\n")
    self.cache.put_bytes(
        "tasks/find/output/receipt.json",
        _receipt_bytes(task_id="find", command="find-diff"),
    )
    self.cache.put_bytes("tasks/find/output/runner.log", b"find\n")
    self.cache.put_bytes(
        "tasks/fix-fail/output/receipt.json",
        _receipt_bytes(
            task_id="fix-fail", status="FAILURE", exit_code=1, error="err"
        ),
    )
    self.cache.put_bytes("tasks/fix-fail/output/runner.log", b"fail\n")
    # Missing receipt classifies as failed/missing ahead of find.
    self.cache.put_bytes("tasks/fix-miss/output/runner.log", b"miss\n")

    tasks = (
        AttemptedTask("fix-pass-b", "fix"),
        AttemptedTask("fix-pass-a", "fix"),
        AttemptedTask("find", "find-diff"),
        AttemptedTask("fix-fail", "fix"),
        AttemptedTask("fix-miss", "fix"),
    )
    # Task-priority-first ordering with max_files=8:
    # 1 summary + fix-fail (receipt+log=2) + fix-miss (log=1) +
    # find (receipt+log=2) + fix-pass-a (receipt+log=2) = 8 files total
    # (7 exported task files + summary.json). fix-pass-b receipt & log omitted.
    with patch.object(export_mod, "LOG_BUNDLE_MAX_FILES", 8):
      export_artifacts(
          self.cache,
          self.out_dir,
          mode="scan",
          attempted_tasks=tasks,
      )
    files = _bundle_files(self.out_dir)
    self.assertEqual(len(files), 8)
    rel_files = {
        p.relative_to(self.out_dir / LOG_BUNDLE_DIR).as_posix() for p in files
    }
    self.assertEqual(
        rel_files,
        {
            "summary.json",
            "tasks/fix-fail/receipt.json",
            "tasks/fix-fail/runner.log",
            "tasks/fix-miss/runner.log",
            "tasks/find/receipt.json",
            "tasks/find/runner.log",
            "tasks/fix-pass-a/receipt.json",
            "tasks/fix-pass-a/runner.log",
        },
    )
    summary = _read_summary(self.out_dir)
    self.assertTrue(summary["truncated"])
    self.assertEqual(summary["exported_files"], 7)
    task_files = _task_bundle_files(self.out_dir)
    self.assertEqual(
        summary["exported_bytes"], sum(p.stat().st_size for p in task_files)
    )
    by_id = {t["task_id"]: t for t in summary["tasks"]}
    self.assertEqual(by_id["fix-pass-b"]["receipt"]["status"], "omitted")
    self.assertEqual(by_id["fix-pass-b"]["log"]["status"], "omitted")
    self.assertIsNone(by_id["fix-pass-b"]["log"]["total_bytes"])

    # With max_files=7, fix-pass-a gets its receipt.json before its runner.log.
    out_seven = self.root / "out-seven"
    with patch.object(export_mod, "LOG_BUNDLE_MAX_FILES", 7):
      export_artifacts(
          self.cache,
          out_seven,
          mode="scan",
          attempted_tasks=tasks,
      )
    rel_seven = {
        p.relative_to(out_seven / LOG_BUNDLE_DIR).as_posix()
        for p in _bundle_files(out_seven)
    }
    self.assertIn("tasks/fix-pass-a/receipt.json", rel_seven)
    self.assertNotIn("tasks/fix-pass-a/runner.log", rel_seven)

    # max_files=1 writes only summary.json; max_files=0 writes nothing.
    out_one = self.root / "out-one"
    with patch.object(export_mod, "LOG_BUNDLE_MAX_FILES", 1):
      export_artifacts(self.cache, out_one, mode="scan", attempted_tasks=tasks)
    self.assertEqual(
        [p.name for p in _bundle_files(out_one)], ["summary.json"]
    )
    one_summary = _read_summary(out_one)
    self.assertEqual(one_summary["exported_files"], 0)
    self.assertEqual(one_summary["exported_bytes"], 0)

    out_zero = self.root / "out-zero"
    with (
        patch.object(export_mod, "LOG_BUNDLE_MAX_FILES", 0),
        self.assertLogs("repohost.export", level="WARNING"),
    ):
      export_artifacts(
          self.cache, out_zero, mode="scan", attempted_tasks=tasks
      )
    self.assertEqual(_bundle_files(out_zero), [])

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0012
  def test_hundred_file_cap_exports_failed_receipt_and_log_ahead_of_passing(
      self,
  ) -> None:
    attempted: list[AttemptedTask] = []
    for idx in range(1, 100):
      tid = f"fix-pass-{idx:03d}"
      self.cache.put_bytes(
          f"tasks/{tid}/output/receipt.json", _receipt_bytes(task_id=tid)
      )
      self.cache.put_bytes(
          f"tasks/{tid}/output/runner.log", f"pass-{idx:03d}\n".encode("ascii")
      )
      attempted.append(AttemptedTask(tid, "fix", finding_id=f"p-{idx:03d}"))

    failed_tid = "fix-zfail-999"
    self.cache.put_bytes(
        f"tasks/{failed_tid}/output/receipt.json",
        _receipt_bytes(
            task_id=failed_tid, status="FAILURE", exit_code=1, error="boom"
        ),
    )
    self.cache.put_bytes(
        f"tasks/{failed_tid}/output/runner.log", b"failed trace\n"
    )
    attempted.append(AttemptedTask(failed_tid, "fix", finding_id="fail-999"))

    export_artifacts(
        self.cache,
        self.out_dir,
        mode="scan",
        attempted_tasks=attempted,
    )
    files = _bundle_files(self.out_dir)
    self.assertEqual(len(files), LOG_BUNDLE_MAX_FILES)
    self.assertTrue(
        (self.out_dir / f"cm-logs/tasks/{failed_tid}/receipt.json").is_file()
    )
    self.assertEqual(
        (self.out_dir / f"cm-logs/tasks/{failed_tid}/runner.log").read_bytes(),
        b"failed trace\n",
    )
    # Passing tasks beyond the 100-file budget are omitted, not the failed log.
    self.assertFalse(
        (self.out_dir / "cm-logs/tasks/fix-pass-099/receipt.json").exists()
    )
    summary = _read_summary(self.out_dir)
    self.assertTrue(summary["truncated"])
    self.assertEqual(summary["exported_files"], LOG_BUNDLE_MAX_FILES - 1)
    self.assertEqual(summary["task_count"], 100)
    self.assertEqual(summary["omitted_tasks"], 0)
    by_id = {t["task_id"]: t for t in summary["tasks"]}
    self.assertEqual(by_id[failed_tid]["receipt"]["status"], "exported")
    self.assertEqual(by_id[failed_tid]["log"]["status"], "exported")
    self.assertEqual(by_id["fix-pass-099"]["receipt"]["status"], "omitted")
    self.assertEqual(by_id["fix-pass-099"]["log"]["status"], "omitted")

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0012
  def test_huge_errors_capped_upfront_in_summary_without_evicting_logs(
      self,
  ) -> None:
    huge_task_error = "T" * (600 * 1024)
    huge_run_error = "R" * (10 * 1024 * 1024)
    receipt_payload = _receipt_bytes(
        task_id="fix-fail",
        status="FAILURE",
        exit_code=1,
        error=huge_task_error,
    )
    self.cache.put_bytes("tasks/fix-fail/output/receipt.json", receipt_payload)
    self.cache.put_bytes(
        "tasks/fix-fail/output/runner.log", b"keep this failure log\n"
    )

    export_artifacts(
        self.cache,
        self.out_dir,
        mode="scan",
        attempted_tasks=(
            AttemptedTask("fix-fail", "fix", finding_id="finding-001"),
        ),
        run_status="ERROR",
        run_error=huge_run_error,
    )
    summary_path = self.out_dir / LOG_BUNDLE_DIR / LOG_BUNDLE_SUMMARY_FILE
    self.assertLessEqual(
        summary_path.stat().st_size, LOG_BUNDLE_MAX_SUMMARY_BYTES
    )
    # Exported runner.log and verbatim receipt.json remain on disk.
    self.assertEqual(
        (self.out_dir / "cm-logs/tasks/fix-fail/runner.log").read_bytes(),
        b"keep this failure log\n",
    )
    self.assertEqual(
        (self.out_dir / "cm-logs/tasks/fix-fail/receipt.json").read_bytes(),
        receipt_payload,
    )
    summary = _read_summary(self.out_dir)
    self.assertTrue(summary["truncated"])
    self.assertEqual(summary["task_count"], 1)
    self.assertEqual(summary["omitted_tasks"], 0)
    self.assertTrue(summary["error"].endswith("... [truncated]"))
    self.assertEqual(len(summary["error"]), LOG_BUNDLE_MAX_ERROR_CHARS)
    self.assertTrue(summary["tasks"][0]["error"].endswith("... [truncated]"))
    self.assertEqual(
        len(summary["tasks"][0]["error"]), LOG_BUNDLE_MAX_ERROR_CHARS
    )
    task_files = _task_bundle_files(self.out_dir)
    self.assertEqual(summary["exported_files"], len(task_files))
    self.assertEqual(
        summary["exported_bytes"], sum(p.stat().st_size for p in task_files)
    )

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0012
  def test_tight_summary_cap_keeps_failed_tasks_first_and_tracks_omitted(
      self,
  ) -> None:
    attempted: list[AttemptedTask] = [AttemptedTask("find", "find-diff")]
    self.cache.put_bytes(
        "tasks/find/output/receipt.json",
        _receipt_bytes(task_id="find", command="find-diff"),
    )
    self.cache.put_bytes("tasks/find/output/runner.log", b"find-log\n")

    for fail_id in ("fix-fail-a", "fix-fail-b"):
      self.cache.put_bytes(
          f"tasks/{fail_id}/output/receipt.json",
          _receipt_bytes(
              task_id=fail_id, status="FAILURE", exit_code=1, error="err"
          ),
      )
      self.cache.put_bytes(
          f"tasks/{fail_id}/output/runner.log", f"{fail_id}-log\n".encode("ascii")
      )
      attempted.append(AttemptedTask(fail_id, "fix"))

    # Missing receipt classifies as failed/missing ahead of find.
    self.cache.put_bytes("tasks/fix-miss/output/runner.log", b"miss-log\n")
    attempted.append(AttemptedTask("fix-miss", "fix"))

    for idx in range(1, 9):
      tid = f"fix-pass-{idx:02d}"
      self.cache.put_bytes(
          f"tasks/{tid}/output/receipt.json", _receipt_bytes(task_id=tid)
      )
      self.cache.put_bytes(
          f"tasks/{tid}/output/runner.log", f"p{idx}\n".encode("ascii")
      )
      attempted.append(AttemptedTask(tid, "fix"))

    summary_cap = 2600
    with (
        patch.object(export_mod, "LOG_BUNDLE_MAX_SUMMARY_BYTES", summary_cap),
        patch.object(export_mod, "LOG_BUNDLE_MAX_TOTAL_BYTES", 50_000),
    ):
      export_artifacts(
          self.cache,
          self.out_dir,
          mode="scan",
          attempted_tasks=attempted,
          run_status="ERROR",
          run_error="One or more tasks failed",
      )
    summary_path = self.out_dir / LOG_BUNDLE_DIR / LOG_BUNDLE_SUMMARY_FILE
    self.assertLessEqual(summary_path.stat().st_size, summary_cap)
    summary = _read_summary(self.out_dir)
    self.assertTrue(summary["truncated"])
    self.assertEqual(summary["task_count"], 12)
    self.assertGreater(summary["omitted_tasks"], 0)
    self.assertEqual(
        len(summary["tasks"]) + summary["omitted_tasks"],
        summary["task_count"],
    )
    kept_ids = [t["task_id"] for t in summary["tasks"]]
    self.assertGreaterEqual(len(kept_ids), 3)
    self.assertEqual(kept_ids[:3], ["fix-fail-a", "fix-fail-b", "fix-miss"])
    # Exported runner logs remain on disk untouched.
    self.assertEqual(
        (self.out_dir / "cm-logs/tasks/fix-fail-a/runner.log").read_bytes(),
        b"fix-fail-a-log\n",
    )
    task_files = _task_bundle_files(self.out_dir)
    self.assertEqual(summary["exported_files"], len(task_files))
    self.assertEqual(
        summary["exported_bytes"], sum(p.stat().st_size for p in task_files)
    )
    self.assertLessEqual(
        sum(p.stat().st_size for p in _bundle_files(self.out_dir)), 50_000
    )

    # Tight summary/total caps skip summary.json without evicting exported
    # files, while never exceeding max_total_bytes.
    out_too_small = self.root / "out-too-small"
    with (
        patch.object(export_mod, "LOG_BUNDLE_MAX_SUMMARY_BYTES", 30),
        patch.object(export_mod, "LOG_BUNDLE_MAX_TOTAL_BYTES", 50),
        self.assertLogs("repohost.export", level="WARNING"),
    ):
      export_artifacts(
          self.cache,
          out_too_small,
          mode="scan",
          attempted_tasks=(AttemptedTask("fix-fail-a", "fix"),),
      )
    self.assertFalse(
        (out_too_small / LOG_BUNDLE_DIR / LOG_BUNDLE_SUMMARY_FILE).exists()
    )
    self.assertEqual(
        (out_too_small / "cm-logs/tasks/fix-fail-a/runner.log").read_bytes(),
        b"fix-fail-a-log\n",
    )
    self.assertLessEqual(
        sum(p.stat().st_size for p in _bundle_files(out_too_small)), 50
    )

    out_tiny_budget = self.root / "out-tiny-budget"
    with (
        patch.object(export_mod, "LOG_BUNDLE_MAX_TOTAL_BYTES", 10),
        self.assertLogs("repohost.export", level="WARNING"),
    ):
      export_artifacts(
          self.cache,
          out_tiny_budget,
          mode="scan",
          attempted_tasks=(AttemptedTask("fix-fail-a", "fix"),),
      )
    self.assertEqual(_bundle_files(out_tiny_budget), [])

    # Large scan hitting the real 1 MiB production summary cap trims excess
    # lower-priority tasks in a single pass while keeping failed tasks first.
    out_huge_scan = self.root / "out-huge-scan"
    huge_attempted: list[AttemptedTask] = []
    for fail_id in ("fix-zfail-1", "fix-zfail-2"):
      self.cache.put_bytes(
          f"tasks/{fail_id}/output/receipt.json",
          _receipt_bytes(
              task_id=fail_id,
              status="FAILURE",
              exit_code=1,
              error="E" * 5000,
          ),
      )
      huge_attempted.append(AttemptedTask(fail_id, "fix"))
    for idx in range(1, 300):
      tid = f"fix-bigpass-{idx:04d}"
      self.cache.put_bytes(
          f"tasks/{tid}/output/receipt.json",
          _receipt_bytes(task_id=tid, error="P" * 5000),
      )
      huge_attempted.append(AttemptedTask(tid, "fix"))
    export_artifacts(
        self.cache,
        out_huge_scan,
        mode="scan",
        attempted_tasks=huge_attempted,
    )
    huge_summary_path = (
        out_huge_scan / LOG_BUNDLE_DIR / LOG_BUNDLE_SUMMARY_FILE
    )
    self.assertLessEqual(
        huge_summary_path.stat().st_size, LOG_BUNDLE_MAX_SUMMARY_BYTES
    )
    huge_summary = _read_summary(out_huge_scan)
    self.assertTrue(huge_summary["truncated"])
    self.assertEqual(huge_summary["task_count"], 301)
    self.assertGreater(huge_summary["omitted_tasks"], 0)
    self.assertEqual(
        len(huge_summary["tasks"]) + huge_summary["omitted_tasks"], 301
    )
    self.assertEqual(
        [t["task_id"] for t in huge_summary["tasks"][:2]],
        ["fix-zfail-1", "fix-zfail-2"],
    )

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0012
  def test_symlinks_and_file_blockers_refused_without_raising(self) -> None:
    self.cache.put_bytes(
        "tasks/verify-f1/output/f1.sarif", b'{"verified":true}'
    )
    self.cache.put_bytes("tasks/verify-f1/output/runner.log", b"log\n")
    outside = self.root / "outside"
    outside.mkdir()
    verify_task = (
        AttemptedTask(
            "verify-f1", "verify", finding_id="f1", fingerprint="f1"
        ),
    )

    # Symlinked out_dir.
    sym_out = self.root / "sym-out"
    sym_out.symlink_to(outside)
    with self.assertLogs("repohost.export", level="WARNING"):
      export_artifacts(
          self.cache,
          sym_out,
          mode="verify",
          attempted_tasks=verify_task,
      )
    self.assertEqual(list(outside.iterdir()), [])

    # Regular-file out_dir.
    file_out = self.root / "file-out"
    file_out.write_text("blocker", encoding="utf-8")
    with self.assertLogs("repohost.export", level="WARNING"):
      export_artifacts(
          self.cache,
          file_out,
          mode="scan",
          attempted_tasks=(AttemptedTask("find", "find-diff"),),
      )

    # Symlinked cm-logs directory (and dangling symlink) still exports verify.
    for target, name in (
        (outside, "sym-logs-dir"),
        (self.root / "does-not-exist", "dangling-logs"),
    ):
      out = self.root / name
      out.mkdir()
      (out / LOG_BUNDLE_DIR).symlink_to(target)
      with self.assertLogs("repohost.export", level="WARNING"):
        export_artifacts(
            self.cache,
            out,
            mode="verify",
            attempted_tasks=verify_task,
        )
      self.assertEqual(
          (out / "verified/finding-f1.sarif").read_bytes(),
          b'{"verified":true}',
      )
      self.assertEqual(list(outside.iterdir()), [])

    # Regular-file cm-logs leaves file intact and still exports verify SARIF.
    out_file_logs = self.root / "file-logs"
    out_file_logs.mkdir()
    (out_file_logs / LOG_BUNDLE_DIR).write_bytes(b"repo-file")
    with self.assertLogs("repohost.export", level="WARNING"):
      export_artifacts(
          self.cache,
          out_file_logs,
          mode="verify",
          attempted_tasks=verify_task,
      )
    self.assertEqual(
        (out_file_logs / LOG_BUNDLE_DIR).read_bytes(), b"repo-file"
    )
    self.assertEqual(
        (out_file_logs / "verified/finding-f1.sarif").read_bytes(),
        b'{"verified":true}',
    )

    # Symlinked cm-logs/summary.json does not write outside.
    out_sym_summary = self.root / "sym-summary"
    (out_sym_summary / LOG_BUNDLE_DIR).mkdir(parents=True)
    escape_target = outside / "pwned.json"
    (out_sym_summary / LOG_BUNDLE_DIR / LOG_BUNDLE_SUMMARY_FILE).symlink_to(
        escape_target
    )
    with self.assertLogs("repohost.export", level="WARNING"):
      export_artifacts(
          self.cache, out_sym_summary, mode="scan", attempted_tasks=()
      )
    self.assertFalse(escape_target.exists())


if __name__ == "__main__":
  unittest.main()
