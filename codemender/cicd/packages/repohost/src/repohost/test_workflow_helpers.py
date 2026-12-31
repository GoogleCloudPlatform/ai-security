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

"""Shared test fixtures, builders, and doubles for workflow unit tests.

Named ``test_*.py`` so setuptools ``exclude-package-data`` excludes it from
built wheels while intentionally defining no ``test_*`` functions or ``Test*``
classes so pytest collects zero tests from this module.
"""

from collections.abc import Iterator, Mapping, Sequence
import datetime
from pathlib import Path
import re
import subprocess
import tempfile
from typing import Any, Optional
import unittest
from unittest.mock import MagicMock, patch

from launcher.base import FindOutcome, FixOutcome, Launcher, VerifyOutcome
from launcher.cache import ArtifactCache, ExecutionReceipt, ScanMetadata
from repohost.formatting import STICKY_SUMMARY_MARKER
from repohost.models import ChangeContext, Comment
from repohost.testing import InMemoryRepoHost
from repohost.workflow import WorkflowConfig

VALID_BASE_SHA = "a" * 40
VALID_HEAD_SHA = "b" * 40

SARIF_SCHEMA = (
    "https://raw.githubusercontent.com/oasis-tcs/sarif-spec/main/"
    "sarif-2.1/schema/sarif-schema-2.1.0.json"
)

SARIF_CLEAN: dict[str, Any] = {
    "$schema": SARIF_SCHEMA,
    "version": "2.1.0",
    "runs": [{"tool": {"driver": {"name": "CodeMender"}}, "results": []}],
}


def make_sarif(
    entries: Sequence[Mapping[str, Any]],
    *,
    include_rules: bool = False,
) -> dict[str, Any]:
  """Builds a SARIF 2.1.0 dict from simplified finding specifications."""
  results: list[dict[str, Any]] = []
  rule_ids: list[str] = []
  for item in entries:
    rule_id = item.get("rule_id", "CWE-78")
    if rule_id not in rule_ids:
      rule_ids.append(rule_id)
    start_line = item.get("line", 10)
    region: dict[str, int] = {"startLine": start_line}
    end_line = item.get("end_line", start_line)
    if end_line is not None:
      region["endLine"] = end_line
    fingerprint = item.get("fingerprint") or item["finding_id"]
    entry: dict[str, Any] = {
        "ruleId": rule_id,
        "level": item.get("level", "error"),
        "message": {"text": item.get("message", "Security finding")},
        "locations": [{
            "physicalLocation": {
                "artifactLocation": {"uri": item["path"]},
                "region": region,
            }
        }],
        "partialFingerprints": {"primaryLocationLineHash": fingerprint},
    }
    if "finding_id" in item:
      props: dict[str, Any] = {"finding_id": item["finding_id"]}
      if "status" in item:
        props["status"] = item["status"]
      entry["properties"] = props
    results.append(entry)
  driver: dict[str, Any] = {"name": "CodeMender"}
  if include_rules:
    driver["rules"] = [{"id": rid} for rid in rule_ids]
  return {
      "$schema": SARIF_SCHEMA,
      "version": "2.1.0",
      "runs": [{"tool": {"driver": driver}, "results": results}],
  }


def single_finding_sarif(
    finding_id: str,
    uri: str = "src/archive/unpack.py",
    *,
    rule_id: str = "CWE-78",
    level: str = "error",
    message: str = "Security finding",
    start_line: int = 1,
    end_line: Optional[int] = None,
    include_rules: bool = False,
) -> dict[str, Any]:
  """Constructs a single-result SARIF 2.1.0 dictionary."""
  return make_sarif(
      [{
          "finding_id": finding_id, "fingerprint": finding_id, "path": uri,
          "rule_id": rule_id, "level": level, "message": message,
          "line": start_line, "end_line": end_line,
      }],
      include_rules=include_rules,
  )


SARIF_WITH_FINDINGS: dict[str, Any] = make_sarif([
    {
        "finding_id": "finding-001", "path": "src/archive/unpack.py",
        "line": 18, "end_line": 19, "rule_id": "CWE-78", "level": "error",
        "message": "OS Command Injection in unpack.py", "status": "OPEN",
    },
    {
        "finding_id": "finding-002", "path": "src/db/query.py",
        "line": 42, "end_line": 43, "rule_id": "CWE-89", "level": "warning",
        "message": "SQL Injection in query.py", "status": "OPEN",
    },
])


def make_change_context(
    *,
    repo_id: str = "org/repo",
    change_id: str = "123",
    base_sha: str = VALID_BASE_SHA,
    head_sha: str = VALID_HEAD_SHA,
    base_ref: str = "main",
    head_ref: str = "feature",
) -> ChangeContext:
  """Constructs a ChangeContext with valid default SHAs."""
  return ChangeContext(
      repo_id=repo_id, change_id=change_id, base_sha=base_sha,
      head_sha=head_sha, base_ref=base_ref, head_ref=head_ref,
  )


