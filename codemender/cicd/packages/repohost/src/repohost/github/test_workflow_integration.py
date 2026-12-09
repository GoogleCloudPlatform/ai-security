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

# Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0002
# Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0003
# Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0004
# Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0005
# Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0007
# Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0008
# Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0009
# Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0010

"""Hermetic integration tests wiring Workflow to real GitHubRepoHost & Launcher.

Exercises the core cross-boundary find, preflight, and verify lifecycles across:
- Real `Workflow` orchestrator
- Real `GitHubRepoHost` backed by an in-process simulated GitHub REST session
- Concrete `Launcher` subclass backed by a real `LocalArtifactCache`
- Real `InMemoryArtifactStore`
"""

from collections.abc import Mapping
import datetime
import json
from pathlib import Path
import re
import subprocess
import tempfile
import threading
from typing import Any
import unittest

from artifactstore.testing import InMemoryArtifactStore
from launcher.base import Launcher
from launcher.cache import ExecutionReceipt, LocalArtifactCache
from repohost.formatting import (
    CELL_DISMISSED,
    CELL_PATCH,
    CELL_SUGGESTED,
    STICKY_SUMMARY_MARKER,
    UNTESTED_NOTE,
    finding_tag,
    verify_tag,
)
from repohost.github.repo_host import GitHubRepoHost
from repohost.models import SecurityGateState
from repohost.workflow import (
    FindStatus,
    TriggerEvent,
    VerifyStatus,
    Workflow,
    WorkflowConfig,
)

_REPO_ID = "acme-sec/payment-service"
_PR_NUMBER = 42
_API_URL = "https://api.github.test"
_TOKEN = "ghs_integration_test_token"

_FP_TIER1 = "aabbcc112233"
_FP_TIER2_MULTI_HUNK = "ddeeff445566"
_FP_PROTECTED = "112233aabbcc"


def _utc_iso() -> str:
  ts = datetime.datetime.now(datetime.timezone.utc)
  return ts.isoformat().replace("+00:00", "Z")


def _git_env() -> dict[str, str]:
  return {
      "PATH": "/usr/bin:/bin",
      "HOME": "/tmp",
      "LANG": "C.UTF-8",
      "GIT_TERMINAL_PROMPT": "0",
      "GIT_CONFIG_NOSYSTEM": "1",
      "GIT_CONFIG_GLOBAL": "/dev/null",
      "GIT_AUTHOR_NAME": "Integration Test",
      "GIT_AUTHOR_EMAIL": "test@example.com",
      "GIT_COMMITTER_NAME": "Integration Test",
      "GIT_COMMITTER_EMAIL": "test@example.com",
  }


def _run_git(repo_dir: Path, *args: str) -> str:
  proc = subprocess.run(
      ["git", "-c", "core.fsmonitor=false", *args],
      cwd=repo_dir,
      env=_git_env(),
      check=True,
      capture_output=True,
      text=True,
  )
  return proc.stdout.strip()


def _init_temp_git_repo(repo_dir: Path) -> tuple[str, str]:
  """Creates a real two-commit git repository and returns (base_sha, head)."""
  repo_dir.mkdir(parents=True, exist_ok=True)
  _run_git(repo_dir, "init", "-b", "main")
  (repo_dir / "README.md").write_text("# Payment Service\n", encoding="utf-8")
  _run_git(repo_dir, "add", "README.md")
  _run_git(repo_dir, "commit", "-m", "Initial commit")
  base_sha = _run_git(repo_dir, "rev-parse", "--verify", "HEAD")

  _run_git(repo_dir, "checkout", "-b", "feat/security-endpoints")

  unpack_py = repo_dir / "src" / "archive" / "unpack.py"
  unpack_py.parent.mkdir(parents=True, exist_ok=True)
  unpack_py.write_text(
      "def extract_archive(tar, dest):\n"
      "  for member in tar.getmembers():\n"
      "    tar.extract(member, dest)\n",
      encoding="utf-8",
  )

  query_py = repo_dir / "src" / "db" / "query.py"
  query_py.parent.mkdir(parents=True, exist_ok=True)
  query_py.write_text(
      "def find_user(db, user_id):\n"
      "  return db.execute(f'SELECT * FROM users WHERE id = {user_id}')\n"
      "\n"
      "def helper_a():\n"
      "  return 1\n"
      "\n"
      "def helper_b():\n"
      "  return 2\n"
      "\n"
      "def find_order(db, order_id):\n"
      "  return db.execute(f'SELECT * FROM orders WHERE id = {order_id}')\n",
      encoding="utf-8",
  )

  workflow_yml = repo_dir / ".github" / "workflows" / "ci.yml"
  workflow_yml.parent.mkdir(parents=True, exist_ok=True)
  workflow_yml.write_text(
      "name: CI\non: [pull_request]\njobs:\n  test:\n    runs-on: ubuntu\n"
      "    steps:\n      - run: echo ${{ github.event.pull_request.title }}\n",
      encoding="utf-8",
  )

  _run_git(repo_dir, "add", ".")
  _run_git(repo_dir, "commit", "-m", "Add archive, query, and workflow")
  head_sha = _run_git(repo_dir, "rev-parse", "--verify", "HEAD")
  return base_sha, head_sha


