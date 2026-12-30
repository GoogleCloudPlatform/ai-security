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

# Governing: docs/openspec/specs/tech/components/github/spec.md#req-0006
# Governing: docs/openspec/specs/tech/components/github/spec.md#req-0007
# Governing: docs/openspec/specs/tech/components/github/spec.md#req-0008
# Governing: docs/openspec/specs/tech/components/github/spec.md#req-0009
# Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0002
# Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0004

"""End-to-end simulation tests for GitHub Actions Cloud Run execution."""

import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from artifactstore import InMemoryArtifactStore
from launcher.cache import ExecutionReceipt, LocalArtifactCache
from repohost.formatting import finding_tag, verify_tag
from repohost.github import gha_runner
from repohost.models import ChangeContext, Comment, SecurityGateState
from repohost.testing import InMemoryRepoHost

_FP_SAMPLE = "aabbcc112233"


def _init_git_repo(repo_dir: Path) -> tuple[str, str]:
  """Creates a minimal two-commit Git repo returning `(base_sha, head_sha)`."""
  repo_dir.mkdir(parents=True, exist_ok=True)
  env = {
      "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
      "HOME": str(repo_dir),
      "GIT_CONFIG_NOSYSTEM": "1",
      "GIT_CONFIG_GLOBAL": "/dev/null",
  }

  def _git(*args: str) -> str:
    return subprocess.check_output(
        ["git", "-c", "commit.gpgsign=false", *args],
        cwd=repo_dir,
        env=env,
        text=True,
    ).strip()

  _git("init", "-b", "main")
  _git("config", "user.name", "Test Runner")
  _git("config", "user.email", "runner@example.com")
  (repo_dir / "app.py").write_text("print('hello world')\n", encoding="utf-8")
  _git("add", "app.py")
  _git("commit", "-m", "Initial")
  base_sha = _git("rev-parse", "HEAD")
  (repo_dir / "app.py").write_text(
      "print('hello world')\nprint('security patch')\n", encoding="utf-8"
  )
  _git("add", "app.py")
  _git("commit", "-m", "Patch")
  head_sha = _git("rev-parse", "HEAD")
  return base_sha, head_sha


class _FakeGcsCache(LocalArtifactCache):
  """LocalArtifactCache presenting a gs:// URI for CloudRunLauncher tests."""

  def __init__(self, root: Path, uri: str) -> None:
    super().__init__(root)
    self._uri = uri

  @property
  def uri(self) -> str:
    return self._uri


class MockCloudRunClient:
  """Mock in-process CloudRunClient implementing run_worker() over cache."""

  def __init__(self, config=None, *, cache: _FakeGcsCache) -> None:
    self.config = config
    self.cache = cache
    self.invocations: list[dict[str, object]] = []

  def run_worker(
      self,
      *,
      task_id: str,
      cache_uri: str,
      timeout_seconds: int | None = None,
  ) -> int:
    self.invocations.append({
        "task_id": task_id,
        "cache_uri": cache_uri,
        "timeout_seconds": timeout_seconds,
    })
    assert self.cache.exists("shared/repo.bundle"), (
        "Expected shared/repo.bundle to be staged before Cloud Run dispatch"
    )
    sarif_key = f"tasks/{task_id}/output/report.sarif"
    md_key = f"tasks/{task_id}/output/report.md"
    sarif_data = {
        "$schema": "https://raw.githubusercontent.com/oasis-tcs/sarif-spec/main/sarif-2.1/schema/sarif-schema-2.1.0.json",
        "version": "2.1.0",
        "runs": [{"tool": {"driver": {"name": "CodeMender"}}, "results": []}],
    }
    self.cache.put_bytes(sarif_key, json.dumps(sarif_data, indent=2).encode())
    self.cache.put_bytes(md_key, b"# CodeMender Scan Report\n\nNo findings.\n")
    self.cache.put_receipt(
        task_id,
        ExecutionReceipt(
            status="SUCCESS",
            exit_code=0,
            command="find-diff",
            task_id=task_id,
            started_at="2026-10-14T00:00:00Z",
            completed_at="2026-10-14T00:01:00Z",
            duration_seconds=60.0,
            finding_count=0,
            artifacts={"sarif": sarif_key, "report": md_key},
        ),
    )
    return 0


