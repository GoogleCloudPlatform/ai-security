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

# Governing: docs/openspec/specs/tech/components/gitlab/spec.md#req-0001
# Governing: docs/openspec/specs/tech/components/gitlab/spec.md#req-0002
# Governing: docs/openspec/specs/tech/components/gitlab/spec.md#req-0003
# Governing: docs/openspec/specs/tech/components/gitlab/spec.md#req-0004
# Governing: docs/openspec/specs/tech/components/gitlab/spec.md#req-0006
# Governing: docs/openspec/specs/tech/components/gitlab/spec.md#req-0007
# Governing: docs/openspec/specs/tech/components/gitlab/spec.md#req-0008
# Governing: docs/openspec/specs/tech/components/gitlab/spec.md#req-0009
# Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0012
# Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0013
"""Behavioral tests for cm-gitlab workflow orchestration and Cloud Run CLI."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping, Sequence
import dataclasses
import io
import json
import os
from pathlib import Path
import signal
import tempfile
import types
from typing import Any
import unittest
from unittest import mock

from artifactstore import testing as artifactstore_testing
from codemender.cm import Finding
from launcher import base as launcher_base
from launcher import cache as launcher_cache
from launcher.cloudrun import client as cloudrun_client
from repohost import export as repohost_export
from repohost import formatting
from repohost import models
from repohost import test_workflow_helpers as helpers
from repohost import testing as repohost_testing
from repohost import workflow
from repohost.gitlab import gitlab_workflow
from repohost.gitlab import repo_host as gitlab_repo_host
from repohost.gitlab import runner
from repohost.gitlab import test_gitlab_helpers as gitlab_helpers
import requests

_FINDING_SARIF = helpers.single_finding_sarif(
    "fp0011223344", "app.py", rule_id="CWE-95"
)


def _make_config(**env_overrides: str) -> runner.GitLabRunnerConfig:
  """Creates a validated `GitLabRunnerConfig` from baseline CI variables."""
  return runner.GitLabRunnerConfig.from_env(
      gitlab_helpers.valid_env(**env_overrides)
  )


def _make_host(
    *,
    base_sha: str = helpers.VALID_BASE_SHA,
    head_sha: str = helpers.VALID_HEAD_SHA,
) -> repohost_testing.InMemoryRepoHost:
  """Builds an in-memory RepoHost with valid non-fork GitLab MR context."""
  return repohost_testing.InMemoryRepoHost(
      change_context=models.ChangeContext(
          repo_id="group/project",
          change_id="19",
          base_sha=base_sha,
          head_sha=head_sha,
          base_ref="main",
          head_ref="feat/mr",
          is_fork=False,
      )
  )


def _make_json_response(
    payload: Any, *, status_code: int = 200
) -> requests.Response:
  """Builds a real `requests.Response` containing JSON bytes."""
  response = requests.Response()
  response.status_code = status_code
  response._content = json.dumps(payload).encode("utf-8")
  response._content_consumed = True
  response.raw = io.BytesIO(response._content)
  return response


def _make_gitlab_note(
    note_id: int,
    body: str,
    *,
    author_id: int = 701,
    username: str = "cm-bot",
) -> dict[str, Any]:
  """Builds a GitLab MR note dict for fake session tests."""
  return {
      "id": note_id,
      "system": False,
      "author": {"id": author_id, "username": username},
      "body": body,
  }


def _stage_worker_outputs(
    cache: launcher_cache.ArtifactCache,
    *,
    sarif_payload: dict[str, Any] | None = None,
    sarif_bytes: bytes | None = None,
    report_markdown: bytes = b"# Raw Report\n",
    write_sarif: bool = True,
    fail_receipt: bool = False,
    runner_log: bytes | None = None,
) -> int:
  """Stages worker output artifacts and receipt into `cache`, returning exit."""
  cache.put_bytes("tasks/find/output/report.md", report_markdown)
  if runner_log is not None:
    cache.put_bytes("tasks/find/output/runner.log", runner_log)
  if write_sarif:
    raw_sarif = (
        sarif_bytes
        if sarif_bytes is not None
        else json.dumps(
            sarif_payload if sarif_payload is not None else helpers.SARIF_CLEAN
        ).encode("utf-8")
    )
    cache.put_bytes("tasks/find/output/report.sarif", raw_sarif)
  receipt = helpers.make_receipt(
      status="FAILURE" if fail_receipt else "SUCCESS",
      exit_code=1 if fail_receipt else 0,
      error="worker failed" if fail_receipt else None,
      command="find-diff",
      task_id="find",
  )
  cache.put_receipt("find", receipt)
  return 1 if fail_receipt else 0


class _StubWorkerLauncher(launcher_base.Launcher):
  """Minimal Launcher stub that lets real `Launcher.find()` run end to end."""

  def __init__(
      self,
      cache: launcher_cache.LocalArtifactCache,
      *,
      sarif_payload: dict[str, Any] | None = None,
      sarif_bytes: bytes | None = None,
      report_markdown: bytes = b"# Raw Report\n",
      write_sarif: bool = True,
      fail_receipt: bool = False,
      runner_log: bytes | None = None,
      dispatch_error: BaseException | None = None,
      on_dispatch: Callable[[], None] | None = None,
      fix_outcomes: Sequence[launcher_base.FixOutcome] | None = None,
      fix_diffs: Mapping[str, bytes] | None = None,
  ) -> None:
    super().__init__(cache=cache)
    self._sarif_payload = sarif_payload
    self._sarif_bytes = sarif_bytes
    self._report_markdown = report_markdown
    self._write_sarif = write_sarif
    self._fail_receipt = fail_receipt
    self._runner_log = runner_log
    self._dispatch_error = dispatch_error
    self._on_dispatch = on_dispatch
    self._fix_outcomes = (
        tuple(fix_outcomes) if fix_outcomes is not None else None
    )
    self._fix_diffs = dict(fix_diffs) if fix_diffs is not None else {}
    self.fix_calls: list[tuple[tuple[str, ...], int]] = []

  def _dispatch_worker(
      self, task_id: str, timeout_seconds: int | None = None
  ) -> int:
    del task_id, timeout_seconds
    assert self.cache is not None
    if self._on_dispatch is not None:
      self._on_dispatch()
    if self._dispatch_error is not None:
      raise self._dispatch_error
    return _stage_worker_outputs(
        self.cache,
        sarif_payload=self._sarif_payload,
        sarif_bytes=self._sarif_bytes,
        report_markdown=self._report_markdown,
        write_sarif=self._write_sarif,
        fail_receipt=self._fail_receipt,
        runner_log=self._runner_log,
    )

  def fix(
      self,
      finding_ids: Sequence[str] | None = None,
      shard: tuple[int, int] | None = None,
      max_workers: int = 4,
      timeout_seconds: int | None = None,
  ) -> Iterator[launcher_base.FixOutcome]:
    del shard, timeout_seconds
    assert self.cache is not None
    requested_ids = tuple(finding_ids or ())
    self.fix_calls.append((requested_ids, max_workers))
    for finding_id, diff_payload in self._fix_diffs.items():
      self.cache.put_bytes(
          f"tasks/fix-{finding_id}/output/{finding_id}.diff", diff_payload
      )
    if self._fix_outcomes is not None:
      yield from self._fix_outcomes
      return
    for finding_id in requested_ids:
      patch = helpers.single_hunk_diff(
          "app.py",
          1,
          old_lines=("x = 2",),
          new_lines=("x = 3",),
      )
      self.cache.put_bytes(
          f"tasks/fix-{finding_id}/output/{finding_id}.diff",
          patch.encode(),
      )
      yield helpers.make_fix_outcome(finding_id, patch)


class _GcsUriLocalCache(launcher_cache.LocalArtifactCache):
  """LocalArtifactCache exposing a `gs://` URI for real CloudRunLauncher."""

  def __init__(self, root: Path, gs_uri: str) -> None:
    super().__init__(root)
    self._gs_uri = gs_uri

  @property
  def uri(self) -> str:
    return self._gs_uri


def _load_log_bundle(
    test_case: unittest.TestCase,
    repo_dir: Path,
    *,
    expected_mode: str = "scan",
    expected_status: str,
    expected_task_ids: Sequence[str],
) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
  """Reads `cm-logs/summary.json` and verifies core REQ-0012 metadata."""
  summary_path = (
      repo_dir
      / repohost_export.LOG_BUNDLE_DIR
      / repohost_export.LOG_BUNDLE_SUMMARY_FILE
  )
  test_case.assertTrue(summary_path.is_file())
  summary = json.loads(summary_path.read_text("utf-8"))
  test_case.assertEqual(summary["schema_version"], 1)
  test_case.assertEqual(summary["mode"], expected_mode)
  test_case.assertEqual(summary["status"], expected_status)
  test_case.assertFalse(summary["truncated"])
  test_case.assertEqual(
      [task["task_id"] for task in summary["tasks"]],
      list(expected_task_ids),
  )
  return summary, {task["task_id"]: task for task in summary["tasks"]}


class TestGitLabFindWorkflow(gitlab_helpers.IsolatedEnvironTestCase):
  """Behavioral tests for `gitlab_workflow.run_find` over real Launcher.find."""

  def _temp_root(self) -> Path:
    return Path(self.enterContext(tempfile.TemporaryDirectory()))

  def _make_repo_and_cache(
      self, root: Path, suffix: str = ""
  ) -> tuple[
      Path,
      str,
      str,
      launcher_cache.LocalArtifactCache,
  ]:
    case_root = root / f"case{suffix}"
    case_root.mkdir(parents=True, exist_ok=True)
    repo_dir, base_sha, head_sha, _ = gitlab_helpers.create_merged_results_repo(
        case_root
    )
    gitlab_helpers.run_git(repo_dir, "checkout", "--detach", head_sha)
    scan_cache = launcher_cache.LocalArtifactCache(case_root / "scan_cache")
    return repo_dir, base_sha, head_sha, scan_cache

  def test_clean_scan_posts_gitlab_summary_and_exports_artifacts(
      self,
  ) -> None:
    repo_dir, base_sha, head_sha, scan_cache = self._make_repo_and_cache(
        self._temp_root()
    )
    posted_urls: list[str] = []
    posted_bodies: list[str] = []

    fake_session = mock.MagicMock(spec=requests.Session)
    fake_session.get.side_effect = [
        _make_json_response({"id": 701, "username": "codemender-bot"}),
        _make_json_response([]),
    ]

    def _handle_post(url: str, **kwargs: Any) -> requests.Response:
      posted_urls.append(url)
      posted_bodies.append(kwargs["json"]["body"])
      return _make_json_response({"id": 9001}, status_code=201)

    fake_session.post.side_effect = _handle_post
    host = gitlab_repo_host.GitLabRepoHost(
        token=gitlab_helpers.SAMPLE_GITLAB_TOKEN,
        env={
            "CI_API_V4_URL": "https://gitlab.example.com/api/v4",
            "CI_PROJECT_ID": "4242",
            "CI_PROJECT_PATH": "group/project",
            "CI_MERGE_REQUEST_PROJECT_ID": "4242",
            "CI_MERGE_REQUEST_SOURCE_PROJECT_ID": "4242",
            "CI_MERGE_REQUEST_IID": "19",
            "CI_MERGE_REQUEST_DIFF_BASE_SHA": base_sha,
            "CI_MERGE_REQUEST_SOURCE_BRANCH_SHA": head_sha,
            "CI_JOB_TOKEN": gitlab_helpers.SAMPLE_JOB_TOKEN,
        },
        session=fake_session,
    )

    exit_code = gitlab_workflow.run_find(
        _make_config(),
        host=host,
        launcher=_StubWorkerLauncher(scan_cache, runner_log=b"find ok\n"),
        workspace_dir=repo_dir,
    )

    self.assertEqual(exit_code, 0)
    # Real Launcher.find() archived the repo and wrote manifest + scan metadata.
    self.assertEqual(scan_cache.get_manifest("find").command, "find-diff")
    self.assertEqual(scan_cache.get_scan_meta().head_sha, head_sha)
    self.assertEqual(
        posted_urls,
        [
            "https://gitlab.example.com/api/v4/projects/group%2Fproject/"
            "merge_requests/19/notes"
        ],
    )
    self.assertIn(formatting.STICKY_SUMMARY_MARKER, posted_bodies[0])
    self.assertIn("runs", (repo_dir / "report.sarif").read_text("utf-8"))
    self.assertEqual((repo_dir / "report.md").read_bytes(), b"# Raw Report\n")
    _, tasks = _load_log_bundle(
        self, repo_dir, expected_status="CLEAN", expected_task_ids=("find",)
    )
    self.assertEqual(tasks["find"]["receipt"]["status"], "exported")
    self.assertEqual(tasks["find"]["log"]["status"], "exported")
    self.assertEqual(
        (repo_dir / "cm-logs" / "tasks" / "find" / "receipt.json").read_bytes(),
        scan_cache.get_bytes("tasks/find/output/receipt.json"),
    )
    self.assertEqual(
        (repo_dir / "cm-logs" / "tasks" / "find" / "runner.log").read_bytes(),
        b"find ok\n",
    )

  def test_actionable_scan_runs_fixes_and_gates_exit_code(self) -> None:
    root = self._temp_root()
    cases = ((None, 0), ("false", 0), ("true", 1))
    for fail_flag, expected_code in cases:
      label = "unset" if fail_flag is None else fail_flag
      with self.subTest(fail_on_findings=label):
        repo_dir, base_sha, head_sha, scan_cache = self._make_repo_and_cache(
            root, f"_{label}"
        )
        host = _make_host(base_sha=base_sha, head_sha=head_sha)
        launcher = _StubWorkerLauncher(scan_cache, sarif_payload=_FINDING_SARIF)
        log_context = (
            self.assertLogs(gitlab_workflow.logger, level="ERROR")
            if fail_flag == "true"
            else self.assertNoLogs(gitlab_workflow.logger, level="ERROR")
        )
        env_overrides = {"CODEMENDER_FIX_ENABLED": "true"}
        if fail_flag is not None:
          env_overrides["CODEMENDER_FAIL_ON_FINDINGS"] = fail_flag
        with log_context as captured_logs:
          exit_code = gitlab_workflow.run_find(
              _make_config(**env_overrides),
              host=host,
              launcher=launcher,
              workspace_dir=repo_dir,
          )
        if fail_flag == "true":
          self.assertIn(
              "CODEMENDER_FAIL_ON_FINDINGS=true",
              "\n".join(captured_logs.output),
          )
        self.assertEqual(exit_code, expected_code)
        self.assertEqual(launcher.fix_calls, [(("finding-001",), 4)])
        summary_body = host.current_summary or ""
        self.assertIn(
            formatting.CELL_SUGGESTED,
            helpers.summary_cell(summary_body, "fp0011223344"),
        )
        self.assertTrue(
            (repo_dir / "findings" / "finding-001.sarif").is_file()
        )
        self.assertTrue((repo_dir / "fixes" / "finding-001.diff").is_file())
        _, tasks = _load_log_bundle(
            self,
            repo_dir,
            expected_status="ACTIONABLE",
            expected_task_ids=("find", "fix-finding-001"),
        )
        self.assertEqual(tasks["find"]["receipt"]["status"], "exported")
        self.assertEqual(
            (
                repo_dir / "cm-logs" / "tasks" / "find" / "receipt.json"
            ).read_bytes(),
            scan_cache.get_bytes("tasks/find/output/receipt.json"),
        )
        self.assertEqual(tasks["fix-finding-001"]["finding_id"], "finding-001")
        self.assertEqual(
            tasks["fix-finding-001"]["fingerprint"], "fp0011223344"
        )
        self.assertEqual(
            tasks["fix-finding-001"]["receipt"]["status"], "missing"
        )
        self.assertEqual(tasks["fix-finding-001"]["log"]["status"], "missing")

  def test_fix_disabled_skips_launcher_fix(self) -> None:
    repo_directory, base_sha, head_sha, scan_cache = self._make_repo_and_cache(
        self._temp_root(), "_disabled"
    )
    host = _make_host(base_sha=base_sha, head_sha=head_sha)
    launcher = _StubWorkerLauncher(scan_cache, sarif_payload=_FINDING_SARIF)

    exit_code = gitlab_workflow.run_find(
        _make_config(
            CODEMENDER_FIX_ENABLED="false",
            CODEMENDER_FAIL_ON_FINDINGS="true",
        ),
        host=host,
        launcher=launcher,
        workspace_dir=repo_directory,
    )

    self.assertEqual(exit_code, 1)
    self.assertEqual(launcher.fix_calls, [])
    summary_body = host.current_summary or ""
    self.assertIn(formatting.CELL_NO_FIX, summary_body)
    self.assertNotIn(formatting.CELL_WORKING, summary_body)

  def test_empty_token_still_runs_fixes_and_exports_artifacts(self) -> None:
    repo_directory, base_sha, head_sha, scan_cache = self._make_repo_and_cache(
        self._temp_root(), "_no_token"
    )
    fake_session = mock.MagicMock(spec=requests.Session)
    host = gitlab_repo_host.GitLabRepoHost(
        token="",
        env={
            "CI_PROJECT_ID": "4242",
            "CI_MERGE_REQUEST_PROJECT_ID": "4242",
            "CI_MERGE_REQUEST_SOURCE_PROJECT_ID": "4242",
            "CI_MERGE_REQUEST_IID": "19",
            "CI_MERGE_REQUEST_DIFF_BASE_SHA": base_sha,
            "CI_MERGE_REQUEST_SOURCE_BRANCH_SHA": head_sha,
        },
        session=fake_session,
    )
    launcher = _StubWorkerLauncher(scan_cache, sarif_payload=_FINDING_SARIF)

    exit_code = gitlab_workflow.run_find(
        _make_config(
            CODEMENDER_GITLAB_TOKEN="",
            CODEMENDER_FIX_ENABLED="true",
            CODEMENDER_FAIL_ON_FINDINGS="false",
        ),
        host=host,
        launcher=launcher,
        workspace_dir=repo_directory,
    )

    self.assertEqual(exit_code, 0)
    self.assertEqual(launcher.fix_calls, [(("finding-001",), 4)])
    fake_session.get.assert_not_called()
    fake_session.post.assert_not_called()
    self.assertTrue(
        (repo_directory / "findings" / "finding-001.sarif").is_file()
    )
    self.assertTrue((repo_directory / "fixes" / "finding-001.diff").is_file())
    _, tasks = _load_log_bundle(
        self,
        repo_directory,
        expected_status="ACTIONABLE",
        expected_task_ids=("find", "fix-finding-001"),
    )
    self.assertEqual(tasks["find"]["receipt"]["status"], "exported")
    self.assertEqual(
        (
            repo_directory / "cm-logs" / "tasks" / "find" / "receipt.json"
        ).read_bytes(),
        scan_cache.get_bytes("tasks/find/output/receipt.json"),
    )

  def test_exports_findings_and_non_blank_fix_diffs(self) -> None:
    repo, base_sha, head_sha, scan_cache = self._make_repo_and_cache(
        self._temp_root(), "_fix_artifacts"
    )
    two_findings_sarif = helpers.make_sarif([
        {"finding_id": "fp-1", "path": "app.py", "line": 1},
        {"finding_id": "fp-2", "path": "app.py", "line": 2},
    ])
    fix_diff = b"--- a/app.py\n+++ b/app.py\n@@ -1 +1 @@\n-bad()\n+good()\n"
    launcher = _StubWorkerLauncher(
        scan_cache,
        sarif_payload=two_findings_sarif,
        fix_outcomes=(),
        fix_diffs={"finding-001": fix_diff, "finding-002": b" \n"},
    )

    exit_code = gitlab_workflow.run_find(
        _make_config(
            CODEMENDER_FIX_ENABLED="true",
            CODEMENDER_FAIL_ON_FINDINGS="false",
        ),
        host=_make_host(base_sha=base_sha, head_sha=head_sha),
        launcher=launcher,
        workspace_dir=repo,
    )

    self.assertEqual(exit_code, 0)
    self.assertEqual(
        sorted(path.name for path in (repo / "findings").iterdir()),
        ["finding-001.sarif", "finding-002.sarif"],
    )
    self.assertEqual(
        {path.name: path.read_bytes() for path in (repo / "fixes").iterdir()},
        {"finding-001.diff": fix_diff},
    )
    _, tasks = _load_log_bundle(
        self,
        repo,
        expected_status="ACTIONABLE",
        expected_task_ids=("find", "fix-finding-001", "fix-finding-002"),
    )
    self.assertEqual(tasks["find"]["receipt"]["status"], "exported")
    self.assertEqual(
        (repo / "cm-logs" / "tasks" / "find" / "receipt.json").read_bytes(),
        scan_cache.get_bytes("tasks/find/output/receipt.json"),
    )

  def test_rejects_unsafe_finding_ids_during_artifact_export(self) -> None:
    repo, base_sha, head_sha, scan_cache = self._make_repo_and_cache(
        self._temp_root(), "_unsafe_ids"
    )
    scan_cache.put_bytes("tasks/find/output/report.md", b"# Raw Report\n")
    scan_cache.put_json(
        scan_cache.SCAN_META_KEY,
        {
            "base_ref": base_sha,
            "head_sha": head_sha,
            "finding_ids": ["../escape", "finding-001"],
            "fingerprints": {},
        },
    )
    scan_cache.put_bytes("findings/finding-001.sarif", b'{"finding":1}')
    scan_cache.put_bytes(
        "tasks/fix-finding-001/output/finding-001.diff", b"+ok\n"
    )
    launcher = _StubWorkerLauncher(
        scan_cache,
        dispatch_error=RuntimeError("boom"),
    )

    with self.assertLogs("repohost", level="WARNING") as logs:
      exit_code = gitlab_workflow.run_find(
          _make_config(),
          host=_make_host(base_sha=base_sha, head_sha=head_sha),
          launcher=launcher,
          workspace_dir=repo,
      )

    self.assertEqual(exit_code, 1)
    # Tampered scan metadata is rejected as a whole; top-level reports still
    # export while per-finding SARIF and fix diffs are skipped.
    self.assertEqual((repo / "report.md").read_bytes(), b"# Raw Report\n")
    self.assertFalse((repo / "findings").exists())
    self.assertFalse((repo / "fixes").exists())
    self.assertIn("scan metadata", "\n".join(logs.output))

  def test_summary_without_token_skips_network_and_stays_best_effort(
      self,
  ) -> None:
    repo_dir, base_sha, head_sha, scan_cache = self._make_repo_and_cache(
        self._temp_root()
    )
    fake_session = mock.MagicMock(spec=requests.Session)
    no_token_host = gitlab_repo_host.GitLabRepoHost(
        token="",
        env={
            "CI_PROJECT_ID": "4242",
            "CI_MERGE_REQUEST_PROJECT_ID": "4242",
            "CI_MERGE_REQUEST_SOURCE_PROJECT_ID": "4242",
            "CI_MERGE_REQUEST_IID": "19",
            "CI_MERGE_REQUEST_DIFF_BASE_SHA": base_sha,
            "CI_MERGE_REQUEST_SOURCE_BRANCH_SHA": head_sha,
            "CI_JOB_TOKEN": gitlab_helpers.SAMPLE_JOB_TOKEN,
        },
        session=fake_session,
    )
    with self.assertLogs("repohost.workflow", level="WARNING") as logs:
      exit_code = gitlab_workflow.run_find(
          _make_config(CODEMENDER_GITLAB_TOKEN=""),
          host=no_token_host,
          launcher=_StubWorkerLauncher(scan_cache),
          workspace_dir=repo_dir,
      )
    self.assertEqual(exit_code, 0)
    fake_session.get.assert_not_called()
    fake_session.post.assert_not_called()
    self.assertIn("CODEMENDER_GITLAB_TOKEN", "\n".join(logs.output))

  def test_failed_worker_or_invalid_sarif_skips_note_and_exits_one(
      self,
  ) -> None:
    empty_runs = {"version": "2.1.0", "runs": []}
    cases = (
        ("dispatch_error", {"dispatch_error": RuntimeError("boom")}, "boom"),
        (
            "failed_receipt",
            {"fail_receipt": True, "runner_log": b"worker failed log\n"},
            "worker failed",
        ),
        (
            "missing_sarif",
            {"write_sarif": False},
            "Failed to parse output SARIF",
        ),
        ("bad_json_sarif", {"sarif_bytes": b"{not-json"}, "SARIF"),
        ("empty_runs_sarif", {"sarif_payload": empty_runs}, "no runs"),
    )
    root = self._temp_root()
    for label, launcher_kwargs, expected_error in cases:
      with self.subTest(case=label):
        repo_dir, base_sha, head_sha, scan_cache = self._make_repo_and_cache(
            root, f"_{label}"
        )
        host = _make_host(base_sha=base_sha, head_sha=head_sha)
        with self.assertLogs(gitlab_workflow.logger, level="ERROR") as logs:
          exit_code = gitlab_workflow.run_find(
              _make_config(),
              host=host,
              launcher=_StubWorkerLauncher(scan_cache, **launcher_kwargs),
              workspace_dir=repo_dir,
          )
        self.assertEqual(exit_code, 1)
        joined_logs = "\n".join(logs.output)
        self.assertIn(expected_error, joined_logs)
        self.assertIn("CI job log", joined_logs)
        self.assertIsNone(host.current_summary)
        _, tasks = _load_log_bundle(
            self, repo_dir, expected_status="ERROR", expected_task_ids=("find",)
        )
        receipt_path = repo_dir / "cm-logs" / "tasks" / "find" / "receipt.json"
        self.assertEqual(tasks["find"]["receipt"]["status"], "exported")
        self.assertEqual(
            receipt_path.read_bytes(),
            scan_cache.get_bytes("tasks/find/output/receipt.json"),
        )
        if label == "dispatch_error":
          self.assertEqual(tasks["find"]["status"], "FAILURE")
          self.assertIn("Dispatch failure: boom", tasks["find"]["error"] or "")
          self.assertEqual(tasks["find"]["log"]["status"], "missing")
        elif label == "failed_receipt":
          self.assertEqual(tasks["find"]["status"], "FAILURE")
          self.assertEqual(tasks["find"]["log"]["status"], "exported")
          self.assertEqual(
              (
                  repo_dir / "cm-logs" / "tasks" / "find" / "runner.log"
              ).read_bytes(),
              b"worker failed log\n",
          )
        else:
          self.assertEqual(tasks["find"]["status"], "SUCCESS")
        if label != "dispatch_error":
          self.assertTrue((repo_dir / "report.md").is_file())

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0012
  def test_pre_dispatch_failure_exports_empty_log_bundle_tasks(self) -> None:
    repo_dir, base_sha, head_sha, scan_cache = self._make_repo_and_cache(
        self._temp_root(), "_pre_dispatch"
    )
    host = _make_host(base_sha=base_sha, head_sha=head_sha)
    with (
        mock.patch.object(
            host,
            "get_change_context",
            side_effect=models.RepoHostError("context lookup failed"),
        ),
        self.assertRaisesRegex(models.RepoHostError, "context lookup failed"),
    ):
      gitlab_workflow.run_find(
          _make_config(),
          host=host,
          launcher=_StubWorkerLauncher(scan_cache),
          workspace_dir=repo_dir,
      )
    summary, _ = _load_log_bundle(
        self, repo_dir, expected_status="ERROR", expected_task_ids=()
    )
    self.assertEqual(summary["error"], "context lookup failed")
    self.assertFalse((repo_dir / "cm-logs" / "tasks").exists())

  def test_artifact_export_guards_block_symlinks_and_resolve_workspace(
      self,
  ) -> None:
    root = self._temp_root()
    outside_sarif = root / "outside.sarif"
    outside_sarif.write_text('{"runs":[{}]}', encoding="utf-8")
    outside_findings = root / "outside_findings"
    outside_findings.mkdir()
    outside_fixes = root / "outside_fixes"
    outside_fixes.mkdir()
    outside_logs = root / "outside_logs"
    outside_logs.mkdir()
    repo, base_sha, head_sha, scan_cache = self._make_repo_and_cache(
        root, "_symlinks"
    )

    def _plant_symlinks() -> None:
      (repo / "report.sarif").symlink_to(outside_sarif)
      (repo / "findings").symlink_to(outside_findings)
      (repo / "fixes").symlink_to(outside_fixes)
      (repo / "cm-logs").symlink_to(outside_logs)

    with self.assertLogs("repohost", level="WARNING") as workflow_logs:
      exit_code = gitlab_workflow.run_find(
          _make_config(
              CODEMENDER_FIX_ENABLED="true",
              CODEMENDER_FAIL_ON_FINDINGS="false",
          ),
          host=_make_host(base_sha=base_sha, head_sha=head_sha),
          launcher=_StubWorkerLauncher(
              scan_cache,
              sarif_payload=_FINDING_SARIF,
              on_dispatch=_plant_symlinks,
          ),
          workspace_dir=repo,
      )

    self.assertEqual(exit_code, 0)
    self.assertEqual(outside_sarif.read_text("utf-8"), '{"runs":[{}]}')
    self.assertEqual(list(outside_findings.iterdir()), [])
    self.assertEqual(list(outside_fixes.iterdir()), [])
    self.assertEqual(list(outside_logs.iterdir()), [])
    joined_export_warnings = "\n".join(workflow_logs.output)
    self.assertIn("report.sarif", joined_export_warnings)
    self.assertIn("findings/finding-001.sarif", joined_export_warnings)
    self.assertIn("fixes/finding-001.diff", joined_export_warnings)
    self.assertIn("cm-logs", joined_export_warnings)

    # Top-level workspace symlinks (such as /var -> /private/var) are resolved
    # before export so valid checkouts still write reports, findings, and diffs.
    alias_repo, alias_base, alias_head, alias_cache = (
        self._make_repo_and_cache(root, "_workspace_alias")
    )
    workspace_alias = root / "workspace_alias"
    workspace_alias.symlink_to(alias_repo)
    alias_exit_code = gitlab_workflow.run_find(
        _make_config(
            CODEMENDER_FIX_ENABLED="true",
            CODEMENDER_FAIL_ON_FINDINGS="false",
        ),
        host=_make_host(base_sha=alias_base, head_sha=alias_head),
        launcher=_StubWorkerLauncher(
            alias_cache, sarif_payload=_FINDING_SARIF
        ),
        workspace_dir=workspace_alias,
    )
    self.assertEqual(alias_exit_code, 0)
    self.assertTrue((alias_repo / "report.sarif").is_file())
    self.assertTrue((alias_repo / "report.md").is_file())
    self.assertTrue(
        (alias_repo / "findings" / "finding-001.sarif").is_file()
    )
    self.assertTrue((alias_repo / "fixes" / "finding-001.diff").is_file())
    _load_log_bundle(
        self,
        alias_repo,
        expected_status="ACTIONABLE",
        expected_task_ids=("find", "fix-finding-001"),
    )


class _VerifyStubLauncher(_StubWorkerLauncher):
  """Launcher stub supporting `verify()` outcomes and cached SARIF outputs."""

  def __init__(
      self,
      cache: launcher_cache.LocalArtifactCache,
      *,
      verify_outcomes: Sequence[launcher_base.VerifyOutcome] = (),
      verify_error: BaseException | None = None,
      verified_sarifs: Mapping[str, bytes] | None = None,
  ) -> None:
    super().__init__(cache=cache)
    self._verify_outcomes = list(verify_outcomes)
    self._verify_error = verify_error
    self._verified_sarifs = dict(verified_sarifs or {})
    self.verify_calls: list[tuple[tuple[str, ...], int]] = []
    self.stop_called = False

  def stop(self) -> None:
    self.stop_called = True
    super().stop()

  def verify(
      self,
      repo_dir: Path | str,
      finding_ids: Sequence[str] | None = None,
      shard: tuple[int, int] | None = None,
      max_workers: int = 4,
      timeout_seconds: int | None = None,
  ) -> Iterator[launcher_base.VerifyOutcome]:
    del repo_dir, shard, timeout_seconds
    assert self.cache is not None
    requested_ids = tuple(finding_ids or ())
    self.verify_calls.append((requested_ids, max_workers))
    for cache_id, sarif_bytes in self._verified_sarifs.items():
      task_id = f"verify-{cache_id}"
      out_key = f"tasks/{task_id}/output/{cache_id}.sarif"
      self.cache.put_bytes(out_key, sarif_bytes)
      self.cache.put_receipt(
          task_id,
          helpers.make_receipt(
              status="SUCCESS",
              exit_code=0,
              command="verify",
              task_id=task_id,
          ),
      )

    def _stream() -> Iterator[launcher_base.VerifyOutcome]:
      yield from self._verify_outcomes
      if self._verify_error is not None:
        raise self._verify_error

    return _stream()


class TestGitLabVerifyWorkflow(gitlab_helpers.IsolatedEnvironTestCase):
  """Behavioral tests for `gitlab_workflow.run_verify` and reply rendering."""

  def _temp_root(self) -> Path:
    return Path(self.enterContext(tempfile.TemporaryDirectory()))

  @staticmethod
  def _thread(
      finding_id: str,
      root_comment_id: str,
  ) -> models.Comment:
    return models.Comment(
        comment_id=root_comment_id,
        finding_id=finding_id,
        body=f"<!-- codemender-finding:{finding_id} -->\nPatch",
    )

  def test_build_verify_reply_renderer_hint_and_job_url_handling(
      self,
  ) -> None:
    job_url = "https://gitlab.example.com/group/project/-/jobs/42"
    # pylint: disable=protected-access
    renderer = gitlab_workflow._build_verify_reply_renderer(job_url)
    # pylint: enable=protected-access
    for status, reason, expects_retry_hint in (
        (formatting.VerifyReplyStatus.FAILED, "Worker OOM", True),
        (formatting.VerifyReplyStatus.CANCELLED, None, True),
        (formatting.VerifyReplyStatus.VERIFIED, None, False),
        (formatting.VerifyReplyStatus.DISMISSED, None, False),
        (formatting.VerifyReplyStatus.OPEN, None, False),
    ):
      with self.subTest(status=status):
        rendered_body = renderer("f1", status, reason)
        self.assertIn(f"\n\n[Pipeline job logs]({job_url})", rendered_body)
        if expects_retry_hint:
          self.assertIn(
              "Reply with `@codemender verify` and re-run the"
              " codemender-verify job to retry.",
              rendered_body,
          )
        else:
          self.assertNotIn("re-run the codemender-verify job", rendered_body)

    for bad_url in ("", "   ", "/group/jobs/42", "javascript:alert(1)"):
      with self.subTest(bad_url=bad_url):
        # pylint: disable=protected-access
        clean_renderer = gitlab_workflow._build_verify_reply_renderer(bad_url)
        # pylint: enable=protected-access
        body = clean_renderer("f1", formatting.VerifyReplyStatus.VERIFIED)
        self.assertNotIn("Pipeline job logs", body)
        self.assertNotIn("\n\n", body)
        if bad_url.strip():
          self.assertNotIn(bad_url.strip(), body)

  def test_run_verify_happy_path_and_symlinked_workspace_export(
      self,
  ) -> None:
    root = self._temp_root()
    workspace_dir = root / "repo"
    workspace_dir.mkdir()
    scan_cache = launcher_cache.LocalArtifactCache(root / "cache")
    host = _make_host()
    wrapped_host = mock.MagicMock(wraps=host)
    artifact_store = artifactstore_testing.InMemoryArtifactStore(
        {
            "f_verified": helpers.single_finding_sarif("f_verified", "a.py"),
            "f_dismissed": helpers.single_finding_sarif("f_dismissed", "b.py"),
        },
        default_change_id="19",
    )
    launcher = _VerifyStubLauncher(
        scan_cache,
        verify_outcomes=[
            helpers.make_verify_outcome("f_verified", "VERIFIED"),
            helpers.make_verify_outcome(
                "f_dismissed", "DISMISSED", dismiss_reason="Validated input"
            ),
        ],
        verified_sarifs={
            "f_verified": b'{"verified": "v"}',
            "f_dismissed": b'{"verified": "d"}',
        },
    )
    # Seed stale outputs on the shared prefix to ensure verify export stays
    # scoped to tasks actually dispatched in this invocation.
    scan_cache.put_bytes(
        "tasks/verify-f_stale/output/f_stale.sarif", b'{"stale": true}'
    )
    scan_cache.put_bytes(
        "tasks/verify-f_stale/output/runner.log", b"stale verify log\n"
    )
    scan_cache.put_bytes(
        "tasks/verify-f_verified/output/runner.log", b"verified log\n"
    )
    workspace_alias = root / "repo-alias"
    workspace_alias.symlink_to(workspace_dir)
    job_url = "https://gitlab.example.com/group/project/-/jobs/55"
    exit_code = gitlab_workflow.run_verify(
        _make_config(CODEMENDER_MAX_WORKERS="3"),
        host=wrapped_host,
        launcher=launcher,
        artifact_store=artifact_store,
        threads=[
            self._thread("f_verified", "101"),
            self._thread("f_dismissed", "102"),
        ],
        workspace_dir=workspace_alias,
        job_url=job_url,
    )

    self.assertEqual(exit_code, 0)
    self.assertEqual(
        launcher.verify_calls, [(("f_verified", "f_dismissed"), 3)]
    )
    wrapped_host.set_security_gate.assert_not_called()
    self.assertEqual(len(host.replies), 2)
    for _, reply_body in host.replies:
      self.assertIn(f"[Pipeline job logs]({job_url})", reply_body)
    self.assertEqual(
        sorted(path.name for path in (workspace_dir / "verified").iterdir()),
        ["finding-f_dismissed.sarif", "finding-f_verified.sarif"],
    )
    self.assertEqual(
        (workspace_dir / "verified" / "finding-f_verified.sarif").read_bytes(),
        b'{"verified": "v"}',
    )
    self.assertEqual(
        (workspace_dir / "verified" / "finding-f_dismissed.sarif").read_bytes(),
        b'{"verified": "d"}',
    )
    _, tasks = _load_log_bundle(
        self,
        workspace_dir,
        expected_mode="verify",
        expected_status="COMPLETED",
        expected_task_ids=("verify-f_dismissed", "verify-f_verified"),
    )
    self.assertEqual(tasks["verify-f_verified"]["log"]["status"], "exported")
    self.assertEqual(
        (
            workspace_dir
            / "cm-logs"
            / "tasks"
            / "verify-f_verified"
            / "runner.log"
        ).read_bytes(),
        b"verified log\n",
    )
    self.assertFalse(
        (workspace_dir / "cm-logs" / "tasks" / "verify-f_stale").exists()
    )

  @staticmethod
  def _build_retry_session(
      discussions: list[dict[str, Any]],
  ) -> mock.MagicMock:
    next_note_id = 3001
    fake_session = mock.MagicMock(spec=requests.Session)

    def _route_get(url: str, **kwargs: Any) -> requests.Response:
      del kwargs
      if url.endswith("/user"):
        return _make_json_response({"id": 701, "username": "cm-bot"})
      if url.endswith("/discussions?per_page=100"):
        return _make_json_response(discussions)
      raise AssertionError(f"Unexpected GET {url}")

    def _route_post(url: str, **kwargs: Any) -> requests.Response:
      nonlocal next_note_id
      body = kwargs["json"]["body"]
      note = _make_gitlab_note(next_note_id, body)
      next_note_id += 1
      for discussion in discussions:
        discussion_id = discussion["id"]
        if f"/discussions/{discussion_id}/notes" in url:
          discussion["notes"].append(note)
          return _make_json_response(note, status_code=201)
      raise AssertionError(f"Unexpected POST {url}")

    fake_session.get.side_effect = _route_get
    fake_session.post.side_effect = _route_post
    return fake_session

  @staticmethod
  def _retry_env() -> dict[str, str]:
    return {
        "CI_API_V4_URL": "https://gitlab.example.com/api/v4",
        "CI_PROJECT_ID": "4242",
        "CI_PROJECT_PATH": "group/project",
        "CI_MERGE_REQUEST_PROJECT_ID": "4242",
        "CI_MERGE_REQUEST_SOURCE_PROJECT_ID": "4242",
        "CI_MERGE_REQUEST_IID": "19",
        "CI_MERGE_REQUEST_DIFF_BASE_SHA": helpers.VALID_BASE_SHA,
        "CI_MERGE_REQUEST_SOURCE_BRANCH_SHA": helpers.VALID_HEAD_SHA,
        "CODEMENDER_GITLAB_TOKEN": gitlab_helpers.SAMPLE_GITLAB_TOKEN,
    }

  # Governing: docs/openspec/specs/tech/components/gitlab/spec.md#req-0009
  def test_failures_exit_one_and_stop_auto_retry(self) -> None:
    root = self._temp_root()
    workspace_dir = root / "repo"
    workspace_dir.mkdir()
    scan_cache = launcher_cache.LocalArtifactCache(root / "cache")
    discussions: list[dict[str, Any]] = [
        {
            "id": "a" * 40,
            "notes": [
                _make_gitlab_note(
                    1001, "<!-- codemender-finding:f_done -->\nPatch A"
                ),
                _make_gitlab_note(
                    1002, "@codemender verify", author_id=801, username="alice"
                ),
            ],
        },
        {
            "id": "b" * 40,
            "notes": [
                _make_gitlab_note(
                    2001, "<!-- codemender-finding:f_retry -->\nPatch B"
                ),
                _make_gitlab_note(
                    2002, "@codemender verify", author_id=801, username="alice"
                ),
            ],
        },
        {
            "id": "c" * 40,
            "notes": [
                _make_gitlab_note(
                    2501,
                    "<!-- codemender-finding:f_missing_path -->\nPatch C",
                ),
                _make_gitlab_note(
                    2502, "@codemender verify", author_id=801, username="alice"
                ),
            ],
        },
    ]
    host = gitlab_repo_host.GitLabRepoHost(
        env=self._retry_env(), session=self._build_retry_session(discussions)
    )
    artifact_store = artifactstore_testing.InMemoryArtifactStore(
        {
            "f_done": helpers.single_finding_sarif("f_done", "a.py"),
            "f_retry": helpers.single_finding_sarif("f_retry", "b.py"),
        },
        default_change_id="19",
    )

    threads_first = host.list_verify_threads()
    launcher_first = _VerifyStubLauncher(
        scan_cache,
        verify_outcomes=[
            helpers.make_verify_outcome("f_done", "DISMISSED"),
            helpers.make_verify_outcome(
                "f_retry",
                "ERROR",
                receipt_status="FAILURE",
                error="sandbox timed out",
            ),
        ],
    )
    with (
        self.assertLogs("repohost.workflow", level="WARNING"),
        self.assertLogs(
            "repohost.gitlab.gitlab_workflow", level="WARNING"
        ) as workflow_logs,
    ):
      exit_code_first = gitlab_workflow.run_verify(
          _make_config(),
          host=host,
          launcher=launcher_first,
          artifact_store=artifact_store,
          threads=threads_first,
          workspace_dir=workspace_dir,
      )
    self.assertEqual(exit_code_first, 1)
    self.assertIn("failed for 2 finding(s)", "\n".join(workflow_logs.output))
    self.assertEqual(
        launcher_first.verify_calls, [(("f_done", "f_retry"), 4)]
    )
    retry_reply = discussions[1]["notes"][-1]["body"]
    self.assertIn(
        "<!-- codemender-verify:failed finding:f_retry -->", retry_reply
    )
    self.assertIn("Reply with `@codemender verify`", retry_reply)
    missing_reply = discussions[2]["notes"][-1]["body"]
    self.assertIn(
        "<!-- codemender-verify:failed finding:f_missing_path -->",
        missing_reply,
    )
    self.assertIn("source file path", missing_reply)

    # Re-running with no new @codemender verify skips both failed threads.
    self.assertEqual(host.list_verify_threads(), [])

  # Governing: docs/openspec/specs/tech/components/gitlab/spec.md#req-0009
  def test_fresh_verify_command_retries_failed_thread_to_verified(
      self,
  ) -> None:
    root = self._temp_root()
    workspace_dir = root / "repo"
    workspace_dir.mkdir()
    scan_cache = launcher_cache.LocalArtifactCache(root / "cache")
    discussions: list[dict[str, Any]] = [
        {
            "id": "b" * 40,
            "notes": [
                _make_gitlab_note(
                    2001, "<!-- codemender-finding:f_retry -->\nPatch B"
                ),
                _make_gitlab_note(
                    2002, "@codemender verify", author_id=801, username="alice"
                ),
                _make_gitlab_note(
                    3001,
                    "<!-- codemender-verify:failed finding:f_retry -->\n"
                    "Failed earlier",
                ),
                _make_gitlab_note(
                    4001, "@codemender verify", author_id=801, username="alice"
                ),
            ],
        },
    ]
    host = gitlab_repo_host.GitLabRepoHost(
        env=self._retry_env(), session=self._build_retry_session(discussions)
    )
    artifact_store = artifactstore_testing.InMemoryArtifactStore(
        {"f_retry": helpers.single_finding_sarif("f_retry", "b.py")},
        default_change_id="19",
    )

    threads = host.list_verify_threads()
    self.assertEqual([thread.finding_id for thread in threads], ["f_retry"])
    launcher = _VerifyStubLauncher(
        scan_cache,
        verify_outcomes=[helpers.make_verify_outcome("f_retry", "VERIFIED")],
    )
    exit_code = gitlab_workflow.run_verify(
        _make_config(),
        host=host,
        launcher=launcher,
        artifact_store=artifact_store,
        threads=threads,
        workspace_dir=workspace_dir,
    )
    self.assertEqual(exit_code, 0)
    self.assertEqual(launcher.verify_calls, [(("f_retry",), 4)])
    self.assertIn("status:VERIFIED", discussions[0]["notes"][-1]["body"])

  # Governing: docs/openspec/specs/tech/components/gitlab/spec.md#req-0009
  def test_hydration_only_failure_exits_one(self) -> None:
    root = self._temp_root()
    workspace_dir = root / "repo"
    workspace_dir.mkdir(parents=True)
    scan_cache = launcher_cache.LocalArtifactCache(root / "cache")
    host = _make_host()
    artifact_store = artifactstore_testing.InMemoryArtifactStore(
        {}, default_change_id="19"
    )
    launcher = _VerifyStubLauncher(scan_cache, verify_outcomes=[])
    with (
        self.assertLogs("repohost.workflow", level="WARNING"),
        self.assertLogs(
            "repohost.gitlab.gitlab_workflow", level="WARNING"
        ) as workflow_logs,
    ):
      exit_code = gitlab_workflow.run_verify(
          _make_config(),
          host=host,
          launcher=launcher,
          artifact_store=artifact_store,
          threads=[self._thread("f_missing", "101")],
          workspace_dir=workspace_dir,
      )
    self.assertEqual(exit_code, 1)
    self.assertEqual(launcher.verify_calls, [])
    self.assertIn("failed for 1 finding(s)", "\n".join(workflow_logs.output))

  # Governing: docs/openspec/specs/tech/components/gitlab/spec.md#req-0009
  def test_open_verdict_exits_zero(self) -> None:
    root = self._temp_root()
    workspace_dir = root / "repo"
    workspace_dir.mkdir(parents=True)
    scan_cache = launcher_cache.LocalArtifactCache(root / "cache")
    host = _make_host()
    artifact_store = artifactstore_testing.InMemoryArtifactStore(
        {"f_open": helpers.single_finding_sarif("f_open", "a.py")},
        default_change_id="19",
    )
    launcher = _VerifyStubLauncher(
        scan_cache,
        verify_outcomes=[helpers.make_verify_outcome("f_open", "OPEN")],
    )
    exit_code = gitlab_workflow.run_verify(
        _make_config(),
        host=host,
        launcher=launcher,
        artifact_store=artifact_store,
        threads=[self._thread("f_open", "102")],
        workspace_dir=workspace_dir,
    )
    self.assertEqual(exit_code, 0)

  @dataclasses.dataclass(frozen=True)
  class _BatchAbortCase:
    """Bundled fixtures for batch verification abort and failure tests."""

    workspace_dir: Path
    raw_host: repohost_testing.InMemoryRepoHost
    host: mock.MagicMock
    scan_cache: launcher_cache.LocalArtifactCache
    artifact_store: artifactstore_testing.InMemoryArtifactStore
    launcher: _VerifyStubLauncher

  def _setup_batch_abort_case(
      self,
      name: str,
      *,
      verify_error: BaseException | None = None,
      fail_reply: bool = False,
  ) -> _BatchAbortCase:
    case_root = self._temp_root() / name
    workspace_dir = case_root / "repo"
    workspace_dir.mkdir(parents=True)
    scan_cache = launcher_cache.LocalArtifactCache(case_root / "cache")
    raw_host = _make_host()
    host = mock.MagicMock(wraps=raw_host)
    if fail_reply:
      host.reply_to_comment.side_effect = models.RepoHostError(
          "503 unavailable"
      )
    artifact_store = artifactstore_testing.InMemoryArtifactStore(
        {
            "f_1": helpers.single_finding_sarif("f_1", "a.py"),
            "f_2": helpers.single_finding_sarif("f_2", "b.py"),
        },
        default_change_id="19",
    )
    outcomes = (
        [helpers.make_verify_outcome("f_1", "VERIFIED")]
        if not fail_reply
        else [
            helpers.make_verify_outcome("f_1", "VERIFIED"),
            helpers.make_verify_outcome("f_2", "OPEN"),
        ]
    )
    launcher = _VerifyStubLauncher(
        scan_cache,
        verify_outcomes=outcomes,
        verify_error=verify_error,
        verified_sarifs={"f_1": b'{"verified": 1}'},
    )
    return self._BatchAbortCase(
        workspace_dir=workspace_dir,
        raw_host=raw_host,
        host=host,
        scan_cache=scan_cache,
        artifact_store=artifact_store,
        launcher=launcher,
    )

  def test_run_verify_fatal_error_notifies_unfinished_and_exits_one(
      self,
  ) -> None:
    case = self._setup_batch_abort_case(
        "fatal_error", verify_error=RuntimeError("Cloud Run down")
    )
    exit_code = gitlab_workflow.run_verify(
        _make_config(),
        host=case.host,
        launcher=case.launcher,
        artifact_store=case.artifact_store,
        threads=[self._thread("f_1", "101"), self._thread("f_2", "102")],
        workspace_dir=case.workspace_dir,
    )
    self.assertEqual(exit_code, 1)
    self.assertTrue(case.launcher.stop_called)
    self.assertTrue(
        (case.workspace_dir / "verified" / "finding-f_1.sarif").is_file()
    )
    self.assertEqual(
        [comment_id for comment_id, _ in case.raw_host.replies], ["101", "102"]
    )
    _, second_reply_body = case.raw_host.replies[1]
    self.assertIn(
        "<!-- codemender-verify:failed finding:f_2 -->",
        second_reply_body,
    )
    self.assertIn("Cloud Run down", second_reply_body)

  def test_run_verify_cancelled_notifies_unfinished_and_exits_one(
      self,
  ) -> None:
    case = self._setup_batch_abort_case(
        "cancelled", verify_error=KeyboardInterrupt()
    )
    with self.assertLogs(
        "repohost.gitlab.gitlab_workflow", level="ERROR"
    ) as logged:
      exit_code = gitlab_workflow.run_verify(
          _make_config(),
          host=case.host,
          launcher=case.launcher,
          artifact_store=case.artifact_store,
          threads=[self._thread("f_1", "101"), self._thread("f_2", "102")],
          workspace_dir=case.workspace_dir,
      )
    self.assertEqual(exit_code, 1)
    self.assertTrue(case.launcher.stop_called)
    self.assertIn("cancelled before completion", "\n".join(logged.output))
    self.assertTrue(
        (case.workspace_dir / "verified" / "finding-f_1.sarif").is_file()
    )
    self.assertEqual(
        [comment_id for comment_id, _ in case.raw_host.replies], ["101", "102"]
    )
    _, second_reply_body = case.raw_host.replies[1]
    self.assertIn(
        "<!-- codemender-verify:failed finding:f_2 -->",
        second_reply_body,
    )
    self.assertIn("cancelled", second_reply_body)

  def test_run_verify_unposted_reply_logs_error_and_exits_one(self) -> None:
    case = self._setup_batch_abort_case("unposted_reply", fail_reply=True)
    with self.assertLogs(
        "repohost.gitlab.gitlab_workflow", level="ERROR"
    ) as logged:
      exit_code = gitlab_workflow.run_verify(
          _make_config(),
          host=case.host,
          launcher=case.launcher,
          artifact_store=case.artifact_store,
          threads=[self._thread("f_1", "101"), self._thread("f_2", "102")],
          workspace_dir=case.workspace_dir,
      )
    self.assertEqual(exit_code, 1)
    self.assertFalse(case.launcher.stop_called)
    self.assertEqual(case.raw_host.replies, ())
    self.assertIn(
        "failed to post 2 verification reply", "\n".join(logged.output)
    )
    self.assertTrue(
        (case.workspace_dir / "verified" / "finding-f_1.sarif").is_file()
    )


class TestCmGitLabCliWiring(gitlab_helpers.IsolatedEnvironTestCase):
  """End-to-end CLI tests driving real `CloudRunLauncher` to the SDK."""

  def _temp_root(self) -> Path:
    return Path(self.enterContext(tempfile.TemporaryDirectory()))

  def _scan_env(
      self,
      workspace_dir: Path,
      base_sha: str = helpers.VALID_BASE_SHA,
      head_sha: str = helpers.VALID_HEAD_SHA,
      **overrides: str,
  ) -> dict[str, str]:
    env = gitlab_helpers.valid_env(
        CI_PROJECT_DIR=str(workspace_dir),
        CI_PROJECT_PATH="group/subgroup/project",
        CI_PROJECT_ID="4242",
        CI_MERGE_REQUEST_PROJECT_ID="4242",
        CI_MERGE_REQUEST_SOURCE_PROJECT_ID="4242",
        CI_MERGE_REQUEST_IID="19",
        CI_MERGE_REQUEST_DIFF_BASE_SHA=base_sha,
        CI_MERGE_REQUEST_SOURCE_BRANCH_SHA=head_sha,
    )
    env.update(overrides)
    return env

  def _make_cli_fixture(
      self, **env_overrides: str
  ) -> tuple[
      Path,
      Path,
      str,
      str,
      dict[str, str],
  ]:
    root = self._temp_root()
    repo_dir, base_sha, head_sha, merged_sha = (
        gitlab_helpers.create_merged_results_repo(root)
    )
    env = self._scan_env(
        repo_dir, base_sha, head_sha, CI_COMMIT_SHA=merged_sha, **env_overrides
    )
    return root, repo_dir, base_sha, head_sha, env

  def _patch_cloudrun_sdk(
      self,
      root: Path,
      *,
      on_result: Callable[[int | None, _GcsUriLocalCache], Any],
  ) -> dict[str, Any]:
    """Patches only GCS cache opening and Google Cloud Run SDK clients."""
    opened_caches: dict[str, _GcsUriLocalCache] = {}
    state: dict[str, Any] = {
        "opened_uris": [],
        "run_job_request": None,
        "observed_adc_path": "",
        "observed_adc_exists": False,
        "observed_timeout": None,
    }

    def _open_local_cache(uri: str, **_kwargs: Any) -> _GcsUriLocalCache:
      state["opened_uris"].append(uri)
      prefix = uri.removeprefix("gs://cm-transit-bucket-01/")
      cache = _GcsUriLocalCache(root / "gcs" / prefix, uri)
      opened_caches[uri] = cache
      return cache

    execution_name = (
        "projects/example-project-01/locations/us-central1/"
        "jobs/codemender-runner/executions/exec-1"
    )
    fake_operation = mock.MagicMock()
    fake_operation.metadata = types.SimpleNamespace(name=execution_name)

    def _run_job(*, request: Any) -> Any:
      state["run_job_request"] = request
      adc_path = os.environ.get("GOOGLE_APPLICATION_CREDENTIALS", "")
      state["observed_adc_path"] = adc_path
      state["observed_adc_exists"] = bool(adc_path and Path(adc_path).is_file())
      return fake_operation

    def _wait_result(*, timeout: int | None = None) -> Any:
      state["observed_timeout"] = timeout
      scan_cache = opened_caches[state["opened_uris"][-1]]
      return on_result(timeout, scan_cache)

    fake_operation.result.side_effect = _wait_result
    fake_jobs_client = mock.MagicMock()
    fake_jobs_client.run_job.side_effect = _run_job
    fake_executions_client = mock.MagicMock()
    state["operation"] = fake_operation
    state["executions_client"] = fake_executions_client

    self.enterContext(
        mock.patch.object(
            launcher_cache, "open_artifact_cache", side_effect=_open_local_cache
        )
    )
    self.enterContext(
        mock.patch.object(
            cloudrun_client.run_v2, "JobsClient", return_value=fake_jobs_client
        )
    )
    self.enterContext(
        mock.patch.object(
            cloudrun_client.run_v2,
            "ExecutionsClient",
            return_value=fake_executions_client,
        )
    )
    return state

  def test_find_cli_runs_end_to_end_through_cloudrun_launcher(self) -> None:
    root, repo_dir, _, head_sha, env = self._make_cli_fixture()
    del env["CODEMENDER_GITLAB_TOKEN"]

    def _complete_scan(_timeout: int | None, cache: _GcsUriLocalCache) -> Any:
      _stage_worker_outputs(cache, runner_log=b"cloudrun find log\n")
      return types.SimpleNamespace(succeeded_count=1)

    state = self._patch_cloudrun_sdk(root, on_result=_complete_scan)
    exit_code, stdout, stderr = gitlab_helpers.run_cli(["find"], env)

    self.assertEqual((exit_code, stdout), (0, ""))
    # Checkout detached to MR source commit before real Launcher archived it.
    self.assertEqual(
        gitlab_helpers.run_git(repo_dir, "rev-parse", "HEAD"), head_sha
    )
    # WIF credentials existed during Cloud Run dispatch and were wiped after.
    self.assertTrue(state["observed_adc_exists"])
    self.assertTrue(state["observed_adc_path"].endswith("adc.json"))
    self.assertFalse(Path(state["observed_adc_path"]).exists())
    # Real CloudRunLauncher dispatched the right job, cache URI, and 35m cap.
    expected_prefix = f"gs://cm-transit-bucket-01/gitlab/4242/prs/19/{head_sha}"
    self.assertEqual(state["opened_uris"], [expected_prefix])
    self.assertEqual(
        state["run_job_request"].name,
        "projects/example-project-01/locations/us-central1/"
        "jobs/codemender-runner",
    )
    container_override = (
        state["run_job_request"].overrides.container_overrides[0]
    )
    container_env = {var.name: var.value for var in container_override.env}
    self.assertEqual(container_env["CM_WORKER_TASK_ID"], "find")
    self.assertEqual(container_env["CM_WORKER_CACHE_URI"], expected_prefix)
    self.assertEqual(
        list(container_override.args),
        ["--cache-uri", expected_prefix, "--task-id", "find"],
    )
    self.assertEqual(
        state["observed_timeout"], launcher_base.DEFAULT_FIND_TIMEOUT_SECONDS
    )
    # Cross-package logs reached stderr, snapshot + metadata staged, exported.
    self.assertIn("Dispatching Cloud Run Job execution", stderr)
    cache_dir = root / "gcs" / "gitlab" / "4242" / "prs" / "19" / head_sha
    self.assertTrue((cache_dir / "shared" / "repo.bundle").is_file())
    self.assertTrue((cache_dir / "shared" / "scan-meta.json").is_file())
    self.assertTrue((repo_dir / "report.sarif").is_file())
    self.assertTrue((repo_dir / "report.md").is_file())
    _, tasks = _load_log_bundle(
        self, repo_dir, expected_status="CLEAN", expected_task_ids=("find",)
    )
    self.assertEqual(tasks["find"]["receipt"]["status"], "exported")
    self.assertEqual(tasks["find"]["log"]["status"], "exported")
    self.assertEqual(
        (repo_dir / "cm-logs" / "tasks" / "find" / "receipt.json").read_bytes(),
        (cache_dir / "tasks" / "find" / "output" / "receipt.json").read_bytes(),
    )
    self.assertEqual(
        (repo_dir / "cm-logs" / "tasks" / "find" / "runner.log").read_bytes(),
        b"cloudrun find log\n",
    )

  # Governing: docs/openspec/specs/tech/components/gitlab/spec.md#req-0001
  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0013
  def test_find_cli_clamps_critical_log_level_to_error_in_manifest(
      self,
  ) -> None:
    root, repo_dir, _, head_sha, env = self._make_cli_fixture(
        CODEMENDER_LOG_LEVEL="critical"
    )
    del env["CODEMENDER_GITLAB_TOKEN"]

    def _fail_scan(_timeout: int | None, cache: _GcsUriLocalCache) -> Any:
      _stage_worker_outputs(cache, fail_receipt=True)
      return types.SimpleNamespace(succeeded_count=0)

    self._patch_cloudrun_sdk(root, on_result=_fail_scan)
    with mock.patch.object(
        workflow,
        "create_cloudrun_launcher",
        wraps=workflow.create_cloudrun_launcher,
    ) as mock_create_launcher:
      exit_code, stdout, stderr = gitlab_helpers.run_cli(["find"], env)

    self.assertEqual((exit_code, stdout), (1, ""))
    mock_create_launcher.assert_called_once()
    self.assertEqual(
        mock_create_launcher.call_args.kwargs["log_level"], "error"
    )
    cache_dir = root / "gcs" / "gitlab" / "4242" / "prs" / "19" / head_sha
    manifest = json.loads(
        (cache_dir / "tasks" / "find" / "input" / "manifest.json").read_text(
            "utf-8"
        )
    )
    self.assertEqual(manifest["log_level"], "error")
    self.assertRegex(
        stderr,
        r"(?m)^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z "
        r"\[ERROR\] repohost\.gitlab\.gitlab_workflow .*worker failed",
    )
    self.assertNotIn("Dispatching Cloud Run Job execution", stderr)
    _load_log_bundle(
        self, repo_dir, expected_status="ERROR", expected_task_ids=("find",)
    )

  def test_retry_on_same_mr_and_commit_reuses_cached_repo_bundle(self) -> None:
    root, repo_dir, _, head_sha, env = self._make_cli_fixture()
    del env["CODEMENDER_GITLAB_TOKEN"]
    worker_runs = 0

    def _complete_scan(_timeout: int | None, cache: _GcsUriLocalCache) -> Any:
      nonlocal worker_runs
      worker_runs += 1
      # First run finds zero issues; retry refreshes SARIF with one finding.
      sarif_payload = (
          helpers.SARIF_CLEAN if worker_runs == 1 else _FINDING_SARIF
      )
      _stage_worker_outputs(
          cache,
          sarif_payload=sarif_payload,
          report_markdown=f"# Report Run {worker_runs}\n".encode(),
      )
      return types.SimpleNamespace(succeeded_count=1)

    state = self._patch_cloudrun_sdk(root, on_result=_complete_scan)
    with mock.patch.object(
        launcher_base,
        "create_repo_bundle",
        wraps=launcher_base.create_repo_bundle,
    ) as mock_create_bundle:
      first_code, _, _ = gitlab_helpers.run_cli(["find"], env)
      second_code, _, _ = gitlab_helpers.run_cli(
          ["find"],
          {
              **env,
              "CODEMENDER_FAIL_ON_FINDINGS": "false",
              "CODEMENDER_FIX_ENABLED": "false",
          },
      )

    expected_prefix = f"gs://cm-transit-bucket-01/gitlab/4242/prs/19/{head_sha}"
    self.assertEqual((first_code, second_code), (0, 0))
    self.assertEqual(state["opened_uris"], [expected_prefix, expected_prefix])
    mock_create_bundle.assert_called_once()
    cache_dir = root / "gcs" / "gitlab" / "4242" / "prs" / "19" / head_sha
    self.assertTrue((cache_dir / "shared" / "repo.bundle").is_file())
    scan_meta = json.loads(
        (cache_dir / "shared" / "scan-meta.json").read_text("utf-8")
    )
    self.assertEqual(scan_meta["head_sha"], head_sha)
    self.assertEqual(len(scan_meta["finding_ids"]), 1)
    exported_sarif = json.loads((repo_dir / "report.sarif").read_text("utf-8"))
    self.assertEqual(len(exported_sarif["runs"][0]["results"]), 1)
    self.assertEqual(
        (repo_dir / "report.md").read_bytes(), b"# Report Run 2\n"
    )
    self.assertTrue((repo_dir / "findings" / "finding-001.sarif").is_file())
    _, tasks = _load_log_bundle(
        self,
        repo_dir,
        expected_status="ACTIONABLE",
        expected_task_ids=("find",),
    )
    self.assertEqual(tasks["find"]["receipt"]["status"], "exported")
    self.assertEqual(
        (repo_dir / "cm-logs" / "tasks" / "find" / "receipt.json").read_bytes(),
        (cache_dir / "tasks" / "find" / "output" / "receipt.json").read_bytes(),
    )

  def test_find_cli_cancels_cloudrun_on_worker_timeout(self) -> None:
    root, _, _, _, env = self._make_cli_fixture()
    del env["CODEMENDER_GITLAB_TOKEN"]

    def _timeout_scan(_timeout: int | None, _cache: _GcsUriLocalCache) -> Any:
      raise TimeoutError("worker timed out")

    state = self._patch_cloudrun_sdk(root, on_result=_timeout_scan)
    exit_code, stdout, stderr = gitlab_helpers.run_cli(["find"], env)

    self.assertEqual((exit_code, stdout), (1, ""))
    self.assertEqual(
        state["observed_timeout"], launcher_base.DEFAULT_FIND_TIMEOUT_SECONDS
    )
    state["operation"].cancel.assert_called_once_with()
    state["executions_client"].cancel_execution.assert_called_once()
    self.assertIn("timed out", stderr)

  def test_find_cli_honors_custom_ca_on_gitlab_api_calls(self) -> None:
    os.environ.pop("REQUESTS_CA_BUNDLE", None)
    os.environ.pop("CURL_CA_BUNDLE", None)
    root, _, base_sha, head_sha, env = self._make_cli_fixture()
    ca_file = root / "corp-ca.pem"
    ca_file.write_text("-----BEGIN CERTIFICATE-----\n", encoding="utf-8")
    env["CI_SERVER_TLS_CA_FILE"] = str(ca_file)
    del env["CI_PROJECT_PATH"]
    del env["CODEMENDER_GITLAB_TOKEN"]
    del env["CI_MERGE_REQUEST_DIFF_BASE_SHA"]
    observed_verify: list[Any] = []

    def _fake_send(
        _session: requests.Session, _request: Any, **kwargs: Any
    ) -> requests.Response:
      observed_verify.append(kwargs.get("verify"))
      return _make_json_response({
          "iid": 19,
          "target_branch": "main",
          "source_branch": "feat/demo",
          "source_project_id": 4242,
          "target_project_id": 4242,
          "diff_refs": {"base_sha": base_sha, "head_sha": head_sha},
      })

    def _complete_scan(_timeout: int | None, cache: _GcsUriLocalCache) -> Any:
      _stage_worker_outputs(cache)
      return types.SimpleNamespace(succeeded_count=1)

    state = self._patch_cloudrun_sdk(root, on_result=_complete_scan)
    with mock.patch.object(requests.Session, "send", _fake_send):
      exit_code, _, _ = gitlab_helpers.run_cli(["find"], env)
    self.assertEqual((exit_code, observed_verify), (0, [str(ca_file)]))
    # Cache URI always uses numeric CI_PROJECT_ID even without CI_PROJECT_PATH.
    self.assertEqual(
        state["opened_uris"],
        [f"gs://cm-transit-bucket-01/gitlab/4242/prs/19/{head_sha}"],
    )

  def test_cli_fails_fast_on_fork_mr_and_invalid_mr_identifiers(self) -> None:
    _, repo_dir, base_sha, head_sha, fork_env = self._make_cli_fixture(
        CI_MERGE_REQUEST_SOURCE_PROJECT_ID="9999"
    )
    with mock.patch.object(
        launcher_cache, "open_artifact_cache"
    ) as mock_open_cache:
      fork_exit_code, _, fork_stderr = gitlab_helpers.run_cli(
          ["find"], fork_env
      )
    self.assertEqual(fork_exit_code, 1)
    self.assertIn("fork merge requests are not supported", fork_stderr)
    mock_open_cache.assert_not_called()

    invalid_cases = (
        (
            "missing_project_id",
            {"CI_PROJECT_ID": ""},
            "CI_PROJECT_ID",
        ),
        (
            "invalid_project_id_segment",
            {
                "CI_PROJECT_ID": "bad/id",
                "CI_MERGE_REQUEST_PROJECT_ID": "bad/id",
                "CI_MERGE_REQUEST_SOURCE_PROJECT_ID": "bad/id",
            },
            "repo",
        ),
        (
            "missing_project",
            {"CI_PROJECT_PATH": "", "CI_PROJECT_ID": ""},
            "CI_PROJECT_PATH",
        ),
        (
            "invalid_mr_iid",
            {"CI_MERGE_REQUEST_IID": "abc"},
            "CI_MERGE_REQUEST_IID",
        ),
    )
    for label, overrides, expected_message in invalid_cases:
      with self.subTest(case=label):
        invalid_env = self._scan_env(
            repo_dir,
            base_sha,
            head_sha,
            CI_COMMIT_SHA=fork_env["CI_COMMIT_SHA"],
            **overrides,
        )
        with mock.patch.object(
            launcher_cache, "open_artifact_cache"
        ) as mock_open:
          exit_code, _, stderr = gitlab_helpers.run_cli(["find"], invalid_env)
        self.assertEqual(exit_code, 1)
        self.assertIn(expected_message, stderr)
        mock_open.assert_not_called()

  def test_cli_formats_cache_and_launcher_errors_without_traceback(
      self,
  ) -> None:
    root, _, _, _, env = self._make_cli_fixture()
    cases = (
        (
            "cache_error",
            launcher_cache,
            "open_artifact_cache",
            launcher_cache.ArtifactCacheError("403 Forbidden on bucket."),
            "CODEMENDER_GCS_TRANSIT_BUCKET",
        ),
        (
            "launcher_error",
            workflow,
            "create_cloudrun_launcher",
            launcher_base.LauncherError("Cloud Run job not found."),
            "CODEMENDER_CLOUD_RUN_JOB_NAME",
        ),
    )
    for label, target, attr, exc, expected_hint in cases:
      with self.subTest(error=label):
        self._patch_cloudrun_sdk(
            root,
            on_result=lambda _t, _c: types.SimpleNamespace(succeeded_count=1),
        )
        with mock.patch.object(target, attr, side_effect=exc):
          exit_code, stdout, stderr = gitlab_helpers.run_cli(["find"], env)
        self.assertEqual((exit_code, stdout), (1, ""))
        self.assertIn(expected_hint, stderr)
        self.assertNotIn("..", stderr)
        self.assertNotIn("Traceback", stderr)

  def test_cli_sigterm_cancels_running_cloudrun_execution_and_exits_one(
      self,
  ) -> None:
    root, _, _, _, env = self._make_cli_fixture()
    del env["CODEMENDER_GITLAB_TOKEN"]

    def _raise_sigterm(_timeout: int | None, _cache: _GcsUriLocalCache) -> Any:
      signal.raise_signal(signal.SIGTERM)
      return types.SimpleNamespace(succeeded_count=1)

    self._patch_cloudrun_sdk(root, on_result=_raise_sigterm)
    with mock.patch.object(
        cloudrun_client.CloudRunClient,
        "cancel",
        autospec=True,
        wraps=cloudrun_client.CloudRunClient.cancel,
    ) as mock_client_cancel:
      exit_code, _, stderr = gitlab_helpers.run_cli(["find"], env)

    self.assertEqual(exit_code, 1)
    mock_client_cancel.assert_called_once()
    self.assertIn("interrupted or cancelled. Check", stderr)

  @staticmethod
  def _verify_e2e_fixtures() -> tuple[str, dict[str, Any]]:
    initial_summary = formatting.default_render_summary(
        [
            Finding(
                finding_id="f_e2e",
                file_path="app.py",
                index=1,
                rule_id="CWE-78",
                severity="HIGH",
                message="Command injection",
            ),
            Finding(
                finding_id="f_unrequested",
                file_path="db.py",
                index=2,
                rule_id="CWE-89",
                severity="MEDIUM",
                message="SQL injection",
            ),
        ],
        {
            "f_e2e": formatting.CELL_PATCH,
            "f_unrequested": formatting.CELL_PATCH,
        },
    )
    multi_finding_sarif = helpers.make_sarif([
        {
            "finding_id": "f_e2e",
            "fingerprint": "f_e2e",
            "path": "app.py",
            "line": 12,
            "rule_id": "CWE-78",
            "level": "error",
            "message": "Artifact-store command injection",
        },
        {
            "finding_id": "f_unrequested",
            "fingerprint": "f_unrequested",
            "path": "db.py",
            "line": 4,
            "rule_id": "CWE-89",
            "level": "warning",
            "message": "Unrequested SQL injection",
        },
    ])
    return initial_summary, multi_finding_sarif

  def test_verify_cli_hydrates_from_artifact_store_end_to_end(self) -> None:
    initial_summary, multi_finding_sarif = self._verify_e2e_fixtures()
    self._run_verify_e2e_case(
        "artifact_store",
        initial_summary=initial_summary,
        multi_finding_sarif=multi_finding_sarif,
    )

  def test_verify_cli_falls_back_to_bot_notes_end_to_end(self) -> None:
    initial_summary, multi_finding_sarif = self._verify_e2e_fixtures()
    self._run_verify_e2e_case(
        "fallback_bot_notes",
        initial_summary=initial_summary,
        multi_finding_sarif=multi_finding_sarif,
    )

  def test_verify_cli_exits_zero_before_cloudrun_when_mr_head_moved(
      self,
  ) -> None:
    _, _, _, head_sha, env = self._make_cli_fixture(CI_PIPELINE_ID="9901")
    newer_head = "9" * 40

    def _route_get(url: str, **kwargs: Any) -> requests.Response:
      del kwargs
      if url.endswith("/merge_requests/19"):
        return _make_json_response(
            {"sha": newer_head, "diff_refs": {"head_sha": newer_head}}
        )
      raise AssertionError(f"Unexpected GET {url}")

    with (
        mock.patch.object(requests.Session, "get", side_effect=_route_get),
        mock.patch.object(runner, "setup_wif_credentials") as mock_wif,
    ):
      exit_code, stdout, stderr = gitlab_helpers.run_cli(["verify"], env)

    self.assertEqual((exit_code, stdout), (0, ""))
    self.assertIn(head_sha, stderr)
    self.assertIn(newer_head, stderr)
    self.assertIn("latest pipeline", stderr)
    mock_wif.assert_not_called()

  def _run_verify_e2e_case(
      self,
      hydration_mode: str,
      *,
      initial_summary: str,
      multi_finding_sarif: dict[str, Any],
  ) -> None:
    root, repo_dir, _, head_sha, env = self._make_cli_fixture(
        CI_PIPELINE_ID="9901",
        CI_JOB_URL=(
            "https://gitlab.example.com/group/subgroup/project/-/jobs/88"
        ),
    )
    summary_note = _make_gitlab_note(100, initial_summary)
    discussions = [
        {"id": "0" * 40, "notes": [summary_note]},
        {
            "id": "a" * 40,
            "notes": [
                _make_gitlab_note(
                    200,
                    "<!-- codemender-finding:f_e2e -->\n"
                    "**CodeMender fix for finding 1:**"
                    " 🔴 High · `CWE-78` · `Cmd`",
                ),
                _make_gitlab_note(
                    201,
                    "@codemender verify",
                    author_id=801,
                    username="alice",
                ),
            ],
        },
        {
            "id": "b" * 40,
            "notes": [
                _make_gitlab_note(
                    250,
                    "<!-- codemender-finding:f_unrequested -->\n"
                    "**CodeMender fix for finding 2:**"
                    " 🟠 Medium · `CWE-89` · `SQLi`",
                ),
            ],
        },
    ]
    posted_replies: list[tuple[str, str]] = []
    updated_summaries: list[str] = []
    artifact_request_headers: list[dict[str, Any]] = []

    def _route_get(url: str, **kwargs: Any) -> requests.Response:
      if url.endswith("/user"):
        return _make_json_response({"id": 701, "username": "cm-bot"})
      if url.endswith("/merge_requests/19"):
        return _make_json_response(
            {"sha": head_sha, "diff_refs": {"head_sha": head_sha}}
        )
      if "/discussions" in url:
        return _make_json_response(discussions)
      if "/notes" in url:
        return _make_json_response([summary_note])
      if "/pipelines/9901/jobs" in url:
        if hydration_mode == "artifact_store":
          return _make_json_response([
              {"id": 501, "name": "codemender-scan", "status": "success"}
          ])
        return _make_json_response({"message": "Not found"}, status_code=404)
      if url.endswith("/jobs/501/artifacts/report.sarif"):
        artifact_request_headers.append(dict(kwargs.get("headers") or {}))
        return _make_json_response(multi_finding_sarif)
      raise AssertionError(f"Unexpected GET {url}")

    def _route_post(url: str, **kwargs: Any) -> requests.Response:
      if f"/discussions/{'a' * 40}/notes" in url:
        body = kwargs["json"]["body"]
        posted_replies.append(("a" * 40, body))
        return _make_json_response(
            {"id": 300, "body": body}, status_code=201
        )
      raise AssertionError(f"Unexpected POST {url}")

    def _route_put(url: str, **kwargs: Any) -> requests.Response:
      if url.endswith("/notes/100"):
        body = kwargs["json"]["body"]
        updated_summaries.append(body)
        return _make_json_response({"id": 100, "body": body})
      raise AssertionError(f"Unexpected PUT {url}")

    with (
        mock.patch.object(requests.Session, "get", side_effect=_route_get),
        mock.patch.object(
            requests.Session, "post", side_effect=_route_post
        ),
        mock.patch.object(requests.Session, "put", side_effect=_route_put),
    ):
      observed_staged: dict[str, Any] = {}

      def _complete_verify(
          _timeout: int | None, cache: _GcsUriLocalCache
      ) -> Any:
        staged_doc = json.loads(
            cache.get_bytes("findings/f_e2e.sarif").decode("utf-8")
        )
        observed_staged["doc"] = staged_doc
        sarif_doc = helpers.single_finding_sarif("f_e2e", "app.py")
        sarif_doc["runs"][0]["results"][0]["properties"] = {
            "status": "DISMISSED",
            "dismiss_reason": "Input is sanitized before shell call.",
        }
        sarif_key = "tasks/verify-f_e2e/output/f_e2e.sarif"
        cache.put_bytes(sarif_key, json.dumps(sarif_doc).encode("utf-8"))
        cache.put_bytes(
            "tasks/verify-f_e2e/output/runner.log", b"cloudrun verify log\n"
        )
        receipt = launcher_cache.ExecutionReceipt(
            status="SUCCESS",
            exit_code=0,
            command="verify",
            task_id="verify-f_e2e",
            started_at="2026-11-18T12:00:00Z",
            completed_at="2026-11-18T12:00:01Z",
            duration_seconds=1.0,
            finding_count=1,
            artifacts={"sarif": sarif_key},
        )
        cache.put_receipt("verify-f_e2e", receipt)
        return types.SimpleNamespace(succeeded_count=1)

      state = self._patch_cloudrun_sdk(root, on_result=_complete_verify)
      exit_code, stdout, stderr = gitlab_helpers.run_cli(["verify"], env)

    self.assertEqual((exit_code, stdout), (0, ""))
    self.assertEqual(
        gitlab_helpers.run_git(repo_dir, "rev-parse", "HEAD"), head_sha
    )
    self.assertTrue(state["observed_adc_exists"])
    self.assertFalse(Path(state["observed_adc_path"]).exists())
    expected_prefix = (
        f"gs://cm-transit-bucket-01/gitlab/4242/prs/19/{head_sha}"
    )
    container_override = (
        state["run_job_request"].overrides.container_overrides[0]
    )
    self.assertEqual(
        list(container_override.args),
        ["--cache-uri", expected_prefix, "--task-id", "verify-f_e2e"],
    )
    override_text = json.dumps({
        "args": list(container_override.args),
        "env": [(var.name, var.value) for var in container_override.env],
    })
    self.assertNotIn(gitlab_helpers.SAMPLE_GITLAB_TOKEN, override_text)
    self.assertNotIn(gitlab_helpers.SAMPLE_JOB_TOKEN, override_text)
    self.assertNotIn(gitlab_helpers.SAMPLE_OIDC_TOKEN, override_text)

    staged_results = observed_staged["doc"]["runs"][0]["results"]
    self.assertEqual(len(staged_results), 1)
    self.assertEqual(staged_results[0]["ruleId"], "CWE-78")
    if hydration_mode == "artifact_store":
      self.assertEqual(
          staged_results[0]["message"]["text"],
          "Artifact-store command injection",
      )
      self.assertEqual(len(artifact_request_headers), 1)
      self.assertEqual(
          artifact_request_headers[0].get("JOB-TOKEN"),
          gitlab_helpers.SAMPLE_JOB_TOKEN,
      )
      self.assertNotIn("PRIVATE-TOKEN", artifact_request_headers[0])
      self.assertNotIn("falling back to trusted bot comments", stderr)
    else:
      self.assertIn("falling back to trusted bot comments", stderr)

    self.assertTrue(
        (repo_dir / "verified" / "finding-f_e2e.sarif").is_file()
    )
    _, tasks = _load_log_bundle(
        self,
        repo_dir,
        expected_mode="verify",
        expected_status="COMPLETED",
        expected_task_ids=("verify-f_e2e",),
    )
    self.assertEqual(tasks["verify-f_e2e"]["receipt"]["status"], "exported")
    self.assertEqual(tasks["verify-f_e2e"]["log"]["status"], "exported")
    self.assertEqual(
        (
            repo_dir / "cm-logs" / "tasks" / "verify-f_e2e" / "runner.log"
        ).read_bytes(),
        b"cloudrun verify log\n",
    )
    self.assertEqual(len(posted_replies), 1)
    reply_discussion_id, reply_body = posted_replies[0]
    self.assertEqual(reply_discussion_id, "a" * 40)
    self.assertIn("status:DISMISSED", reply_body)
    self.assertIn("Input is sanitized before shell call.", reply_body)
    self.assertIn(
        "[Pipeline job logs](https://gitlab.example.com/group/subgroup/"
        "project/-/jobs/88)",
        reply_body,
    )
    self.assertEqual(len(updated_summaries), 1)
    self.assertEqual(
        helpers.summary_cell(updated_summaries[0], "f_e2e"),
        formatting.CELL_DISMISSED,
    )
    self.assertEqual(
        helpers.summary_cell(updated_summaries[0], "f_unrequested"),
        formatting.CELL_PATCH,
    )


if __name__ == "__main__":
  unittest.main()
