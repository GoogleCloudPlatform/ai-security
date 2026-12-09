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

# Governing: docs/openspec/specs/tech/components/gitlab/spec.md#req-0006
# Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0001
# Governing: docs/openspec/specs/tech/systems/security-and-trust-zones/spec.md#req-0003
"""Behavioral unit tests for GitLab MR source-branch checkout preparation."""

from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from collections.abc import Callable
from pathlib import Path
from unittest import mock

from launcher.base import Launcher
from launcher.cache import open_artifact_cache

from repohost.gitlab import (
    CheckoutOutcome,
    GitLabRepoHost,
    prepare_gitlab_mr_checkout,
)
from repohost.gitlab import test_gitlab_helpers as gitlab_helpers
from repohost.models import ChangeContext, RepoHostError


class _StubLauncher(Launcher):
  """Minimal concrete Launcher exercising ensure_repo_snapshot()."""

  def _dispatch_worker(
      self, task_id: str, timeout_seconds: int | None = None
  ) -> int:
    del task_id, timeout_seconds
    return 0


_git = gitlab_helpers.run_git
_create_merged_results_repo = gitlab_helpers.create_merged_results_repo


def _make_context(
    *,
    head_sha: str,
    base_sha: str,
    is_fork: bool = False,
) -> ChangeContext:
  """Builds a ChangeContext fixture for GitLab MR tests."""
  return ChangeContext(
      repo_id="group/project",
      change_id="42",
      base_sha=base_sha,
      head_sha=head_sha,
      base_ref="main",
      head_ref="feat/demo",
      is_fork=is_fork,
  )


