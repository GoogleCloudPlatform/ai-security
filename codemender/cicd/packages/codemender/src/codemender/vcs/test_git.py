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

# Governing: docs/openspec/specs/tech/components/find-diff/spec.md#req-0002
# Governing: docs/openspec/specs/tech/components/fix/spec.md#req-0003
# Governing: docs/openspec/specs/tech/components/fix/spec.md#req-0005
# Governing: docs/openspec/specs/tech/components/verify/spec.md#req-0003
# Governing: docs/openspec/specs/tech/components/verify/spec.md#req-0007
# Governing: docs/openspec/specs/tech/systems/security-and-trust-zones/spec.md#req-0003
"""Unit tests for codemender.vcs.git module."""

import base64
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

_PKG_DIR = Path(__file__).resolve().parents[2]
if str(_PKG_DIR) not in sys.path:
  sys.path.insert(0, str(_PKG_DIR))

from codemender.vcs.git import (
    diff_working_tree,
    enforce_https_url,
    get_git_auth_header,
    is_git_repository,
    is_protected_config_path,
    list_uncommitted_paths,
    normalize_repo_relative_path,
    parse_patch_to_suggestions,
    parse_repo_owner_and_name,
    ref_exists,
    reset_working_tree,
    sanitize_git_url,
)


class TestVcsGit(unittest.TestCase):

  def test_get_git_auth_header(self):
    """Verify the generation of HTTP Basic auth header for Git."""
    token = "fake_token"
    header = get_git_auth_header(token)
    expected_token_b64 = base64.b64encode(b"x-access-token:fake_token").decode(
        "utf-8"
    )
    self.assertEqual(
        header, f"http.extraheader=AUTHORIZATION: Basic {expected_token_b64}"
    )

  def test_enforce_https_url(self):
    """Verify SSH git repository URLs are correctly converted to HTTPS."""
    test_cases = [
        (
            "git@github.com:my-org/my-repo.git",
            "https://github.com/my-org/my-repo.git",
        ),
        (
            "ssh://git@github.com/my-org/my-repo.git",
            "https://github.com/my-org/my-repo.git",
        ),
        ("git@github.corp.com:org/repo", "https://github.corp.com/org/repo"),
        ("https://github.com/org/repo.git", "https://github.com/org/repo.git"),
    ]
    for url, expected in test_cases:
      with self.subTest(url=url):
        self.assertEqual(enforce_https_url(url), expected)

  def test_sanitize_git_url(self):
    """Verify embedded credentials and parameters are removed from Git URLs."""
    test_cases = [
        (
            "https://github.com/my-org/my-repo.git",
            "https://github.com/my-org/my-repo.git",
        ),
        (
            "https://x-access-token:token123@github.com/my-org/my-repo.git",
            "https://github.com/my-org/my-repo.git",
        ),
        (
            "http://user:pass@github.corp.com:8443/org/repo?branch=main#readme",
            "http://github.corp.com:8443/org/repo",
        ),
        ("git@github.com:org/repo.git", "https://github.com/org/repo.git"),
    ]
    for url, expected in test_cases:
      with self.subTest(url=url):
        self.assertEqual(sanitize_git_url(url), expected)

  def test_parse_repo_owner_and_name(self):
    """Verify parsing owner and repo name from GitHub URLs."""
    owner, repo = parse_repo_owner_and_name(
        "https://github.com/my-org/my-repo.git"
    )
    self.assertEqual(owner, "my-org")
    self.assertEqual(repo, "my-repo")

  def test_is_git_repository(self):
    """Verify is_git_repository identifies valid Git worktrees and subdirectories and rejects non-Git paths."""
    with tempfile.TemporaryDirectory() as non_git_dir:
      self.assertFalse(is_git_repository(non_git_dir))
      self.assertFalse(is_git_repository(os.path.join(non_git_dir, "does_not_exist")))
      self.assertFalse(is_git_repository(""))

    with tempfile.TemporaryDirectory() as repo_dir:
      subprocess.run(["git", "init"], cwd=repo_dir, check=True, capture_output=True)
      self.assertTrue(is_git_repository(repo_dir))

      sub_dir = os.path.join(repo_dir, "nested", "subdir")
      os.makedirs(sub_dir, exist_ok=True)
      self.assertTrue(is_git_repository(sub_dir))

  def test_ref_exists(self):
    """Verify ref_exists resolves valid commit refs and rejects missing, malformed, or flag-like refs."""
    with tempfile.TemporaryDirectory() as repo_dir:
      self.assertFalse(ref_exists(os.path.join(repo_dir, "nonexistent_dir"), "HEAD"))
      self.assertFalse(ref_exists("", "HEAD"))

      subprocess.run(["git", "init"], cwd=repo_dir, check=True, capture_output=True)
      subprocess.run(
          ["git", "config", "user.name", "Test"],
          cwd=repo_dir,
          check=True,
          capture_output=True,
      )
      subprocess.run(
          ["git", "config", "user.email", "test@example.com"],
          cwd=repo_dir,
          check=True,
          capture_output=True,
      )

      with open(os.path.join(repo_dir, "README.md"), "w") as f:
        f.write("# Test\n")
      subprocess.run(
          ["git", "add", "README.md"], cwd=repo_dir, check=True, capture_output=True
      )
      subprocess.run(
          ["git", "commit", "-m", "initial commit"],
          cwd=repo_dir,
          check=True,
          capture_output=True,
      )

      # Create a branch and a tag
      subprocess.run(
          ["git", "branch", "feature-branch"],
          cwd=repo_dir,
          check=True,
          capture_output=True,
      )
      subprocess.run(
          ["git", "tag", "--no-sign", "v1.0.0"],
          cwd=repo_dir,
          check=True,
          capture_output=True,
      )

      sha_res = subprocess.run(
          ["git", "rev-parse", "HEAD"],
          cwd=repo_dir,
          check=True,
          capture_output=True,
          text=True,
      )
      full_sha = sha_res.stdout.strip()
      short_sha = full_sha[:7]

      # Valid references
      self.assertTrue(ref_exists(repo_dir, "HEAD"))
      self.assertTrue(ref_exists(repo_dir, "feature-branch"))
      self.assertTrue(ref_exists(repo_dir, "v1.0.0"))
      self.assertTrue(ref_exists(repo_dir, full_sha))
      self.assertTrue(ref_exists(repo_dir, short_sha))

      # Invalid / missing references
      self.assertFalse(ref_exists(repo_dir, "origin/nonexistent"))
      self.assertFalse(ref_exists(repo_dir, "origin/..bad..ref"))
      self.assertFalse(ref_exists(repo_dir, ""))
      self.assertFalse(ref_exists(repo_dir, "   "))
      self.assertFalse(ref_exists(repo_dir, "--help"))
      self.assertFalse(ref_exists(repo_dir, "-q"))