def _parse_github_output(output_path: Path) -> dict[str, str]:
  """Parses GitHub Actions GITHUB_OUTPUT key=value and heredoc records."""
  if not output_path.exists():
    return {}
  parsed: dict[str, str] = {}
  lines = output_path.read_text(encoding="utf-8").splitlines()
  idx = 0
  while idx < len(lines):
    line = lines[idx]
    if "<<" in line:
      key, delimiter = line.split("<<", 1)
      idx += 1
      val_lines: list[str] = []
      while idx < len(lines) and lines[idx] != delimiter:
        val_lines.append(lines[idx])
        idx += 1
      parsed[key] = "\n".join(val_lines)
    elif "=" in line:
      key, val = line.split("=", 1)
      parsed[key] = val
    idx += 1
  return parsed


def _summary_cell(summary: str | None, finding_id: str) -> str | None:
  """Extracts the Fix Status table cell for finding_id from a summary body."""
  if not summary:
    return None
  for line in summary.splitlines():
    stripped = line.strip()
    if not stripped.startswith("|") or not stripped.endswith("|"):
      continue
    cells = [c.strip() for c in stripped.strip("|").split("|")]
    if cells and cells[0].strip("`") == finding_id:
      return cells[-1]
  return None


def _make_find_sarif(include_all: bool = True) -> dict[str, Any]:
  """Builds a realistic SARIF 2.1.0 report for integration testing."""
  results: list[dict[str, Any]] = [
      {
          "ruleId": "CWE-22",
          "level": "error",
          "message": {"text": "Arbitrary file write via tar extraction"},
          "partialFingerprints": {"primaryLocationLineHash": _FP_TIER1},
          "locations": [{
              "physicalLocation": {
                  "artifactLocation": {"uri": "src/archive/unpack.py"},
                  "region": {"startLine": 3, "endLine": 3},
              }
          }],
      },
  ]
  if include_all:
    results.extend([
        {
            "ruleId": "CWE-89",
            "level": "error",
            "message": {"text": "SQL injection in database helpers"},
            "partialFingerprints": {
                "primaryLocationLineHash": _FP_TIER2_MULTI_HUNK
            },
            "locations": [{
                "physicalLocation": {
                    "artifactLocation": {"uri": "src/db/query.py"},
                    "region": {"startLine": 2, "endLine": 2},
                }
            }],
        },
        {
            "ruleId": "CWE-78",
            "level": "warning",
            "message": {"text": "Workflow script injection via PR title"},
            "partialFingerprints": {
                "primaryLocationLineHash": _FP_PROTECTED
            },
            "locations": [{
                "physicalLocation": {
                    "artifactLocation": {"uri": ".github/workflows/ci.yml"},
                    "region": {"startLine": 7, "endLine": 7},
                }
            }],
        },
    ])
  return {
      "version": "2.1.0",
      "runs": [{
          "tool": {"driver": {"name": "CodeMender"}},
          "results": results,
      }],
  }


_DIFF_TIER1_UNPACK = (
    "diff --git a/src/archive/unpack.py b/src/archive/unpack.py\n"
    "--- a/src/archive/unpack.py\n"
    "+++ b/src/archive/unpack.py\n"
    "@@ -3,1 +3,1 @@\n"
    "-    tar.extract(member, dest)\n"
    "+    tar.extract(member, dest, filter='data')\n"
)

_DIFF_TIER2_MULTI_HUNK_QUERY = (
    "diff --git a/src/db/query.py b/src/db/query.py\n"
    "--- a/src/db/query.py\n"
    "+++ b/src/db/query.py\n"
    "@@ -2,1 +2,1 @@\n"
    "-  return db.execute(f'SELECT * FROM users WHERE id = {user_id}')\n"
    "+  return db.execute('SELECT * FROM users WHERE id = ?', (user_id,))\n"
    "@@ -11,1 +11,1 @@\n"
    "-  return db.execute(f'SELECT * FROM orders WHERE id = {order_id}')\n"
    "+  return db.execute('SELECT * FROM orders WHERE id = ?', (order_id,))\n"
)

_DIFF_PROTECTED_WORKFLOW = (
    "diff --git a/.github/workflows/ci.yml b/.github/workflows/ci.yml\n"
    "--- a/.github/workflows/ci.yml\n"
    "+++ b/.github/workflows/ci.yml\n"
    "@@ -7,1 +7,1 @@\n"
    "-      - run: echo ${{ github.event.pull_request.title }}\n"
    "+      - run: echo \"$PR_TITLE\"\n"
)

_DIFF_TIER2_MULTI_FILE_UNPACK = (
    "diff --git a/src/archive/unpack.py b/src/archive/unpack.py\n"
    "--- a/src/archive/unpack.py\n"
    "+++ b/src/archive/unpack.py\n"
    "@@ -3,1 +3,1 @@\n"
    "-    tar.extract(member, dest)\n"
    "+    tar.extract(member, dest, filter='data')\n"
    "diff --git a/tests/test_unpack.py b/tests/test_unpack.py\n"
    "--- /dev/null\n"
    "+++ b/tests/test_unpack.py\n"
    "@@ -0,0 +1,2 @@\n"
    "+def test_unpack_safe():\n"
    "+  assert True\n"
)