def make_receipt(
    status: str = "SUCCESS",
    exit_code: int = 0,
    error: Optional[str] = None,
    *,
    command: str = "fix",
    task_id: str = "task-1",
    error_code: str | None = None,
) -> ExecutionReceipt:
  """Constructs a validated ExecutionReceipt for workflow unit tests."""
  resolved_error: Optional[str] = None
  if exit_code != 0:
    resolved_error = error or (
        None if exit_code == 3 else f"Worker exited with code {exit_code}"
    )
  return ExecutionReceipt(
      status=status, exit_code=exit_code, command=command, task_id=task_id,
      started_at="2026-11-18T12:00:00Z", completed_at="2026-11-18T12:00:01Z",
      duration_seconds=1.0, error=resolved_error, error_code=error_code,
  )


def make_scan_meta(
    finding_ids: Sequence[str] = (),
    fingerprints: Optional[Mapping[str, str]] = None,
) -> ScanMetadata:
  """Constructs a validated ScanMetadata instance."""
  return ScanMetadata(
      base_ref=VALID_BASE_SHA, head_sha=VALID_HEAD_SHA,
      finding_ids=tuple(finding_ids), fingerprints=dict(fingerprints or {}),
  )


def make_find_outcome(
    sarif_report: Any = SARIF_CLEAN,
    finding_ids: Sequence[str] = (),
    fingerprints: Optional[Mapping[str, str]] = None,
    receipt: Optional[ExecutionReceipt] = None,
) -> FindOutcome:
  """Constructs a FindOutcome with validated metadata and receipt."""
  fids = tuple(finding_ids)
  return FindOutcome(
      scan_meta=make_scan_meta(finding_ids=fids, fingerprints=fingerprints),
      finding_ids=fids,
      sarif_report=sarif_report,
      receipt=receipt or make_receipt(command="find-diff", task_id="find"),
  )


def make_fix_outcome(
    finding_id: str,
    diff: str = "",
    *,
    receipt: Optional[ExecutionReceipt] = None,
    error: str = "",
) -> FixOutcome:
  """Constructs a FixOutcome with a default successful receipt."""
  return FixOutcome(
      finding_id=finding_id,
      diff=diff,
      receipt=receipt or make_receipt(task_id=f"fix-{finding_id}"),
      error=error,
  )


def make_verify_outcome(
    finding_id: str = "finding_001",
    status: str = "DISMISSED",
    *,
    dismiss_reason: str = "",
    receipt_status: str = "SUCCESS",
    error: str = "",
) -> VerifyOutcome:
  """Constructs a VerifyOutcome backed by a validated ExecutionReceipt."""
  return VerifyOutcome(
      finding_id=finding_id,
      status=status,
      verified_sarif={},
      receipt=make_receipt(
          status=receipt_status,
          exit_code=0 if receipt_status == "SUCCESS" else 1,
          error=error or None,
          command="verify",
          task_id="verify-task",
      ),
      dismiss_reason=dismiss_reason,
      error=error,
  )


def make_comment(
    comment_id: str = "c1",
    *,
    finding_id: Optional[str] = None,
    kind: str = "comment",
    body: str = "",
    is_bot_comment: bool = True,
    outdated: bool = False,
    created_at: datetime.datetime | None = None,
    updated_at: datetime.datetime | None = None,
) -> Comment:
  """Constructs a Comment with a deterministic in-memory URL."""
  return Comment(
      comment_id=comment_id, url=f"https://inmemory.repo/{comment_id}",
      finding_id=finding_id, kind=kind, body=body,
      is_bot_comment=is_bot_comment, outdated=outdated,
      created_at=created_at, updated_at=updated_at,
  )


def make_sticky_summary_comment(
    finding_id: str,
    *,
    location: str,
    rule_id: str = "CWE-78",
    title: str = "Finding",
    status: str = "Pending",
    comment_id: str = "c_sum",
    is_bot_comment: bool = True,
) -> Comment:
  """Builds a 5-column sticky summary Comment for verify fallback tests."""
  body = (
      f"{STICKY_SUMMARY_MARKER}\n"
      "| Finding ID | Rule | Location | Title | Status |\n"
      "| :--- | :--- | :--- | :--- | :--- |\n"
      f"| {finding_id} | {rule_id} | {location} | {title} | {status} |\n"
  )
  return make_comment(
      comment_id,
      kind="summary",
      body=body,
      is_bot_comment=is_bot_comment,
  )