class TestWorkingTreeHelpers(unittest.TestCase):
  """`list_uncommitted_paths` and `diff_working_tree`, used by `cm-runner fix`."""

  _EXCLUDE = (".cm_project", ".exploit")

  def setUp(self):
    super().setUp()
    self.repo = tempfile.mkdtemp(prefix="cm_runner_worktree_")
    self.addCleanup(shutil.rmtree, self.repo, True)
    self.git("init", "-q")
    self.git("config", "user.name", "Test User")
    self.git("config", "user.email", "test@example.com")
    self.git("config", "core.autocrlf", "false")
    self.write("app.py", b"x = 1\n")
    self.write("crlf.txt", b"one\r\ntwo\r\n")
    self.write("sub/old.py", b"y = 2\n")
    self.write(".gitignore", b"*.log\n")
    self.git("add", ".")
    self.git("commit", "-q", "-m", "init")

  def git(self, *args):
    return subprocess.run(
        ["git", *args], cwd=self.repo, check=True, capture_output=True,
        timeout=30,
    ).stdout

  def write(self, path, data):
    full = os.path.join(self.repo, path)
    os.makedirs(os.path.dirname(full), exist_ok=True)
    with open(full, "wb") as handle:
      handle.write(data)

  def test_clean_tree_with_only_excluded_and_ignored_files(self):
    self.write(".cm_project", b"{}")
    self.write(".exploit/poc.sh", b"#!/bin/sh\n")
    self.write("debug.log", b"noise\n")
    self.assertEqual(list_uncommitted_paths(self.repo, self._EXCLUDE), [])
    self.assertEqual(diff_working_tree(self.repo, self._EXCLUDE), b"")

  def test_lists_modified_staged_untracked_and_renamed(self):
    self.write("app.py", b"x = 3\n")
    self.write("new.py", b"z = 4\n")
    self.git("mv", "sub/old.py", "sub/renamed.py")
    self.write(".cm_project", b"{}")
    self.assertEqual(
        sorted(list_uncommitted_paths(self.repo, self._EXCLUDE)),
        ["app.py", "new.py", "sub/renamed.py"],
    )

  def test_not_a_repository(self):
    plain = tempfile.mkdtemp(prefix="cm_runner_plain_")
    self.addCleanup(shutil.rmtree, plain, True)
    with self.assertLogs("codemender-orchestrator", level="ERROR"):
      self.assertIsNone(list_uncommitted_paths(plain))
      self.assertIsNone(diff_working_tree(plain))

  def test_patch_round_trips_byte_for_byte(self):
    self.write("app.py", b"x = 3\n")
    self.write("crlf.txt", b"one\r\nTWO\r\n")
    self.write("new.py", b"z = 4\n")
    self.write("blob.bin", bytes(range(256)))
    self.write(".cm_project", b"{}")
    self.write(".exploit/poc.sh", b"#!/bin/sh\n")

    patch = diff_working_tree(self.repo, self._EXCLUDE)

    self.assertIn(b"one\r\n-two\r\n+TWO\r\n", patch)
    self.assertNotIn(b".cm_project", patch)
    self.assertNotIn(b".exploit", patch)
    clone = tempfile.mkdtemp(prefix="cm_runner_clone_")
    self.addCleanup(shutil.rmtree, clone, True)
    subprocess.run(
        ["git", "clone", "-q", "-c", "core.autocrlf=false", self.repo, clone],
        check=True, capture_output=True, timeout=30,
    )
    subprocess.run(
        ["git", "apply", "-"], cwd=clone, input=patch, check=True,
        capture_output=True, timeout=30,
    )
    for name in ("app.py", "crlf.txt", "new.py", "blob.bin"):
      with self.subTest(file=name):
        with open(os.path.join(clone, name), "rb") as got, open(
            os.path.join(self.repo, name), "rb"
        ) as want:
          self.assertEqual(got.read(), want.read())

  def test_new_file_contents_are_not_staged(self):
    self.write("new.py", b"z = 4\n")
    diff_working_tree(self.repo, self._EXCLUDE)
    self.assertEqual(self.git("diff", "--cached"), b"")
    self.assertEqual(self.git("ls-files", "new.py").strip(), b"new.py")

  def test_diff_working_tree_with_ignored_and_excluded_path(self):
    self.write(".gitignore", b"*.log\n.cm_project\n.cm_project/\n")
    self.git("add", ".gitignore")
    self.git("commit", "-q", "-m", "ignore cm_project")
    self.write("app.py", b"x = 99\n")
    self.write(".cm_project", b'{"key": "value"}')

    patch = diff_working_tree(self.repo, self._EXCLUDE)
    self.assertIsNotNone(patch)
    self.assertIn(b"-x = 1\n+x = 99\n", patch)
    self.assertNotIn(b".cm_project", patch)

  def test_user_git_config_cannot_change_the_format(self):
    for key, value in (
        ("color.diff", "always"),
        ("diff.noprefix", "true"),
        ("diff.mnemonicPrefix", "true"),
        ("diff.relative", "true"),
    ):
      self.git("config", key, value)
    self.write("app.py", b"x = 3\n")
    patch = diff_working_tree(os.path.join(self.repo), self._EXCLUDE)
    self.assertTrue(patch.startswith(b"diff --git a/app.py b/app.py\n"), patch)
    self.assertNotIn(b"\x1b[", patch)

  def test_reset_working_tree_restores_tracked_and_cleans_untracked_except_exclude(self):
    self.write("app.py", b"x = 999\n")
    self.write("untracked.txt", b"junk\n")
    self.write(".cm_project", b"{}")
    self.write(".exploit/poc.sh", b"#!/bin/sh\n")

    self.assertTrue(reset_working_tree(self.repo, self._EXCLUDE))

    with open(os.path.join(self.repo, "app.py"), "rb") as handle:
      self.assertEqual(handle.read(), b"x = 1\n")
    self.assertFalse(os.path.exists(os.path.join(self.repo, "untracked.txt")))
    self.assertTrue(os.path.exists(os.path.join(self.repo, ".cm_project")))
    self.assertTrue(os.path.exists(os.path.join(self.repo, ".exploit/poc.sh")))