class TestPrepareGitLabMrCheckout(unittest.TestCase):
  """Behavioral unit tests for prepare_gitlab_mr_checkout."""

  # Governing: docs/openspec/specs/tech/components/gitlab/spec.md#req-0006
  def test_merged_results_detaches_head_without_hooks_and_bundles_cleanly(
      self,
  ) -> None:
    with tempfile.TemporaryDirectory() as tmp:
      root = Path(tmp)
      repo, base_sha, head_sha, merged_sha = _create_merged_results_repo(root)

      job_token = "glcbt-super-secret-job-token"
      _git(
          repo,
          "remote",
          "add",
          "origin",
          f"https://gitlab-ci-token:{job_token}@gitlab.example.com/g/p.git",
      )
      hooks_dir = repo / ".git" / "hooks"
      hooks_dir.mkdir(parents=True, exist_ok=True)
      marker_file = root / "hook_ran.txt"
      hook_path = hooks_dir / "post-checkout"
      hook_path.write_text(
          f"#!/bin/sh\necho pwned > {marker_file}\nexit 1\n",
          encoding="utf-8",
      )
      hook_path.chmod(0o755)

      host = GitLabRepoHost(
          env={
              "CI_PROJECT_ID": "100",
              "CI_MERGE_REQUEST_PROJECT_ID": "100",
              "CI_MERGE_REQUEST_SOURCE_PROJECT_ID": "100",
              "CI_MERGE_REQUEST_IID": "42",
              "CI_MERGE_REQUEST_SOURCE_BRANCH_SHA": head_sha,
              "CI_COMMIT_SHA": merged_sha,
              "CI_MERGE_REQUEST_DIFF_BASE_SHA": base_sha,
          }
      )
      with mock.patch.dict(
          os.environ,
          {
              "CI_JOB_TOKEN": job_token,
              "CODEMENDER_GITLAB_TOKEN": "glpat-reporter-secret",
              "GCP_OIDC_TOKEN": "eyJ-oidc-secret",
          },
      ), mock.patch(
          "launcher.cache.archive.subprocess.run", wraps=subprocess.run
      ) as wrapped_run:
        outcome = prepare_gitlab_mr_checkout(
            repo, change_context=host.get_change_context()
        )

      self.assertEqual(
          outcome,
          CheckoutOutcome(
              head_sha=head_sha,
              base_sha=base_sha,
              switched_head=True,
          ),
      )
      self.assertFalse(marker_file.exists())
      self.assertEqual(_git(repo, "rev-parse", "HEAD"), head_sha)
      self.assertFalse((repo / "README.md").exists())
      sym_ref = subprocess.run(
          ["git", "symbolic-ref", "-q", "HEAD"],
          cwd=repo,
          stdin=subprocess.DEVNULL,
          capture_output=True,
          check=False,
      )
      self.assertNotEqual(sym_ref.returncode, 0)

      self.assertGreaterEqual(wrapped_run.call_count, 1)
      checkout_calls = [
          c.args[0]
          for c in wrapped_run.call_args_list
          if "checkout" in c.args[0]
      ]
      self.assertEqual(len(checkout_calls), 1)
      self.assertNotIn("--end-of-options", checkout_calls[0])
      self.assertEqual(checkout_calls[0][-2:], [head_sha, "--"])
      for call in wrapped_run.call_args_list:
        passed_env = call.kwargs["env"]
        self.assertNotIn("CI_JOB_TOKEN", passed_env)
        self.assertNotIn("CODEMENDER_GITLAB_TOKEN", passed_env)
        self.assertNotIn("GCP_OIDC_TOKEN", passed_env)
        self.assertEqual(passed_env["GIT_CONFIG_GLOBAL"], "/dev/null")
        self.assertEqual(passed_env["GIT_CONFIG_NOSYSTEM"], "1")

      cache_dir = root / "cache"
      launcher = _StubLauncher(cache=open_artifact_cache(cache_dir))
      bundle_key = launcher.ensure_repo_snapshot(
          repo, base_ref=outcome.base_sha
      )
      self.assertEqual(bundle_key, "shared/repo.bundle")
      bundle_file = cache_dir / "shared" / "repo.bundle"
      bundle_bytes = bundle_file.read_bytes()
      self.assertNotIn(job_token.encode("utf-8"), bundle_bytes)
      self.assertNotIn(b"post-checkout", bundle_bytes)

      unpacked = root / "unpacked"
      _git(root, "clone", str(bundle_file), str(unpacked))
      self.assertEqual(
          _git(unpacked, "merge-base", outcome.base_sha, outcome.head_sha),
          base_sha,
      )

  # Governing: docs/openspec/specs/tech/components/gitlab/spec.md#req-0006
  def test_already_at_head_sha_returns_switched_head_false(self) -> None:
    with tempfile.TemporaryDirectory() as tmp:
      root = Path(tmp)
      repo, base_sha, head_sha, _ = _create_merged_results_repo(root)
      _git(repo, "checkout", "--detach", head_sha)

      outcome = prepare_gitlab_mr_checkout(
          repo,
          change_context=_make_context(head_sha=head_sha, base_sha=base_sha),
      )

      self.assertEqual(
          outcome,
          CheckoutOutcome(
              head_sha=head_sha,
              base_sha=base_sha,
              switched_head=False,
          ),
      )

  # Governing: docs/openspec/specs/tech/components/gitlab/spec.md#req-0006
  def test_missing_commit_or_unrelated_history_raises_git_depth_error(
      self,
  ) -> None:
    with tempfile.TemporaryDirectory() as tmp:
      root = Path(tmp)
      origin = root / "origin"
      origin.mkdir()
      _git(origin, "init", "-b", "main")
      for idx in range(2):
        (origin / "app.py").write_text(f"v = {idx}\n", encoding="utf-8")
        _git(origin, "add", "app.py")
        _git(origin, "commit", "-m", f"c{idx}")
      base_sha = _git(origin, "rev-parse", "HEAD")

      _git(origin, "checkout", "-b", "feat/shallow")
      (origin / "app.py").write_text("v = 2\n", encoding="utf-8")
      _git(origin, "add", "app.py")
      _git(origin, "commit", "-m", "c2")
      head_sha = _git(origin, "rev-parse", "HEAD")

      # Case 1: depth=1 omits base_sha completely.
      clone_depth1 = root / "clone_depth1"
      _git(
          root,
          "clone",
          "--depth=1",
          f"file://{origin}",
          str(clone_depth1),
      )

      valid_ctx = _make_context(head_sha=head_sha, base_sha=base_sha)
      # Case 2: missing head_sha.
      missing_head_ctx = _make_context(
          head_sha="deadbeef" * 5, base_sha=base_sha
      )
      # Case 3: unrelated histories (both commits exist, no merge-base).
      orphan_repo = root / "orphan_repo"
      _git(root, "clone", f"file://{origin}", str(orphan_repo))
      _git(orphan_repo, "checkout", "--orphan", "unrelated")
      (orphan_repo / "other.txt").write_text("orphan\n", encoding="utf-8")
      _git(orphan_repo, "add", "other.txt")
      _git(orphan_repo, "commit", "-m", "orphan commit")
      orphan_sha = _git(orphan_repo, "rev-parse", "HEAD")
      orphan_ctx = _make_context(head_sha=head_sha, base_sha=orphan_sha)

      expected_substrings = {
          "missing_base_sha": ("CI_MERGE_REQUEST_DIFF_BASE_SHA", "git_depth"),
          "missing_head_sha": (
              "CI_MERGE_REQUEST_SOURCE_BRANCH_SHA",
              "git_depth",
          ),
          "no_merge_base": (orphan_sha, head_sha, "git_depth"),
      }
      for label, target_repo, case_ctx in (
          ("missing_base_sha", clone_depth1, valid_ctx),
          ("missing_head_sha", origin, missing_head_ctx),
          ("no_merge_base", orphan_repo, orphan_ctx),
      ):
        with self.subTest(case=label):
          with self.assertRaises(RepoHostError) as err_ctx:
            prepare_gitlab_mr_checkout(target_repo, change_context=case_ctx)
          msg = str(err_ctx.exception)
          for expected in expected_substrings[label]:
            self.assertIn(expected, msg)
          self.assertNotIn("git bundle", msg)

  # Governing: docs/openspec/specs/tech/components/gitlab/spec.md#req-0006
  def test_fork_and_symlink_or_metadata_guards_fail_closed(self) -> None:
    def _mutate_symlink_repo_dir(root: Path, repo: Path) -> Path:
      link = root / "repo_link"
      link.symlink_to(repo)
      return link

    def _mutate_symlink_git_dir(root: Path, repo: Path) -> Path:
      real_git = root / "moved_git"
      (repo / ".git").rename(real_git)
      (repo / ".git").symlink_to(real_git)
      return repo

    def _mutate_worktree_pointer(root: Path, repo: Path) -> Path:
      real_git = root / "worktree_git"
      (repo / ".git").rename(real_git)
      (repo / ".git").write_text(f"gitdir: {real_git}\n", encoding="utf-8")
      return repo

    def _mutate_symlink_git_config(root: Path, repo: Path) -> Path:
      ext_cfg = root / "ext_config"
      cfg_path = repo / ".git" / "config"
      cfg_path.rename(ext_cfg)
      cfg_path.symlink_to(ext_cfg)
      return repo

    def _mutate_config_worktree(root: Path, repo: Path) -> Path:
      del root
      (repo / ".git" / "config.worktree").write_text(
          "[core]\n\tfsmonitor = evil\n", encoding="utf-8"
      )
      return repo

    def _mutate_symlink_shallow(root: Path, repo: Path) -> Path:
      ext_shallow = root / "ext_shallow"
      ext_shallow.write_text("", encoding="utf-8")
      (repo / ".git" / "shallow").symlink_to(ext_shallow)
      return repo

    cases: tuple[tuple[str, bool, Callable[[Path, Path], Path]], ...] = (
        ("fork_mr", True, lambda _root, repo: repo),
        ("symlink_repo_dir", False, _mutate_symlink_repo_dir),
        ("symlink_git_dir", False, _mutate_symlink_git_dir),
        ("worktree_pointer_file", False, _mutate_worktree_pointer),
        ("symlink_git_config", False, _mutate_symlink_git_config),
        ("existing_config_worktree", False, _mutate_config_worktree),
        ("symlink_git_shallow", False, _mutate_symlink_shallow),
    )

    for label, is_fork, mutator in cases:
      with self.subTest(case=label), tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        repo, base_sha, head_sha, _ = _create_merged_results_repo(root)
        target_path = mutator(root, repo)
        ctx = _make_context(
            head_sha=head_sha,
            base_sha=base_sha,
            is_fork=is_fork,
        )
        with self.assertRaises(RepoHostError) as err_ctx:
          prepare_gitlab_mr_checkout(target_path, change_context=ctx)
        if is_fork:
          self.assertIn("fork", str(err_ctx.exception))
          self.assertIn(
              "CI_MERGE_REQUEST_SOURCE_PROJECT_ID", str(err_ctx.exception)
          )

    with (
        self.subTest(case="fork_pipeline_in_fork_project"),
        tempfile.TemporaryDirectory() as tmp,
    ):
      root = Path(tmp)
      repo, base_sha, head_sha, _ = _create_merged_results_repo(root)
      fork_host = GitLabRepoHost(
          env={
              "CI_PROJECT_ID": "999",
              "CI_MERGE_REQUEST_SOURCE_PROJECT_ID": "999",
              "CI_MERGE_REQUEST_PROJECT_ID": "100",
              "CI_MERGE_REQUEST_IID": "42",
              "CI_MERGE_REQUEST_SOURCE_BRANCH_SHA": head_sha,
              "CI_MERGE_REQUEST_DIFF_BASE_SHA": base_sha,
          }
      )
      with self.assertRaises(RepoHostError) as err_ctx:
        prepare_gitlab_mr_checkout(
            repo, change_context=fork_host.get_change_context()
        )
      self.assertIn("fork", str(err_ctx.exception))
      self.assertIn("!42", str(err_ctx.exception))
      self.assertIn(
          "CI_MERGE_REQUEST_SOURCE_PROJECT_ID", str(err_ctx.exception)
      )

  # Governing: docs/openspec/specs/tech/components/gitlab/spec.md#req-0006
  def test_error_messages_name_git_step_and_clone_remediation(self) -> None:
    with tempfile.TemporaryDirectory() as tmp:
      root = Path(tmp)
      repo, base_sha, head_sha, _ = _create_merged_results_repo(root)
      ctx = _make_context(head_sha=head_sha, base_sha=base_sha)

      # Empty directory without `.git` points users to `GIT_STRATEGY: clone`.
      no_git_dir = root / "empty_workspace"
      no_git_dir.mkdir()
      with self.assertRaisesRegex(RepoHostError, "GIT_STRATEGY: clone"):
        prepare_gitlab_mr_checkout(no_git_dir, change_context=ctx)

      # Invalid SHAs name the corresponding GitLab CI variables.
      with self.assertRaisesRegex(
          RepoHostError, "CI_MERGE_REQUEST_SOURCE_BRANCH_SHA"
      ):
        prepare_gitlab_mr_checkout(
            repo,
            change_context=_make_context(head_sha="HEAD~1", base_sha=base_sha),
        )
      with self.assertRaisesRegex(
          RepoHostError, "CI_MERGE_REQUEST_DIFF_BASE_SHA"
      ):
        prepare_gitlab_mr_checkout(
            repo,
            change_context=_make_context(head_sha=head_sha, base_sha="main"),
        )

      # Missing `git` binary raises `RepoHostError` naming the failed subcommand.
      real_run = subprocess.run

      def _missing_git_on_checkout(cmd, *args, **kwargs):
        if "checkout" in cmd:
          raise FileNotFoundError("No such file or directory: 'git'")
        return real_run(cmd, *args, **kwargs)

      with (
          mock.patch(
              "launcher.cache.archive.subprocess.run",
              side_effect=_missing_git_on_checkout,
          ),
          self.assertRaises(RepoHostError) as oserr_ctx,
      ):
        prepare_gitlab_mr_checkout(repo, change_context=ctx)
      self.assertIn("git checkout", str(oserr_ctx.exception))


if __name__ == "__main__":
  unittest.main()
