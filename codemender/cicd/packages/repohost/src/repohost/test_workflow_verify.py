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

# Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0004
# Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0007
# Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0009
# Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0010
# Governing: docs/openspec/specs/tech/components/launcher/spec.md#req-0002
# Governing: docs/openspec/specs/tech/components/launcher/spec.md#req-0005

"""Unit tests for Workflow.run_verify hydration, staging, and replies."""

from collections.abc import Sequence
import hashlib
import json
from pathlib import Path
import tempfile
from typing import Any, Optional
import unittest
from unittest.mock import MagicMock, patch

from artifactstore.testing import InMemoryArtifactStore
from codemender.cm import Finding
from codemender.sarif import SarifDocument
from launcher import validators
from launcher.base import Launcher, LauncherError
from launcher.cache import safe_git_run
from launcher.cache.local import LocalArtifactCache
from launcher.cache.models import ExecutionReceipt
from repohost.formatting import (
    CELL_DISMISSED,
    CELL_PATCH,
    CELL_SUGGESTED,
    STICKY_SUMMARY_MARKER,
    VERIFY_TAG_RE,
    default_render_summary,
    verify_tag,
)
from repohost.models import (
    Comment,
    RepoHostError,
)
from repohost.store import ArtifactStoreError
from repohost.test_workflow_helpers import (
    RecordingLauncher,
    WorkflowCaseBase,
    make_change_context,
    make_comment,
    make_sarif,
    make_sticky_summary_comment,
    make_verify_outcome,
    summary_cell,
)
from repohost import export as repohost_export
from repohost import workflow as workflow_mod
from repohost.export import verify_cache_id
from repohost.testing import InMemoryRepoHost
from repohost.workflow import (
    VerifyStatus,
    Workflow,
    WorkflowConfig,
    WorkflowVerifyOutcome,
)


def sample_sarif(finding_id: str = "finding_001") -> dict[str, Any]:
  """Builds a canonical single-result SARIF dict for verify tests."""
  return make_sarif(
      [{
          "fingerprint": finding_id,
          "path": "src/archive/unpack.py",
          "line": 18,
          "end_line": 19,
          "rule_id": "CWE-78",
          "level": "error",
          "message": "OS Command Injection in unpack.py",
      }],
      include_rules=True,
  )


def init_git_repo(repo_dir: Path) -> tuple[str, str]:
  """Creates a 2-commit Git repository and returns ``(base_sha, head_sha)``."""
  repo_dir.mkdir(parents=True, exist_ok=True)
  safe_git_run(["init", "-b", "main"], cwd=repo_dir, check=True)
  (repo_dir / "README.md").write_text("base\n", encoding="utf-8")
  safe_git_run(["add", "."], cwd=repo_dir, check=True)
  safe_git_run(["commit", "-m", "base commit"], cwd=repo_dir, check=True)
  base_sha = (
      safe_git_run(["rev-parse", "HEAD"], cwd=repo_dir, check=True)
      .stdout.decode("utf-8")
      .strip()
  )

  safe_git_run(["checkout", "-b", "feature"], cwd=repo_dir, check=True)
  target = repo_dir / "src" / "archive" / "unpack.py"
  target.parent.mkdir(parents=True, exist_ok=True)
  target.write_text("import os\nos.system('id')\n", encoding="utf-8")
  safe_git_run(["add", "."], cwd=repo_dir, check=True)
  safe_git_run(["commit", "-m", "feature commit"], cwd=repo_dir, check=True)
  head_sha = (
      safe_git_run(["rev-parse", "HEAD"], cwd=repo_dir, check=True)
      .stdout.decode("utf-8")
      .strip()
  )
  return base_sha, head_sha


def clone_staged_bundle(
    cache: LocalArtifactCache, work_root: Path
) -> tuple[str, Path]:
  """Clones ``shared/repo.bundle`` via ``Worker._prepare_workspace`` steps."""
  bundle_dest = work_root / "repo.bundle"
  clone_dir = work_root / "cloned"
  cache.get_repo_archive(bundle_dest)
  safe_git_run(
      ["clone", "--quiet", str(bundle_dest), str(clone_dir)],
      cwd=work_root,
      check=True,
  )
  safe_git_run(
      ["fetch", "--quiet", "origin", "+refs/*:refs/*"],
      cwd=clone_dir,
      check=True,
  )
  safe_git_run(
      ["checkout", "--quiet", "--detach", "HEAD"],
      cwd=clone_dir,
      check=True,
  )
  cloned_head = (
      safe_git_run(["rev-parse", "HEAD"], cwd=clone_dir, check=True)
      .stdout.decode("utf-8")
      .strip()
  )
  return cloned_head, clone_dir


class _RealVerifyLauncher(Launcher):
  """Concrete Launcher subclass simulating a verify worker over real cache."""

  def __init__(
      self,
      cache: LocalArtifactCache,
      *,
      clone_root: Path | None = None,
      dismiss_reason: str = "Patched upstream",
  ) -> None:
    super().__init__(cache=cache)
    self.clone_root = clone_root
    self.dismiss_reason = dismiss_reason
    self.dispatched_tasks: list[str] = []
    self.staged_sarifs: list[dict[str, Any]] = []
    self.cloned_heads: list[str] = []
    self.stop_called = False

  def stop(self) -> None:
    self.stop_called = True

  def _dispatch_worker(
      self, task_id: str, timeout_seconds: Optional[int] = None
  ) -> int:
    del timeout_seconds
    assert isinstance(self.cache, LocalArtifactCache)
    self.dispatched_tasks.append(task_id)
    assert self.cache.exists("shared/repo.bundle")
    if self.clone_root is not None:
      cloned_head, cloned_dir = clone_staged_bundle(
          self.cache, self.clone_root
      )
      assert (cloned_dir / "src" / "archive" / "unpack.py").is_file()
      self.cloned_heads.append(cloned_head)
    manifest = self.cache.get_manifest(task_id)
    assert manifest.finding_key is not None
    raw = self.cache.get_bytes(manifest.finding_key)
    staged_doc = json.loads(raw.decode("utf-8"))
    self.staged_sarifs.append(staged_doc)
    staged_doc["runs"][0]["results"][0]["properties"] = {
        "status": "DISMISSED",
        "dismiss_reason": self.dismiss_reason,
    }
    out_key = f"tasks/{task_id}/output/verified.sarif"
    self.cache.put_bytes(out_key, json.dumps(staged_doc).encode("utf-8"))
    self.cache.put_receipt(
        task_id,
        ExecutionReceipt(
            status="SUCCESS",
            exit_code=0,
            command="verify",
            task_id=task_id,
            started_at="2026-01-01T00:00:00Z",
            completed_at="2026-01-01T00:00:01Z",
            duration_seconds=1.0,
            finding_count=1,
            artifacts={"sarif": out_key},
        ),
    )
    return 0