class _FakeHTTPResponse:
  """Minimal requests.Response stand-in for GitHubRepoHost REST calls."""

  def __init__(
      self,
      status_code: int,
      payload: Any = None,
      *,
      headers: dict[str, str] | None = None,
  ) -> None:
    self.status_code = status_code
    self._payload = payload
    self.headers = headers or {}
    self.links: dict[str, Any] = {}
    self.text = json.dumps(payload) if payload is not None else ""

  def json(self) -> Any:
    if self._payload is None:
      raise ValueError("No JSON payload")
    return self._payload


class _FakeGitHubSession:
  """Thread-safe in-process GitHub REST API simulator for integration tests."""

  def __init__(
      self,
      repo: str = _REPO_ID,
      pr_number: int = _PR_NUMBER,
      *,
      reject_inline_paths: set[str] | None = None,
  ) -> None:
    self.repo = repo
    self.pr_number = pr_number
    self.reject_inline_paths = set(reject_inline_paths or ())
    self._lock = threading.Lock()
    self._next_id = 1000
    self.review_comments: list[dict[str, Any]] = []
    self.issue_comments: list[dict[str, Any]] = []
    self.statuses: list[dict[str, Any]] = []
    self.reactions: list[tuple[str, str, str]] = []
    self.requests: list[tuple[str, str, Any]] = []

  def _alloc_id(self) -> int:
    self._next_id += 1
    return self._next_id

  def seed_review_comment(
      self,
      *,
      body: str,
      path: str = "src/archive/unpack.py",
      line: int | None = 3,
      subject_type: str | None = None,
      in_reply_to_id: int | None = None,
      is_bot: bool = True,
      created_at: str | None = None,
  ) -> dict[str, Any]:
    with self._lock:
      cid = self._alloc_id()
      ts = created_at or _utc_iso()
      item: dict[str, Any] = {
          "id": cid,
          "body": body,
          "path": path,
          "html_url": (
              f"https://github.com/{self.repo}/pull/{self.pr_number}"
              f"#discussion_r{cid}"
          ),
          "user": {
              "login": "codemender[bot]" if is_bot else "external-user",
              "type": "Bot" if is_bot else "User",
          },
          "created_at": ts,
          "updated_at": ts,
      }
      if line is not None:
        item["line"] = line
      if subject_type is not None:
        item["subject_type"] = subject_type
      if in_reply_to_id is not None:
        item["in_reply_to_id"] = in_reply_to_id
      self.review_comments.append(item)
      return item

  def seed_issue_comment(
      self,
      *,
      body: str,
      is_bot: bool = True,
      created_at: str | None = None,
  ) -> dict[str, Any]:
    with self._lock:
      cid = self._alloc_id()
      ts = created_at or _utc_iso()
      item: dict[str, Any] = {
          "id": cid,
          "body": body,
          "html_url": (
              f"https://github.com/{self.repo}/pull/{self.pr_number}"
              f"#issuecomment-{cid}"
          ),
          "user": {
              "login": "codemender[bot]" if is_bot else "external-user",
              "type": "Bot" if is_bot else "User",
          },
          "created_at": ts,
          "updated_at": ts,
      }
      self.issue_comments.append(item)
      return item

  def get(self, url: str, **_kwargs: Any) -> _FakeHTTPResponse:
    with self._lock:
      self.requests.append(("GET", url, None))
      base = f"{_API_URL}/repos/{self.repo}"
      if url.startswith(f"{base}/pulls/{self.pr_number}/comments"):
        return _FakeHTTPResponse(200, list(self.review_comments))
      if url.startswith(f"{base}/issues/{self.pr_number}/comments"):
        return _FakeHTTPResponse(200, list(self.issue_comments))
      return _FakeHTTPResponse(404, {"message": f"Not found: {url}"})

  def post(
      self, url: str, *, json: Any = None, **_kwargs: Any
  ) -> _FakeHTTPResponse:
    payload = dict(json or {})
    with self._lock:
      self.requests.append(("POST", url, payload))
      base = f"{_API_URL}/repos/{self.repo}"

      # 1. Create review comment (inline or file-level)
      if url == f"{base}/pulls/{self.pr_number}/comments":
        is_line_level = "line" in payload and payload.get("subject_type") != (
            "file"
        )
        if is_line_level and payload.get("path") in self.reject_inline_paths:
          return _FakeHTTPResponse(
              422, {"message": "Validation Failed: line outside diff hunk"}
          )
        cid = self._alloc_id()
        ts = _utc_iso()
        item: dict[str, Any] = {
            "id": cid,
            "body": payload.get("body", ""),
            "path": payload.get("path", ""),
            "commit_id": payload.get("commit_id", ""),
            "html_url": (
                f"https://github.com/{self.repo}/pull/{self.pr_number}"
                f"#discussion_r{cid}"
            ),
            "user": {"login": "codemender[bot]", "type": "Bot"},
            "created_at": ts,
            "updated_at": ts,
        }
        if "line" in payload:
          item["line"] = payload["line"]
        if "subject_type" in payload:
          item["subject_type"] = payload["subject_type"]
        self.review_comments.append(item)
        return _FakeHTTPResponse(201, item)

      # 2. Reply to a PR review comment
      reply_match = re.fullmatch(
          rf"{re.escape(base)}/pulls/{self.pr_number}/comments/(\d+)/replies",
          url,
      )
      if reply_match:
        parent_id = int(reply_match.group(1))
        parent = next(
            (c for c in self.review_comments if c.get("id") == parent_id),
            None,
        )
        cid = self._alloc_id()
        ts = _utc_iso()
        item = {
            "id": cid,
            "body": payload.get("body", ""),
            "in_reply_to_id": parent_id,
            "html_url": (
                f"https://github.com/{self.repo}/pull/{self.pr_number}"
                f"#discussion_r{cid}"
            ),
            "user": {"login": "codemender[bot]", "type": "Bot"},
            "created_at": ts,
            "updated_at": ts,
        }
        if parent is not None:
          for key in ("path", "commit_id", "line", "position", "subject_type"):
            if key in parent:
              item[key] = parent[key]
        self.review_comments.append(item)
        return _FakeHTTPResponse(201, item)

      # 3. Create PR issue comment (sticky summary)
      if url == f"{base}/issues/{self.pr_number}/comments":
        cid = self._alloc_id()
        ts = _utc_iso()
        item = {
            "id": cid,
            "body": payload.get("body", ""),
            "html_url": (
                f"https://github.com/{self.repo}/pull/{self.pr_number}"
                f"#issuecomment-{cid}"
            ),
            "user": {"login": "codemender[bot]", "type": "Bot"},
            "created_at": ts,
            "updated_at": ts,
        }
        self.issue_comments.append(item)
        return _FakeHTTPResponse(201, item)

      # 4. Create commit status (security gate)
      status_match = re.fullmatch(
          rf"{re.escape(base)}/statuses/([0-9a-fA-F]+)", url
      )
      if status_match:
        record = {"sha": status_match.group(1), **payload}
        self.statuses.append(record)
        return _FakeHTTPResponse(201, record)

      # 5. Reactions on review or issue comments
      pull_react = re.fullmatch(
          rf"{re.escape(base)}/pulls/comments/(\d+)/reactions", url
      )
      if pull_react:
        cid_str = pull_react.group(1)
        if any(str(c["id"]) == cid_str for c in self.review_comments):
          self.reactions.append(("pull", cid_str, payload.get("content", "")))
          return _FakeHTTPResponse(201, {"content": payload.get("content", "")})
        return _FakeHTTPResponse(404, {"message": "Review comment not found"})

      issue_react = re.fullmatch(
          rf"{re.escape(base)}/issues/comments/(\d+)/reactions", url
      )
      if issue_react:
        cid_str = issue_react.group(1)
        self.reactions.append(("issue", cid_str, payload.get("content", "")))
        return _FakeHTTPResponse(201, {"content": payload.get("content", "")})

      return _FakeHTTPResponse(404, {"message": f"Unhandled POST: {url}"})

  def patch(
      self, url: str, *, json: Any = None, **_kwargs: Any
  ) -> _FakeHTTPResponse:
    payload = dict(json or {})
    with self._lock:
      self.requests.append(("PATCH", url, payload))
      base = f"{_API_URL}/repos/{self.repo}"
      patch_match = re.fullmatch(
          rf"{re.escape(base)}/issues/comments/(\d+)", url
      )
      if patch_match:
        cid = int(patch_match.group(1))
        for item in self.issue_comments:
          if item["id"] == cid:
            item["body"] = payload.get("body", item["body"])
            item["updated_at"] = _utc_iso()
            return _FakeHTTPResponse(200, dict(item))
        return _FakeHTTPResponse(404, {"message": f"Comment {cid} not found"})
      return _FakeHTTPResponse(404, {"message": f"Unhandled PATCH: {url}"})