class MockFailingCloudRunClient(MockCloudRunClient):
  """Mock CloudRunClient that simulates a remote failure with exit code 2."""

  def run_worker(
      self,
      *,
      task_id: str,
      cache_uri: str,
      timeout_seconds: int | None = None,
  ) -> int:
    self.invocations.append({
        "task_id": task_id,
        "cache_uri": cache_uri,
        "timeout_seconds": timeout_seconds,
    })
    assert self.cache.exists("shared/repo.bundle")
    self.cache.put_receipt(
        task_id,
        ExecutionReceipt(
            status="FAILURE",
            exit_code=2,
            command="find-diff",
            task_id=task_id,
            started_at="2026-10-14T00:00:00Z",
            completed_at="2026-10-14T00:00:05Z",
            duration_seconds=5.0,
            error="Remote execution error",
        ),
    )
    return 2


class TestEndToEndSimulation(unittest.TestCase):
  """End-to-end simulation of gha_runner with Cloud Run client execution."""

  def test_e2e_cloudrun_simulation_success(self):
    """Simulates gha_runner.main() with Cloud Run backend and ArtifactCache."""
    with tempfile.TemporaryDirectory() as temp_dir:
      root = Path(temp_dir)
      repo_dir = root / "repo"
      out_dir = root / "out"
      cache_dir = root / "gcs_cache"
      base_sha, head_sha = _init_git_repo(repo_dir)

      event_path = root / "event.json"
      pr_event = {
          "pull_request": {
              "number": 42,
              "head": {"sha": head_sha, "repo": {"full_name": "org/repo"}},
              "base": {"sha": base_sha, "repo": {"full_name": "org/repo"}},
          },
          "repository": {"full_name": "org/repo"},
      }
      event_path.write_text(json.dumps(pr_event), encoding="utf-8")

      expected_uri = f"gs://test-transit-bucket/org/repo/prs/42/{head_sha}"
      fake_cache = _FakeGcsCache(cache_dir, expected_uri)
      created_clients: list[MockCloudRunClient] = []

      def _make_client(config):
        c = MockCloudRunClient(config, cache=fake_cache)
        created_clients.append(c)
        return c

      env = {
          "CODEMENDER_BACKEND": "cloudrun",
          "GITHUB_EVENT_NAME": "pull_request",
          "GITHUB_EVENT_PATH": str(event_path),
          "GITHUB_REPOSITORY": "org/repo",
          "GITHUB_TOKEN": "ghp_test_secret_token",
          "GITHUB_WORKSPACE": str(repo_dir),
          "GITHUB_SERVER_URL": "https://github.com",
          "GITHUB_RUN_ID": "987654",
          "CODEMENDER_OUT_DIR": str(out_dir),
          "GOOGLE_CLOUD_PROJECT": "test-gcp-project",
          "GCS_TRANSIT_BUCKET": "test-transit-bucket",
          "CLOUD_RUN_JOB_NAME": "codemender-runner",
          "CLOUD_RUN_REGION": "us-central1",
      }
      host = InMemoryRepoHost(
          change_context=ChangeContext(
              repo_id="org/repo",
              change_id="42",
              base_sha=base_sha,
              head_sha=head_sha,
              base_ref="main",
              head_ref="feature",
          )
      )

      with (
          patch("launcher.cloudrun.CloudRunClient", side_effect=_make_client),
          patch.object(
              gha_runner, "open_artifact_cache", return_value=fake_cache
          ) as mock_open_cache,
      ):
        rc = gha_runner.main(env, argv=[], host=host)

      self.assertEqual(rc, 0, "gha_runner.main() should exit 0 on success")
      mock_open_cache.assert_called_once_with(
          expected_uri, project="test-gcp-project"
      )
      self.assertEqual(len(created_clients), 1)
      self.assertEqual(created_clients[0].invocations[0]["task_id"], "find")
      self.assertTrue((out_dir / "report.sarif").is_file())
      self.assertTrue((out_dir / "report.md").is_file())
      self.assertIsNotNone(host.current_summary)
      self.assertIn(
          "https://github.com/org/repo/actions/runs/987654",
          host.current_summary or "",
      )
      self.assertEqual(
          host.latest_security_gate.state, SecurityGateState.SUCCESS
      )

  def test_e2e_cloudrun_simulation_failure_on_remote_error(self):
    """Simulates handling when Cloud Run worker returns failure exit code 2."""
    with tempfile.TemporaryDirectory() as temp_dir:
      root = Path(temp_dir)
      repo_dir = root / "repo"
      cache_dir = root / "gcs_cache"
      base_sha, head_sha = _init_git_repo(repo_dir)

      event_path = root / "event.json"
      pr_event = {
          "pull_request": {
              "number": 10,
              "head": {"sha": head_sha, "repo": {"full_name": "org/repo"}},
              "base": {"sha": base_sha, "repo": {"full_name": "org/repo"}},
          },
          "repository": {"full_name": "org/repo"},
      }
      event_path.write_text(json.dumps(pr_event), encoding="utf-8")

      expected_uri = f"gs://test-transit-bucket/org/repo/prs/10/{head_sha}"
      fake_cache = _FakeGcsCache(cache_dir, expected_uri)

      env = {
          "CODEMENDER_BACKEND": "cloudrun",
          "GITHUB_EVENT_NAME": "pull_request",
          "GITHUB_EVENT_PATH": str(event_path),
          "GITHUB_REPOSITORY": "org/repo",
          "GITHUB_TOKEN": "ghp_test_secret_token",
          "GITHUB_WORKSPACE": str(repo_dir),
          "GOOGLE_CLOUD_PROJECT": "test-gcp-project",
          "GCS_TRANSIT_BUCKET": "test-transit-bucket",
      }
      host = InMemoryRepoHost(
          change_context=ChangeContext(
              repo_id="org/repo",
              change_id="10",
              base_sha=base_sha,
              head_sha=head_sha,
              base_ref="main",
              head_ref="feature",
          )
      )

      with (
          patch(
              "launcher.cloudrun.CloudRunClient",
              side_effect=lambda cfg: MockFailingCloudRunClient(
                  cfg, cache=fake_cache
              ),
          ),
          patch.object(
              gha_runner, "open_artifact_cache", return_value=fake_cache
          ),
      ):
        rc = gha_runner.main(env, argv=[], host=host)

      self.assertEqual(rc, 1)
      self.assertEqual(host.latest_security_gate.state, SecurityGateState.ERROR)
      receipt = fake_cache.get_receipt("find")
      self.assertEqual(receipt.status, "FAILURE")
      self.assertEqual(receipt.exit_code, 2)

  def test_e2e_cloudrun_verify_dispatch_and_export(self):
    """Simulates pull_request_review_comment verify through CloudRunLauncher."""
    with tempfile.TemporaryDirectory() as temp_dir:
      root = Path(temp_dir)
      repo_dir = root / "repo"
      out_dir = root / "out"
      cache_dir = root / "gcs_cache"
      base_sha, head_sha = _init_git_repo(repo_dir)

      event_path = root / "verify_event.json"
      event_path.write_text(
          json.dumps({
              "action": "created",
              "pull_request": {
                  "number": 42,
                  "head": {"sha": head_sha, "repo": {"full_name": "org/repo"}},
                  "base": {"sha": base_sha, "repo": {"full_name": "org/repo"}},
              },
              "comment": {
                  "id": 2001,
                  "in_reply_to_id": 1001,
                  "commit_id": head_sha,
                  "body": "@codemender verify",
                  "author_association": "MEMBER",
                  "user": {"login": "alice", "type": "User"},
              },
              "repository": {"full_name": "org/repo"},
          }),
          encoding="utf-8",
      )
      expected_uri = f"gs://test-transit-bucket/org/repo/prs/42/{head_sha}"
      fake_cache = _FakeGcsCache(cache_dir, expected_uri)

      class _VerifyCloudRunClient:

        def __init__(self, config) -> None:
          self.config = config

        def run_worker(
            self,
            *,
            task_id: str,
            cache_uri: str,
            timeout_seconds: int | None = None,
        ) -> int:
          del cache_uri, timeout_seconds
          fid = task_id.removeprefix("verify-")
          assert fake_cache.exists("shared/repo.bundle"), (
              "Expected shared/repo.bundle to be staged before verify dispatch"
          )
          assert fake_cache.exists(f"findings/{fid}.sarif"), (
              f"Expected findings/{fid}.sarif to be staged before verify"
          )
          verified = {
              "version": "2.1.0",
              "runs": [{
                  "tool": {"driver": {"name": "CodeMender"}},
                  "results": [{
                      "ruleId": "CWE-94",
                      "level": "error",
                      "message": {"text": "Code injection"},
                      "partialFingerprints": {
                          "primaryLocationLineHash": _FP_SAMPLE
                      },
                      "properties": {
                          "status": "DISMISSED",
                          "dismiss_reason": "Constant argument.",
                      },
                  }],
              }],
          }
          out_key = f"tasks/{task_id}/output/{fid}.sarif"
          fake_cache.put_bytes(out_key, json.dumps(verified).encode("utf-8"))
          fake_cache.put_receipt(
              task_id,
              ExecutionReceipt(
                  status="SUCCESS",
                  exit_code=0,
                  command="verify",
                  task_id=task_id,
                  started_at="2026-11-24T00:00:00Z",
                  completed_at="2026-11-24T00:00:03Z",
                  duration_seconds=3.0,
                  finding_count=1,
                  artifacts={"sarif": out_key},
              ),
          )
          return 0

      parent = Comment(
          comment_id="1001",
          url="https://github.com/org/repo/pull/42#discussion_r1001",
          finding_id=_FP_SAMPLE,
          kind="suggestion",
          body=f"{finding_tag(_FP_SAMPLE)}\nFix",
          is_bot_comment=True,
      )
      host = InMemoryRepoHost(
          change_context=ChangeContext(
              repo_id="org/repo",
              change_id="42",
              base_sha=base_sha,
              head_sha=head_sha,
              base_ref="main",
              head_ref="feature",
          ),
          existing_comments=[parent],
      )
      store = InMemoryArtifactStore(
          findings_sarif={
              _FP_SAMPLE: {
                  "version": "2.1.0",
                  "runs": [{
                      "tool": {"driver": {"name": "CodeMender"}},
                      "results": [{
                          "ruleId": "CWE-94",
                          "level": "error",
                          "message": {"text": "Code injection"},
                          "partialFingerprints": {
                              "primaryLocationLineHash": _FP_SAMPLE
                          },
                          "locations": [{
                              "physicalLocation": {
                                  "artifactLocation": {"uri": "app.py"},
                                  "region": {"startLine": 12},
                              }
                          }],
                      }],
                  }],
              }
          },
          default_change_id="42",
      )
      env = {
          "CODEMENDER_BACKEND": "cloudrun",
          "GITHUB_EVENT_NAME": "pull_request_review_comment",
          "GITHUB_EVENT_PATH": str(event_path),
          "GITHUB_REPOSITORY": "org/repo",
          "GITHUB_TOKEN": "ghp_test_secret_token",
          "GITHUB_WORKSPACE": str(repo_dir),
          "CODEMENDER_VERIFY_REPLY_ID": "9001",
          "CODEMENDER_OUT_DIR": str(out_dir),
          "GOOGLE_CLOUD_PROJECT": "test-gcp-project",
          "GCS_TRANSIT_BUCKET": "test-transit-bucket",
      }
      with (
          patch("launcher.cloudrun.CloudRunClient", _VerifyCloudRunClient),
          patch.object(
              gha_runner, "open_artifact_cache", return_value=fake_cache
          ),
      ):
        rc = gha_runner.main(env, argv=[], host=host, store=store)

      self.assertEqual(rc, 0)
      self.assertEqual(host.emitted_outputs.get("dismissed"), "true")
      self.assertEqual(len(host.replies), 1)
      self.assertIn(
          verify_tag("done", _FP_SAMPLE, "DISMISSED"), host.replies[0][1]
      )
      self.assertTrue(
          (out_dir / "verified" / f"finding-{_FP_SAMPLE}.sarif").is_file()
      )


if __name__ == "__main__":
  unittest.main()