def single_hunk_diff(
    path: str = "src/app.py",
    old_start: int = 10,
    old_lines: Sequence[str] = ("bad()",),
    new_lines: Sequence[str] = ("safe()",),
    *,
    include_git_header: bool = True,
) -> str:
  """Constructs a single-hunk unified diff string."""
  lines = [f"diff --git a/{path} b/{path}"] if include_git_header else []
  lines.extend([
      f"--- a/{path}",
      f"+++ b/{path}",
      f"@@ -{old_start},{len(old_lines)} +{old_start},{len(new_lines)} @@",
      *[f"-{line}" for line in old_lines],
      *[f"+{line}" for line in new_lines],
  ])
  return "\n".join(lines) + "\n"


def completed_git_head(
    sha: str = VALID_HEAD_SHA,
) -> subprocess.CompletedProcess[str]:
  """Builds a successful ``git rev-parse HEAD`` CompletedProcess."""
  return subprocess.CompletedProcess(
      args=[
          "git", "-c", "core.fsmonitor=false", "rev-parse", "--verify", "HEAD"
      ],
      returncode=0,
      stdout=f"{sha}\n",
      stderr="",
  )


def summary_cell(summary: Optional[str], finding_id: str) -> str:
  """Extracts the Fix Status column for finding_id from rendered summary."""
  if not summary:
    raise AssertionError("Expected a non-empty rendered sticky summary")
  for line in summary.splitlines():
    stripped = line.strip()
    if not (stripped.startswith("|") and stripped.endswith("|")):
      continue
    cells = [cell.strip() for cell in re.split(r"(?<!\\)\|", stripped[1:-1])]
    if cells and cells[0] == finding_id:
      return cells[-1]
  raise AssertionError(
      f"Finding {finding_id!r} not found in summary:\n{summary}"
  )


def utc_minutes_ago(minutes: int) -> datetime.datetime:
  """Returns a timezone-aware UTC datetime ``minutes`` in the past."""
  return datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(
      minutes=minutes
  )


def iso_minutes_ago(minutes: int) -> str:
  """Returns a UTC ISO-8601 ``Z`` timestamp ``minutes`` in the past."""
  return utc_minutes_ago(minutes).isoformat().replace("+00:00", "Z")


class RecordingLauncher(Launcher):
  """Concrete Launcher double exposing a real ArtifactCache."""

  def __init__(
      self,
      cache: Optional[ArtifactCache] = None,
      outcomes: Optional[Sequence[VerifyOutcome]] = None,
      verify_error: Optional[BaseException] = None,
  ) -> None:
    super().__init__(cache=cache)
    self.outcomes = list(outcomes or [])
    self.verify_error = verify_error
    self.verify_calls: list[dict[str, Any]] = []
    self.stop_called = False

  def _dispatch_worker(
      self, task_id: str, timeout_seconds: Optional[int] = None
  ) -> int:
    del task_id, timeout_seconds
    return 0

  def verify(
      self,
      repo_dir: Path | str,
      finding_ids: Optional[Sequence[str]] = None,
      shard: Optional[tuple[int, int]] = None,
      max_workers: int = 4,
      timeout_seconds: Optional[int] = None,
  ) -> Iterator[VerifyOutcome]:
    self.verify_calls.append({
        "repo_dir": Path(repo_dir),
        "finding_ids": list(finding_ids) if finding_ids is not None else None,
        "shard": shard,
        "max_workers": max_workers,
        "timeout_seconds": timeout_seconds,
    })
    if self.verify_error is not None:
      raise self.verify_error
    return iter(self.outcomes)

  def stop(self) -> None:
    self.stop_called = True


class WorkflowCaseBase(unittest.TestCase):
  """Shared workspace, ChangeContext, host, launcher, and git patch base."""

  change_id: str = "123"
  patch_git_head: bool = True

  def setUp(self) -> None:
    self.temp_dir = tempfile.TemporaryDirectory()
    self.workspace = Path(self.temp_dir.name)
    (self.workspace / "src" / "archive").mkdir(parents=True, exist_ok=True)
    (self.workspace / "src" / "archive" / "unpack.py").write_text(
        "import os\nos.system('tar -xzf archive.tar.gz')\n"
    )
    (self.workspace / "src" / "db").mkdir(parents=True, exist_ok=True)
    (self.workspace / "src" / "db" / "query.py").write_text(
        "def query(db, sql):\n  return db.execute(sql)\n"
    )
    (self.workspace / "src" / "app.py").write_text("bad()\n" * 20)
    (self.workspace / "src" / "db.py").write_text("query()\n" * 20)

    self.change_ctx = make_change_context(change_id=self.change_id)
    self.host = InMemoryRepoHost(change_context=self.change_ctx)
    self.launcher = MagicMock(spec=Launcher)
    self.config = WorkflowConfig(workspace_dir=self.workspace)
    if self.patch_git_head:
      git_patcher = patch(
          "repohost.workflow._get_workspace_head",
          return_value=VALID_HEAD_SHA,
      )
      git_patcher.start()
      self.addCleanup(git_patcher.stop)

  def tearDown(self) -> None:
    self.temp_dir.cleanup()