class _IntegrationLauncher(Launcher):
  """Concrete Launcher backed by LocalArtifactCache via _dispatch_worker()."""

  def __init__(
      self,
      cache: LocalArtifactCache,
      *,
      find_sarif: dict[str, Any] | None = None,
      fix_diffs_by_fp: Mapping[str, str] | None = None,
      verify_status: str = "DISMISSED",
      verify_dismiss_reason: str = (
          "Tar extraction now passes filter='data'; path traversal blocked."
      ),
  ) -> None:
    super().__init__(cache=cache)
    self._find_sarif = find_sarif or _make_find_sarif()
    self._fix_diffs_by_fp = dict(fix_diffs_by_fp or {})
    self._verify_status = verify_status
    self._verify_dismiss_reason = verify_dismiss_reason
    self._lock = threading.Lock()
    self.observed_task_ids: list[str] = []
    self.observed_verify_sarifs: dict[str, dict[str, Any]] = {}

  def _dispatch_worker(
      self,
      task_id: str,
      timeout_seconds: int | None = None,
  ) -> int:
    del timeout_seconds
    assert self.cache is not None
    now = _utc_iso()
    manifest = self.cache.get_manifest(task_id)
    with self._lock:
      self.observed_task_ids.append(task_id)

    if task_id == "find":
      assert self.cache.exists("shared/repo.bundle")
      sarif_bytes = json.dumps(self._find_sarif, indent=2).encode("utf-8")
      self.cache.put_bytes("tasks/find/output/report.sarif", sarif_bytes)
      self.cache.put_bytes("tasks/find/output/runner.log", b"find ok\n")
      self.cache.put_receipt(
          task_id,
          ExecutionReceipt(
              status="SUCCESS",
              exit_code=0,
              command="find-diff",
              task_id=task_id,
              started_at=now,
              completed_at=now,
              duration_seconds=0.1,
              finding_count=len(self._find_sarif["runs"][0]["results"]),
              artifacts={
                  "sarif": "tasks/find/output/report.sarif",
                  "log": "tasks/find/output/runner.log",
              },
          ),
      )
      return 0

    if task_id.startswith("fix-"):
      fid = task_id.removeprefix("fix-")
      finding_key = manifest.finding_key or f"findings/{fid}.sarif"
      staged_doc = json.loads(
          self.cache.get_bytes(finding_key).decode("utf-8")
      )
      first_res = staged_doc["runs"][0]["results"][0]
      fp = (first_res.get("partialFingerprints") or {}).get(
          "primaryLocationLineHash", fid
      )
      diff_text = self._fix_diffs_by_fp.get(fp, "")
      self.cache.put_bytes(
          f"tasks/{task_id}/output/{fid}.diff", diff_text.encode("utf-8")
      )
      self.cache.put_bytes(
          f"tasks/{task_id}/output/runner.log",
          f"fix generated for {fp}\n".encode("utf-8"),
      )
      self.cache.put_receipt(
          task_id,
          ExecutionReceipt(
              status="SUCCESS",
              exit_code=0,
              command="fix",
              task_id=task_id,
              started_at=now,
              completed_at=now,
              duration_seconds=0.1,
              finding_count=1,
              artifacts={
                  "diff": f"tasks/{task_id}/output/{fid}.diff",
                  "log": f"tasks/{task_id}/output/runner.log",
              },
          ),
      )
      return 0

    if task_id.startswith("verify-"):
      assert self.cache.exists("shared/repo.bundle")
      fid = task_id.removeprefix("verify-")
      finding_key = manifest.finding_key or f"findings/{fid}.sarif"
      staged_doc = json.loads(
          self.cache.get_bytes(finding_key).decode("utf-8")
      )
      with self._lock:
        self.observed_verify_sarifs[fid] = staged_doc

      verified_doc = json.loads(json.dumps(staged_doc))
      verified_doc["runs"][0]["results"][0]["properties"] = {
          "status": self._verify_status,
          "dismiss_reason": self._verify_dismiss_reason,
      }
      out_key = f"tasks/{task_id}/output/{fid}.sarif"
      self.cache.put_bytes(
          out_key, json.dumps(verified_doc, indent=2).encode("utf-8")
      )
      self.cache.put_bytes(
          f"tasks/{task_id}/output/runner.log",
          f"verify {fid}: {self._verify_status}\n".encode("utf-8"),
      )
      self.cache.put_receipt(
          task_id,
          ExecutionReceipt(
              status="SUCCESS",
              exit_code=0,
              command="verify",
              task_id=task_id,
              started_at=now,
              completed_at=now,
              duration_seconds=0.1,
              finding_count=1,
              artifacts={
                  "sarif": out_key,
                  "log": f"tasks/{task_id}/output/runner.log",
              },
          ),
      )
      return 0

    raise AssertionError(f"Unexpected worker task_id: {task_id!r}")