class TestWorkflowVerifyHydrationAndReplies(unittest.TestCase):
  """Tests for SARIF hydration/staging (REQ-0010) and verify UX (REQ-0004)."""

  def setUp(self) -> None:
    self.temp_dir = tempfile.TemporaryDirectory()
    self.workspace = Path(self.temp_dir.name) / "repo"
    self.workspace.mkdir(parents=True, exist_ok=True)
    self.cache = LocalArtifactCache(Path(self.temp_dir.name) / "cache")
    self.change_ctx = make_change_context(change_id="123")
    self.config = WorkflowConfig(workspace_dir=self.workspace)

  def tearDown(self) -> None:
    self.temp_dir.cleanup()

  def load_staged_finding(self, cache_id: str) -> Finding:
    staged = json.loads(
        self.cache.get_bytes(f"findings/{cache_id}.sarif").decode("utf-8")
    )
    parsed = SarifDocument.from_dict(staged).to_findings()
    self.assertEqual(len(parsed), 1)
    return parsed[0]

  def make_store(
      self, finding_id: str = "finding_001"
  ) -> InMemoryArtifactStore:
    return InMemoryArtifactStore(
        {finding_id: sample_sarif(finding_id)}, default_change_id="123"
    )

  def run_verify_case(
      self,
      finding_id: str = "finding_001",
      *,
      comment_id: str = "c100",
      status: str = "DISMISSED",
      dismiss_reason: str = "",
      existing: Sequence[Comment] = (),
      store: Any = None,
      use_default_store: bool = False,
      verify_reply_id: Optional[str] = None,
      wrap_host: bool = False,
      cache: Any = "DEFAULT",
  ) -> tuple[Any, RecordingLauncher, WorkflowVerifyOutcome]:
    raw_host = InMemoryRepoHost(
        change_context=self.change_ctx, existing_comments=list(existing)
    )
    host: Any = MagicMock(wraps=raw_host) if wrap_host else raw_host
    resolved_cache = self.cache if cache == "DEFAULT" else cache
    launcher = RecordingLauncher(
        cache=resolved_cache,
        outcomes=[
            make_verify_outcome(
                finding_id, status=status, dismiss_reason=dismiss_reason
            )
        ],
    )
    resolved_store = (
        self.make_store(finding_id) if use_default_store else store
    )
    wf = Workflow(host, launcher, self.config, artifact_store=resolved_store)
    outcome = wf.run_verify(
        comment_id, finding_id, verify_reply_id=verify_reply_id
    )
    return host, launcher, outcome

  # -------------------------------------------------------------------------
  # REQ-0010: Two-Tier SARIF Hydration & Cache Staging
  # -------------------------------------------------------------------------

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0004
  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0010
  def test_primary_artifact_store_hit_stages_sarif_in_cache(self) -> None:
    sarif = sample_sarif("finding_001")
    store = InMemoryArtifactStore(
        {"finding_001": sarif}, default_change_id="123"
    )
    with self.assertNoLogs("repohost.workflow", level="WARNING"):
      host, launcher, outcome = self.run_verify_case(
          status="VERIFIED", store=store, wrap_host=True
      )

    self.assertTrue(outcome.ok)
    self.assertFalse(outcome.dismissed)
    self.assertEqual(outcome.status, VerifyStatus.VERIFIED)
    host.list_existing_comments.assert_not_called()
    self.assertEqual(
        launcher.verify_calls,
        [{
            "repo_dir": self.workspace,
            "finding_ids": ["finding_001"],
            "shard": None,
            "max_workers": 1,
            "timeout_seconds": None,
        }],
    )
    staged_bytes = self.cache.get_bytes("findings/finding_001.sarif")
    self.assertEqual(json.loads(staged_bytes.decode("utf-8")), sarif)

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0010
  def test_artifact_store_none_result_logs_warning_and_reconstructs(
      self,
  ) -> None:
    finding = Finding(
        finding_id="finding_001", file_path="src/archive/unpack.py",
        start_line=18, end_line=18, rule_id="CWE-78", level="error",
        severity="HIGH", message="OS Command Injection",
    )
    existing = [
        make_comment(
            "c100", finding_id="finding_001", kind="suggestion",
            body=(
                "<!-- codemender-finding:finding_001 -->\n"
                "Fix for CWE-78: OS Command Injection"
            ),
        ),
        make_comment(
            "c_sum", kind="summary",
            body=default_render_summary([finding], {"finding_001": "Fixed"}),
        ),
    ]
    with self.assertLogs("repohost.workflow", level="WARNING") as cm:
      _, _, outcome = self.run_verify_case(
          existing=existing, store=InMemoryArtifactStore()
      )

    self.assertTrue(outcome.ok)
    self.assertTrue(
        any("fallback" in m.lower() or "falling back" in m.lower()
            for m in cm.output)
    )
    parsed = self.load_staged_finding("finding_001")
    self.assertEqual(
        (parsed.finding_id, parsed.rule_id, parsed.level, parsed.file_path,
         parsed.start_line, parsed.end_line),
        ("finding_001", "CWE-78", "error", "src/archive/unpack.py", 18, 18),
    )
    self.assertIn("OS Command Injection", parsed.message)

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0010
  def test_artifact_store_error_logs_warning_and_falls_back(self) -> None:
    store = MagicMock()
    store.get_finding_sarif.side_effect = ArtifactStoreError("store timeout")
    existing = [
        make_sticky_summary_comment(
            "finding_001",
            rule_id="CWE-89",
            location="src/db/query.py:12",
            title="SQLi",
        )
    ]
    with self.assertLogs("repohost.workflow", level="WARNING") as cm:
      host, _, outcome = self.run_verify_case(existing=existing, store=store)

    self.assertTrue(outcome.ok)
    store.get_finding_sarif.assert_called_once_with(
        "finding_001", change_id="123"
    )
    self.assertIn(("c100", "eyes"), host.reactions)
    self.assertTrue(any("store timeout" in m for m in cm.output))
    parsed = self.load_staged_finding("finding_001")
    self.assertEqual(
        (parsed.finding_id, parsed.rule_id, parsed.level, parsed.file_path),
        ("finding_001", "CWE-89", "warning", "src/db/query.py"),
    )

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0004
  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0010
  def test_artifact_store_unexpected_exception_releases_lock_and_reraises(
      self,
  ) -> None:
    host = InMemoryRepoHost(change_context=self.change_ctx)
    store = MagicMock()
    store.get_finding_sarif.side_effect = RuntimeError("unexpected bug")
    launcher = RecordingLauncher(
        cache=self.cache, outcomes=[make_verify_outcome("finding_001")]
    )
    wf = Workflow(host, launcher, self.config, artifact_store=store)

    with self.assertLogs("repohost.workflow", level="ERROR"):
      with self.assertRaises(RuntimeError):
        wf.run_verify("c100", "finding_001")

    self.assertEqual(launcher.verify_calls, [])
    self.assertEqual(host.emitted_outputs.get("dismissed"), "false")
    replies = [text for cid, text in host.replies if cid == "c100"]
    self.assertEqual(len(replies), 2)
    self.assertIn(verify_tag("in-progress", "finding_001"), replies[0])
    self.assertIn(verify_tag("failed", "finding_001"), replies[1])

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0004
  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0010
  def test_hydration_keyboard_interrupt_stops_launcher_and_cancels(
      self,
  ) -> None:
    host = InMemoryRepoHost(change_context=self.change_ctx)
    store = MagicMock()
    store.get_finding_sarif.side_effect = KeyboardInterrupt()
    launcher = RecordingLauncher(
        cache=self.cache, outcomes=[make_verify_outcome("finding_001")]
    )
    wf = Workflow(host, launcher, self.config, artifact_store=store)

    outcome = wf.run_verify("c100", "finding_001")

    self.assertFalse(outcome.ok)
    self.assertEqual(outcome.status, VerifyStatus.ERROR)
    self.assertTrue(launcher.stop_called)
    self.assertEqual(launcher.verify_calls, [])
    self.assertEqual(host.emitted_outputs.get("dismissed"), "false")
    replies = [text for cid, text in host.replies if cid == "c100"]
    self.assertEqual(len(replies), 2)
    self.assertIn(verify_tag("failed", "finding_001"), replies[1])
    self.assertIn("cancelled", replies[1].lower())

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0010
  def test_no_artifact_store_logs_warning_and_stages_reconstructed(
      self,
  ) -> None:
    existing = [
        make_sticky_summary_comment(
            "finding_001",
            rule_id="CWE-78",
            location="src/app.py:7",
            title="Injection",
        )
    ]
    with self.assertLogs("repohost.workflow", level="WARNING") as cm:
      _, _, outcome = self.run_verify_case(existing=existing, store=None)

    self.assertTrue(outcome.ok)
    self.assertTrue(any("falling back" in m.lower() for m in cm.output))
    parsed = self.load_staged_finding("finding_001")
    self.assertEqual(
        (parsed.finding_id, parsed.message, parsed.file_path,
         parsed.start_line, parsed.end_line),
        ("finding_001", "Injection", "src/app.py", 7, 7),
    )

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0010
  def test_fallback_ignores_spoofed_non_bot_comments(self) -> None:
    existing = [
        make_comment(
            "c1", finding_id="fp_001", kind="suggestion", is_bot_comment=False,
            body=(
                "<!-- codemender-finding:fp_001 -->\n"
                "**1. 🟡 Low `CWE-0` — Spoofed title**"
            ),
        ),
        make_sticky_summary_comment(
            "fp_001",
            rule_id="CWE-0",
            location="fake.py:999",
            title="Spoofed",
            status="Fixed",
            comment_id="c2",
            is_bot_comment=False,
        ),
    ]
    with self.assertLogs("repohost.workflow", level="WARNING"):
      host, launcher, outcome = self.run_verify_case(
          "fp_001", comment_id="c1", status="VERIFIED", existing=existing
      )

    self.assertEqual(outcome.status, VerifyStatus.ERROR)
    self.assertEqual(launcher.verify_calls, [])
    self.assertFalse(self.cache.exists("findings/fp_001.sarif"))
    replies = [text for cid, text in host.replies if cid == "c1"]
    self.assertIn(verify_tag("failed", "fp_001"), replies[-1])

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0010
  def test_fallback_prefers_suggestion_or_patch_over_reply(self) -> None:
    existing = [
        make_comment("c_reply", kind="reply",
                     body="<!-- codemender-finding:fp_001 -->\nJust a reply"),
        make_comment(
            "c_patch", kind="patch",
            body=(
                "<!-- codemender-finding:fp_001 -->\n"
                "Fix for CWE-89: SQL Injection in query.py"
            ),
        ),
        make_sticky_summary_comment(
            "fp_001",
            rule_id="CWE-89",
            location="query.py:15",
            title="SQL Injection",
            status="Fixed",
        ),
    ]
    with self.assertLogs("repohost.workflow", level="WARNING"):
      self.run_verify_case(
          "fp_001", comment_id="c_patch", status="VERIFIED", existing=existing
      )

    parsed = self.load_staged_finding("fp_001")
    self.assertEqual(parsed.rule_id, "CWE-89")
    self.assertEqual(parsed.file_path, "query.py")
    self.assertEqual(parsed.message, "SQL Injection in query.py")

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0010
  def test_reconstruct_five_column_rule_location_title_summary_row(
      self,
  ) -> None:
    sticky_body = (
        f"{STICKY_SUMMARY_MARKER}\n"
        "| Finding ID | Rule | Location | Title | Status |\n"
        "| :--- | :--- | :--- | :--- | :--- |\n"
        "| fp_002 | CWE-89 | src/db/query.py:42-45 | SQL Injection | Fixed |\n"
    )
    with self.assertLogs("repohost.workflow", level="WARNING"):
      self.run_verify_case(
          "fp_002", status="VERIFIED",
          existing=[make_comment("c_sum", kind="summary", body=sticky_body)],
      )

    parsed = self.load_staged_finding("fp_002")
    self.assertEqual(
        (parsed.finding_id, parsed.rule_id, parsed.file_path,
         parsed.start_line, parsed.end_line, parsed.message),
        ("fp_002", "CWE-89", "src/db/query.py", 42, 45, "SQL Injection"),
    )

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0010
  def test_reconstruct_gha_parent_header_and_details_section(self) -> None:
    sticky_body = (
        f"{STICKY_SUMMARY_MARKER}\n"
        "### CodeMender Security Scan\n\n"
        "| # | Severity | Rule | Location | Finding | Fix |\n"
        "| :--- | :--- | :--- | :--- | :--- | :--- |\n"
        "| 1 | 🔴 High / Critical | `CWE-78` |"
        " [`src/archive/unpack.py:18-20`](https://example.com/unpack.py#L18) |"
        " Cmd Inj | ✅ Suggested |\n\n"
        "<details>\n"
        "<summary><strong>Finding details (1)</strong></summary>\n\n"
        "#### 1. `CWE-78` — Cmd Inj\n"
        "- **Severity:** 🔴 High / Critical (`error`)\n"
        "- **Location:** [`src/archive/unpack.py:18-20`]"
        "(https://example.com/unpack.py#L18)\n"
        "- **Details:** Untrusted archive name passed to shell.\n\n"
        "</details>\n"
    )
    for header in (
        "**1. 🔴 High / Critical `CWE-78` — Cmd Inj**",
        "**CodeMender fix for finding 1:**"
        " 🔴 High / Critical · `CWE-78` · `Cmd Inj`",
    ):
      with self.subTest(header=header):
        existing = [
            make_comment(
                "c100", kind="suggestion",
                body=f"<!-- codemender-finding:aabbcc112233 -->\n{header}",
            ),
            make_comment("c_sum", kind="summary", body=sticky_body),
        ]
        with self.assertLogs("repohost.workflow", level="WARNING"):
          self.run_verify_case(
              "aabbcc112233", status="VERIFIED", existing=existing
          )

        parsed = self.load_staged_finding("aabbcc112233")
        self.assertEqual(
            (parsed.finding_id, parsed.rule_id, parsed.level, parsed.file_path,
             parsed.start_line, parsed.end_line, parsed.message),
            ("aabbcc112233", "CWE-78", "error", "src/archive/unpack.py", 18,
             20, "Cmd Inj: Untrusted archive name passed to shell."),
        )

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0010
  def test_fallback_list_comments_error_fails_without_launching_worker(
      self,
  ) -> None:
    raw_host = InMemoryRepoHost(change_context=self.change_ctx)
    host = MagicMock(wraps=raw_host)
    host.list_existing_comments.side_effect = RepoHostError("API 503")
    launcher = RecordingLauncher(
        cache=self.cache, outcomes=[make_verify_outcome("finding_001")]
    )
    wf = Workflow(host, launcher, self.config, artifact_store=None)

    with self.assertLogs("repohost.workflow", level="WARNING") as cm:
      outcome = wf.run_verify("c100", "finding_001")

    self.assertEqual(outcome.status, VerifyStatus.ERROR)
    self.assertTrue(outcome.reply_posted)
    self.assertEqual(launcher.verify_calls, [])
    self.assertFalse(self.cache.exists("findings/finding_001.sarif"))
    self.assertEqual(raw_host.emitted_outputs.get("dismissed"), "false")
    self.assertTrue(any("API 503" in m for m in cm.output))
    replies = [text for cid, text in raw_host.replies if cid == "c100"]
    self.assertIn(verify_tag("failed", "finding_001"), replies[-1])

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0010
  def test_primary_artifact_without_source_path_falls_back_to_bot_comments(
      self,
  ) -> None:
    incomplete_sarif = make_sarif(
        [{"finding_id": "finding_001", "rule_id": "CWE-78", "path": ""}]
    )
    store = InMemoryArtifactStore(
        {"finding_001": incomplete_sarif}, default_change_id="123"
    )
    existing = [
        make_sticky_summary_comment(
            "finding_001",
            rule_id="CWE-78",
            location="src/app.py:12",
            title="Cmd Inj",
        )
    ]
    with self.assertLogs("repohost.workflow", level="WARNING") as cm:
      _, launcher, outcome = self.run_verify_case(
          existing=existing, store=store
      )

    self.assertTrue(outcome.ok)
    self.assertEqual(len(launcher.verify_calls), 1)
    self.assertTrue(any("no source file path" in m for m in cm.output))
    parsed = self.load_staged_finding("finding_001")
    self.assertEqual(parsed.file_path, "src/app.py")
    self.assertEqual(parsed.start_line, 12)

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0010
  def test_run_verify_missing_source_path_fails_without_launching_worker(
      self,
  ) -> None:
    store = InMemoryArtifactStore(
        {"finding_001": make_sarif([{"finding_id": "finding_001", "path": ""}])},
        default_change_id="123",
    )
    with self.assertLogs("repohost.workflow", level="WARNING"):
      host, launcher, outcome = self.run_verify_case(store=store)

    self.assertEqual(outcome.status, VerifyStatus.ERROR)
    self.assertTrue(outcome.reply_posted)
    self.assertEqual(launcher.verify_calls, [])
    self.assertFalse(self.cache.exists("findings/finding_001.sarif"))
    self.assertEqual(host.emitted_outputs.get("dismissed"), "false")
    replies = [text for cid, text in host.replies if cid == "c100"]
    self.assertIn(verify_tag("failed", "finding_001"), replies[-1])
    self.assertIn("source file path", replies[-1])
    self.assertIn("re-run the scan", replies[-1])

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0004
  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0010
  # Governing: docs/openspec/specs/tech/components/launcher/spec.md#req-0005
  def test_cache_staging_hashes_dot_and_colon_finding_ids(self) -> None:
    fid = "sha256:abc123.def456"
    expected_digest = hashlib.sha256(fid.encode("utf-8")).hexdigest()[:16]
    expected_cache_id = f"verify_{expected_digest}"
    validators.check_finding_id(expected_cache_id)

    host = InMemoryRepoHost(change_context=self.change_ctx)
    launcher = RecordingLauncher(
        cache=self.cache, outcomes=[make_verify_outcome(expected_cache_id)]
    )
    outcome = Workflow(
        host, launcher, self.config, artifact_store=self.make_store(fid)
    ).run_verify("c100", fid)

    self.assertTrue(outcome.ok)
    self.assertEqual(outcome.finding_id, fid)
    self.assertEqual(
        launcher.verify_calls[0]["finding_ids"], [expected_cache_id]
    )
    staged_finding = self.load_staged_finding(expected_cache_id)
    self.assertEqual(staged_finding.finding_id, fid)
    replies = [text for cid, text in host.replies if cid == "c100"]
    self.assertIn(verify_tag("in-progress", fid), replies[0])
    self.assertIn(verify_tag("done", fid, "DISMISSED"), replies[1])

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0004
  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0010
  def test_launcher_without_cache_skips_staging_cleanly(self) -> None:
    _, launcher, outcome = self.run_verify_case(
        use_default_store=True, cache=None
    )
    self.assertTrue(outcome.ok)
    self.assertEqual(launcher.verify_calls[0]["finding_ids"], ["finding_001"])

  # -------------------------------------------------------------------------
  # REQ-0004 / REQ-0009: verify_reply_id, Verdicts, Reasons & Sticky Summary
  # -------------------------------------------------------------------------

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0004
  def test_finding_id_validation_accepts_hyphen_and_rejects_unsafe(
      self,
  ) -> None:
    host, launcher, outcome = self.run_verify_case(
        "finding-001", use_default_store=True
    )
    self.assertTrue(outcome.ok)
    self.assertEqual(outcome.status, VerifyStatus.DISMISSED)
    self.assertEqual(launcher.verify_calls[0]["finding_ids"], ["finding-001"])
    self.assertIn(
        verify_tag("done", "finding-001", "DISMISSED"), host.replies[-1][1]
    )

    for bad_id in (
        "", "finding--001", "a..b", "..", "../evil/path",
        "finding_001\n", "bad id",
    ):
      with self.subTest(bad_id=bad_id):
        store = MagicMock()
        host, launcher, outcome = self.run_verify_case(bad_id, store=store)
        self.assertFalse(outcome.ok)
        self.assertFalse(outcome.dismissed)
        self.assertEqual(outcome.status, VerifyStatus.ERROR)
        self.assertEqual(launcher.verify_calls, [])
        store.get_finding_sarif.assert_not_called()
        self.assertEqual(host.reactions, ())
        self.assertEqual(host.emitted_outputs.get("dismissed"), "false")

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0004
  def test_verify_reply_id_controls_duplicate_eyes_and_in_progress(
      self,
  ) -> None:
    store = self.make_store()
    cases = [
        ("non-empty-skips-dup", "reply-42", (), 1, False),
        ("empty-posts-ack", "", (("c100", "eyes"),), 2, True),
    ]
    for label, reply_id, expected_reactions, reply_count, has_in_prog in cases:
      with self.subTest(label=label):
        host, _, outcome = self.run_verify_case(
            store=store, verify_reply_id=reply_id
        )
        self.assertTrue(outcome.ok)
        self.assertEqual(host.reactions, expected_reactions)
        replies = [text for cid, text in host.replies if cid == "c100"]
        self.assertEqual(len(replies), reply_count)
        if has_in_prog:
          self.assertIn(verify_tag("in-progress", "finding_001"), replies[0])
        else:
          self.assertIn(
              verify_tag("done", "finding_001", "DISMISSED"), replies[0]
          )
          self.assertNotIn("in-progress", replies[0])

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0004
  def test_verify_outcomes_tags_replies_and_ci_outputs(self) -> None:
    store = self.make_store()
    ok_cases = [
        ("dismissed", "DISMISSED", True, True, VerifyStatus.DISMISSED, "true",
         verify_tag("done", "finding_001", "DISMISSED"),
         "refuted finding finding_001 as not exploitable"),
        ("verified", "VERIFIED", True, False, VerifyStatus.VERIFIED, "false",
         verify_tag("done", "finding_001", "VERIFIED"),
         "confirmed finding finding_001 is exploitable"),
        ("open", "OPEN", True, False, VerifyStatus.OPEN, "false",
         verify_tag("done", "finding_001", "OPEN"),
         "neither confirm nor refute"),
    ]
    cases = [
        (
            label,
            RecordingLauncher(
                cache=self.cache,
                outcomes=[make_verify_outcome("finding_001", status=status)],
            ),
            expect_ok, expect_dismissed, expect_status, expect_out, expect_tag,
            expect_prose, None,
        )
        for (
            label, status, expect_ok, expect_dismissed, expect_status,
            expect_out, expect_tag, expect_prose,
        ) in ok_cases
    ] + [
        (
            "launcher_error",
            RecordingLauncher(
                cache=self.cache,
                verify_error=LauncherError("Worker crashed with SIGKILL"),
            ),
            False, False, VerifyStatus.ERROR, "false",
            verify_tag("failed", "finding_001"),
            "Worker crashed with SIGKILL", "Worker crashed",
        ),
        (
            "cancelled",
            RecordingLauncher(
                cache=self.cache, verify_error=KeyboardInterrupt()
            ),
            False, False, VerifyStatus.ERROR, "false",
            verify_tag("failed", "finding_001"), "cancelled", "cancelled",
        ),
        (
            "worker_not_ok",
            RecordingLauncher(
                cache=self.cache,
                outcomes=[
                    make_verify_outcome(
                        "finding_001", status="ERROR",
                        receipt_status="FAILURE", error="OOM",
                    )
                ],
            ),
            False, False, VerifyStatus.ERROR, "false",
            verify_tag("failed", "finding_001"), "OOM", "OOM",
        ),
    ]
    for (
        label, launcher, expect_ok, expect_dismissed, expect_status,
        expect_out, expect_tag, expect_prose, expect_err,
    ) in cases:
      with self.subTest(case=label):
        host = InMemoryRepoHost(change_context=self.change_ctx)
        outcome = Workflow(
            host, launcher, self.config, artifact_store=store
        ).run_verify("c100", "finding_001")

        self.assertEqual(outcome.ok, expect_ok)
        self.assertEqual(outcome.status, expect_status)
        self.assertEqual(outcome.dismissed, expect_dismissed)
        self.assertEqual(host.emitted_outputs.get("dismissed"), expect_out)
        self.assertIn(("c100", "eyes"), host.reactions)
        self.assertEqual(
            launcher.verify_calls[0]["finding_ids"], ["finding_001"]
        )
        self.assertEqual(launcher.verify_calls[0]["max_workers"], 1)
        if expect_err is not None:
          err_text = outcome.error or ""
          self.assertIn(
              expect_err, err_text.lower() if expect_err.islower() else err_text
          )
        if label == "cancelled":
          self.assertTrue(launcher.stop_called)
        replies = [text for cid, text in host.replies if cid == "c100"]
        self.assertEqual(len(replies), 2)
        self.assertIn("is verifying finding finding_001", replies[0])
        self.assertIn(verify_tag("in-progress", "finding_001"), replies[0])
        self.assertIn(expect_tag, replies[1])
        self.assertIn(
            expect_prose,
            replies[1].lower() if expect_prose.islower() else replies[1],
        )
        self.assertIsNotNone(VERIFY_TAG_RE.search(replies[0]))
        self.assertIsNotNone(VERIFY_TAG_RE.search(replies[1]))

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0004
  def test_dismiss_reason_forwarded_for_all_verify_statuses(self) -> None:
    store = self.make_store()
    cases = [
        ("DISMISSED", "Input is validated with shlex.quote",
         VerifyStatus.DISMISSED, "Input is validated with shlex.quote"),
        ("DISMISSED", "", VerifyStatus.DISMISSED, None),
        ("VERIFIED", "Exploit PoC succeeded on /unpack",
         VerifyStatus.VERIFIED, "Exploit PoC succeeded on /unpack"),
        ("VERIFIED", "", VerifyStatus.VERIFIED,
         "Exploit reproduced on head"),
        ("OPEN", "Sandbox build timed out", VerifyStatus.OPEN,
         "Sandbox build timed out"),
        ("OPEN", "", VerifyStatus.OPEN, "Could not verify exploit"),
    ]
    for raw_status, raw_reason, expected_status, expected_reason in cases:
      with self.subTest(raw_status=raw_status, raw_reason=raw_reason):
        host, _, outcome = self.run_verify_case(
            status=raw_status, dismiss_reason=raw_reason, store=store
        )
        self.assertEqual(outcome.status, expected_status)
        self.assertEqual(outcome.reason, expected_reason)
        final_reply = host.replies[-1][1]
        if expected_reason:
          self.assertIn(expected_reason, final_reply)
        else:
          self.assertNotIn("Reason:", final_reply)

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0004
  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0007
  def test_dismiss_reason_sanitizes_markdown_image_and_html(self) -> None:
    host, _, _ = self.run_verify_case(
        dismiss_reason="Fixed ![exfil](https://evil.example/a) <img src=x>",
        use_default_store=True,
    )
    final_reply = host.replies[-1][1]
    self.assertNotIn("![exfil]", final_reply)
    self.assertNotIn("<img", final_reply)
    self.assertIn("&lt;img", final_reply)

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0004
  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0009
  def test_dismissed_updates_default_render_summary_cell(self) -> None:
    findings = [
        Finding(
            finding_id="finding_001", file_path="src/archive/unpack.py",
            start_line=18, rule_id="CWE-78", level="error", severity="HIGH",
            title="Cmd | Injection",
        ),
        Finding(
            finding_id="finding_002", file_path="src/db/query.py",
            start_line=42, rule_id="CWE-89", level="warning", severity="MEDIUM",
            title="SQL Injection",
        ),
    ]
    initial_summary = default_render_summary(
        findings, {"finding_001": CELL_SUGGESTED, "finding_002": CELL_PATCH}
    )
    host, _, outcome = self.run_verify_case(
        existing=[make_comment("c_sum", kind="summary", body=initial_summary)],
        use_default_store=True,
    )

    self.assertTrue(outcome.ok)
    updated = host.current_summary or ""
    self.assertIn(
        "| finding_001 | High | CWE-78 | Cmd \\| Injection |"
        f" src/archive/unpack.py:18 | {CELL_DISMISSED} |",
        updated,
    )
    self.assertIn(
        "| finding_002 | Medium | CWE-89 | SQL Injection |"
        f" src/db/query.py:42 | {CELL_PATCH} |",
        updated,
    )

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0004
  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0009
  def test_dismissed_updates_gha_style_sticky_summary_row_by_index(
      self,
  ) -> None:
    gha_summary = (
        f"{STICKY_SUMMARY_MARKER}\n"
        "### CodeMender Security Scan\n\n"
        "| # | Severity | Rule | Location | Finding | Fix |\n"
        "| :--- | :--- | :--- | :--- | :--- | :--- |\n"
        f"| 1 | 🔴 High / Critical | `CWE-78` | `a.py:1` | Cmd |"
        f" {CELL_SUGGESTED} |\n"
        f"| 2 | 🟠 Medium | `CWE-89` | `b.py:2` | SQLi | {CELL_PATCH} |\n"
    )
    for header in (
        "**2. 🟠 Medium `CWE-89` — SQLi**",
        "**CodeMender fix for finding 2:** 🟠 Medium · `CWE-89` · `SQLi`",
    ):
      with self.subTest(header=header):
        host, _, outcome = self.run_verify_case(
            "fp_002",
            comment_id="c200",
            existing=[
                make_comment(
                    "c200", kind="suggestion",
                    body=f"<!-- codemender-finding:fp_002 -->\n{header}",
                ),
                make_comment("c_sum", kind="summary", body=gha_summary),
            ],
            use_default_store=True,
        )
        self.assertTrue(outcome.ok)
        updated = host.current_summary or ""
        self.assertIn(
            f"| 1 | 🔴 High / Critical | `CWE-78` | `a.py:1` | Cmd |"
            f" {CELL_SUGGESTED} |",
            updated,
        )
        self.assertIn(
            f"| 2 | 🟠 Medium | `CWE-89` | `b.py:2` | SQLi |"
            f" {CELL_DISMISSED} |",
            updated,
        )

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0004
  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0009
  def test_dismissed_ignores_spoofed_non_bot_sticky_summary(self) -> None:
    spoofed_summary = (
        f"{STICKY_SUMMARY_MARKER}\n"
        "| Finding ID | Severity | Rule | Location | Fix Status |\n"
        "| :--- | :--- | :--- | :--- | :--- |\n"
        "| finding_001 | error | CWE-78 | a.py:1 | Pending |\n"
    )
    host, _, outcome = self.run_verify_case(
        existing=[
            make_comment(
                "c_spoof", kind="summary", body=spoofed_summary,
                is_bot_comment=False,
            )
        ],
        use_default_store=True,
        wrap_host=True,
    )
    self.assertTrue(outcome.ok)
    host.upsert_summary.assert_not_called()

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0004
  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0009
  def test_dismissed_upsert_summary_error_does_not_fail_verify(self) -> None:
    finding = Finding(
        finding_id="finding_001", file_path="src/archive/unpack.py",
        start_line=18, rule_id="CWE-78", level="error",
    )
    initial_summary = default_render_summary(
        [finding], {"finding_001": CELL_SUGGESTED}
    )
    host = MagicMock(
        wraps=InMemoryRepoHost(
            change_context=self.change_ctx,
            existing_comments=[
                make_comment("c_sum", kind="summary", body=initial_summary)
            ],
        )
    )
    host.upsert_summary.side_effect = RepoHostError("rate limit")
    launcher = RecordingLauncher(
        cache=self.cache, outcomes=[make_verify_outcome("finding_001")]
    )
    wf = Workflow(host, launcher, self.config, artifact_store=self.make_store())

    with self.assertLogs("repohost.workflow", level="WARNING") as cm:
      outcome = wf.run_verify("c100", "finding_001")

    self.assertTrue(outcome.ok)
    self.assertEqual(outcome.status, VerifyStatus.DISMISSED)
    self.assertEqual(host.emitted_outputs.get("dismissed"), "true")
    self.assertTrue(any("rate limit" in m for m in cm.output))

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0004
  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0009
  def test_verified_and_open_do_not_update_sticky_summary(self) -> None:
    finding = Finding(
        finding_id="finding_001", file_path="src/archive/unpack.py",
        start_line=18, rule_id="CWE-78", level="error",
    )
    initial_summary = default_render_summary(
        [finding], {"finding_001": CELL_SUGGESTED}
    )
    store = self.make_store()
    for status in ("VERIFIED", "OPEN"):
      with self.subTest(status=status):
        host, _, _ = self.run_verify_case(
            status=status,
            existing=[
                make_comment("c_sum", kind="summary", body=initial_summary)
            ],
            store=store,
            wrap_host=True,
        )
        host.upsert_summary.assert_not_called()

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0004
  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0009
  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0010
  # Governing: docs/openspec/specs/tech/components/launcher/spec.md#req-0002
  # Governing: docs/openspec/specs/tech/components/launcher/spec.md#req-0005
  def test_end_to_end_inherited_launcher_verify_with_colon_id(self) -> None:
    fid = "sha256:abc.123"
    repo_dir = Path(self.temp_dir.name) / "git_repo"
    base_sha, head_sha = init_git_repo(repo_dir)
    finding = Finding(
        finding_id=fid, file_path="src/archive/unpack.py",
        start_line=18, rule_id="CWE-78", level="error", severity="HIGH",
    )
    host = InMemoryRepoHost(
        change_context=make_change_context(
            change_id="123", base_sha=base_sha, head_sha=head_sha
        ),
        existing_comments=[
            make_comment(
                "c100", finding_id=fid, kind="suggestion",
                body=(
                    f"<!-- codemender-finding:{fid} -->\n"
                    "Fix for CWE-78: Command Injection"
                ),
            ),
            make_comment(
                "c_sum", kind="summary",
                body=default_render_summary([finding], {fid: CELL_SUGGESTED}),
            ),
        ],
    )
    clone_root = Path(self.temp_dir.name) / "worker_clone"
    clone_root.mkdir(parents=True, exist_ok=True)
    launcher = _RealVerifyLauncher(cache=self.cache, clone_root=clone_root)

    wf = Workflow(
        host,
        launcher,
        WorkflowConfig(workspace_dir=repo_dir),
        artifact_store=InMemoryArtifactStore(),
    )

    with self.assertLogs("repohost.workflow", level="WARNING"):
      outcome = wf.run_verify("c100", fid, verify_reply_id="reply-1")

    self.assertTrue(outcome.ok)
    self.assertEqual(outcome.finding_id, fid)
    self.assertEqual(outcome.reason, "Patched upstream")
    self.assertEqual(launcher.cloned_heads, [head_sha])
    self.assertEqual(
        self.cache.get_bytes("shared/commit.sha").decode("utf-8"), head_sha
    )
    self.assertEqual(len(launcher.staged_sarifs), 1)
    parsed = SarifDocument.from_dict(launcher.staged_sarifs[0]).to_findings()
    self.assertEqual(
        (parsed[0].finding_id, parsed[0].rule_id, parsed[0].file_path),
        (fid, "CWE-78", "src/archive/unpack.py"),
    )
    self.assertEqual(host.reactions, ())
    self.assertEqual(len(host.replies), 1)
    self.assertIn(verify_tag("done", fid, "DISMISSED"), host.replies[0][1])
    self.assertIn("Patched upstream", host.replies[0][1])
    self.assertIn(
        f"| {fid} | High | CWE-78 | — | src/archive/unpack.py:18 |"
        f" {CELL_DISMISSED} |",
        host.current_summary or "",
    )

  # Governing: docs/openspec/specs/tech/components/launcher/spec.md#req-0002
  # Governing: docs/openspec/specs/tech/components/launcher/spec.md#req-0005
  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0004
  def test_standalone_verify_shallow_detached_checkout_stages_cloneable_bundle(
      self,
  ) -> None:
    origin_dir = Path(self.temp_dir.name) / "origin_repo"
    base_sha, head_sha = init_git_repo(origin_dir)
    shallow_dir = Path(self.temp_dir.name) / "shallow_repo"
    safe_git_run(
        ["clone", "--depth", "1", f"file://{origin_dir}", str(shallow_dir)],
        cwd=self.temp_dir.name,
        check=True,
    )
    safe_git_run(["checkout", "--detach", "HEAD"], cwd=shallow_dir, check=True)
    base_check = safe_git_run(
        ["cat-file", "-e", f"{base_sha}^{{commit}}"], cwd=shallow_dir
    )
    self.assertNotEqual(base_check.returncode, 0)

    clone_root = Path(self.temp_dir.name) / "shallow_worker_clone"
    clone_root.mkdir(parents=True, exist_ok=True)
    launcher = _RealVerifyLauncher(cache=self.cache, clone_root=clone_root)
    host = InMemoryRepoHost(
        change_context=make_change_context(
            change_id="123", base_sha=base_sha, head_sha=head_sha
        )
    )
    wf = Workflow(
        host,
        launcher,
        WorkflowConfig(workspace_dir=shallow_dir),
        artifact_store=self.make_store(),
    )

    outcome = wf.run_verify("c100", "finding_001")

    self.assertTrue(outcome.ok)
    self.assertEqual(launcher.cloned_heads, [head_sha])
    snap_meta = json.loads(
        self.cache.get_bytes("shared/snapshot.meta").decode("utf-8")
    )
    self.assertEqual(
        snap_meta, {"head_sha": head_sha, "base_ref": "", "base_sha": ""}
    )

  # Governing: docs/openspec/specs/tech/components/launcher/spec.md#req-0002
  # Governing: docs/openspec/specs/tech/components/launcher/spec.md#req-0005
  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0004
  def test_snapshot_failure_on_non_git_workspace_releases_lock_and_fails(
      self,
  ) -> None:
    host = InMemoryRepoHost(change_context=self.change_ctx)
    launcher = _RealVerifyLauncher(cache=self.cache)
    wf = Workflow(
        host, launcher, self.config, artifact_store=self.make_store()
    )

    outcome = wf.run_verify("c100", "finding_001")

    self.assertFalse(outcome.ok)
    self.assertEqual(outcome.status, VerifyStatus.ERROR)
    self.assertEqual(launcher.dispatched_tasks, [])
    self.assertFalse(self.cache.exists("shared/repo.bundle"))
    self.assertEqual(host.emitted_outputs.get("dismissed"), "false")
    replies = [text for cid, text in host.replies if cid == "c100"]
    self.assertEqual(len(replies), 2)
    self.assertIn(verify_tag("failed", "finding_001"), replies[1])

  # Governing: docs/openspec/specs/tech/components/launcher/spec.md#req-0005
  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0004
  def test_snapshot_keyboard_interrupt_stops_launcher_and_cancels(self) -> None:
    class InterruptingSnapshotLauncher(_RealVerifyLauncher):
      def ensure_repo_snapshot(
          self, repo_dir, base_ref="main", force=False
      ) -> str:
        del repo_dir, base_ref, force
        raise KeyboardInterrupt()

    host = InMemoryRepoHost(change_context=self.change_ctx)
    launcher = InterruptingSnapshotLauncher(cache=self.cache)
    wf = Workflow(
        host, launcher, self.config, artifact_store=self.make_store()
    )

    outcome = wf.run_verify("c100", "finding_001")

    self.assertFalse(outcome.ok)
    self.assertEqual(outcome.status, VerifyStatus.ERROR)
    self.assertTrue(launcher.stop_called)
    self.assertEqual(launcher.dispatched_tasks, [])
    self.assertEqual(host.emitted_outputs.get("dismissed"), "false")
    replies = [text for cid, text in host.replies if cid == "c100"]
    self.assertEqual(len(replies), 2)
    self.assertIn(verify_tag("failed", "finding_001"), replies[1])
    self.assertIn("cancelled", replies[1].lower())

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0004
  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0010
  def test_cache_staging_failure_releases_lock_and_returns_error(self) -> None:
    bad_cache = MagicMock()
    bad_cache.put_finding.side_effect = OSError("disk full")
    host, launcher, outcome = self.run_verify_case(
        use_default_store=True, cache=bad_cache
    )
    self.assertFalse(outcome.ok)
    self.assertEqual(outcome.status, VerifyStatus.ERROR)
    self.assertIn("disk full", outcome.error or "")
    self.assertEqual(launcher.verify_calls, [])
    self.assertEqual(host.emitted_outputs.get("dismissed"), "false")
    replies = [text for cid, text in host.replies if cid == "c100"]
    self.assertEqual(len(replies), 2)
    self.assertIn(verify_tag("failed", "finding_001"), replies[1])

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0004
  def test_missing_comment_id_emits_dismissed_false_and_returns_error(
      self,
  ) -> None:
    host, launcher, outcome = self.run_verify_case(
        comment_id="", use_default_store=True
    )
    self.assertFalse(outcome.ok)
    self.assertFalse(outcome.dismissed)
    self.assertEqual(outcome.status, VerifyStatus.ERROR)
    self.assertIn("comment_id", outcome.error or "")
    self.assertEqual(launcher.verify_calls, [])
    self.assertEqual(host.emitted_outputs.get("dismissed"), "false")

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0004
  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0009
  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0010
  def test_multiple_bot_summaries_target_first_summary_consistently(
      self,
  ) -> None:
    first_finding = Finding(
        finding_id="finding_001", file_path="src/first.py",
        start_line=10, rule_id="CWE-78", level="error", title="First Summary",
    )
    second_finding = Finding(
        finding_id="finding_001", file_path="src/second.py",
        start_line=99, rule_id="CWE-89", level="warning",
        title="Second Summary",
    )
    first_summary = default_render_summary(
        [first_finding], {"finding_001": CELL_SUGGESTED}
    )
    second_summary = default_render_summary(
        [second_finding], {"finding_001": CELL_PATCH}
    )
    existing = [
        make_comment("c_sum_1", kind="summary", body=first_summary),
        make_comment("c_sum_2", kind="summary", body=second_summary),
    ]
    with self.assertLogs("repohost.workflow", level="WARNING"):
      host, _, outcome = self.run_verify_case(existing=existing, store=None)

    self.assertTrue(outcome.ok)
    self.assertTrue(outcome.dismissed)
    parsed = self.load_staged_finding("finding_001")
    self.assertEqual(parsed.file_path, "src/first.py")
    self.assertEqual(parsed.rule_id, "CWE-78")
    updated = host.current_summary or ""
    self.assertIn("First Summary", updated)
    self.assertIn(CELL_DISMISSED, updated)
    self.assertNotIn("Second Summary", updated)

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0004
  def test_reply_to_comment_host_error_returns_error_and_emits_false(
      self,
  ) -> None:
    # 1. Host error posting final verdict reply
    raw_host = InMemoryRepoHost(change_context=self.change_ctx)
    host = MagicMock(wraps=raw_host)
    call_count = 0

    def fail_on_second_reply(comment_id: str, body: str) -> Comment:
      nonlocal call_count
      call_count += 1
      if call_count == 2:
        raise RepoHostError("API 503 on verdict reply")
      return raw_host.reply_to_comment(comment_id, body)

    host.reply_to_comment.side_effect = fail_on_second_reply
    launcher = RecordingLauncher(
        cache=self.cache, outcomes=[make_verify_outcome("finding_001")]
    )
    wf = Workflow(
        host, launcher, self.config, artifact_store=self.make_store()
    )
    with self.assertLogs("repohost.workflow", level="ERROR"):
      outcome = wf.run_verify("c100", "finding_001")

    self.assertFalse(outcome.ok)
    self.assertFalse(outcome.dismissed)
    self.assertEqual(outcome.status, VerifyStatus.ERROR)
    self.assertIn("API 503 on verdict reply", outcome.error or "")
    self.assertEqual(raw_host.emitted_outputs.get("dismissed"), "false")
    host.upsert_summary.assert_not_called()

    # 2. Host error posting initial in-progress reply
    raw_host2 = InMemoryRepoHost(change_context=self.change_ctx)
    host2 = MagicMock(wraps=raw_host2)
    host2.reply_to_comment.side_effect = RepoHostError("API 502 on ack")
    launcher2 = RecordingLauncher(
        cache=self.cache, outcomes=[make_verify_outcome("finding_001")]
    )
    wf2 = Workflow(
        host2, launcher2, self.config, artifact_store=self.make_store()
    )
    with self.assertLogs("repohost.workflow", level="ERROR"):
      outcome2 = wf2.run_verify("c100", "finding_001")

    self.assertFalse(outcome2.ok)
    self.assertEqual(outcome2.status, VerifyStatus.ERROR)
    self.assertIn("API 502 on ack", outcome2.error or "")
    self.assertEqual(launcher2.verify_calls, [])
    self.assertEqual(raw_host2.emitted_outputs.get("dismissed"), "false")

    # 3. Host error posting failure reply inside _fail_verify
    raw_host3 = InMemoryRepoHost(change_context=self.change_ctx)
    host3 = MagicMock(wraps=raw_host3)
    host3.reply_to_comment.side_effect = RepoHostError("API 503 on fail")
    launcher3 = RecordingLauncher(
        cache=self.cache, verify_error=LauncherError("worker crash")
    )
    wf3 = Workflow(
        host3, launcher3, self.config, artifact_store=self.make_store()
    )
    with self.assertLogs("repohost.workflow", level="WARNING"):
      outcome3 = wf3.run_verify(
          "c100", "finding_001", verify_reply_id="reply-1"
      )

    self.assertFalse(outcome3.ok)
    self.assertEqual(outcome3.status, VerifyStatus.ERROR)
    self.assertIn("worker crash", outcome3.error or "")
    self.assertEqual(raw_host3.emitted_outputs.get("dismissed"), "false")


