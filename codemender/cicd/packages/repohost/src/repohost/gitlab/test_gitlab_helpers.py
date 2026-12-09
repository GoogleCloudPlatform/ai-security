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

"""Shared test fixtures and builders for `repohost.gitlab` unit tests.

Named ``test_*.py`` so setuptools ``exclude-package-data`` excludes it from
built wheels while intentionally defining no ``test_*`` functions or ``Test*``
classes so pytest collects zero tests from this module.
"""

from __future__ import annotations

import contextlib
import io
import itertools
import os
from pathlib import Path
import subprocess
import unittest

from repohost.gitlab import __main__ as gitlab_main

SAMPLE_OIDC_TOKEN = "eyJhbGciOiJSUzI1NiJ9.synthetic-oidc.signature"
SAMPLE_GITLAB_TOKEN = "glpat-synthetic-reporter-secret"
SAMPLE_JOB_TOKEN = "glcbt-synthetic-ci-job-secret"
SAMPLE_PROVIDER = (
    "projects/123456789012/locations/global/"
    "workloadIdentityPools/cm-pool/providers/cm-prov"
)
SAMPLE_SERVICE_ACCOUNT = "cm-caller@example-project-01.iam.gserviceaccount.com"

_COMMIT_EPOCH = itertools.count(1_700_000_000, 60)


def valid_env(**overrides: str) -> dict[str, str]:
  """Builds a valid baseline GitLab CI environment dictionary."""
  env = {
      "GCP_PROJECT_ID": "example-project-01",
      "GCP_WIF_PROVIDER": SAMPLE_PROVIDER,
      "GCP_SERVICE_ACCOUNT": SAMPLE_SERVICE_ACCOUNT,
      "CODEMENDER_GCS_TRANSIT_BUCKET": "cm-transit-bucket-01",
      "CODEMENDER_CLOUD_RUN_JOB_NAME": "codemender-runner",
      "CODEMENDER_GCP_REGION": "us-central1",
      "GCP_OIDC_TOKEN": SAMPLE_OIDC_TOKEN,
      "CODEMENDER_GITLAB_TOKEN": SAMPLE_GITLAB_TOKEN,
      "CI_JOB_TOKEN": SAMPLE_JOB_TOKEN,
  }
  env.update(overrides)
  return env


def run_cli(
    argv: list[str],
    env: dict[str, str] | None = None,
) -> tuple[int, str, str]:
  """Runs `gitlab_main.main` capturing `(exit_code, stdout, stderr)`."""
  stdout_buffer = io.StringIO()
  stderr_buffer = io.StringIO()
  with (
      contextlib.redirect_stdout(stdout_buffer),
      contextlib.redirect_stderr(stderr_buffer),
  ):
    exit_code = gitlab_main.main(argv=argv, env=env)
  return exit_code, stdout_buffer.getvalue(), stderr_buffer.getvalue()


class IsolatedEnvironTestCase(unittest.TestCase):
  """Base TestCase restoring `os.environ` after every test method."""

  def setUp(self) -> None:
    super().setUp()
    snapshot = dict(os.environ)

    def _restore() -> None:
      os.environ.clear()
      os.environ.update(snapshot)

    self.addCleanup(_restore)


def run_git(repo_dir: Path, *args: str) -> str:
  """Runs scrubbed local git in `repo_dir` and returns stripped stdout."""
  stamp = f"{next(_COMMIT_EPOCH)} +0000"
  env = {
      "PATH": os.environ.get("PATH", "/bin:/usr/bin"),
      "HOME": str(repo_dir),
      "LANG": "C.UTF-8",
      "GIT_CONFIG_NOSYSTEM": "1",
      "GIT_CONFIG_GLOBAL": "/dev/null",
      "GIT_AUTHOR_DATE": stamp,
      "GIT_COMMITTER_DATE": stamp,
  }
  completed = subprocess.run(
      [
          "git",
          "-c",
          "user.name=Test User",
          "-c",
          "user.email=dev@example.com",
          "-c",
          "commit.gpgsign=false",
          *args,
      ],
      cwd=repo_dir,
      env=env,
      stdin=subprocess.DEVNULL,
      capture_output=True,
      text=True,
      timeout=30,
      check=True,
  )
  return completed.stdout.strip()


def create_merged_results_repo(root: Path) -> tuple[Path, str, str, str]:
  """Creates a local git repo with base, MR source head, and merged commit."""
  repo = root / "repo"
  repo.mkdir()
  run_git(repo, "init", "-b", "main")
  (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
  run_git(repo, "add", "app.py")
  run_git(repo, "commit", "-m", "base commit")
  base_sha = run_git(repo, "rev-parse", "HEAD")

  run_git(repo, "checkout", "-b", "feat/demo")
  (repo / "app.py").write_text("x = 2\n", encoding="utf-8")
  run_git(repo, "add", "app.py")
  run_git(repo, "commit", "-m", "mr source commit")
  head_sha = run_git(repo, "rev-parse", "HEAD")

  run_git(repo, "checkout", "main")
  (repo / "README.md").write_text("# Main advance\n", encoding="utf-8")
  run_git(repo, "add", "README.md")
  run_git(repo, "commit", "-m", "main advance")
  run_git(repo, "merge", "--no-ff", "feat/demo", "-m", "merged results")
  merged_sha = run_git(repo, "rev-parse", "HEAD")
  run_git(repo, "checkout", "--detach", merged_sha)
  return repo, base_sha, head_sha, merged_sha