class TestWorkflowGitHubLauncherIntegration(unittest.TestCase):
  """End-to-end integration tests across Workflow, GitHubRepoHost, Launcher."""

  def setUp(self) -> None:
    self._tmp = tempfile.TemporaryDirectory()
    self.root = Path(self._tmp.name)
    self.repo_dir = self.root / "repo"
    self.cache_dir = self.root / "cache"
    self.output_file = self.root / "github_output.txt"
    self.base_sha, self.head_sha = _init_temp_git_repo(self.repo_dir)
    self.cache = LocalArtifactCache(self.cache_dir)
    self.config = WorkflowConfig(
        workspace_dir=self.repo_dir,
        fail_on_findings=True,
        max_parallel=2,
        verify_lock_ttl_seconds=1800,
        max_concurrent_verifies=2,
    )

  def tearDown(self) -> None:
    self._tmp.cleanup()

  def _make_github_host(
      self,
      session: _FakeGitHubSession,
      *,
      output_file: Path | None = None,
  ) -> GitHubRepoHost:
    out_path = output_file or self.output_file
    event_payload = {
        "pull_request": {
            "number": _PR_NUMBER,
            "base": {
                "sha": self.base_sha,
                "ref": "main",
                "repo": {"full_name": _REPO_ID},
            },
            "head": {
                "sha": self.head_sha,
                "ref": "feat/security-endpoints",
                "repo": {"full_name": _REPO_ID},
            },
        },
        "repository": {"full_name": _REPO_ID},
    }
    return GitHubRepoHost(
        token=_TOKEN,
        event=event_payload,
        env={
            "GITHUB_OUTPUT": str(out_path),
            "GITHUB_RUN_ID": "99001",
            "GITHUB_SERVER_URL": "https://github.com",
        },
        api_url=_API_URL,
        session=session,  # type: ignore[arg-type]
    )

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0002
  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0003
  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0007
  def test_run_find_end_to_end_multi_file_patch_anchors_and_deduplicates(self):
    cases = [
        ("line_anchored", set(), 3, None),
        ("http_422_file_fallback", {"src/archive/unpack.py"}, None, "file"),
    ]
    for label, reject_paths, expected_line, expected_subject_type in cases:
      with self.subTest(case=label):
        session = _FakeGitHubSession(reject_inline_paths=reject_paths)
        cache_dir = self.root / f"cache_multifile_{label}"
        local_cache = LocalArtifactCache(cache_dir)
        launcher = _IntegrationLauncher(
            local_cache,
            find_sarif=_make_find_sarif(include_all=False),
            fix_diffs_by_fp={_FP_TIER1: _DIFF_TIER2_MULTI_FILE_UNPACK},
        )
        host = self._make_github_host(session)

        outcome1 = Workflow(host, launcher, self.config).run_find()
        self.assertTrue(outcome1.ok)
        self.assertEqual(len(session.review_comments), 1)
        patch_comment = session.review_comments[0]
        self.assertEqual(patch_comment["path"], "src/archive/unpack.py")
        self.assertEqual(patch_comment.get("line"), expected_line)
        self.assertEqual(
            patch_comment.get("subject_type"), expected_subject_type
        )
        self.assertIn(finding_tag(_FP_TIER1), patch_comment["body"])
        self.assertIn("2 files", patch_comment["body"])
        self.assertNotIn("```suggestion", patch_comment["body"])
        self.assertEqual(patch_comment["body"].count("<details>"), 1)
        self.assertEqual(
            _summary_cell(session.issue_comments[0]["body"], _FP_TIER1),
            f"[{CELL_PATCH}]({patch_comment['html_url']})",
        )

        # Second find run deduplicates the posted multi-file patch comment
        # without dispatching another fix task and preserves its clickable link.
        launcher.observed_task_ids.clear()
        outcome2 = Workflow(host, launcher, self.config).run_find()
        self.assertTrue(outcome2.ok)
        self.assertEqual(launcher.observed_task_ids, ["find"])
        self.assertEqual(len(session.review_comments), 1)
        self.assertEqual(
            _summary_cell(session.issue_comments[0]["body"], _FP_TIER1),
            f"[{CELL_PATCH}]({patch_comment['html_url']})",
        )

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0008
  def test_run_preflight_end_to_end_discovers_parent_trust_and_fails_closed(
      self,
  ):
    session = _FakeGitHubSession()
    bot_finding = session.seed_review_comment(
        body=(
            f"{finding_tag(_FP_TIER1)}\n"
            "Fix for CWE-22: Arbitrary file write via tar extraction\n\n"
            "```suggestion\n    tar.extract(member, dest, filter='data')\n```"
        ),
        path="src/archive/unpack.py",
        line=3,
        is_bot=True,
    )
    human_spoof = session.seed_review_comment(
        body=f"{finding_tag(_FP_TIER1)}\nSpoofed human finding comment",
        path="src/archive/unpack.py",
        line=3,
        is_bot=False,
    )
    bot_summary = session.seed_issue_comment(
        body=f"{STICKY_SUMMARY_MARKER}\n## CodeMender Scan Summary\n",
        is_bot=True,
    )
    launcher = _IntegrationLauncher(self.cache)

    # 1. Human parent comment is filtered out by GitHubRepoHost and MUST fail
    # closed when parent_is_trusted_bot is None.
    out_human = self.root / "output_human_parent.txt"
    host_human = self._make_github_host(session, output_file=out_human)
    res_human = Workflow(host_human, launcher, self.config).run_preflight(
        TriggerEvent(
            event_type="pull_request_review_comment",
            change_id=str(_PR_NUMBER),
            comment_id="9001",
            parent_comment_id=str(human_spoof["id"]),
            comment_body="@codemender verify",
            finding_id=_FP_TIER1,
            actor="reviewer-alice",
            actor_association="MEMBER",
            parent_is_trusted_bot=None,
        )
    )
    self.assertFalse(res_human.should_run)
    self.assertEqual(
        _parse_github_output(out_human).get("should_run"), "false"
    )
    self.assertEqual(len(session.reactions), 0)

    # 2. Bot summary comment (not a finding thread) and mismatched finding_id
    # MUST also be rejected.
    for label, parent_id, fid in (
        ("bot-summary", str(bot_summary["id"]), _FP_TIER1),
        ("finding-mismatch", str(bot_finding["id"]), _FP_TIER2_MULTI_HUNK),
    ):
      with self.subTest(case=label):
        out_bad = self.root / f"output_{label}.txt"
        host_bad = self._make_github_host(session, output_file=out_bad)
        res_bad = Workflow(host_bad, launcher, self.config).run_preflight(
            TriggerEvent(
                event_type="pull_request_review_comment",
                change_id=str(_PR_NUMBER),
                comment_id="9002",
                parent_comment_id=parent_id,
                comment_body="@codemender verify",
                finding_id=fid,
                actor="reviewer-alice",
                actor_association="MEMBER",
                parent_is_trusted_bot=None,
            )
        )
        self.assertFalse(res_bad.should_run)
        self.assertEqual(
            _parse_github_output(out_bad).get("should_run"), "false"
        )
    self.assertEqual(len(session.reactions), 0)

    # 3. Genuine bot finding thread IS discovered via GitHubRepoHost and
    # authorized when parent_is_trusted_bot is None.
    reviewer_reply = session.seed_review_comment(
        body="@codemender verify",
        in_reply_to_id=bot_finding["id"],
        is_bot=False,
    )
    reply_cid = str(reviewer_reply["id"])
    out_ok = self.root / "output_bot_parent_ok.txt"
    host_ok = self._make_github_host(session, output_file=out_ok)
    res_ok = Workflow(host_ok, launcher, self.config).run_preflight(
        TriggerEvent(
            event_type="pull_request_review_comment",
            change_id=str(_PR_NUMBER),
            comment_id=reply_cid,
            parent_comment_id=str(bot_finding["id"]),
            comment_body="@codemender verify",
            finding_id=_FP_TIER1,
            actor="reviewer-alice",
            actor_association="MEMBER",
            parent_is_trusted_bot=None,
        )
    )
    self.assertTrue(res_ok.should_run)
    self.assertTrue(res_ok.verify_reply_id)
    self.assertEqual(_parse_github_output(out_ok).get("should_run"), "true")
    self.assertIn(("pull", reply_cid, "eyes"), session.reactions)

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0002
  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0003
  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0004
  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0005
  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0007
  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0008
  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0009
  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0010
  def test_full_lifecycle_find_preflight_verify_and_reverify_block(self):
    session = _FakeGitHubSession()
    launcher = _IntegrationLauncher(
        self.cache,
        find_sarif=_make_find_sarif(include_all=True),
        fix_diffs_by_fp={
            _FP_TIER1: _DIFF_TIER1_UNPACK,
            _FP_TIER2_MULTI_HUNK: _DIFF_TIER2_MULTI_HUNK_QUERY,
            _FP_PROTECTED: _DIFF_PROTECTED_WORKFLOW,
        },
    )

    # Stage 1: run_find() populates LocalArtifactCache, GitHub review comments
    # (Tier 1 suggestion, Tier 2 multi-hunk patch, protected-file downgrade),
    # sticky summary (1 POST + PATCHes), and commit statuses (pending->failure).
    find_host = self._make_github_host(session)
    find_outcome = Workflow(find_host, launcher, self.config).run_find()
    self.assertTrue(find_outcome.ok)
    self.assertEqual(find_outcome.status, FindStatus.ACTIONABLE)
    self.assertEqual(find_outcome.gate_state, SecurityGateState.FAILURE)
    self.assertEqual(
        find_outcome.finding_ids,
        [_FP_TIER1, _FP_TIER2_MULTI_HUNK, _FP_PROTECTED],
    )

    scan_meta = self.cache.get_scan_meta()
    self.assertEqual(
        scan_meta.finding_ids,
        ("finding-001", "finding-002", "finding-003"),
    )
    self.assertTrue(self.cache.exists("shared/repo.bundle"))
    for norm_id in scan_meta.finding_ids:
      self.assertTrue(self.cache.exists(f"findings/{norm_id}.sarif"))

    by_path = {c["path"]: c for c in session.review_comments}
    tier1_comment = by_path["src/archive/unpack.py"]
    tier2_comment = by_path["src/db/query.py"]
    protected_comment = by_path[".github/workflows/ci.yml"]
    self.assertEqual(tier1_comment["line"], 3)
    self.assertEqual(tier1_comment["body"].count("```suggestion"), 1)
    self.assertNotIn("<details>", tier1_comment["body"])
    self.assertIn(UNTESTED_NOTE, tier1_comment["body"])
    self.assertEqual(tier2_comment["line"], 2)
    self.assertIsNone(tier2_comment.get("subject_type"))
    self.assertNotIn("```suggestion", tier2_comment["body"])
    self.assertEqual(tier2_comment["body"].count("<details>"), 1)
    self.assertEqual(tier2_comment["body"].count("```diff"), 1)
    self.assertEqual(protected_comment["line"], 7)
    self.assertNotIn("```suggestion", protected_comment["body"])
    self.assertEqual(protected_comment["body"].count("<details>"), 1)
    self.assertEqual(len(session.issue_comments), 1)
    summary_id = session.issue_comments[0]["id"]
    self.assertIn(STICKY_SUMMARY_MARKER, session.issue_comments[0]["body"])
    self.assertEqual(
        _summary_cell(session.issue_comments[0]["body"], _FP_TIER1),
        f"[{CELL_SUGGESTED}]({tier1_comment['html_url']})",
    )
    self.assertEqual(
        [s["state"] for s in session.statuses], ["pending", "failure"]
    )
    self.assertEqual(session.statuses[-1]["sha"], self.head_sha)
    cid = str(tier1_comment["id"])

    # Stage 2: run_preflight() authorizes verification and acquires lock.
    pre_out = self.root / "chain_preflight.txt"
    pre_host = self._make_github_host(session, output_file=pre_out)
    reviewer_reply = session.seed_review_comment(
        body="@codemender verify",
        in_reply_to_id=tier1_comment["id"],
        is_bot=False,
    )
    reply_cid = str(reviewer_reply["id"])
    trigger = TriggerEvent(
        event_type="pull_request_review_comment",
        change_id=str(_PR_NUMBER),
        comment_id=reply_cid,
        parent_comment_id=cid,
        comment_body="@codemender verify",
        finding_id=_FP_TIER1,
        actor="dev-bob",
        actor_association="MEMBER",
        parent_is_trusted_bot=None,
    )
    pre_res = Workflow(pre_host, launcher, self.config).run_preflight(trigger)
    self.assertTrue(pre_res.should_run)
    pre_outputs = _parse_github_output(pre_out)
    self.assertEqual(pre_outputs.get("should_run"), "true")
    verify_reply_id = pre_outputs["verify_reply_id"]
    self.assertIn(("pull", reply_cid, "eyes"), session.reactions)

    # Stage 3: run_verify() hydrates from the real find comments via Tier 2
    # fallback, stages reconstructed SARIF in LocalArtifactCache, skips
    # duplicate eyes/in-progress reply, and PATCHes sticky summary to Dismissed.
    ver_out = self.root / "chain_verify.txt"
    ver_host = self._make_github_host(session, output_file=ver_out)
    ver_cache = LocalArtifactCache(self.root / "verify_cache")
    ver_launcher = _IntegrationLauncher(ver_cache)
    ver_wf = Workflow(
        ver_host,
        ver_launcher,
        self.config,
        artifact_store=InMemoryArtifactStore(),
    )
    reactions_before_verify = len(session.reactions)
    ver_res = ver_wf.run_verify(
        comment_id=cid,
        finding_id=_FP_TIER1,
        verify_reply_id=verify_reply_id,
    )
    self.assertTrue(ver_res.ok)
    self.assertEqual(ver_res.status, VerifyStatus.DISMISSED)
    self.assertTrue(ver_res.dismissed)
    self.assertTrue(ver_cache.exists("shared/repo.bundle"))
    self.assertEqual(len(session.reactions), reactions_before_verify)
    self.assertEqual(_parse_github_output(ver_out), {"dismissed": "true"})

    staged_sarif = ver_launcher.observed_verify_sarifs[_FP_TIER1]
    result0 = staged_sarif["runs"][0]["results"][0]
    self.assertEqual(result0["ruleId"], "CWE-22")
    self.assertEqual(
        result0["locations"][0]["physicalLocation"]["artifactLocation"]["uri"],
        "src/archive/unpack.py",
    )

    replies = [
        c
        for c in session.review_comments
        if c.get("in_reply_to_id") == tier1_comment["id"]
        and c["user"]["type"] == "Bot"
    ]
    self.assertEqual(len(replies), 2)
    self.assertIn(verify_tag("in-progress", _FP_TIER1), replies[0]["body"])
    self.assertIn(
        verify_tag("done", _FP_TIER1, "DISMISSED"), replies[1]["body"]
    )
    self.assertTrue(
        any(
            m == "PATCH" and u.endswith(f"/issues/comments/{summary_id}")
            for m, u, _ in session.requests
        )
    )

    summary_body = session.issue_comments[0]["body"]
    self.assertEqual(_summary_cell(summary_body, _FP_TIER1), CELL_DISMISSED)
    self.assertEqual(
        _summary_cell(summary_body, _FP_TIER2_MULTI_HUNK),
        f"[{CELL_PATCH}]({tier2_comment['html_url']})",
    )
    self.assertEqual(
        _summary_cell(summary_body, _FP_PROTECTED),
        f"[{CELL_PATCH}]({protected_comment['html_url']})",
    )

    # Stage 4: subsequent run_preflight() on the remediated finding is blocked.
    re_out = self.root / "chain_reverify.txt"
    re_host = self._make_github_host(session, output_file=re_out)
    re_res = Workflow(re_host, launcher, self.config).run_preflight(trigger)
    self.assertFalse(re_res.should_run)
    self.assertEqual(_parse_github_output(re_out).get("should_run"), "false")

    # Stage 5: once a subsequent push outdates the diff thread (line=None, even
    # with GitHub REST 2022-11-28's stale position=1), old DISMISSED verdicts
    # do not carry over to block fresh verification.
    for comment in session.review_comments:
      if (
          comment.get("id") == tier1_comment["id"]
          or comment.get("in_reply_to_id") == tier1_comment["id"]
      ):
        comment["line"] = None
        comment["position"] = 1
    push_out = self.root / "chain_after_push.txt"
    push_host = self._make_github_host(session, output_file=push_out)
    push_res = Workflow(push_host, launcher, self.config).run_preflight(trigger)
    self.assertTrue(push_res.should_run)
    self.assertEqual(_parse_github_output(push_out).get("should_run"), "true")


if __name__ == "__main__":
  unittest.main()