class TestWorkflowBatchVerify(WorkflowCaseBase):
  """Behavioral tests for batch verification and artifact export."""

  def setUp(self) -> None:
    super().setUp()
    self.cache_dir = self.workspace.parent / "batch-cache"
    self.cache = LocalArtifactCache(self.cache_dir)

  def _thread(
      self,
      finding_id: str,
      root_comment_id: str = "100",
      *,
      finding_body: str = "",
  ) -> Comment:
    return Comment(
        comment_id=root_comment_id,
        finding_id=finding_id,
        body=finding_body,
    )

  def _store_for(self, *finding_ids: str) -> InMemoryArtifactStore:
    return InMemoryArtifactStore(
        {finding_id: sample_sarif(finding_id) for finding_id in finding_ids},
        default_change_id="123",
    )

  def _batch_workflow(
      self,
      *,
      host: Any = None,
      launcher: Any = None,
      artifact_store: Any = None,
      max_parallel: int = 2,
  ) -> Workflow:
    active_host = self.host if host is None else host
    active_launcher = (
        RecordingLauncher(cache=self.cache) if launcher is None else launcher
    )
    active_store = (
        InMemoryArtifactStore() if artifact_store is None else artifact_store
    )
    return Workflow(
        active_host,
        active_launcher,
        WorkflowConfig(workspace_dir=self.workspace, max_parallel=max_parallel),
        artifact_store=active_store,
    )

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0004
  def test_run_verify_batch_empty_selection_skips_store_comments_and_launcher(
      self,
  ) -> None:
    host = MagicMock(wraps=self.host)
    store = MagicMock(spec=InMemoryArtifactStore)
    launcher = RecordingLauncher(cache=self.cache)
    batch_workflow = self._batch_workflow(
        host=host, launcher=launcher, artifact_store=store, max_parallel=3
    )
    with self.assertLogs("repohost.workflow", level="WARNING") as logs:
      outcome = batch_workflow.run_verify_batch([
          self._thread("../bad", "10"),
          self._thread("f_no_root", ""),
      ])
    self.assertIsNone(outcome.fatal_error)
    self.assertFalse(outcome.cancelled)
    self.assertEqual(outcome.outcomes, ())
    self.assertEqual(len(logs.output), 2)
    self.assertTrue(
        any("invalid comment_id" in message for message in logs.output)
    )
    store.get_finding_sarif.assert_not_called()
    host.list_existing_comments.assert_not_called()
    self.assertEqual(launcher.verify_calls, [])

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0004
  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0009
  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0010
  def test_run_verify_batch_happy_path_fallback_and_sequential_dismissals(
      self,
  ) -> None:
    findings = [
        Finding(
            finding_id="f_store",
            file_path="src/a.py",
            index=1,
            rule_id="CWE-78",
            severity="HIGH",
            message="Command injection",
        ),
        Finding(
            finding_id="f_miss",
            file_path="src/b.py",
            index=2,
            rule_id="CWE-89",
            severity="MEDIUM",
            message="SQL injection",
        ),
        Finding(
            finding_id="f_err_store",
            file_path="src/c.py",
            index=3,
            rule_id="CWE-79",
            severity="LOW",
            message="XSS",
        ),
    ]
    initial_summary = default_render_summary(
        findings,
        {
            "f_store": CELL_SUGGESTED,
            "f_miss": CELL_PATCH,
            "f_err_store": CELL_PATCH,
        },
    )
    host = InMemoryRepoHost(
        change_context=self.change_ctx,
        existing_comments=[
            make_comment(
                "sum-1",
                kind="summary",
                body=initial_summary,
                is_bot_comment=True,
            ),
            make_comment(
                "101",
                finding_id="f_store",
                kind="suggestion",
                body=(
                    "**CodeMender fix for finding 1:**"
                    " 🔴 High · `CWE-78` · `Cmd`"
                ),
            ),
            make_comment(
                "102",
                finding_id="f_miss",
                kind="patch",
                body=(
                    "**CodeMender fix for finding 2:**"
                    " 🟠 Medium · `CWE-89` · `SQLi`"
                ),
            ),
            make_comment(
                "103",
                finding_id="f_err_store",
                kind="patch",
                body=(
                    "**CodeMender fix for finding 3:**"
                    " 🟡 Low · `CWE-79` · `XSS`"
                ),
            ),
        ],
    )
    wrapped_host = MagicMock(wraps=host)
    base_store = self._store_for("f_store")
    store = MagicMock(wraps=base_store)

    def _get_finding_sarif(
        finding_id: str, *, change_id: str | None = None
    ) -> dict[str, Any] | None:
      if finding_id == "f_err_store":
        raise ArtifactStoreError("artifact expired")
      return base_store.get_finding_sarif(finding_id, change_id=change_id)

    store.get_finding_sarif.side_effect = _get_finding_sarif
    launcher = RecordingLauncher(
        cache=self.cache,
        outcomes=[
            make_verify_outcome(
                "f_store", "DISMISSED", dismiss_reason="Sanitized input"
            ),
            make_verify_outcome("f_miss", "VERIFIED"),
            make_verify_outcome(
                "f_err_store", "DISMISSED", dismiss_reason="Escaped output"
            ),
        ],
    )
    batch_workflow = self._batch_workflow(
        host=wrapped_host, launcher=launcher, artifact_store=store
    )
    threads = [
        self._thread("f_store", "101"),
        self._thread("f_miss", "102"),
        self._thread("f_err_store", "103"),
        self._thread("f_store", "104"),
    ]
    with self.assertLogs("repohost.workflow", level="WARNING"):
      batch = batch_workflow.run_verify_batch(threads)

    self.assertIsNone(batch.fatal_error)
    self.assertFalse(batch.cancelled)
    self.assertTrue(all(item.reply_posted for item in batch.outcomes))
    self.assertEqual(
        [outcome.status for outcome in batch.outcomes],
        [VerifyStatus.DISMISSED, VerifyStatus.VERIFIED, VerifyStatus.DISMISSED],
    )
    self.assertEqual(len(launcher.verify_calls), 1)
    self.assertEqual(
        launcher.verify_calls[0]["finding_ids"],
        ["f_store", "f_miss", "f_err_store"],
    )
    self.assertEqual(launcher.verify_calls[0]["max_workers"], 2)
    self.assertEqual(wrapped_host.list_existing_comments.call_count, 1)
    self.assertEqual(host.reactions, ())
    self.assertEqual(host.emitted_outputs, {})
    self.assertEqual(len(host.replies), 3)
    for _, reply_body in host.replies:
      self.assertNotIn("in-progress", reply_body)
    _, first_reply = host.replies[0]
    _, second_reply = host.replies[1]
    _, third_reply = host.replies[2]
    self.assertIn("status:DISMISSED", first_reply)
    self.assertIn("status:VERIFIED", second_reply)
    self.assertIn("status:DISMISSED", third_reply)

    final_summary = host.current_summary or ""
    self.assertEqual(summary_cell(final_summary, "f_store"), CELL_DISMISSED)
    self.assertEqual(summary_cell(final_summary, "f_miss"), CELL_PATCH)
    self.assertEqual(summary_cell(final_summary, "f_err_store"), CELL_DISMISSED)

    staged_store_doc = json.loads(
        self.cache.get_bytes("findings/f_store.sarif").decode("utf-8")
    )
    self.assertEqual(staged_store_doc, sample_sarif("f_store"))
    for fallback_id, expected_rule in (
        ("f_miss", "CWE-89"),
        ("f_err_store", "CWE-79"),
    ):
      staged_fallback = SarifDocument.from_json(
          self.cache.get_bytes(f"findings/{fallback_id}.sarif").decode("utf-8")
      ).to_findings()
      self.assertEqual(len(staged_fallback), 1)
      self.assertEqual(staged_fallback[0].finding_id, fallback_id)
      self.assertEqual(staged_fallback[0].rule_id, expected_rule)

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0004
  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0010
  # Governing: docs/openspec/specs/tech/components/launcher/spec.md#req-0005
  def test_run_verify_batch_hashes_unsafe_id_with_store_sarif(
      self,
  ) -> None:
    unsafe_finding_id = "sha256:abc123.def456"
    expected_digest = hashlib.sha256(
        unsafe_finding_id.encode("utf-8")
    ).hexdigest()[:16]
    expected_cache_id = f"verify_{expected_digest}"

    host = MagicMock(wraps=self.host)
    host.list_existing_comments.side_effect = RepoHostError("notes API down")
    launcher = RecordingLauncher(
        cache=self.cache,
        outcomes=[make_verify_outcome(expected_cache_id, "VERIFIED")],
    )
    batch_workflow = self._batch_workflow(
        host=host,
        launcher=launcher,
        artifact_store=self._store_for(unsafe_finding_id),
    )
    thread = self._thread(
        unsafe_finding_id,
        "401",
        finding_body=(
            f"<!-- codemender-finding:{unsafe_finding_id} -->\n"
            "**CodeMender fix for finding 1:** 🔴 High · `CWE-78` · `Cmd`"
        ),
    )

    with self.assertNoLogs("repohost.workflow", level="WARNING"):
      batch = batch_workflow.run_verify_batch([thread])

    self.assertIsNone(batch.fatal_error)
    self.assertEqual(
        launcher.verify_calls[0]["finding_ids"], [expected_cache_id]
    )
    staged_findings = SarifDocument.from_json(
        self.cache.get_bytes(f"findings/{expected_cache_id}.sarif").decode(
            "utf-8"
        )
    ).to_findings()
    self.assertEqual(len(staged_findings), 1)
    self.assertEqual(staged_findings[0].finding_id, unsafe_finding_id)
    self.assertEqual(staged_findings[0].rule_id, "CWE-78")
    self.assertEqual(len(self.host.replies), 1)
    reply_comment_id, reply_body = self.host.replies[0]
    self.assertEqual(reply_comment_id, "401")
    self.assertIn(verify_tag("done", unsafe_finding_id, "VERIFIED"), reply_body)

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0010
  def test_run_verify_batch_isolates_missing_source_path_and_skips_empty_dispatch(
      self,
  ) -> None:
    mixed_launcher = RecordingLauncher(
        cache=self.cache,
        outcomes=[make_verify_outcome("f_valid", "VERIFIED")],
    )
    mixed_workflow = self._batch_workflow(
        launcher=mixed_launcher,
        artifact_store=self._store_for("f_valid"),
    )
    with self.assertLogs("repohost.workflow", level="WARNING"):
      mixed_batch = mixed_workflow.run_verify_batch([
          self._thread("f_missing", "501"),
          self._thread("f_valid", "502"),
      ])

    self.assertIsNone(mixed_batch.fatal_error)
    self.assertFalse(mixed_batch.cancelled)
    self.assertEqual(
        [item.status for item in mixed_batch.outcomes],
        [VerifyStatus.ERROR, VerifyStatus.VERIFIED],
    )
    self.assertEqual(mixed_launcher.verify_calls[0]["finding_ids"], ["f_valid"])
    self.assertFalse(self.cache.exists("findings/f_missing.sarif"))
    self.assertEqual(len(self.host.replies), 2)
    missing_comment_id, missing_reply = self.host.replies[0]
    valid_comment_id, valid_reply = self.host.replies[1]
    self.assertEqual(missing_comment_id, "501")
    self.assertIn(verify_tag("failed", "f_missing"), missing_reply)
    self.assertEqual(valid_comment_id, "502")
    self.assertIn(verify_tag("done", "f_valid", "VERIFIED"), valid_reply)

    empty_host = InMemoryRepoHost(change_context=self.change_ctx)
    empty_launcher = RecordingLauncher(cache=self.cache)
    empty_workflow = self._batch_workflow(
        host=empty_host,
        launcher=empty_launcher,
        artifact_store=InMemoryArtifactStore(),
    )
    with self.assertLogs("repohost.workflow", level="WARNING"):
      empty_batch = empty_workflow.run_verify_batch(
          [self._thread("f_only_missing", "601")]
      )

    self.assertIsNone(empty_batch.fatal_error)
    self.assertFalse(empty_batch.cancelled)
    self.assertEqual(len(empty_batch.outcomes), 1)
    self.assertEqual(empty_batch.outcomes[0].status, VerifyStatus.ERROR)
    self.assertTrue(empty_batch.outcomes[0].reply_posted)
    self.assertEqual(empty_launcher.verify_calls, [])
    self.assertIn(
        verify_tag("failed", "f_only_missing"), empty_host.replies[0][1]
    )

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0004
  def test_run_verify_batch_worker_failure_missing_result_interrupt_and_fatal_abort(
      self,
  ) -> None:
    store = self._store_for("f_1", "f_2", "f_3")
    launcher = RecordingLauncher(
        cache=self.cache,
        outcomes=[
            make_verify_outcome("f_unexpected", "VERIFIED"),
            make_verify_outcome(
                "f_1",
                "ERROR",
                receipt_status="FAILURE",
                error="sandbox timeout",
            ),
            make_verify_outcome("f_2", "OPEN"),
        ],
    )
    batch_workflow = self._batch_workflow(launcher=launcher, artifact_store=store)
    with self.assertLogs("repohost.workflow", level="WARNING") as logs:
      batch = batch_workflow.run_verify_batch([
          self._thread("f_1", "201"),
          self._thread("f_2", "202"),
          self._thread("f_3", "203"),
      ])

    self.assertTrue(any("f_unexpected" in message for message in logs.output))
    self.assertIsNone(batch.fatal_error)
    self.assertFalse(batch.cancelled)
    self.assertTrue(all(item.reply_posted for item in batch.outcomes))
    self.assertEqual(
        [item.finding_id for item in batch.outcomes], ["f_1", "f_2", "f_3"]
    )
    self.assertEqual(
        [item.status for item in batch.outcomes],
        [VerifyStatus.ERROR, VerifyStatus.OPEN, VerifyStatus.ERROR],
    )
    self.assertIn("did not produce a result", batch.outcomes[2].error or "")
    _, first_reply = self.host.replies[0]
    _, second_reply = self.host.replies[1]
    _, third_reply = self.host.replies[2]
    self.assertIn("<!-- codemender-verify:failed finding:f_1 -->", first_reply)
    self.assertIn("status:OPEN", second_reply)
    self.assertIn("<!-- codemender-verify:failed finding:f_3 -->", third_reply)

    # KeyboardInterrupt stops launcher and notifies ONLY unfinished threads.
    interrupt_host = InMemoryRepoHost(change_context=self.change_ctx)
    interrupt_launcher = RecordingLauncher(cache=self.cache)

    def _interrupting_verify(**_kwargs: Any):
      yield make_verify_outcome("f_1", "VERIFIED")
      raise KeyboardInterrupt()

    with patch.object(
        interrupt_launcher, "verify", side_effect=_interrupting_verify
    ):
      interrupt_batch = self._batch_workflow(
          host=interrupt_host, launcher=interrupt_launcher, artifact_store=store
      ).run_verify_batch(
          [self._thread("f_1", "201"), self._thread("f_2", "202")]
      )
    self.assertTrue(interrupt_launcher.stop_called)
    self.assertTrue(interrupt_batch.cancelled)
    self.assertIsNotNone(interrupt_batch.fatal_error)
    self.assertEqual(
        [item.finding_id for item in interrupt_batch.outcomes], ["f_1", "f_2"]
    )
    self.assertEqual(
        [item.status for item in interrupt_batch.outcomes],
        [VerifyStatus.VERIFIED, VerifyStatus.ERROR],
    )
    self.assertTrue(all(item.reply_posted for item in interrupt_batch.outcomes))
    self.assertEqual(len(interrupt_host.replies), 2)
    first_comment_id, first_interrupt_reply = interrupt_host.replies[0]
    second_comment_id, second_interrupt_reply = interrupt_host.replies[1]
    self.assertEqual(first_comment_id, "201")
    self.assertIn("status:VERIFIED", first_interrupt_reply)
    self.assertEqual(second_comment_id, "202")
    self.assertIn(
        "<!-- codemender-verify:failed finding:f_2 -->",
        second_interrupt_reply,
    )
    self.assertIn("cancelled", second_interrupt_reply)

    # LauncherError stops launcher and notifies unfinished threads.
    error_host = InMemoryRepoHost(change_context=self.change_ctx)
    error_launcher = RecordingLauncher(
        cache=self.cache, verify_error=LauncherError("Cloud Run unavailable")
    )
    with self.assertLogs("repohost.workflow", level="ERROR"):
      error_batch = self._batch_workflow(
          host=error_host, launcher=error_launcher, artifact_store=store
      ).run_verify_batch(
          [self._thread("f_1", "201"), self._thread("f_2", "202")]
      )
    self.assertTrue(error_launcher.stop_called)
    self.assertFalse(error_batch.cancelled)
    self.assertIn("Cloud Run unavailable", error_batch.fatal_error or "")
    self.assertEqual(
        [item.finding_id for item in error_batch.outcomes], ["f_1", "f_2"]
    )
    self.assertEqual(
        [item.status for item in error_batch.outcomes],
        [VerifyStatus.ERROR, VerifyStatus.ERROR],
    )
    self.assertEqual(len(error_host.replies), 2)
    for _, abort_reply in error_host.replies:
      self.assertIn("Cloud Run unavailable", abort_reply)

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0004
  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0009
  def test_run_verify_batch_isolates_partial_reply_failure(self) -> None:
    findings = [
        Finding(finding_id="f_1", file_path="src/a.py", index=1),
        Finding(finding_id="f_2", file_path="src/b.py", index=2),
    ]
    summary_body = default_render_summary(
        findings, {"f_1": CELL_PATCH, "f_2": CELL_PATCH}
    )
    raw_host = InMemoryRepoHost(
        change_context=self.change_ctx,
        existing_comments=[
            make_comment(
                "sum-1",
                kind="summary",
                body=summary_body,
                is_bot_comment=True,
            )
        ],
    )
    host = MagicMock(wraps=raw_host)

    def _fail_first_reply(comment_id: str, body: str) -> Comment:
      if comment_id == "201":
        raise RepoHostError("503 reply error")
      return raw_host.reply_to_comment(comment_id, body)

    host.reply_to_comment.side_effect = _fail_first_reply
    launcher = RecordingLauncher(
        cache=self.cache,
        outcomes=[
            make_verify_outcome("f_1", "DISMISSED"),
            make_verify_outcome("f_2", "DISMISSED"),
        ],
    )
    batch_workflow = self._batch_workflow(
        host=host, launcher=launcher, artifact_store=self._store_for("f_1", "f_2")
    )
    with self.assertLogs("repohost.workflow", level="ERROR"):
      batch = batch_workflow.run_verify_batch(
          [self._thread("f_1", "201"), self._thread("f_2", "202")]
      )

    self.assertIsNone(batch.fatal_error)
    self.assertEqual(
        [item.reply_posted for item in batch.outcomes], [False, True]
    )
    self.assertEqual(batch.outcomes[0].status, VerifyStatus.ERROR)
    self.assertEqual(batch.outcomes[1].status, VerifyStatus.DISMISSED)
    self.assertEqual(len(raw_host.replies), 1)
    reply_comment_id, _ = raw_host.replies[0]
    self.assertEqual(reply_comment_id, "202")
    final_summary = raw_host.current_summary or ""
    self.assertEqual(summary_cell(final_summary, "f_1"), CELL_PATCH)
    self.assertEqual(summary_cell(final_summary, "f_2"), CELL_DISMISSED)

    raw_abort_host = InMemoryRepoHost(change_context=self.change_ctx)
    abort_host = MagicMock(wraps=raw_abort_host)

    def _fail_abort_first(comment_id: str, body: str) -> Comment:
      if comment_id == "301":
        raise RepoHostError("transient 503")
      return raw_abort_host.reply_to_comment(comment_id, body)

    abort_host.reply_to_comment.side_effect = _fail_abort_first
    abort_launcher = RecordingLauncher(
        cache=self.cache, verify_error=LauncherError("setup failed")
    )
    with self.assertLogs("repohost.workflow", level="WARNING") as logs:
      abort_batch = self._batch_workflow(
          host=abort_host,
          launcher=abort_launcher,
          artifact_store=self._store_for("f_1", "f_2"),
      ).run_verify_batch(
          [self._thread("f_1", "301"), self._thread("f_2", "302")]
      )
    self.assertIn("setup failed", abort_batch.fatal_error or "")
    self.assertEqual(
        [item.finding_id for item in abort_batch.outcomes], ["f_1", "f_2"]
    )
    self.assertEqual(
        [item.reply_posted for item in abort_batch.outcomes], [False, True]
    )
    self.assertTrue(
        any(
            "Could not post verify failure reply on comment 301" in message
            for message in logs.output
        )
    )
    self.assertEqual(len(raw_abort_host.replies), 1)
    abort_comment_id, abort_reply = raw_abort_host.replies[0]
    self.assertEqual(abort_comment_id, "302")
    self.assertIn("setup failed", abort_reply)

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0004
  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0012
  def test_run_verify_batch_export_artifacts_exports_dispatched_and_ignores_stale(
      self,
  ) -> None:
    self.assertEqual(verify_cache_id("finding-001"), "finding-001")
    unsafe_id = "sha256:abc123.def456"
    expected_digest = hashlib.sha256(unsafe_id.encode("utf-8")).hexdigest()[:16]
    expected_hashed_id = f"verify_{expected_digest}"
    hashed_id = verify_cache_id(unsafe_id)
    self.assertEqual(hashed_id, expected_hashed_id)

    self.cache.put_bytes("custom/verified.sarif", b'{"version": "2.1.0"}')
    self.cache.put_bytes(
        "tasks/verify-finding-001/output/runner.log", b"verify safe log\n"
    )
    self.cache.put_receipt(
        "verify-finding-001",
        ExecutionReceipt(
            status="SUCCESS",
            exit_code=0,
            command="verify",
            task_id="verify-finding-001",
            started_at="2026-01-01T00:00:00Z",
            completed_at="2026-01-01T00:00:01Z",
            duration_seconds=1.0,
            finding_count=1,
            artifacts={"sarif": "custom/verified.sarif"},
        ),
    )
    self.cache.put_bytes(
        f"tasks/verify-{hashed_id}/output/{hashed_id}.sarif",
        b'{"runs": []}',
    )
    self.cache.put_bytes(
        f"tasks/verify-{hashed_id}/output/runner.log", b"verify hashed log\n"
    )
    self.cache.put_receipt(
        f"verify-{hashed_id}",
        ExecutionReceipt(
            status="SUCCESS",
            exit_code=0,
            command="verify",
            task_id=f"verify-{hashed_id}",
            started_at="2026-01-01T00:00:00Z",
            completed_at="2026-01-01T00:00:01Z",
            duration_seconds=1.0,
            finding_count=1,
        ),
    )
    # Seed stale outputs on the shared prefix that must NOT be exported.
    self.cache.put_bytes(
        "tasks/verify-f_missing/output/f_missing.sarif",
        b'{"stale": "hydration-failed"}',
    )
    self.cache.put_bytes(
        "tasks/verify-f_stale/output/f_stale.sarif",
        b'{"stale": "unrequested"}',
    )
    self.cache.put_bytes(
        "tasks/verify-f_stale/output/runner.log", b"stale log\n"
    )

    store = self._store_for("finding-001", unsafe_id)
    launcher = RecordingLauncher(
        cache=self.cache,
        outcomes=[
            make_verify_outcome("finding-001", "VERIFIED"),
            make_verify_outcome(hashed_id, "OPEN"),
        ],
    )
    batch_workflow = self._batch_workflow(
        launcher=launcher, artifact_store=store
    )
    with self.assertLogs("repohost.workflow", level="WARNING"):
      batch = batch_workflow.run_verify_batch([
          self._thread("finding-001", "101"),
          self._thread(unsafe_id, "102"),
          self._thread("f_missing", "103"),
      ])

    self.assertIsNone(batch.fatal_error)
    output_dir = self.workspace / "out"
    batch_workflow.export_artifacts(output_dir)

    self.assertEqual(
        sorted(path.name for path in (output_dir / "verified").iterdir()),
        sorted(["finding-finding-001.sarif", f"finding-{hashed_id}.sarif"]),
    )
    self.assertEqual(
        (output_dir / "verified" / "finding-finding-001.sarif").read_bytes(),
        b'{"version": "2.1.0"}',
    )
    self.assertEqual(
        (output_dir / "verified" / f"finding-{hashed_id}.sarif").read_bytes(),
        b'{"runs": []}',
    )

    summary = json.loads(
        (
            output_dir
            / repohost_export.LOG_BUNDLE_DIR
            / repohost_export.LOG_BUNDLE_SUMMARY_FILE
        ).read_text("utf-8")
    )
    self.assertEqual(summary["mode"], "verify")
    self.assertEqual(summary["status"], "ERROR")
    self.assertIn("source file path", summary["error"] or "")
    self.assertEqual(
        [entry["task_id"] for entry in summary["tasks"]],
        sorted(["verify-finding-001", f"verify-{hashed_id}"]),
    )
    self.assertEqual(
        (
            output_dir
            / "cm-logs"
            / "tasks"
            / "verify-finding-001"
            / "runner.log"
        ).read_bytes(),
        b"verify safe log\n",
    )
    self.assertFalse(
        (output_dir / "cm-logs" / "tasks" / "verify-f_stale").exists()
    )

    outside_dir = self.workspace / "outside"
    outside_dir.mkdir()
    symlink_output = self.workspace / "symlink-out"
    symlink_output.symlink_to(outside_dir)
    with self.assertLogs("repohost.export", level="WARNING"):
      batch_workflow.export_artifacts(symlink_output)
    self.assertEqual(list(outside_dir.iterdir()), [])

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0012
  def test_run_verify_batch_zero_dispatched_writes_empty_tasks_summary(
      self,
  ) -> None:
    self.cache.put_bytes(
        "tasks/verify-f_missing/output/f_missing.sarif",
        b'{"stale": "prior"}',
    )
    empty_wf = self._batch_workflow(
        launcher=RecordingLauncher(cache=self.cache),
        artifact_store=InMemoryArtifactStore(),
    )
    with self.assertLogs("repohost.workflow", level="WARNING"):
      empty_wf.run_verify_batch([self._thread("../bad", "101")])
    invalid_out = self.workspace / "invalid-out"
    empty_wf.export_artifacts(invalid_out)
    invalid_summary = json.loads(
        (invalid_out / "cm-logs" / "summary.json").read_text("utf-8")
    )
    self.assertEqual(invalid_summary["mode"], "verify")
    self.assertEqual(invalid_summary["status"], "COMPLETED")
    self.assertIsNone(invalid_summary["error"])
    self.assertEqual(invalid_summary["tasks"], [])
    self.assertEqual(invalid_summary["task_count"], 0)
    self.assertEqual(invalid_summary["omitted_tasks"], 0)
    self.assertFalse((invalid_out / "verified").exists())

    hydrate_fail_wf = self._batch_workflow(
        launcher=RecordingLauncher(cache=self.cache),
        artifact_store=InMemoryArtifactStore(),
    )
    with self.assertLogs("repohost.workflow", level="WARNING"):
      hydrate_fail_wf.run_verify_batch([self._thread("f_missing", "102")])
    hydrate_out = self.workspace / "hydrate-out"
    hydrate_fail_wf.export_artifacts(hydrate_out)
    hydrate_summary = json.loads(
        (hydrate_out / "cm-logs" / "summary.json").read_text("utf-8")
    )
    self.assertEqual(hydrate_summary["mode"], "verify")
    self.assertEqual(hydrate_summary["status"], "ERROR")
    self.assertIn("source file path", hydrate_summary["error"] or "")
    self.assertEqual(hydrate_summary["tasks"], [])
    self.assertEqual(hydrate_summary["task_count"], 0)
    self.assertEqual(hydrate_summary["omitted_tasks"], 0)
    self.assertFalse((hydrate_out / "verified").exists())

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0012
  def test_run_verify_batch_abort_and_cancel_record_export_status(
      self,
  ) -> None:
    self.cache.put_bytes(
        "tasks/verify-f_1/output/f_1.sarif", b'{"verified": 1}'
    )
    self.cache.put_bytes("tasks/verify-f_1/output/runner.log", b"log f_1\n")
    self.cache.put_bytes("tasks/verify-f_2/output/runner.log", b"log f_2\n")
    store = self._store_for("f_1", "f_2")

    cancel_launcher = RecordingLauncher(cache=self.cache)

    def _cancel_stream(**_kwargs: Any):
      yield make_verify_outcome("f_1", "VERIFIED")
      raise KeyboardInterrupt()

    with patch.object(cancel_launcher, "verify", side_effect=_cancel_stream):
      cancel_wf = self._batch_workflow(
          launcher=cancel_launcher, artifact_store=store
      )
      cancel_wf.run_verify_batch(
          [self._thread("f_1", "201"), self._thread("f_2", "202")]
      )
    cancel_out = self.workspace / "cancel-out"
    cancel_wf.export_artifacts(cancel_out)
    cancel_summary = json.loads(
        (cancel_out / "cm-logs" / "summary.json").read_text("utf-8")
    )
    self.assertEqual(cancel_summary["mode"], "verify")
    self.assertEqual(cancel_summary["status"], "CANCELLED")
    self.assertIn("cancelled", (cancel_summary["error"] or "").lower())
    self.assertEqual(
        [entry["task_id"] for entry in cancel_summary["tasks"]],
        ["verify-f_1", "verify-f_2"],
    )
    self.assertTrue((cancel_out / "verified" / "finding-f_1.sarif").is_file())
    self.assertEqual(
        (
            cancel_out / "cm-logs" / "tasks" / "verify-f_2" / "runner.log"
        ).read_bytes(),
        b"log f_2\n",
    )

    err_launcher = RecordingLauncher(
        cache=self.cache, verify_error=LauncherError("Cloud Run down")
    )
    err_wf = self._batch_workflow(launcher=err_launcher, artifact_store=store)
    with self.assertLogs("repohost.workflow", level="ERROR"):
      err_wf.run_verify_batch(
          [self._thread("f_1", "301"), self._thread("f_2", "302")]
      )
    err_out = self.workspace / "err-out"
    err_wf.export_artifacts(err_out)
    err_summary = json.loads(
        (err_out / "cm-logs" / "summary.json").read_text("utf-8")
    )
    self.assertEqual(err_summary["mode"], "verify")
    self.assertEqual(err_summary["status"], "ERROR")
    self.assertEqual(err_summary["error"], "Cloud Run down")
    self.assertEqual(
        [entry["task_id"] for entry in err_summary["tasks"]],
        ["verify-f_1", "verify-f_2"],
    )

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0004
  def test_run_verify_batch_retries_summary_after_hydration_comment_error(
      self,
  ) -> None:
    findings = [
        Finding(finding_id="f_missing", file_path="src/a.py", index=1),
        Finding(finding_id="f_valid", file_path="src/b.py", index=2),
    ]
    summary_body = default_render_summary(
        findings, {"f_missing": CELL_PATCH, "f_valid": CELL_PATCH}
    )
    raw_host = InMemoryRepoHost(
        change_context=self.change_ctx,
        existing_comments=[
            make_comment(
                "sum-1",
                kind="summary",
                body=summary_body,
                is_bot_comment=True,
            ),
            make_comment(
                "fc-2",
                kind="patch",
                finding_id="f_valid",
                body="<!-- codemender-finding:f_valid -->\nFix",
                is_bot_comment=True,
            ),
        ],
    )
    host = MagicMock(wraps=raw_host)
    list_calls = 0

    def _fail_first_list() -> list[Comment]:
      nonlocal list_calls
      list_calls += 1
      if list_calls == 1:
        raise RepoHostError("transient 503 listing notes")
      return raw_host.list_existing_comments()

    host.list_existing_comments.side_effect = _fail_first_list
    launcher = RecordingLauncher(
        cache=self.cache,
        outcomes=[make_verify_outcome("f_valid", "DISMISSED")],
    )
    batch_workflow = self._batch_workflow(
        host=host, launcher=launcher, artifact_store=self._store_for("f_valid")
    )
    with self.assertLogs("repohost.workflow", level="WARNING") as logs:
      batch = batch_workflow.run_verify_batch([
          self._thread("f_missing", "201", finding_body="No path"),
          self._thread("f_valid", "202", finding_body=""),
      ])

    self.assertIsNone(batch.fatal_error)
    self.assertEqual(
        [item.status for item in batch.outcomes],
        [VerifyStatus.ERROR, VerifyStatus.DISMISSED],
    )
    self.assertEqual(list_calls, 2)
    self.assertTrue(
        any("transient 503 listing notes" in message for message in logs.output)
    )
    final_summary = raw_host.current_summary or ""
    self.assertEqual(summary_cell(final_summary, "f_missing"), CELL_PATCH)
    self.assertEqual(summary_cell(final_summary, "f_valid"), CELL_DISMISSED)

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0004
  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0010
  def test_run_verify_batch_staging_failure_and_interrupt_abort_unfinished(
      self,
  ) -> None:
    cases: tuple[tuple[str, BaseException, bool, str], ...] = (
        ("cache_error", OSError("disk full"), False, "disk full"),
        ("interrupt", KeyboardInterrupt(), True, "cancelled"),
    )
    for label, staging_error, expected_cancelled, expected_fragment in cases:
      with self.subTest(staging_abort=label):
        host = InMemoryRepoHost(change_context=self.change_ctx)
        launcher = RecordingLauncher(cache=self.cache)
        batch_workflow = self._batch_workflow(
            host=host,
            launcher=launcher,
            artifact_store=self._store_for("f_1", "f_2"),
        )
        with (
            self.assertLogs("repohost.workflow", level="WARNING"),
            patch.object(
                self.cache, "put_finding", side_effect=staging_error
            ),
        ):
          batch = batch_workflow.run_verify_batch([
              self._thread("f_missing", "200"),
              self._thread("f_1", "201"),
              self._thread("f_2", "202"),
          ])

        self.assertTrue(launcher.stop_called)
        self.assertEqual(launcher.verify_calls, [])
        self.assertEqual(batch.cancelled, expected_cancelled)
        self.assertIsNotNone(batch.fatal_error)
        self.assertEqual(
            [item.finding_id for item in batch.outcomes],
            ["f_missing", "f_1", "f_2"],
        )
        self.assertEqual(
            [item.status for item in batch.outcomes],
            [VerifyStatus.ERROR, VerifyStatus.ERROR, VerifyStatus.ERROR],
        )
        self.assertEqual(
            [comment_id for comment_id, _ in host.replies],
            ["200", "201", "202"],
        )
        _, first_abort_reply = host.replies[1]
        _, second_abort_reply = host.replies[2]
        self.assertIn(expected_fragment, first_abort_reply.lower())
        self.assertIn(expected_fragment, second_abort_reply.lower())


if __name__ == "__main__":
  unittest.main()