class TestProtectedConfigPaths(unittest.TestCase):
  """Tests for CI/CodeMender config path protection in suggestion parsing."""

  def test_normalize_repo_relative_path(self):
    cases = (
        ("scripts/../.github/workflows/ci.yml", ".github/workflows/ci.yml"),
        ("dir/../.gitlab-ci.yml", ".gitlab-ci.yml"),
        ("pkg/../.codemender.yaml", ".codemender.yaml"),
        ("./../.gitlab-ci.yml", ".gitlab-ci.yml"),
        ("././.github/workflows/ci.yml", ".github/workflows/ci.yml"),
        ("../.gitlab-ci.yml", ".gitlab-ci.yml"),
        ("../../.gitlab-ci.yml", ".gitlab-ci.yml"),
        ("scripts\\..\\.github\\workflows\\ci.yml", ".github/workflows/ci.yml"),
        ("/github/workspace/src/app.py", "src/app.py"),
        ("//github/workspace/scripts/../.github/ci.yml", ".github/ci.yml"),
        (
            "/__w/owner/repo/repo/scripts/../.codemender.yaml",
            ".codemender.yaml",
        ),
        ("src/app.py", "src/app.py"),
        ("./src/app.py", "src/app.py"),
        ("/src/app.py", "src/app.py"),
        ("", ""),
        ("   ", ""),
        (".", ""),
        ("..", ""),
        ("/", ""),
    )
    for raw, expected in cases:
      with self.subTest(raw=raw):
        self.assertEqual(normalize_repo_relative_path(raw), expected)

    self.assertEqual(
        normalize_repo_relative_path(
            "/tmp/repo/scripts/../.github/workflows/ci.yml",
            repo_dir="/tmp/repo",
        ),
        ".github/workflows/ci.yml",
    )
    self.assertEqual(
        normalize_repo_relative_path(
            "//tmp/repo/src/app.py",
            repo_dir="/tmp/repo",
        ),
        "src/app.py",
    )
    self.assertEqual(
        normalize_repo_relative_path("/tmp/repo/.", repo_dir="/tmp/repo"), ""
    )

  def test_is_protected_config_path(self):
    protected = (
        ".github/workflows/ci.yml",
        ".GitHub/Actions/run/action.yml",
        ".github",
        ".gitlab/ci.yml",
        ".gitlab-ci.yml",
        ".gitlab-ci.yaml",
        ".GITLAB-CI.YML",
        ".codemender.yaml",
        ".codemender.yml",
        "codemender.yaml",
        "codemender.yml",
        ".codemender/command_policy.yaml",
        "./.github/workflows/deploy.yml",
        "././.github/workflows/ci.yml",
        "scripts/../.github/workflows/ci.yml",
        "dir/../.gitlab-ci.yml",
        "pkg/../.codemender.yaml",
        "./../.gitlab-ci.yml",
        "../.gitlab-ci.yml",
        "../../.gitlab-ci.yml",
        "foo/../../.github/workflows/ci.yml",
        "dir/subdir/../../.codemender.yaml",
        "nested/../.gitlab-ci.yaml",
        "a/b/../../codemender.yaml",
    )
    for path in protected:
      with self.subTest(protected=path):
        self.assertTrue(is_protected_config_path(path))

    allowed = (
        "",
        ".",
        "..",
        "src/app.py",
        "templates/index.html",
        ".github_backup/ci.yml",
        ".gitlab_notes/readme.md",
        "docs/codemender.yaml",
        "scripts/../src/app.py",
        "foo/../docs/codemender.yaml",
    )
    for path in allowed:
      with self.subTest(allowed=path):
        self.assertFalse(is_protected_config_path(path))

  def test_parse_patch_to_suggestions_blocks_ci_and_codemender_configs(self):
    cases = (
        (
            ".github/workflows/ci.yml",
            "modifies workflow or GitHub configuration",
        ),
        (".gitlab-ci.yml", "modifies CI or CodeMender configuration"),
        (".gitlab/pipeline.yml", "modifies CI or CodeMender configuration"),
        (".codemender.yaml", "modifies CI or CodeMender configuration"),
        (".codemender/policy.yaml", "modifies CI or CodeMender configuration"),
        (
            "scripts/../.github/workflows/ci.yml",
            "modifies workflow or GitHub configuration",
        ),
        ("dir/../.gitlab-ci.yml", "modifies CI or CodeMender configuration"),
        ("./../.gitlab-ci.yml", "modifies CI or CodeMender configuration"),
        ("pkg/../.codemender.yaml", "modifies CI or CodeMender configuration"),
    )
    for path, expected_fragment in cases:
      with self.subTest(path=path):
        patch = (
            f"diff --git a/{path} b/{path}\n"
            f"--- a/{path}\n"
            f"+++ b/{path}\n"
            "@@ -1,1 +1,1 @@\n"
            "-old\n"
            "+new\n"
        )
        hunks, blockers = parse_patch_to_suggestions(".", patch)
        self.assertEqual(hunks, [])
        self.assertTrue(
            any(expected_fragment in b for b in blockers),
            f"Expected {expected_fragment!r} in {blockers!r}",
        )


  def test_validate_https_git_url(self):
    from codemender.vcs.git import validate_https_git_url  # pylint: disable=g-import-not-at-top

    self.assertEqual(
        validate_https_git_url("git@github.com:org/repo.git"),
        "https://github.com/org/repo.git",
    )
    self.assertEqual(
        validate_https_git_url("https://user:tok@github.com/org/repo.git"),
        "https://github.com/org/repo.git",
    )
    for bad_url in (
        "http://github.com/org/repo.git",
        "file:///tmp/repo",
        "ext::sh -c evil",
        "--upload-pack=evil",
        "https://github.com/org/repo with space",
    ):
      with self.subTest(bad_url=bad_url):
        with self.assertRaises(ValueError):
          validate_https_git_url(bad_url)

  def test_run_git_for_bytes_disables_hooks_and_fsmonitor(self):
    from unittest.mock import MagicMock, patch  # pylint: disable=g-import-not-at-top
    from codemender.vcs.git import _run_git_for_bytes  # pylint: disable=g-import-not-at-top

    with patch("codemender.vcs.git.subprocess.run") as mock_run:
      mock_run.return_value = MagicMock(returncode=0, stdout=b"ok", stderr=b"")
      self.assertEqual(_run_git_for_bytes("/tmp", ["status"]), b"ok")
      cmd = mock_run.call_args.args[0]
      self.assertEqual(
          cmd[:5],
          [
              "git",
              "-c",
              "core.hooksPath=/dev/null",
              "-c",
              "core.fsmonitor=false",
          ],
      )


if __name__ == "__main__":
  unittest.main()

