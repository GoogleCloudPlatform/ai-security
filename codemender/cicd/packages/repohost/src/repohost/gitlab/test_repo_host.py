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

# Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0003
# Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0004
# Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0005
# Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0007
# Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0008
# Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0009
# Governing: docs/openspec/specs/tech/components/gitlab/spec.md#req-0006
# Governing: docs/openspec/specs/tech/components/gitlab/spec.md#req-0007
# Governing: docs/openspec/specs/tech/components/gitlab/spec.md#req-0009
# Governing: docs/openspec/specs/tech/systems/codemender-runner/spec.md#req-0001
# Governing: docs/openspec/specs/tech/systems/codemender-runner/spec.md#req-0003
# Governing: docs/openspec/specs/tech/systems/security-and-trust-zones/spec.md#req-0002

"""Unit tests for repohost.gitlab.repo_host (GitLabRepoHost)."""

import datetime
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock

import requests

import repohost.gitlab as gitlab_pkg
from repohost.base import RepoHost
from repohost.gitlab.repo_host import (
    GITLAB_API_URL,
    GitLabRepoHost,
    MAX_GITLAB_NOTE_CHARACTERS,
    STICKY_SUMMARY_MARKER,
    _SHA_RE,
    is_fork_from_env,
    sanitize_gitlab_markdown,
    truncate_gitlab_note,
)
from repohost.models import (
    ChangeContext,
    Comment,
    InvalidOutputError,
    RepoHostAuthError,
    RepoHostError,
    RepoHostRateLimitError,
    SecurityGate,
    SecurityGateState,
    SuggestedEdit,
)


def _mock_response(
    json_body=None, status_code=200, links=None, text="", headers=None
):
  resp = MagicMock()
  resp.status_code = status_code
  resp.json.return_value = json_body
  resp.links = links or {}
  resp.headers = headers or {}
  resp.text = (
      text
      if text
      else (json.dumps(json_body) if json_body is not None else "")
  )
  return resp


_PROJECT_URL = "https://gitlab.example.com/group/subgroup/project"
_MR_WEB_URL = f"{_PROJECT_URL}/-/merge_requests/42"
_MR_API_BASE = (
    "https://gitlab.example.com/api/v4/projects/"
    "group%2Fsubgroup%2Fproject/merge_requests/42"
)
_BOT_USER = {"id": 701, "username": "codemender-bot"}


def _note(
    note_id=1001,
    body="<!-- codemender-finding:f1 -->\nPatch",
    *,
    author_id=701,
    username=None,
    author_bot=None,
    system=False,
    note_type=None,
    position=None,
    change_position=None,
    web_url=None,
    created_at=None,
    updated_at=None,
):
  author = {"id": author_id, "username": username or f"user-{author_id}"}
  if author_bot is not None:
    author["bot"] = author_bot
  payload = {
      "id": note_id,
      "system": system,
      "author": author,
      "body": body,
  }
  if note_type is not None:
    payload["type"] = note_type
  if position is not None:
    payload["position"] = position
  if change_position is not None:
    payload["change_position"] = change_position
  if web_url is not None:
    payload["web_url"] = web_url
  if created_at is not None:
    payload["created_at"] = created_at
  if updated_at is not None:
    payload["updated_at"] = updated_at
  return payload


_DEFAULT_BASE_SHA = "0123456789abcdef0123456789abcdef01234567"
_DEFAULT_START_SHA = "fedcba9876543210fedcba9876543210fedcba98"
_DEFAULT_HEAD_SHA = "a1b2c3d4e5f60718293a4b5c6d7e8f9012345678"
_SAMPLE_PATCH = "diff --git a/app.py b/app.py\n@@ -1 +1 @@\n-old\n+new\n"


def _diff_entry(new_path, diff, *, old_path=None, **extra):
  return {"old_path": old_path or new_path, "new_path": new_path, "diff": diff,
          **extra}


class _FakeGitLabSession:
  """In-memory fake requests.Session for MR diff and discussion tests."""

  def __init__(
      self, *, diffs=(), head_sha=_DEFAULT_HEAD_SHA,
      created_at=None, updated_at=None,
  ):
    self.diffs = list(diffs)
    self.head_sha = head_sha
    self.created_at = created_at
    self.updated_at = updated_at
    self.get_urls: list[str] = []
    self.posted: list[tuple[str, dict]] = []
    self.get_overrides: list = []
    self.post_overrides: list = []
    self._next_note_id = 6001
    self._next_discussion = 1
    self.last_discussion_id = ""

  def get(self, url, **kwargs):
    del kwargs
    self.get_urls.append(url)
    if self.get_overrides:
      return self.get_overrides.pop(0)
    if url.endswith("/diffs?per_page=100"):
      return _mock_response(self.diffs)
    if url == _MR_API_BASE:
      return _mock_response({
          "iid": 42,
          "diff_refs": {
              "base_sha": _DEFAULT_BASE_SHA,
              "start_sha": _DEFAULT_START_SHA,
              "head_sha": self.head_sha,
          },
      })
    raise AssertionError(f"Unexpected GET {url}")

  def post(self, url, *, json=None, **kwargs):
    del kwargs
    payload = {} if json is None else json
    self.posted.append((url, payload))
    if self.post_overrides:
      return self.post_overrides.pop(0)
    note_id = self._next_note_id
    self._next_note_id += 1
    if url.endswith("/notes"):
      return _mock_response(
          {"id": note_id, "body": payload.get("body", "")}, status_code=201
      )
    if url.endswith("/discussions"):
      discussion_id = f"{self._next_discussion:040x}"
      self._next_discussion += 1
      self.last_discussion_id = discussion_id
      note = _note(
          note_id, body="", created_at=self.created_at,
          updated_at=self.updated_at,
      )
      return _mock_response(
          {"id": discussion_id, "notes": [note]}, status_code=201
      )
    raise AssertionError(f"Unexpected POST {url}")


def _discussion(disc_id="1" * 40, notes=None, **note_kwargs):
  return {
      "id": disc_id,
      "notes": [_note(**note_kwargs)] if notes is None else notes,
  }


class TestGitLabRepoHost(unittest.TestCase):
  """Comprehensive unit test suite for GitLabRepoHost."""

  def setUp(self):
    self.temp_dir = tempfile.TemporaryDirectory()
    self.temp_path = Path(self.temp_dir.name)
    self.mock_session = MagicMock()
    self.default_env = {
        "CI_API_V4_URL": "https://gitlab.example.com/api/v4",
        "CI_PROJECT_ID": "12345",
        "CI_PROJECT_PATH": "group/subgroup/project",
        "CI_MERGE_REQUEST_IID": "42",
        "CI_MERGE_REQUEST_SOURCE_BRANCH_SHA": (
            "a1b2c3d4e5f60718293a4b5c6d7e8f9012345678"
        ),
        "CI_COMMIT_SHA": "deadbeef999999999999deadbeef999999999999",
        "CI_MERGE_REQUEST_DIFF_BASE_SHA": (
            "0123456789abcdef0123456789abcdef01234567"
        ),
        "CI_MERGE_REQUEST_TARGET_BRANCH_NAME": "main",
        "CI_MERGE_REQUEST_SOURCE_BRANCH_NAME": "feat/gitlab-host",
        "CI_MERGE_REQUEST_SOURCE_PROJECT_ID": "12345",
        "CODEMENDER_GITLAB_TOKEN": "glpat-secret-token-123",
    }

  def tearDown(self):
    self.temp_dir.cleanup()

  # --- Interface & Package Exports ---

  def test_implements_repo_host_interface_and_exports(self):
    host = GitLabRepoHost(env=self.default_env, session=self.mock_session)
    self.assertIsInstance(host, RepoHost)
    self.assertEqual(GITLAB_API_URL, "https://gitlab.com/api/v4")
    self.assertTrue(issubclass(InvalidOutputError, RepoHostError))
    self.assertTrue(issubclass(InvalidOutputError, ValueError))
    for exported in (
        "GITLAB_API_URL",
        "GitLabRepoHost",
    ):
      self.assertTrue(hasattr(gitlab_pkg, exported))

  # --- Constructor, Headers & Session TLS Hygiene ---

  def test_api_url_and_token_resolution_precedence(self):
    mr_payload = {
        "iid": 42,
        "target_branch": "main",
        "source_branch": "feat/gitlab-host",
        "source_project_id": 12345,
        "target_project_id": 12345,
        "diff_refs": {
            "base_sha": "0123456789abcdef0123456789abcdef01234567",
            "head_sha": "a1b2c3d4e5f60718293a4b5c6d7e8f9012345678",
        },
    }
    base_env = {
        "CI_PROJECT_ID": "12345",
        "CI_MERGE_REQUEST_IID": "42",
    }

    cases = [
        (
            "default_url_no_token",
            {},
            {},
            "https://gitlab.com/api/v4/projects/12345/merge_requests/42",
            {"Accept": "application/json"},
        ),
        (
            "env_url_and_token",
            {
                "CI_API_V4_URL": "https://gitlab.internal.example/api/v4/",
                "CODEMENDER_GITLAB_TOKEN": "  glpat-env-tok  ",
            },
            {},
            "https://gitlab.internal.example/api/v4/projects/12345/merge_requests/42",
            {
                "Accept": "application/json",
                "PRIVATE-TOKEN": "glpat-env-tok",
            },
        ),
        (
            "explicit_overrides_env",
            {
                "CI_API_V4_URL": "https://gitlab.internal.example/api/v4/",
                "CODEMENDER_GITLAB_TOKEN": "glpat-env-tok",
            },
            {
                "token": "glpat-explicit",
                "api_url": "https://custom.gitlab.io/api/v4///",
            },
            "https://custom.gitlab.io/api/v4/projects/12345/merge_requests/42",
            {
                "Accept": "application/json",
                "PRIVATE-TOKEN": "glpat-explicit",
            },
        ),
        (
            "job_token_fallback",
            {"CI_JOB_TOKEN": "  ci-job-token-fallback  "},
            {},
            "https://gitlab.com/api/v4/projects/12345/merge_requests/42",
            {
                "Accept": "application/json",
                "JOB-TOKEN": "ci-job-token-fallback",
            },
        ),
    ]

    for label, extra_env, kwargs, expected_url, expected_headers in cases:
      with self.subTest(case=label):
        self.mock_session.get.reset_mock()
        self.mock_session.get.return_value = _mock_response(mr_payload)
        host = GitLabRepoHost(
            env={**base_env, **extra_env},
            session=self.mock_session,
            **kwargs,
        )
        host.get_change_context()
        self.mock_session.get.assert_called_once_with(
            expected_url,
            headers=expected_headers,
            timeout=15,
            allow_redirects=False,
        )

    for bad_Case, setup_fn in (
        (
            "get_request_exception",
            lambda: setattr(
                self.mock_session.get,
                "side_effect",
                requests.RequestException("network error glpat-secret-token-123"),
            ),
        ),
        (
            "non_dict_json_response",
            lambda: setattr(
                self.mock_session.get,
                "return_value",
                _mock_response([{"iid": 42}]),
            ),
        ),
    ):
      with self.subTest(negative_case=bad_Case):
        self.mock_session.get.reset_mock()
        self.mock_session.get.side_effect = None
        setup_fn()
        env = dict(self.default_env)
        del env["CI_MERGE_REQUEST_DIFF_BASE_SHA"]
        host = GitLabRepoHost(env=env, session=self.mock_session)
        with self.assertRaises(RepoHostError) as ctx:
          host.get_change_context()
        self.assertNotIn("glpat-secret-token-123", str(ctx.exception))

    with self.subTest(negative_case="post_request_exception"):
      self.mock_session.post.reset_mock()
      self.mock_session.post.side_effect = requests.RequestException(
          "post failed glpat-secret-token-123"
      )
      host = GitLabRepoHost(env=self.default_env, session=self.mock_session)
      with self.assertRaises(RepoHostError) as ctx:
        host.set_security_gate(SecurityGate(state=SecurityGateState.SUCCESS))
      self.assertNotIn("glpat-secret-token-123", str(ctx.exception))
      self.mock_session.post.side_effect = None

  def test_tls_ca_file_configured_on_session(self):
    ca_path = str(self.temp_path / "custom-ca.pem")
    env = dict(self.default_env)
    env["CI_SERVER_TLS_CA_FILE"] = ca_path

    host = GitLabRepoHost(env=env)
    self.assertEqual(host._session.verify, ca_path)

    custom_session = requests.Session()
    host_with_session = GitLabRepoHost(env=env, session=custom_session)
    self.assertEqual(host_with_session._session.verify, ca_path)

  def test_non_json_200_response_raises_scrubbed_repo_host_error(self):
    env = dict(self.default_env)
    env["CI_JOB_TOKEN"] = "ci-job-token-secret-999"
    del env["CI_MERGE_REQUEST_DIFF_BASE_SHA"]
    html_resp = _mock_response(
        status_code=200,
        text="<html>Sign in glpat-secret-token-123 / ci-job-token-secret-999</html>",
    )
    html_resp.json.side_effect = json.JSONDecodeError(
        "Expecting value", html_resp.text, 0
    )
    self.mock_session.get.return_value = html_resp
    host = GitLabRepoHost(env=env, session=self.mock_session)
    with self.assertRaises(RepoHostError) as ctx:
      host.get_change_context()
    self.assertNotIn("glpat-secret-token-123", str(ctx.exception))
    self.assertNotIn("ci-job-token-secret-999", str(ctx.exception))
    self.assertIn("[REDACTED]", str(ctx.exception))

  # --- get_change_context() ---

  def test_get_change_context_from_env_prefers_source_branch_sha(self):
    host = GitLabRepoHost(env=self.default_env, session=self.mock_session)
    ctx = host.get_change_context()
    self.assertEqual(
        ctx,
        ChangeContext(
            repo_id="group/subgroup/project",
            change_id="42",
            base_sha="0123456789abcdef0123456789abcdef01234567",
            head_sha="a1b2c3d4e5f60718293a4b5c6d7e8f9012345678",
            base_ref="main",
            head_ref="feat/gitlab-host",
            is_fork=False,
        ),
    )
    # Cached instance returned on second call, no HTTP calls made
    self.assertIs(host.get_change_context(), ctx)
    self.mock_session.get.assert_not_called()
    self.assertEqual(
        host._encoded_project_id(),
        "group%2Fsubgroup%2Fproject",
    )
    self.assertEqual(
        host._encoded_project_id("custom/fallback"),
        "custom%2Ffallback",
    )

  # Governing: docs/openspec/specs/tech/components/gitlab/spec.md#req-0006
  def test_get_change_context_falls_back_to_ci_commit_sha_and_detects_fork(
      self,
  ):
    env = dict(self.default_env)
    del env["CI_MERGE_REQUEST_SOURCE_BRANCH_SHA"]
    del env["CI_MERGE_REQUEST_SOURCE_BRANCH_NAME"]
    env["CI_COMMIT_REF_NAME"] = "fork-branch"
    env["CI_MERGE_REQUEST_SOURCE_PROJECT_ID"] = "99999"

    host = GitLabRepoHost(env=env, session=self.mock_session)
    ctx = host.get_change_context()
    self.assertEqual(ctx.head_sha, "deadbeef999999999999deadbeef999999999999")
    self.assertEqual(ctx.head_ref, "fork-branch")
    self.assertTrue(ctx.is_fork)

    # Fork MR pipeline executing inside the fork project itself:
    # CI_PROJECT_ID == CI_MERGE_REQUEST_SOURCE_PROJECT_ID != target project.
    fork_pipeline_env = dict(self.default_env)
    fork_pipeline_env["CI_PROJECT_ID"] = "99999"
    fork_pipeline_env["CI_MERGE_REQUEST_SOURCE_PROJECT_ID"] = "99999"
    fork_pipeline_env["CI_MERGE_REQUEST_PROJECT_ID"] = "12345"
    fork_pipeline_host = GitLabRepoHost(
        env=fork_pipeline_env, session=self.mock_session
    )
    self.assertTrue(fork_pipeline_host.get_change_context().is_fork)

  def test_get_change_context_fails_closed_for_missing_or_null_source_project(
      self,
  ):
    # Missing CI_MERGE_REQUEST_SOURCE_PROJECT_ID in env when SHAs are present.
    env_missing_src = dict(self.default_env)
    del env_missing_src["CI_MERGE_REQUEST_SOURCE_PROJECT_ID"]
    host_env = GitLabRepoHost(env=env_missing_src, session=self.mock_session)
    self.assertTrue(host_env.get_change_context().is_fork)

    # Deleted fork where API returns source_project_id: None.
    env_api = {
        "CI_API_V4_URL": "https://gitlab.example.com/api/v4",
        "CI_PROJECT_PATH": "group/project",
        "CI_MERGE_REQUEST_IID": "78",
    }
    self.mock_session.get.return_value = _mock_response({
        "iid": 78,
        "target_branch": "main",
        "source_branch": "deleted-fork-branch",
        "source_project_id": None,
        "target_project_id": 100,
        "diff_refs": {
            "base_sha": "1111111111111111111111111111111111111111",
            "head_sha": "2222222222222222222222222222222222222222",
        },
    })
    host_api = GitLabRepoHost(env=env_api, session=self.mock_session)
    self.assertTrue(host_api.get_change_context().is_fork)

  def test_get_change_context_fetches_mr_api_when_shas_missing_in_env(self):
    env = {
        "CI_API_V4_URL": "https://gitlab.example.com/api/v4",
        "CI_PROJECT_PATH": "group/project",
        "CI_MERGE_REQUEST_IID": "77",
        "CODEMENDER_GITLAB_TOKEN": "glpat-tok",
    }
    self.mock_session.get.return_value = _mock_response({
        "iid": 77,
        "target_branch": "main",
        "source_branch": "feature-api",
        "source_project_id": 200,
        "target_project_id": 100,
        "diff_refs": {
            "base_sha": "1111111111111111111111111111111111111111",
            "head_sha": "2222222222222222222222222222222222222222",
        },
    })
    host = GitLabRepoHost(env=env, session=self.mock_session)
    ctx = host.get_change_context()
    self.assertEqual(ctx.repo_id, "group/project")
    self.assertEqual(ctx.change_id, "77")
    self.assertEqual(ctx.base_sha, "1111111111111111111111111111111111111111")
    self.assertEqual(ctx.head_sha, "2222222222222222222222222222222222222222")
    self.assertEqual(ctx.base_ref, "main")
    self.assertEqual(ctx.head_ref, "feature-api")
    self.assertTrue(ctx.is_fork)

    called_url = self.mock_session.get.call_args[0][0]
    self.assertEqual(
        called_url,
        "https://gitlab.example.com/api/v4/projects/group%2Fproject/merge_requests/77",
    )

    self.mock_session.get.reset_mock()
    environment_with_job_token = {
        "CI_API_V4_URL": "https://gitlab.example.com/api/v4",
        "CI_PROJECT_PATH": "group/project",
        "CI_MERGE_REQUEST_IID": "77",
        "CI_JOB_TOKEN": "job-token-value",
    }
    host_with_job_token = GitLabRepoHost(
        env=environment_with_job_token, session=self.mock_session
    )
    change_context = host_with_job_token.get_change_context()
    self.assertEqual(
        change_context.base_sha, "1111111111111111111111111111111111111111"
    )
    self.assertEqual(
        self.mock_session.get.call_args.kwargs.get("headers"),
        {
            "Accept": "application/json",
            "JOB-TOKEN": "job-token-value",
        },
    )

  # Governing: docs/openspec/specs/tech/components/gitlab/spec.md#req-0006
  def test_get_change_context_rejects_missing_or_invalid_shas_and_ids(self):
    # Missing project ID/path
    host_no_proj = GitLabRepoHost(
        env={"CI_MERGE_REQUEST_IID": "42"}, session=self.mock_session
    )
    with self.assertRaisesRegex(
        RepoHostError, "CI_PROJECT_PATH.*CI_PROJECT_ID"
    ):
      host_no_proj.get_change_context()

    # Dot-segment or empty-segment project paths
    for bad_proj in (".", "..", "group/../other", "group/./other", "/group/p"):
      with self.subTest(bad_proj=bad_proj):
        env = dict(
            self.default_env,
            CI_PROJECT_PATH=bad_proj,
            CI_PROJECT_ID="",
        )
        host_bad_proj = GitLabRepoHost(env=env, session=self.mock_session)
        with self.assertRaises(RepoHostError):
          host_bad_proj.get_change_context()
        with self.assertRaises(RepoHostError):
          host_bad_proj.set_security_gate(
              SecurityGate(state=SecurityGateState.SUCCESS)
          )

    # Invalid MR IID
    for bad_iid in ("", "abc", "0", "-3"):
      with self.subTest(bad_iid=bad_iid):
        env = dict(self.default_env, CI_MERGE_REQUEST_IID=bad_iid)
        host_bad_iid = GitLabRepoHost(env=env, session=self.mock_session)
        with self.assertRaises(RepoHostError):
          host_bad_iid.get_change_context()

    # Invalid base_sha or head_sha (including HEAD~1 and short <40-char SHAs)
    invalid_shas = [
        "HEAD~1",
        "main",
        "0123456",  # short 7-char SHA (< 40 chars)
        "a" * 39,  # < 40 chars
        "a" * 65,  # > 64 chars
        "z" * 40,  # non-hex
        "--upload-pack=evil",
        "a1b2c3d4e5f60718293a\n4b5c6d7e8f9012345678",
    ]
    for bad_sha in invalid_shas:
      with self.subTest(bad_base_sha=bad_sha):
        env = dict(self.default_env, CI_MERGE_REQUEST_DIFF_BASE_SHA=bad_sha)
        host_bad_base = GitLabRepoHost(env=env, session=self.mock_session)
        with self.assertRaisesRegex(
            RepoHostError, "CI_MERGE_REQUEST_DIFF_BASE_SHA"
        ):
          host_bad_base.get_change_context()

      with self.subTest(bad_head_sha=bad_sha):
        env = dict(
            self.default_env, CI_MERGE_REQUEST_SOURCE_BRANCH_SHA=bad_sha
        )
        host_bad_head = GitLabRepoHost(env=env, session=self.mock_session)
        with self.assertRaisesRegex(
            RepoHostError, "CI_MERGE_REQUEST_SOURCE_BRANCH_SHA"
        ):
          host_bad_head.get_change_context()

    # _SHA_RE must reject trailing newlines via \Z anchor
    self.assertIsNone(
        _SHA_RE.match("a1b2c3d4e5f60718293a4b5c6d7e8f9012345678\n")
    )

  # --- set_security_gate() ---

  def test_set_security_gate_posts_commit_status_for_all_states(self):
    state_expectations = [
        (SecurityGateState.PENDING, "pending"),
        (SecurityGateState.SUCCESS, "success"),
        (SecurityGateState.FAILURE, "failed"),
        (SecurityGateState.ERROR, "failed"),
    ]
    host = GitLabRepoHost(env=self.default_env, session=self.mock_session)
    for gate_state, expected_gitlab_state in state_expectations:
      with self.subTest(gate_state=gate_state):
        self.mock_session.post.reset_mock()
        self.mock_session.post.return_value = _mock_response(
            {"status": expected_gitlab_state}, status_code=201
        )
        gate = SecurityGate(
            state=gate_state,
            context="CodeMender / Security Gate",
            description="x" * 150,
            target_url="https://gitlab.example.com/jobs/1",
        )
        host.set_security_gate(gate)
        self.mock_session.post.assert_called_once()
        called_url = self.mock_session.post.call_args[0][0]
        self.assertEqual(
            called_url,
            "https://gitlab.example.com/api/v4/projects/"
            "group%2Fsubgroup%2Fproject/statuses/"
            "a1b2c3d4e5f60718293a4b5c6d7e8f9012345678",
        )
        payload = self.mock_session.post.call_args[1]["json"]
        self.assertEqual(payload["state"], expected_gitlab_state)
        self.assertEqual(payload["name"], "CodeMender / Security Gate")
        self.assertEqual(len(payload["description"]), 140)
        self.assertTrue(payload["description"].endswith("..."))
        self.assertEqual(
            payload["target_url"], "https://gitlab.example.com/jobs/1"
        )

  def test_set_security_gate_without_token_logs_warning_and_returns_cleanly(
      self,
  ):
    env = dict(self.default_env)
    env["CODEMENDER_GITLAB_TOKEN"] = ""
    host = GitLabRepoHost(env=env, session=self.mock_session)
    gate = SecurityGate(state=SecurityGateState.SUCCESS)
    with self.assertLogs("codemender-gitlab-repohost", level="WARNING") as cm:
      host.set_security_gate(gate)
    self.mock_session.post.assert_not_called()
    self.assertTrue(any("token" in msg.lower() for msg in cm.output))

  def test_set_security_gate_403_reporter_token_logs_warning_and_returns_cleanly(
      self,
  ):
    self.mock_session.post.return_value = _mock_response(
        {"message": "403 Forbidden"}, status_code=403
    )
    host = GitLabRepoHost(env=self.default_env, session=self.mock_session)
    gate = SecurityGate(state=SecurityGateState.SUCCESS)
    with self.assertLogs("codemender-gitlab-repohost", level="WARNING") as cm:
      host.set_security_gate(gate)
    self.mock_session.post.assert_called_once()
    self.assertTrue(any("403" in msg for msg in cm.output))

  def test_set_security_gate_raises_on_401_and_429(self):
    host = GitLabRepoHost(env=self.default_env, session=self.mock_session)
    gate = SecurityGate(state=SecurityGateState.SUCCESS)

    self.mock_session.post.return_value = _mock_response(
        {"message": "401 Unauthorized"}, status_code=401
    )
    with self.assertRaises(RepoHostAuthError):
      host.set_security_gate(gate)

    self.mock_session.post.return_value = _mock_response(
        {"message": "429 Too Many Requests"}, status_code=429
    )
    with self.assertRaises(RepoHostRateLimitError):
      host.set_security_gate(gate)

    self.mock_session.post.return_value = _mock_response(
        {"message": "500 Internal Server Error"}, status_code=500
    )
    with self.assertRaises(RepoHostError):
      host.set_security_gate(gate)

  # --- emit_ci_outputs() ---

  def test_emit_ci_outputs_writes_and_merges_json_file(self):
    out_file = self.temp_path / "subdir" / "ci-outputs.json"
    env = dict(self.default_env, CODEMENDER_CI_OUTPUT_PATH=str(out_file))
    host = GitLabRepoHost(env=env, session=self.mock_session)

    host.emit_ci_outputs({"findings_count": "3", "status": "passed"})
    data1 = json.loads(out_file.read_text(encoding="utf-8"))
    self.assertEqual(data1, {"findings_count": "3", "status": "passed"})

    # Subsequent call merges with existing JSON
    host.emit_ci_outputs({"status": "updated", "patches_ready": "1"})
    data2 = json.loads(out_file.read_text(encoding="utf-8"))
    self.assertEqual(
        data2,
        {
            "findings_count": "3",
            "patches_ready": "1",
            "status": "updated",
        },
    )

  def test_emit_ci_outputs_defaults_to_codemender_cache_ci_outputs_json(self):
    prev_cwd = os.getcwd()
    os.chdir(self.temp_path)
    self.addCleanup(os.chdir, prev_cwd)

    env = dict(
        self.default_env,
        GITLAB_OUTPUT=str(self.temp_path / "ignored-gitlab-output.json"),
        CI_OUTPUT_PATH=str(self.temp_path / "ignored-ci-output.json"),
    )
    host = GitLabRepoHost(env=env, session=self.mock_session)
    host.emit_ci_outputs({"status": "ok"})

    default_out = self.temp_path / ".codemender-cache" / "ci-outputs.json"
    self.assertTrue(default_out.exists())
    self.assertEqual(
        json.loads(default_out.read_text(encoding="utf-8")),
        {"status": "ok"},
    )
    self.assertFalse(
        (self.temp_path / "ignored-gitlab-output.json").exists()
    )
    self.assertFalse((self.temp_path / "ignored-ci-output.json").exists())

  def test_emit_ci_outputs_rejects_invalid_keys_and_values(self):
    out_file = self.temp_path / "ci-outputs.json"
    host = GitLabRepoHost(
        env=self.default_env,
        output_path=str(out_file),
        session=self.mock_session,
    )
    invalid_keys = [
        "",
        "bad key",
        "key=val",
        "key\ninj",
        "key\n",
        "key/slash",
        "k:v",
    ]
    for bad_key in invalid_keys:
      with self.subTest(bad_key=bad_key):
        with self.assertRaises(InvalidOutputError):
          host.emit_ci_outputs({bad_key: "val"})

    # Null byte or non-primitive value
    with self.assertRaises(InvalidOutputError):
      host.emit_ci_outputs({"valid_key": "bad\x00value"})
    with self.assertRaises(InvalidOutputError):
      host.emit_ci_outputs({"valid_key": {"nested": "dict"}})  # type: ignore[dict-item]

  def test_emit_ci_outputs_raises_repo_host_error_on_corrupt_existing_file(
      self,
  ):
    out_file = self.temp_path / "corrupt.json"
    host = GitLabRepoHost(
        env=self.default_env,
        output_path=str(out_file),
        session=self.mock_session,
    )
    for bad_content in ("{not valid json", '["not", "a", "dict"]'):
      with self.subTest(bad_content=bad_content):
        out_file.write_text(bad_content, encoding="utf-8")
        with self.assertRaises(RepoHostError):
          host.emit_ci_outputs({"status": "ok"})

  def test_emit_ci_outputs_rejects_symlink_file_or_parent_directory(self):
    target_file = self.temp_path / "sensitive-target.json"
    target_file.write_text('{"secret": "keep"}', encoding="utf-8")

    symlink_file = self.temp_path / "symlink-output.json"
    symlink_file.symlink_to(target_file)
    host_file_link = GitLabRepoHost(
        env=self.default_env,
        output_path=str(symlink_file),
        session=self.mock_session,
    )
    with self.assertRaises(RepoHostError):
      host_file_link.emit_ci_outputs({"status": "overwritten"})
    self.assertEqual(
        target_file.read_text(encoding="utf-8"), '{"secret": "keep"}'
    )

    real_dir = self.temp_path / "real-dir"
    real_dir.mkdir()
    symlink_dir = self.temp_path / "symlink-dir"
    symlink_dir.symlink_to(real_dir)
    host_dir_link = GitLabRepoHost(
        env=self.default_env,
        output_path=str(symlink_dir / "ci-outputs.json"),
        session=self.mock_session,
    )
    with self.assertRaises(RepoHostError):
      host_dir_link.emit_ci_outputs({"status": "overwritten"})
    self.assertFalse((real_dir / "ci-outputs.json").exists())

  # --- upsert_summary() ---

  def test_upsert_summary_creates_new_note_when_none_exists(self):
    environment = dict(
        self.default_env,
        CI_MERGE_REQUEST_PROJECT_URL=(
            "https://gitlab.example.com/group/subgroup/project"
        ),
    )
    self.mock_session.get.side_effect = [
        _mock_response({"id": 701, "username": "codemender-bot"}),
        _mock_response([]),
    ]
    self.mock_session.post.return_value = _mock_response(
        {
            "id": 9001,
            "body": f"{STICKY_SUMMARY_MARKER}\n## Scan Summary\nAll clean.",
        },
        status_code=201,
    )

    host = GitLabRepoHost(env=environment, session=self.mock_session)
    comment = host.upsert_summary("## Scan Summary\nAll clean.")

    self.assertEqual(
        comment,
        Comment(
            comment_id="9001",
            url="https://gitlab.example.com/group/subgroup/project/-/merge_requests/42#note_9001",
            finding_id=None,
            outdated=False,
            kind="summary",
            body=f"{STICKY_SUMMARY_MARKER}\n## Scan Summary\nAll clean.",
            is_bot_comment=True,
        ),
    )
    self.assertEqual(self.mock_session.get.call_count, 2)
    self.assertEqual(
        self.mock_session.get.call_args_list[0][0][0],
        "https://gitlab.example.com/api/v4/user",
    )
    self.assertEqual(
        self.mock_session.get.call_args_list[1][0][0],
        "https://gitlab.example.com/api/v4/projects/group%2Fsubgroup%2Fproject/merge_requests/42/notes?per_page=100",
    )
    self.mock_session.post.assert_called_once()
    self.assertEqual(
        self.mock_session.post.call_args[0][0],
        "https://gitlab.example.com/api/v4/projects/group%2Fsubgroup%2Fproject/merge_requests/42/notes",
    )
    self.assertEqual(
        self.mock_session.post.call_args.kwargs["json"],
        {"body": f"{STICKY_SUMMARY_MARKER}\n## Scan Summary\nAll clean."},
    )

  def test_upsert_summary_updates_own_note_and_ignores_spoofed_note(self):
    spoofed_human_note = {
        "id": 500,
        "system": False,
        "author": {"id": 999, "username": "human-attacker"},
        "body": f"{STICKY_SUMMARY_MARKER}\nSpoofed summary note",
    }
    system_note = {
        "id": 501,
        "system": True,
        "author": {"id": 701, "username": "codemender-bot"},
        "body": f"{STICKY_SUMMARY_MARKER}\nsystem activity",
    }
    bot_diff_note = _note(
        498,
        f"{STICKY_SUMMARY_MARKER}\nDiff note starting with summary marker",
        note_type="DiffNote",
        position={
            "head_sha": "a1b2c3d4e5f60718293a4b5c6d7e8f9012345678",
            "new_line": 5,
        },
    )
    bot_patch_quoting_marker = _note(
        499,
        (
            "<!-- codemender-finding:f1 -->\n"
            f"```diff\n+{STICKY_SUMMARY_MARKER}\n```"
        ),
    )
    existing_bot_note = {
        "id": 502,
        "system": False,
        "author": {"id": 701, "username": "codemender-bot"},
        "body": f"{STICKY_SUMMARY_MARKER}\nPrevious bot summary",
    }
    non_summary_notes = [
        spoofed_human_note,
        system_note,
        bot_diff_note,
        bot_patch_quoting_marker,
    ]
    self.mock_session.get.side_effect = [
        _mock_response({"id": 701, "username": "codemender-bot"}),
        _mock_response(non_summary_notes),
        _mock_response([*non_summary_notes, existing_bot_note]),
    ]
    self.mock_session.post.return_value = _mock_response(
        {
            "id": 502,
            "web_url": "https://gitlab.example.com/group/project/-/merge_requests/42#note_502",
            "body": f"{STICKY_SUMMARY_MARKER}\nFirst real bot summary",
        },
        status_code=201,
    )
    self.mock_session.put.return_value = _mock_response(
        {
            "id": 502,
            "web_url": "https://gitlab.example.com/group/project/-/merge_requests/42#note_502",
            "body": f"{STICKY_SUMMARY_MARKER}\nUpdated bot summary",
        },
        status_code=200,
    )

    host = GitLabRepoHost(env=self.default_env, session=self.mock_session)

    # First call: only spoofed human note and system note exist -> POST new note
    created_comment = host.upsert_summary("First real bot summary")
    self.assertEqual(created_comment.comment_id, "502")
    self.mock_session.post.assert_called_once()
    self.mock_session.put.assert_not_called()

    # Second call: existing_bot_note is found -> PUT to note 502, /user is cached
    updated_comment = host.upsert_summary(
        f"{STICKY_SUMMARY_MARKER}\nUpdated bot summary"
    )
    self.assertEqual(updated_comment.comment_id, "502")
    self.assertEqual(
        updated_comment.url,
        "https://gitlab.example.com/group/project/-/merge_requests/42#note_502",
    )
    self.assertEqual(self.mock_session.get.call_count, 3)
    self.mock_session.put.assert_called_once()
    self.assertEqual(
        self.mock_session.put.call_args[0][0],
        "https://gitlab.example.com/api/v4/projects/group%2Fsubgroup%2Fproject/merge_requests/42/notes/502",
    )
    self.assertEqual(
        self.mock_session.put.call_args.kwargs["json"],
        {"body": f"{STICKY_SUMMARY_MARKER}\nUpdated bot summary"},
    )

  def test_upsert_summary_neutralizes_quick_actions_and_mentions_outside_code_fences(
      self,
  ):
    raw_markdown = "\n".join([
        "/label ~security ~critical",
        "  /approve",
        "> /assign @alice",
        "Please review with @all and (@bob) or email security@example.com.",
        "Inline code `/label ~ignore` and `@all` should stay untouched.",
        "Unmatched backtick ` should still escape @charlie.",
        "Next line in same paragraph ` @all ` is also escaped.",
        "",
        "After a blank line, `@all` in a balanced span stays untouched.",
        "```python",
        "@decorator",
        "/bin/python3",
        "```",
        "~~~",
        "/quick_action_inside_tilde_fence",
        "@inside_tilde_fence",
        "~~~",
        "~~~ exploit ~~~",
        "/approve",
        "</details>",
    ])
    expected_body = "\n".join([
        STICKY_SUMMARY_MARKER,
        "&#47;label ~security ~critical",
        "  &#47;approve",
        "> &#47;assign &#64;alice",
        "Please review with &#64;all and (&#64;bob) or email security@example.com.",
        "Inline code `/label ~ignore` and `@all` should stay untouched.",
        "Unmatched backtick ` should still escape &#64;charlie.",
        "Next line in same paragraph ` &#64;all ` is also escaped.",
        "",
        "After a blank line, `@all` in a balanced span stays untouched.",
        "```python",
        "@decorator",
        "/bin/python3",
        "```",
        "~~~",
        "/quick_action_inside_tilde_fence",
        "@inside_tilde_fence",
        "~~~",
        "~~~ exploit ~~~",
        "&#47;approve",
        "</details>",
    ])

    self.mock_session.get.side_effect = [
        _mock_response({"id": 701, "username": "codemender-bot"}),
        _mock_response([]),
    ]
    self.mock_session.post.return_value = _mock_response(
        {
            "id": 9002,
            "web_url": (
                "https://gitlab.example.com/group/subgroup/project"
                "/-/merge_requests/42#note_9002"
            ),
        },
        status_code=201,
    )

    host = GitLabRepoHost(env=self.default_env, session=self.mock_session)
    comment = host.upsert_summary(raw_markdown)

    self.mock_session.post.assert_called_once()
    posted_body = self.mock_session.post.call_args.kwargs["json"]["body"]
    self.assertEqual(posted_body, expected_body)
    self.assertEqual(
        comment,
        Comment(
            comment_id="9002",
            url=(
                "https://gitlab.example.com/group/subgroup/project"
                "/-/merge_requests/42#note_9002"
            ),
            finding_id=None,
            outdated=False,
            kind="summary",
            body=expected_body,
            is_bot_comment=True,
        ),
    )

  def test_sanitize_gitlab_markdown_html_blocks_cannot_desynchronize_code_fences(
      self,
  ):
    exploit_payload = "\n".join([
        "<!--",
        "```",
        "-->",
        "/approve",
        "/label ~security-bypass",
        "```",
    ])
    sanitized = sanitize_gitlab_markdown(exploit_payload)
    self.assertIn("&#47;approve", sanitized)
    self.assertIn("&#47;label ~security-bypass", sanitized)

    pre_payload = "\n".join([
        "<pre>",
        "```",
        "</pre>",
        "/approve",
        "/label ~security-bypass",
        "```",
    ])
    sanitized_pre = sanitize_gitlab_markdown(pre_payload)
    self.assertIn("&#47;approve", sanitized_pre)
    self.assertIn("&#47;label ~security-bypass", sanitized_pre)

    single_line_comment = "\n".join([
        "<!-- ``` -->",
        "/approve",
        "@alice",
    ])
    sanitized_single = sanitize_gitlab_markdown(single_line_comment)
    self.assertIn("&#47;approve", sanitized_single)
    self.assertIn("&#64;alice", sanitized_single)

    for block_open, block_close in [
        ("<script>", "</script>"),
        ("<style>", "</style>"),
        ("<textarea>", "</textarea>"),
        ("<?xml", "?>"),
        ("<!DOCTYPE html [", "]>"),
        ("<![CDATA[", "]]>"),
    ]:
      with self.subTest(block_open=block_open):
        payload = "\n".join([
            block_open,
            "```",
            block_close,
            "/approve",
            "@user",
            "```",
        ])
        res = sanitize_gitlab_markdown(payload)
        self.assertIn("&#47;approve", res)
        self.assertIn("&#64;user", res)

    legit_code = "\n".join([
        "```xml",
        "<!-- this is a comment -->",
        "/bin/sh",
        "@decorator",
        "```",
    ])
    self.assertEqual(sanitize_gitlab_markdown(legit_code), legit_code)

    div_payload = "\n".join([
        "<div>",
        "```",
        "</div>",
        "",
        "/approve",
        "/label ~security-bypass",
        "```",
    ])
    sanitized_div = sanitize_gitlab_markdown(div_payload)
    self.assertIn("&#47;approve", sanitized_div)
    self.assertIn("&#47;label ~security-bypass", sanitized_div)

    for tag in [
        "table",
        "p",
        "blockquote",
        "h1",
        "ul",
        "li",
        "section",
        "article",
    ]:
      with self.subTest(type_6_tag=tag):
        payload = "\n".join([
            f"<{tag}>",
            "```",
            f"</{tag}>",
            "",
            "/approve",
            "/label ~security-bypass",
            "```",
        ])
        res = sanitize_gitlab_markdown(payload)
        self.assertIn("&#47;approve", res)
        self.assertIn("&#47;label ~security-bypass", res)

    for tag in ["span", "custom-element"]:
      with self.subTest(type_7_tag=tag):
        payload = "\n".join([
            f"<{tag}>",
            "```",
            f"</{tag}>",
            "",
            "/approve",
            "@alice",
            "```",
        ])
        res = sanitize_gitlab_markdown(payload)
        self.assertIn("&#47;approve", res)
        self.assertIn("&#64;alice", res)

    legit_code_html = "\n".join([
        "```html",
        "<div>",
        "  /bin/sh",
        "  @decorator",
        "</div>",
        "```",
    ])
    self.assertEqual(sanitize_gitlab_markdown(legit_code_html), legit_code_html)

  def test_upsert_summary_truncates_at_one_million_characters_and_closes_fences_and_details(
      self,
  ):
    self.assertEqual(MAX_GITLAB_NOTE_CHARACTERS, 1_000_000)

    prefix_block = (
        f"{STICKY_SUMMARY_MARKER}\n"
        "<details><summary>Findings</summary>\n"
        "```diff\n"
    )
    repeated_line = "+added line of code in diff\n"
    repeat_count = (MAX_GITLAB_NOTE_CHARACTERS // len(repeated_line)) + 500
    oversized_markdown = (
        prefix_block
        + (repeated_line * repeat_count)
        + "```\n</details>\n"
    )
    self.assertGreater(len(oversized_markdown), MAX_GITLAB_NOTE_CHARACTERS)

    self.mock_session.get.side_effect = [
        _mock_response({"id": 701, "username": "codemender-bot"}),
        _mock_response([]),
    ]
    self.mock_session.post.return_value = _mock_response(
        {
            "id": 9003,
            "web_url": (
                "https://gitlab.example.com/group/subgroup/project"
                "/-/merge_requests/42#note_9003"
            ),
        },
        status_code=201,
    )

    host = GitLabRepoHost(env=self.default_env, session=self.mock_session)
    comment = host.upsert_summary(oversized_markdown)

    self.mock_session.post.assert_called_once()
    posted_body = self.mock_session.post.call_args.kwargs["json"]["body"]
    self.assertLessEqual(len(posted_body), MAX_GITLAB_NOTE_CHARACTERS)
    self.assertTrue(posted_body.startswith(f"{STICKY_SUMMARY_MARKER}\n"))
    self.assertIn(
        "\n```\n</details>\n\n---\n*⚠️ This comment was truncated",
        posted_body,
    )
    self.assertEqual(comment.comment_id, "9003")
    self.assertEqual(comment.kind, "summary")
    self.assertEqual(comment.body, posted_body)

  def test_truncate_gitlab_note_handles_multiple_open_details_and_same_line_tags(
      self,
  ):
    markdown_lines = [
        STICKY_SUMMARY_MARKER,
        "</details><details><summary>Outer</summary>",
        "<details><summary>Second</summary>",
        "<details><summary>Third</summary>",
        "Unmatched ` backtick before details",
        "` <details><summary>Fourth</summary> `",
        "```python",
        *([f"variable_line_{index} = {index}" for index in range(20)]),
        "```",
    ]
    raw_markdown = "\n".join(markdown_lines)
    self.assertGreater(len(raw_markdown), 420)
    truncated_markdown = truncate_gitlab_note(
        raw_markdown, maximum_characters=420
    )
    self.assertLessEqual(len(truncated_markdown), 420)
    self.assertTrue(truncated_markdown.startswith(f"{STICKY_SUMMARY_MARKER}\n"))
    self.assertIn(
        "\n```\n</details>\n</details>\n</details>\n</details>\n\n---\n*⚠️ This comment was truncated",
        truncated_markdown,
    )

  # Governing: docs/openspec/specs/tech/components/gitlab/spec.md#req-0007
  def test_upsert_summary_rejects_missing_or_boolean_note_id_in_response(self):
    self.mock_session.get.side_effect = [
        _mock_response({"id": 701, "username": "codemender-bot"}),
        _mock_response([]),
    ]
    self.mock_session.post.return_value = _mock_response(
        {"id": True, "body": "invalid boolean id"},
        status_code=201,
    )
    host = GitLabRepoHost(env=self.default_env, session=self.mock_session)
    with self.assertRaisesRegex(RepoHostError, "missing valid integer id"):
      host.upsert_summary("Summary text")

  # Governing: docs/openspec/specs/tech/components/gitlab/spec.md#req-0007
  def test_upsert_summary_requires_token_and_propagates_api_errors(
      self,
  ):
    no_token_env = dict(
        self.default_env,
        CODEMENDER_GITLAB_TOKEN="",
        CI_JOB_TOKEN="job-token-cannot-post-notes",
    )
    no_token_host = GitLabRepoHost(
        env=no_token_env,
        session=self.mock_session,
    )
    with self.assertRaisesRegex(RepoHostAuthError, "CODEMENDER_GITLAB_TOKEN"):
      no_token_host.upsert_summary("Summary text")
    self.mock_session.get.assert_not_called()
    self.mock_session.post.assert_not_called()

    self.mock_session.get.side_effect = requests.ConnectionError(
        f"boom {self.default_env['CODEMENDER_GITLAB_TOKEN']}"
    )
    api_err_host = GitLabRepoHost(
        env=self.default_env,
        session=self.mock_session,
    )
    with self.assertRaises(RepoHostError) as err_ctx:
      api_err_host.upsert_summary("Summary text")
    self.assertNotIn(
        self.default_env["CODEMENDER_GITLAB_TOKEN"],
        str(err_ctx.exception),
    )

  # --- list_existing_comments() ---

  # Governing: docs/openspec/specs/tech/components/gitlab/spec.md#req-0009
  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0003
  def test_list_existing_comments_requires_gitlab_token(self):
    env = dict(
        self.default_env,
        CODEMENDER_GITLAB_TOKEN="",
        CI_JOB_TOKEN="job-token-cannot-read-bot-user",
    )
    host = GitLabRepoHost(env=env, session=self.mock_session)
    with self.assertRaises(RepoHostAuthError):
      host.list_existing_comments()
    self.mock_session.get.assert_not_called()

  # Governing: docs/openspec/specs/tech/components/gitlab/spec.md#req-0009
  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0003
  def test_list_existing_comments_paginates_filters_and_anchors_markers(self):
    env = dict(self.default_env, CI_MERGE_REQUEST_PROJECT_URL=_PROJECT_URL)
    sugg_body = (
        "<!-- codemender-finding:bbb222 -->\nFix SQLi\n\n"
        "```suggestion:-0+0\nsafe_query()\n```"
    )
    patch_with_quoted_markers = (
        "<!-- codemender-finding:ccc333 -->\nPatch quoting markers:\n"
        f"```diff\n+{STICKY_SUMMARY_MARKER}\n"
        "+<!-- codemender-finding:quoted999 -->\n```"
    )
    page_1 = [
        _discussion("1" * 40, note_id=1001, system=True),
        _discussion("2" * 40, note_id=1002, author_id=999),
        _discussion(
            "3" * 40,
            note_id=1003,
            author_id=999,
            body=f"{STICKY_SUMMARY_MARKER}\nSpoofed summary",
        ),
        _discussion(
            "4" * 40,
            note_id=1004,
            body=f"  \n{STICKY_SUMMARY_MARKER}\n## Official Bot Summary",
        ),
        # Diff note starting with summary marker must NOT become a summary.
        _discussion(
            "5" * 40,
            note_id=1005,
            note_type="DiffNote",
            position={
                "head_sha": "a1b2c3d4e5f60718293a4b5c6d7e8f9012345678",
                "new_line": 3,
            },
            body=f"{STICKY_SUMMARY_MARKER}\nDiff note with summary marker",
        ),
        # Unanchored markers inside diff hunks must NOT classify non-bot-tagged
        # comments as summaries or finding comments.
        _discussion(
            "6" * 40,
            note_id=1006,
            body=(
                f"Intro prose\n```diff\n+{STICKY_SUMMARY_MARKER}\n"
                "+<!-- codemender-finding:hunk_only -->\n```"
            ),
        ),
    ]
    page_2 = [
        _discussion(
            "7" * 40,
            notes=[
                _note(
                    1007,
                    sugg_body,
                    note_type="DiffNote",
                    position={
                        "head_sha": "a1b2c3d4e5f60718293a4b5c6d7e8f9012345678",
                        "new_path": "app/db.py",
                        "new_line": 15,
                    },
                ),
                _note(
                    1008,
                    "<!-- codemender-finding:reply_ignored -->\nReply",
                    note_type="DiffNote",
                ),
            ],
        ),
        _discussion(
            "8" * 40,
            note_id=1009,
            body=patch_with_quoted_markers,
            web_url=f"{_MR_WEB_URL}#note_1009",
        ),
    ]
    next_url = f"{_MR_API_BASE}/discussions?per_page=100&page=2"
    self.mock_session.get.side_effect = [
        _mock_response(_BOT_USER),
        _mock_response(page_1, links={"next": {"url": next_url}}),
        _mock_response(page_2),
    ]

    host = GitLabRepoHost(env=env, session=self.mock_session)
    comments = list(host.list_existing_comments())

    self.assertEqual(
        comments,
        [
            Comment(
                comment_id="1004",
                url=f"{_MR_WEB_URL}#note_1004",
                kind="summary",
                body=f"  \n{STICKY_SUMMARY_MARKER}\n## Official Bot Summary",
                author="user-701",
                is_bot_comment=True,
            ),
            Comment(
                comment_id="1007",
                url=f"{_MR_WEB_URL}#note_1007",
                finding_id="bbb222",
                outdated=False,
                kind="suggestion",
                body=sugg_body,
                author="user-701",
                is_bot_comment=True,
            ),
            Comment(
                comment_id="1009",
                url=f"{_MR_WEB_URL}#note_1009",
                finding_id="ccc333",
                outdated=False,
                kind="patch",
                body=patch_with_quoted_markers,
                author="user-701",
                is_bot_comment=True,
            ),
        ],
    )
    self.assertEqual(
        [call[0][0] for call in self.mock_session.get.call_args_list],
        [
            "https://gitlab.example.com/api/v4/user",
            f"{_MR_API_BASE}/discussions?per_page=100",
            next_url,
        ],
    )

  # Governing: docs/openspec/specs/tech/components/gitlab/spec.md#req-0009
  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0003
  def test_list_existing_comments_evaluates_diff_note_currency_by_head_sha(
      self,
  ):
    cases = [
        ("top_level", None, None, None, False),
        (
            "current_diff_no_change_pos",
            "DiffNote",
            {
                "head_sha": "a1b2c3d4e5f60718293a4b5c6d7e8f9012345678",
                "new_line": 10,
            },
            None,
            False,
        ),
        (
            "outdated_with_change_pos_new_line",
            "DiffNote",
            {"head_sha": "0" * 20, "new_line": 10},
            {"new_line": 14, "old_line": None},
            True,
        ),
        (
            "outdated_with_change_pos_old_line",
            "DiffNote",
            {"head_sha": "0" * 20, "old_line": 8},
            {"new_line": None, "old_line": 8},
            True,
        ),
        (
            "outdated_without_change_pos",
            "DiffNote",
            {"head_sha": "0" * 20, "new_line": 20},
            None,
            True,
        ),
        ("diff_missing_head_sha", "DiffNote", {}, None, True),
    ]
    for idx, (label, note_type, pos, change_pos, expected) in enumerate(
        cases, start=1
    ):
      with self.subTest(case=label):
        self.mock_session.get.side_effect = [
            _mock_response(_BOT_USER),
            _mock_response([
                _discussion(
                    f"{idx:040x}",
                    note_id=1100 + idx,
                    body=f"<!-- codemender-finding:{label} -->\nBody",
                    note_type=note_type,
                    position=pos,
                    change_position=change_pos,
                )
            ]),
        ]
        host = GitLabRepoHost(env=self.default_env, session=self.mock_session)
        comments = host.list_existing_comments()
        self.assertEqual(len(comments), 1)
        self.assertEqual(comments[0].outdated, expected)

  # Governing: docs/openspec/specs/tech/components/gitlab/spec.md#req-0009
  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0003
  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0004
  def test_list_existing_comments_caches_discussions_and_resolves_api_head_sha(
      self,
  ):
    disc_id = "abcdef0123456789abcdef0123456789abcdef01"
    self.mock_session.get.side_effect = [
        _mock_response(_BOT_USER),
        _mock_response([
            _discussion(
                disc_id,
                notes=[
                    _note(
                        1201,
                        "<!-- codemender-finding:f_cached -->\nPatch",
                        note_type="DiffNote",
                        position={
                            "head_sha": (
                                "a1b2c3d4e5f60718293a4b5c6d7e8f9012345678"
                            )
                        },
                    ),
                    _note(1202, "Follow-up reply", author_id=888),
                ],
            )
        ]),
    ]
    self.mock_session.post.return_value = _mock_response(
        {"id": 1299, "body": "Cached reply"}, status_code=201
    )

    host = GitLabRepoHost(env=self.default_env, session=self.mock_session)
    self.assertEqual(len(host.list_existing_comments()), 1)
    self.mock_session.get.reset_mock()
    self.mock_session.get.side_effect = None

    for target_note in ("1201", "1202"):
      with self.subTest(target_note=target_note):
        self.mock_session.post.reset_mock()
        reply = host.reply_to_comment(target_note, "Reply text")
        self.mock_session.get.assert_not_called()
        self.assertEqual(
            self.mock_session.post.call_args[0][0],
            f"{_MR_API_BASE}/discussions/{disc_id}/notes",
        )
        self.assertEqual(reply.comment_id, "1299")

    # Fallback to MR API when env SHAs are absent, and skip malformed disc IDs.
    env_no_shas = dict(self.default_env)
    for key in (
        "CI_MERGE_REQUEST_SOURCE_BRANCH_SHA",
        "CI_COMMIT_SHA",
        "CI_MERGE_REQUEST_DIFF_BASE_SHA",
    ):
      env_no_shas.pop(key, None)
    self.mock_session.get.side_effect = [
        _mock_response(_BOT_USER),
        _mock_response(
            {"diff_refs": {"base_sha": "1" * 40, "head_sha": "2" * 40}}
        ),
        _mock_response([
            _discussion(
                "../malformed-id",
                note_id=1301,
                note_type="DiffNote",
                position={"head_sha": "2" * 40},
            )
        ]),
    ]
    fresh_host = GitLabRepoHost(env=env_no_shas, session=self.mock_session)
    fetched = fresh_host.list_existing_comments()
    self.assertEqual(len(fetched), 1)
    self.assertFalse(fetched[0].outdated)
    self.assertNotIn("1301", fresh_host._note_to_discussion)

  # Governing: docs/openspec/specs/tech/components/gitlab/spec.md#req-0009
  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0003
  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0004
  def test_list_existing_comments_discovers_bot_verify_replies(self):
    env = dict(self.default_env, CI_MERGE_REQUEST_PROJECT_URL=_PROJECT_URL)
    in_progress_body = (
        "<!-- codemender-verify:in-progress finding:finding-001 -->\n"
        "Verifying..."
    )
    done_body = (
        "  \n<!-- codemender-verify:done finding:finding-001"
        " status:DISMISSED -->\nDismissed."
    )
    failed_body = (
        "<!-- codemender-verify:failed finding:fp_002 -->\nFailed."
    )
    discussions = [
        _discussion(
            "a" * 40,
            notes=[
                _note(
                    2001,
                    "<!-- codemender-finding:finding-001 -->\nPatch",
                    created_at="2026-11-18T10:00:00Z",
                    updated_at="2026-11-18T10:00:00Z",
                ),
                _note(
                    2002,
                    in_progress_body,
                    created_at="2026-11-18T10:01:00Z",
                    updated_at="2026-11-18T10:01:30Z",
                ),
                # Non-bot spoofed verify reply must be ignored.
                _note(
                    2003,
                    "<!-- codemender-verify:done finding:finding-001"
                    " status:DISMISSED -->\nSpoofed",
                    author_id=999,
                ),
                # System note must be ignored.
                _note(
                    2004,
                    "<!-- codemender-verify:done finding:finding-001"
                    " status:VERIFIED -->\nSystem",
                    system=True,
                ),
                # Unanchored/quoted verify tag in bot reply must be ignored.
                _note(
                    2005,
                    "Quoted:\n```diff\n+<!-- codemender-verify:done"
                    " finding:finding-001 status:OPEN -->\n```",
                ),
                # Non-verify bot reply with finding tag must be ignored.
                _note(
                    2006,
                    "<!-- codemender-finding:finding-001 -->\nExtra reply",
                ),
                _note(
                    2007,
                    done_body,
                    created_at="2026-11-18T10:05:00+00:00",
                    updated_at="2026-11-18T10:06:00+00:00",
                ),
            ],
        ),
        # Top-level root note carrying a verify tag (not a reply) is ignored,
        # while a bot verify reply under a human root note is still discovered.
        _discussion(
            "b" * 40,
            notes=[
                _note(
                    2010,
                    "<!-- codemender-verify:in-progress finding:root_only -->"
                    "\nRoot verify tag ignored",
                ),
                _note(
                    2011,
                    failed_body,
                    created_at="2026-11-18T11:00:00Z",
                    updated_at="2026-11-18T11:02:00Z",
                ),
            ],
        ),
    ]
    self.mock_session.get.side_effect = [
        _mock_response(_BOT_USER),
        _mock_response(discussions),
    ]
    host = GitLabRepoHost(env=env, session=self.mock_session)
    comments = list(host.list_existing_comments())
    self.assertEqual(
        comments,
        [
            Comment(
                comment_id="2001",
                url=f"{_MR_WEB_URL}#note_2001",
                finding_id="finding-001",
                outdated=False,
                kind="patch",
                body="<!-- codemender-finding:finding-001 -->\nPatch",
                author="user-701",
                is_bot_comment=True,
                created_at=datetime.datetime(
                    2026, 11, 18, 10, 0, 0, tzinfo=datetime.timezone.utc
                ),
                updated_at=datetime.datetime(
                    2026, 11, 18, 10, 0, 0, tzinfo=datetime.timezone.utc
                ),
            ),
            Comment(
                comment_id="2002",
                url=f"{_MR_WEB_URL}#note_2002",
                finding_id="finding-001",
                outdated=False,
                kind="reply",
                body=in_progress_body,
                author="user-701",
                is_bot_comment=True,
                created_at=datetime.datetime(
                    2026, 11, 18, 10, 1, 0, tzinfo=datetime.timezone.utc
                ),
                updated_at=datetime.datetime(
                    2026, 11, 18, 10, 1, 30, tzinfo=datetime.timezone.utc
                ),
            ),
            Comment(
                comment_id="2007",
                url=f"{_MR_WEB_URL}#note_2007",
                finding_id="finding-001",
                outdated=False,
                kind="reply",
                body=done_body,
                author="user-701",
                is_bot_comment=True,
                created_at=datetime.datetime(
                    2026, 11, 18, 10, 5, 0, tzinfo=datetime.timezone.utc
                ),
                updated_at=datetime.datetime(
                    2026, 11, 18, 10, 6, 0, tzinfo=datetime.timezone.utc
                ),
            ),
            Comment(
                comment_id="2011",
                url=f"{_MR_WEB_URL}#note_2011",
                finding_id="fp_002",
                outdated=False,
                kind="reply",
                body=failed_body,
                author="user-701",
                is_bot_comment=True,
                created_at=datetime.datetime(
                    2026, 11, 18, 11, 0, 0, tzinfo=datetime.timezone.utc
                ),
                updated_at=datetime.datetime(
                    2026, 11, 18, 11, 2, 0, tzinfo=datetime.timezone.utc
                ),
            ),
        ],
    )

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0003
  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0004
  def test_list_existing_comments_marks_outdated_diff_verify_replies(self):
    env = dict(self.default_env, CI_MERGE_REQUEST_PROJECT_URL=_PROJECT_URL)
    current_head = env["CI_MERGE_REQUEST_SOURCE_BRANCH_SHA"]
    stale_head = "0000000000000000dead"
    verify_done = (
        "<!-- codemender-verify:done finding:f_old status:DISMISSED -->\nOld"
    )
    verify_current = (
        "<!-- codemender-verify:done finding:f_cur status:DISMISSED -->\nCur"
    )
    verify_top = (
        "<!-- codemender-verify:done finding:f_top status:DISMISSED -->\nTop"
    )
    discussions = [
        # Outdated DiffNote discussion: both a reply carrying the old position
        # and a reply without its own position inherit outdated=True.
        _discussion(
            "d" * 40,
            notes=[
                _note(
                    2101,
                    "<!-- codemender-finding:f_old -->\nOld diff finding",
                    note_type="DiffNote",
                    position={"head_sha": stale_head},
                ),
                _note(
                    2102,
                    verify_done,
                    note_type="DiffNote",
                    position={"head_sha": stale_head},
                ),
                _note(
                    2103,
                    verify_done,
                ),
            ],
        ),
        # Current DiffNote discussion: root and verify reply stay active.
        _discussion(
            "e" * 40,
            notes=[
                _note(
                    2201,
                    "<!-- codemender-finding:f_cur -->\nCurrent diff finding",
                    note_type="DiffNote",
                    position={"head_sha": current_head},
                ),
                _note(
                    2202,
                    verify_current,
                    note_type="DiffNote",
                    position={"head_sha": current_head},
                ),
            ],
        ),
        # Top-level non-diff MR discussion stays active.
        _discussion(
            "f" * 40,
            notes=[
                _note(
                    2301,
                    "<!-- codemender-finding:f_top -->\nFallback patch",
                ),
                _note(2302, verify_top),
            ],
        ),
    ]
    self.mock_session.get.side_effect = [
        _mock_response(_BOT_USER),
        _mock_response(discussions),
    ]
    host = GitLabRepoHost(env=env, session=self.mock_session)
    by_id = {c.comment_id: c for c in host.list_existing_comments()}
    self.assertTrue(by_id["2101"].outdated)
    self.assertTrue(by_id["2102"].outdated)
    self.assertTrue(by_id["2103"].outdated)
    self.assertFalse(by_id["2201"].outdated)
    self.assertFalse(by_id["2202"].outdated)
    self.assertFalse(by_id["2301"].outdated)
    self.assertFalse(by_id["2302"].outdated)

  # Governing: docs/openspec/specs/tech/components/gitlab/spec.md#req-0009
  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0003
  def test_comment_metadata_populates_author_is_bot_and_utc_timestamps(self):
    env = dict(self.default_env, CI_MERGE_REQUEST_PROJECT_URL=_PROJECT_URL)
    disc_id = "c" * 40
    self.mock_session.get.side_effect = [
        _mock_response(_BOT_USER),
        _mock_response([]),
        _mock_response([_discussion(disc_id, note_id=3001, body="Root")]),
    ]
    self.mock_session.post.side_effect = [
        _mock_response(
            {
                "id": 9101,
                "body": f"{STICKY_SUMMARY_MARKER}\nSummary",
                "author": {"id": 701, "username": "codemender-bot"},
                "created_at": "2026-11-18T12:00:00.250Z",
                "updated_at": "2026-11-18T14:30:00+02:00",
            },
            status_code=201,
        ),
        _mock_response(
            {
                "id": 9102,
                "body": "Reply body",
                "author": {"id": 701, "username": "codemender-bot"},
                "created_at": "2026-11-18T13:00:00Z",
                "updated_at": "2026-11-18T13:05:00Z",
            },
            status_code=201,
        ),
    ]
    host = GitLabRepoHost(env=env, session=self.mock_session)
    summary = host.upsert_summary("Summary")
    self.assertTrue(summary.is_bot_comment)
    self.assertEqual(summary.author, "codemender-bot")
    self.assertEqual(
        summary.created_at,
        datetime.datetime(
            2026, 11, 18, 12, 0, 0, 250000, tzinfo=datetime.timezone.utc
        ),
    )
    self.assertEqual(
        summary.updated_at,
        datetime.datetime(
            2026, 11, 18, 12, 30, 0, tzinfo=datetime.timezone.utc
        ),
    )

    reply = host.reply_to_comment("3001", "Reply body")
    self.assertTrue(reply.is_bot_comment)
    self.assertEqual(reply.author, "codemender-bot")
    self.assertEqual(
        reply.created_at,
        datetime.datetime(2026, 11, 18, 13, 0, 0, tzinfo=datetime.timezone.utc),
    )
    self.assertEqual(
        reply.updated_at,
        datetime.datetime(2026, 11, 18, 13, 5, 0, tzinfo=datetime.timezone.utc),
    )

  # --- reply_to_comment() ---

  # Governing: docs/openspec/specs/tech/components/gitlab/spec.md#req-0009
  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0004
  def test_reply_to_comment_requires_token_and_positive_ascii_note_id(self):
    env_no_token = dict(
        self.default_env, CODEMENDER_GITLAB_TOKEN="", CI_JOB_TOKEN="job-only"
    )
    with self.assertRaises(RepoHostAuthError):
      GitLabRepoHost(
          env=env_no_token, session=self.mock_session
      ).reply_to_comment("123", "reply")

    host = GitLabRepoHost(env=self.default_env, session=self.mock_session)
    invalid_ids = (
        "",
        "   ",
        "0",
        "0123",
        "-42",
        "²",
        "../123",
        "123/456",
        "123\n456",
        "not-a-valid-id",
        "0123456789abcdef0123456789abcdef01234567",
    )
    for bad_id in invalid_ids:
      with self.subTest(bad_id=bad_id), self.assertRaises(RepoHostError):
        host.reply_to_comment(bad_id, "reply")
    self.mock_session.get.assert_not_called()
    self.mock_session.post.assert_not_called()

  # Governing: docs/openspec/specs/tech/components/gitlab/spec.md#req-0009
  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0004
  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0007
  def test_reply_to_comment_resolves_uncached_note_sanitizes_and_truncates(
      self,
  ):
    env = dict(self.default_env, CI_MERGE_REQUEST_PROJECT_URL=_PROJECT_URL)
    disc_id = "9988776655443322110099887766554433221100"
    self.mock_session.get.return_value = _mock_response(
        [_discussion(disc_id, note_id=2001, body="Root finding note")]
    )
    self.mock_session.post.return_value = _mock_response(
        {"id": 2050}, status_code=201
    )

    raw_reply = "/approve\nPlease check @security-team and `/keep_inline`."
    expected = (
        "&#47;approve\nPlease check &#64;security-team and `/keep_inline`."
    )
    host = GitLabRepoHost(env=env, session=self.mock_session)
    reply = host.reply_to_comment("2001", raw_reply)

    self.mock_session.get.assert_called_once()
    self.mock_session.post.assert_called_once()
    self.assertEqual(
        self.mock_session.post.call_args[0][0],
        f"{_MR_API_BASE}/discussions/{disc_id}/notes",
    )
    self.assertEqual(
        self.mock_session.post.call_args.kwargs["json"], {"body": expected}
    )
    self.assertEqual(
        reply,
        Comment(
            comment_id="2050",
            url=f"{_MR_WEB_URL}#note_2050",
            kind="reply",
            body=expected,
            is_bot_comment=True,
        ),
    )

    # Oversized replies are truncated and cached reply note IDs avoid GETs.
    self.mock_session.get.reset_mock()
    self.mock_session.post.reset_mock()
    oversized = "line of reply text\n" * (
        (MAX_GITLAB_NOTE_CHARACTERS // 18) + 200
    )
    host.reply_to_comment("2050", oversized)
    self.mock_session.get.assert_not_called()
    posted = self.mock_session.post.call_args.kwargs["json"]["body"]
    self.assertLessEqual(len(posted), MAX_GITLAB_NOTE_CHARACTERS)
    self.assertIn("*⚠️ This comment was truncated", posted)

  # Governing: docs/openspec/specs/tech/components/gitlab/spec.md#req-0009
  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0004
  def test_reply_to_comment_raises_without_top_level_fallback(self):
    host = GitLabRepoHost(env=self.default_env, session=self.mock_session)
    self.mock_session.get.return_value = _mock_response(
        [_discussion("1" * 40, note_id=5000, body="Existing note")]
    )

    # Missing target note raises RepoHostError with zero POST calls.
    with self.assertRaises(RepoHostError):
      host.reply_to_comment("9999", "Unanchored reply must not post")
    self.mock_session.post.assert_not_called()

    # Failed discussion reply raises directly without falling back to /notes.
    for status_code, expected_exc in (
        (400, RepoHostError),
        (404, RepoHostError),
        (401, RepoHostAuthError),
        (429, RepoHostRateLimitError),
        (500, RepoHostError),
    ):
      with self.subTest(status_code=status_code):
        self.mock_session.post.reset_mock()
        self.mock_session.post.return_value = _mock_response(
            {"message": f"HTTP {status_code}"}, status_code=status_code
        )
        with self.assertRaises(expected_exc):
          host.reply_to_comment("5000", "Reply text")
        self.mock_session.post.assert_called_once()
        self.assertEqual(
            self.mock_session.post.call_args[0][0],
            f"{_MR_API_BASE}/discussions/{'1' * 40}/notes",
        )

    for bad_payload in ({"id": True}, {"id": 0}, {"id": "bad"}, {}, ["list"]):
      with self.subTest(bad_payload=bad_payload):
        self.mock_session.post.return_value = _mock_response(
            bad_payload, status_code=201
        )
        with self.assertRaises(RepoHostError):
          host.reply_to_comment("5000", "Reply text")

  # --- add_reaction() ---

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0004
  def test_add_reaction_validates_inputs_and_maps_awards(self):
    env_no_token = dict(
        self.default_env, CODEMENDER_GITLAB_TOKEN="", CI_JOB_TOKEN="job-only"
    )
    with self.assertRaises(RepoHostAuthError):
      GitLabRepoHost(
          env=env_no_token, session=self.mock_session
      ).add_reaction("123", "eyes")

    host = GitLabRepoHost(env=self.default_env, session=self.mock_session)
    for bad_id in (
        "",
        "   ",
        "0",
        "01",
        "-5",
        "²",
        "../123",
        "not-a-note-id",
        "fedcba9876543210fedcba9876543210fedcba98",
    ):
      with self.subTest(bad_id=bad_id), self.assertRaises(RepoHostError):
        host.add_reaction(bad_id, "eyes")

    for bad_reaction in ("", "   ", "../evil", "thumbs up", "eyes\nevil"):
      with (
          self.subTest(bad_reaction=bad_reaction),
          self.assertRaises(RepoHostError),
      ):
        host.add_reaction("123", bad_reaction)
    self.mock_session.get.assert_not_called()
    self.mock_session.post.assert_not_called()

    mappings = (
        ("+1", "thumbsup"),
        ("-1", "thumbsdown"),
        ("eyes", "eyes"),
        ("rocket", "rocket"),
        ("laugh", "smile"),
        ("hooray", "tada"),
        ("confused", "thinking"),
        ("heart", "heart"),
        ("fire", "fire"),
    )
    for reaction, expected_award in mappings:
      with self.subTest(reaction=reaction):
        self.mock_session.post.reset_mock()
        self.mock_session.post.return_value = _mock_response(
            {"id": 1, "name": expected_award}, status_code=201
        )
        host.add_reaction("3001", reaction)
        self.mock_session.post.assert_called_once_with(
            f"{_MR_API_BASE}/notes/3001/award_emoji",
            headers={
                "Accept": "application/json",
                "PRIVATE-TOKEN": "glpat-secret-token-123",
            },
            json={"name": expected_award},
            timeout=20,
            allow_redirects=False,
        )

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0004
  def test_add_reaction_treats_already_taken_404_as_idempotent_success(self):
    host = GitLabRepoHost(env=self.default_env, session=self.mock_session)
    self.mock_session.post.return_value = _mock_response(
        {"message": "404 Award Emoji Name has already been taken Not Found"},
        status_code=404,
    )
    host.add_reaction("3001", "eyes")
    self.mock_session.post.assert_called_once()

    error_cases = (
        (404, {"message": "404 Not found"}, RepoHostError),
        (409, {"message": "409 Conflict"}, RepoHostError),
        (401, {"message": "401 Unauthorized"}, RepoHostAuthError),
        (403, {"message": "403 Forbidden"}, RepoHostAuthError),
        (429, {"message": "429 Too Many Requests"}, RepoHostRateLimitError),
        (500, {"message": "500 Internal Server Error"}, RepoHostError),
    )
    for status_code, payload, expected_exc in error_cases:
      with self.subTest(status_code=status_code):
        self.mock_session.post.return_value = _mock_response(
            payload, status_code=status_code
        )
        with self.assertRaises(expected_exc):
          host.add_reaction("3001", "eyes")

  # --- post_suggestion() ---

  def test_post_suggestion_requires_token_and_valid_finding_id(self):
    fake_session = _FakeGitLabSession()
    no_token_env = {
        **self.default_env,
        "CODEMENDER_GITLAB_TOKEN": "",
        "CI_JOB_TOKEN": "job-token-cannot-post-discussions",
    }
    with self.assertRaisesRegex(RepoHostAuthError, "CODEMENDER_GITLAB_TOKEN"):
      GitLabRepoHost(env=no_token_env, session=fake_session).post_suggestion(
          SuggestedEdit(finding_id="finding-001", patch=_SAMPLE_PATCH)
      )

    host = GitLabRepoHost(env=self.default_env, session=fake_session)
    for bad_finding_id in ("", "bad--id"):
      with (
          self.subTest(bad_finding_id=bad_finding_id),
          self.assertRaisesRegex(ValueError, "Invalid finding_id"),
      ):
        host.post_suggestion(SuggestedEdit(finding_id=bad_finding_id, patch=""))
    self.assertEqual((fake_session.get_urls, fake_session.posted), ([], []))

  def test_post_suggestion_top_level_sanitization_truncation_and_reply(self):
    fake_session = _FakeGitLabSession(
        created_at="2026-11-18T12:00:00Z", updated_at="2026-11-18T12:01:00Z"
    )
    environment = {
        **self.default_env,
        "CI_MERGE_REQUEST_PROJECT_URL": _PROJECT_URL,
    }
    host = GitLabRepoHost(env=environment, session=fake_session)
    comment = host.post_suggestion(
        SuggestedEdit(
            finding_id="finding-001",
            patch=(
                "diff --git a/app.py b/app.py\n@@ -1,2 +1,2 @@\n"
                "-/bin/sh\n+@decorator\n"
            ),
            summary="/label ~critical\n\nPlease review with @security-team.",
        )
    )

    discussion_url, payload = fake_session.posted[-1]
    self.assertEqual(discussion_url, f"{_MR_API_BASE}/discussions")
    self.assertEqual(set(payload.keys()), {"body"})
    posted_body = payload["body"]
    self.assertTrue(
        posted_body.startswith(
            "<!-- codemender-finding:finding-001 -->\nFinding `finding-001`"
        )
    )
    self.assertIn(
        "&#47;label ~critical\n\nPlease review with &#64;security-team.",
        posted_body,
    )
    self.assertIn("-/bin/sh\n+@decorator\n", posted_body)
    self.assertEqual(
        comment,
        Comment(
            comment_id="6001",
            url=f"{_MR_WEB_URL}#note_6001",
            finding_id="finding-001",
            outdated=False,
            kind="patch",
            body=posted_body,
            author="user-701",
            is_bot_comment=True,
            created_at=datetime.datetime(
                2026, 11, 18, 12, 0, 0, tzinfo=datetime.timezone.utc
            ),
            updated_at=datetime.datetime(
                2026, 11, 18, 12, 1, 0, tzinfo=datetime.timezone.utc
            ),
        ),
    )

    # Immediate reply_to_comment reuses the cached discussion ID without GETs.
    reply = host.reply_to_comment("6001", "Overlap reply")
    self.assertEqual(fake_session.get_urls, [])
    self.assertEqual(
        fake_session.posted[-1][0],
        f"{_MR_API_BASE}/discussions/{fake_session.last_discussion_id}/notes",
    )
    self.assertEqual(reply.comment_id, "6002")

    # Oversized patches respect the 1,000,000-char cap and link CI_JOB_URL.
    repeated_line = "+safe_value = '0123456789abcdef0123456789'\n"
    repeat_count = (MAX_GITLAB_NOTE_CHARACTERS // len(repeated_line)) + 500
    oversized_patch = (
        "diff --git a/big.py b/big.py\n@@ -1 +1 @@\n"
        + repeated_line * repeat_count
    )
    for label, extra_env, expected_text in (
        (
            "with_ci_job_url",
            {"CI_JOB_URL": f"{_PROJECT_URL}/-/jobs/999"},
            "[pipeline job artifacts]"
            f"({_PROJECT_URL}/-/jobs/999/artifacts/browse)",
        ),
        ("without_ci_job_url", {}, "from the pipeline job artifacts,"),
    ):
      with self.subTest(case=label):
        fake_session.posted.clear()
        sized_host = GitLabRepoHost(
            env={**self.default_env, **extra_env}, session=fake_session
        )
        sized_host.post_suggestion(
            SuggestedEdit(finding_id="f_large", patch=oversized_patch)
        )
        truncated_body = fake_session.posted[-1][1]["body"]
        self.assertLessEqual(len(truncated_body), MAX_GITLAB_NOTE_CHARACTERS)
        self.assertTrue(
            truncated_body.startswith("<!-- codemender-finding:f_large -->\n")
        )
        self.assertIn(expected_text, truncated_body)

  def test_post_suggestion_tier1_inline_suggestions_and_diff_positions(self):
    fake_session = _FakeGitLabSession(
        diffs=[
            _diff_entry(
                "app/db.py",
                "@@ -10,3 +12,4 @@\r\n header\r\n-old\r\n+added_one\r\n"
                "+added_two\r\n footer\r\n@@ -30,2 +33,2 @@\r\n-before\r\n"
                "\\ No newline at end of file\r\n+after\r\n"
                "\\ No newline at end of file\r\n",
            ),
            _diff_entry(
                "new/auth.py",
                "@@ -1,2 +1,2 @@\n-old_auth()\n+new_auth()\n keep()\n",
                old_path="old/auth.py",
                renamed_file=True,
            ),
        ]
    )
    base_position = {
        "position_type": "text",
        "base_sha": _DEFAULT_BASE_SHA,
        "start_sha": _DEFAULT_START_SHA,
        "head_sha": _DEFAULT_HEAD_SHA,
    }
    host = GitLabRepoHost(env=self.default_env, session=fake_session)

    # 1. Added line: no old_line, sanitized prose + closed fence, code verbatim,
    # and follow-up reply reuses cached discussion ID.
    added_comment = host.post_suggestion(
        SuggestedEdit(
            finding_id="f_added",
            patch="diff",
            file_path="app/db.py",
            line=13,
            summary="/approve\nCheck @sec-team\n```txt\nunclosed",
            replacement="@decorator\n/bin/sh\n",
        )
    )
    self.assertEqual(added_comment.kind, "suggestion")
    added_payload = fake_session.posted[-1][1]
    self.assertEqual(
        added_payload["position"],
        {**base_position, "old_path": "app/db.py", "new_path": "app/db.py",
         "new_line": 13},
    )
    self.assertEqual(
        added_payload["body"],
        "<!-- codemender-finding:f_added -->\n"
        "&#47;approve\nCheck &#64;sec-team\n```txt\nunclosed\n```\n\n"
        "```suggestion:-0+0\n@decorator\n/bin/sh\n```",
    )
    host.reply_to_comment(added_comment.comment_id, "Follow-up")
    self.assertEqual(
        fake_session.posted[-1][0],
        f"{_MR_API_BASE}/discussions/{fake_session.last_discussion_id}/notes",
    )

    # 2. Context line (old_line + new_line), second hunk after CRLF/no-newline,
    # and pure deletion on a renamed file via normalized ./new/auth.py lookup.
    anchor_cases = (
        (
            "context_multiline",
            SuggestedEdit(
                finding_id="f_context", patch="diff", file_path="app/db.py",
                start_line=12, line=15, replacement="clean()\n",
            ),
            {"old_path": "app/db.py", "new_path": "app/db.py", "new_line": 15,
             "old_line": 12},
            "<!-- codemender-finding:f_context -->\n"
            "```suggestion:-3+0\nclean()\n```",
        ),
        (
            "second_hunk_crlf",
            SuggestedEdit(
                finding_id="f_hunk2", patch="diff", file_path="app/db.py",
                line=33, replacement="after_fixed\n",
            ),
            {"old_path": "app/db.py", "new_path": "app/db.py", "new_line": 33},
            "<!-- codemender-finding:f_hunk2 -->\n"
            "```suggestion:-0+0\nafter_fixed\n```",
        ),
        (
            "renamed_pure_deletion",
            SuggestedEdit(
                finding_id="f_delete", patch="diff", file_path="./new/auth.py",
                line=1, replacement="",
            ),
            {"old_path": "old/auth.py", "new_path": "new/auth.py",
             "new_line": 1},
            "<!-- codemender-finding:f_delete -->\n```suggestion:-0+0\n```",
        ),
    )
    for label, edit, extra_position, expected_body in anchor_cases:
      with self.subTest(case=label):
        comment = host.post_suggestion(edit)
        payload = fake_session.posted[-1][1]
        self.assertEqual(comment.kind, "suggestion")
        self.assertEqual(
            payload["position"], {**base_position, **extra_position}
        )
        self.assertEqual(payload["body"], expected_body)
    # MR metadata + /diffs fetched once and cached for all suggestions.
    self.assertEqual(
        fake_session.get_urls,
        [_MR_API_BASE, f"{_MR_API_BASE}/diffs?per_page=100"],
    )

  def test_post_suggestion_downgrades_ineligible_anchored_edits_to_tier2a(self):
    fake_session = _FakeGitLabSession(
        diffs=[
            _diff_entry(".gitlab-ci.yml", "@@ -1,1 +1,1 @@\n-old\n+new\n"),
            _diff_entry(
                "app/big.py", "@@ -100,3 +100,3 @@\n keep100\n+l101\n+l102\n"
            ),
        ]
    )
    host = GitLabRepoHost(env=self.default_env, session=fake_session)

    # Boundary check: lines_above == 100 stays on Tier 1.
    max_ok = host.post_suggestion(
        SuggestedEdit(
            finding_id="f_max_ok", patch=_SAMPLE_PATCH, file_path="app/big.py",
            start_line=1, line=101, replacement="ok()\n",
        )
    )
    self.assertEqual(max_ok.kind, "suggestion")
    self.assertIn(
        "```suggestion:-100+0\nok()\n```", fake_session.posted[-1][1]["body"]
    )

    ineligible_cases = (
        ("protected_path", ".gitlab-ci.yml", None, 1, "safe: true\n"),
        ("backtick_fence", "app/big.py", None, 101, "x = '```'\n"),
        ("tilde_fence", "app/big.py", None, 101, "x = '~~~'\n"),
        ("lines_above_over_100", "app/big.py", 1, 102, "ok()\n"),
        (
            "oversized_inline_body", "app/big.py", None, 101,
            "x" * (MAX_GITLAB_NOTE_CHARACTERS + 10),
        ),
        ("no_replacement", "app/big.py", None, 101, None),
    )
    for label, file_path, start_line, line, replacement in ineligible_cases:
      with self.subTest(case=label):
        fake_session.posted.clear()
        comment = host.post_suggestion(
            SuggestedEdit(
                finding_id=f"f_{label}", patch=_SAMPLE_PATCH,
                file_path=file_path, start_line=start_line, line=line,
                replacement=replacement,
            )
        )
        self.assertEqual(len(fake_session.posted), 1)
        payload = fake_session.posted[0][1]
        self.assertEqual(comment.kind, "patch")
        self.assertEqual(payload["position"]["new_path"], file_path)
        self.assertEqual(payload["position"]["new_line"], line)
        self.assertNotIn("```suggestion", payload["body"])
        self.assertLessEqual(len(payload["body"]), MAX_GITLAB_NOTE_CHARACTERS)

  def test_post_suggestion_fallback_ladder_and_logs(self):
    fake_session = _FakeGitLabSession(
        diffs=[
            _diff_entry("app.py", "@@ -1,1 +1,1 @@\n-old\n+new\n"),
            _diff_entry(
                "removed.py", "@@ -1,1 +0,0 @@\n-gone\n", deleted_file=True
            ),
            _diff_entry("huge.py", "@@ -1,1 +1,1 @@\n-a\n+b\n", too_large=True),
        ]
    )
    host = GitLabRepoHost(env=self.default_env, session=fake_session)

    # Tier 1 400/422 skips Tier 2a -> Tier 2b; Tier 2a 422 -> Tier 2b, with
    # scrubbed fallback diagnostic log.
    for label, status_code, replacement, expect_suggestion in (
        ("tier1_400", 400, "new\n", True),
        ("tier1_422", 422, "new\n", True),
        ("tier2a_422", 422, None, False),
    ):
      with self.subTest(rejection=label):
        fake_session.posted.clear()
        fake_session.post_overrides = [
            _mock_response(
                {"message": ("x" * 280) + " glpat-secret-token-123"},
                status_code,
            )
        ]
        with self.assertLogs("codemender-gitlab-repohost", level="INFO") as log:
          comment = host.post_suggestion(
              SuggestedEdit(
                  finding_id=f"f_{label}", patch=_SAMPLE_PATCH,
                  file_path="app.py", line=1, replacement=replacement,
              )
          )
        self.assertEqual(comment.kind, "patch")
        self.assertEqual(len(fake_session.posted), 2)
        self.assertIn("position", fake_session.posted[0][1])
        self.assertEqual(
            "```suggestion:-0+0" in fake_session.posted[0][1]["body"],
            expect_suggestion,
        )
        self.assertNotIn("position", fake_session.posted[1][1])
        combined_logs = "\n".join(log.output)
        self.assertIn("falling back to top-level MR discussion", combined_logs)
        self.assertNotIn("glpat-secret", combined_logs)

    # Deleted, too_large, and out-of-hunk lines go directly to Tier 2b (1 POST).
    for label, file_path, line in (
        ("deleted_file", "removed.py", 1),
        ("too_large_file", "huge.py", 1),
        ("line_outside_hunk", "app.py", 99),
    ):
      with self.subTest(unanchorable=label):
        fake_session.posted.clear()
        comment = host.post_suggestion(
            SuggestedEdit(
                finding_id="f_unanchorable", patch=_SAMPLE_PATCH,
                file_path=file_path, line=line, replacement="safe\n",
            )
        )
        self.assertEqual(comment.kind, "patch")
        self.assertEqual(len(fake_session.posted), 1)
        self.assertNotIn("position", fake_session.posted[0][1])

    # Moved MR head logs fallback, skips /diffs, caches miss, posts Tier 2b.
    moved_session = _FakeGitLabSession(head_sha="9" * 40)
    moved_host = GitLabRepoHost(env=self.default_env, session=moved_session)
    with self.assertLogs("codemender-gitlab-repohost", level="INFO") as log:
      for finding_id in ("f_moved_1", "f_moved_2"):
        moved_comment = moved_host.post_suggestion(
            SuggestedEdit(
                finding_id=finding_id, patch=_SAMPLE_PATCH,
                file_path="app.py", line=1, replacement="safe\n",
            )
        )
        self.assertEqual(moved_comment.kind, "patch")
        self.assertNotIn("position", moved_session.posted[-1][1])
    self.assertEqual(moved_session.get_urls, [_MR_API_BASE])
    self.assertIn("Skipping inline diff anchoring", "\n".join(log.output))

  def test_post_suggestion_fails_closed_on_api_errors_and_malformed_json(self):
    fake_session = _FakeGitLabSession(
        diffs=[_diff_entry("app.py", "@@ -1,1 +1,1 @@\n-old\n+new\n")]
    )
    host = GitLabRepoHost(env=self.default_env, session=fake_session)
    top_level_edit = SuggestedEdit(finding_id="f_err", patch=_SAMPLE_PATCH)
    anchored_edit = SuggestedEdit(
        finding_id="f_err", patch=_SAMPLE_PATCH, file_path="app.py",
        line=1, replacement="new\n",
    )

    for status_code in (400, 422):
      with self.subTest(top_level_status=status_code):
        fake_session.post_overrides = [
            _mock_response({"message": f"HTTP {status_code}"}, status_code)
        ]
        with self.assertRaisesRegex(
            RepoHostError, f"GitLab API error {status_code}"
        ):
          host.post_suggestion(top_level_edit)

    for label, bad_payload in (
        ("non_mapping", ["unexpected"]),
        ("missing_discussion_id", {"notes": [_note(6100)]}),
        ("blank_discussion_id", {"id": "   ", "notes": [_note(6100)]}),
        ("non_hex_discussion_id", {"id": "not-40-hex", "notes": [_note(6100)]}),
        ("empty_notes", {"id": "a" * 40, "notes": []}),
        ("missing_note_id", {"id": "a" * 40, "notes": [{"body": "x"}]}),
    ):
      with self.subTest(bad_payload=label):
        fake_session.post_overrides = [_mock_response(bad_payload, 201)]
        with self.assertRaisesRegex(RepoHostError, "verify CI_API_V4_URL"):
          host.post_suggestion(top_level_edit)

    # Transient 500 on MR metadata raises without caching a miss.
    fake_session.posted.clear()
    fake_session.get_overrides = [
        _mock_response({"message": "Internal error"}, status_code=500)
    ]
    with self.assertRaisesRegex(RepoHostError, "GitLab API error 500"):
      host.post_suggestion(anchored_edit)
    self.assertEqual(fake_session.posted, [])

    # 401/403/429/500 on anchored POST raise directly with zero fallback.
    for status_code, expected_error, pattern in (
        (401, RepoHostAuthError, r"authentication failed \(401\)"),
        (403, RepoHostAuthError, r"authentication failed \(403\)"),
        (429, RepoHostRateLimitError, "rate limit exceeded"),
        (500, RepoHostError, "GitLab API error 500"),
    ):
      with self.subTest(post_status=status_code):
        fake_session.posted.clear()
        fake_session.post_overrides = [
            _mock_response({"message": f"HTTP {status_code}"}, status_code)
        ]
        with self.assertRaisesRegex(expected_error, pattern):
          host.post_suggestion(anchored_edit)
        self.assertEqual(len(fake_session.posted), 1)

  # --- list_verify_threads() ---

  def _stub_verify_session(self, discussions):
    """Configures GET routes for /user and /discussions."""
    requested_urls = []

    def _route_get(url, **kwargs):
      del kwargs
      requested_urls.append(url)
      if url == "https://gitlab.example.com/api/v4/user":
        return _mock_response(_BOT_USER)
      if url == f"{_MR_API_BASE}/discussions?per_page=100":
        return _mock_response(discussions)
      raise AssertionError(f"Unexpected GET {url}")

    self.mock_session.get.side_effect = _route_get
    return requested_urls

  # Governing: docs/openspec/specs/tech/components/gitlab/spec.md#req-0006
  def test_is_fork_from_env(self):
    self.assertFalse(
        is_fork_from_env({
            "CI_MERGE_REQUEST_SOURCE_PROJECT_ID": "100",
            "CI_MERGE_REQUEST_PROJECT_ID": "100",
            "CI_PROJECT_ID": "100",
        })
    )
    self.assertFalse(
        is_fork_from_env({
            "CI_MERGE_REQUEST_SOURCE_PROJECT_ID": "100",
            "CI_PROJECT_ID": "100",
        })
    )
    self.assertTrue(
        is_fork_from_env({
            "CI_MERGE_REQUEST_SOURCE_PROJECT_ID": "200",
            "CI_MERGE_REQUEST_PROJECT_ID": "100",
            "CI_PROJECT_ID": "200",
        })
    )
    self.assertTrue(
        is_fork_from_env({
            "CI_MERGE_REQUEST_SOURCE_PROJECT_ID": "100",
            "CI_MERGE_REQUEST_PROJECT_ID": "100",
            "CI_PROJECT_ID": "200",
        })
    )
    self.assertIsNone(is_fork_from_env({"CI_PROJECT_ID": "100"}))
    self.assertIsNone(
        is_fork_from_env({"CI_MERGE_REQUEST_SOURCE_PROJECT_ID": "100"})
    )

  # Governing: docs/openspec/specs/tech/components/gitlab/spec.md#req-0009
  def test_get_live_head_sha(self):
    no_token_env = {**self.default_env, "CODEMENDER_GITLAB_TOKEN": ""}
    with self.assertRaises(RepoHostAuthError):
      GitLabRepoHost(
          env=no_token_env, session=self.mock_session
      ).get_live_head_sha()

    sha_from_diff_refs = "a" * 40
    sha_from_top_level = "b" * 40
    self.mock_session.get.return_value = _mock_response({
        "sha": sha_from_top_level,
        "diff_refs": {"head_sha": sha_from_diff_refs},
    })
    host = GitLabRepoHost(env=self.default_env, session=self.mock_session)
    self.assertEqual(host.get_live_head_sha(), sha_from_top_level)

    self.mock_session.get.return_value = _mock_response(
        {"diff_refs": {"head_sha": sha_from_diff_refs}}
    )
    self.assertEqual(host.get_live_head_sha(), sha_from_diff_refs)

    for bad_payload in ({}, {"sha": "not-a-sha"}):
      with self.subTest(bad_payload=bad_payload):
        self.mock_session.get.return_value = _mock_response(bad_payload)
        with self.assertRaises(RepoHostError):
          host.get_live_head_sha()

  # Governing: docs/openspec/specs/tech/components/gitlab/spec.md#req-0009
  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0004
  def test_list_verify_threads_requires_token_and_caches_reply_targets(self):
    no_token_env = {
        **self.default_env,
        "CODEMENDER_GITLAB_TOKEN": "",
        "CI_JOB_TOKEN": "job-token-cannot-read-bot-user",
    }
    with self.assertRaises(RepoHostAuthError):
      GitLabRepoHost(
          env=no_token_env, session=self.mock_session
      ).list_verify_threads()
    self.mock_session.get.assert_not_called()

    discussion_diff = "a" * 40
    suggestion_body = (
        "<!-- codemender-finding:f_diff -->\n"
        "```suggestion:-0+0\nfixed()\n```"
    )
    discussions = [
        _discussion(
            discussion_diff,
            notes=[
                _note(
                    3001,
                    suggestion_body,
                    note_type="DiffNote",
                    position={"head_sha": _DEFAULT_HEAD_SHA, "new_line": 12},
                ),
                _note(3002, "Looks good, thanks!", author_id=801),
                _note(
                    3003,
                    "Please check:\n@CodeMender verify",
                    author_id=802,
                    username="alice",
                ),
            ],
        ),
        _discussion(
            "0a" * 20,
            notes=[
                _note(3025, "<!-- codemender-finding:f_diff -->\nDuplicate"),
                _note(3026, "@codemender verify", author_id=804),
            ],
        ),
    ]
    requested_urls = self._stub_verify_session(discussions)
    self.mock_session.post.return_value = _mock_response(
        {"id": 3999, "body": "Cached reply"}, status_code=201
    )

    host = GitLabRepoHost(env=self.default_env, session=self.mock_session)
    threads = host.list_verify_threads()

    self.assertEqual(
        threads,
        [
            Comment(
                comment_id="3001",
                url="",
                finding_id="f_diff",
                outdated=False,
                kind="suggestion",
                body=suggestion_body,
                author="user-701",
                is_bot_comment=True,
            ),
        ],
    )
    self.assertEqual(
        requested_urls,
        [
            "https://gitlab.example.com/api/v4/user",
            f"{_MR_API_BASE}/discussions?per_page=100",
        ],
    )

    # _note_to_discussion was populated so reply_to_comment makes zero GETs.
    self.mock_session.get.reset_mock()
    reply = host.reply_to_comment("3001", "Verdict posted")
    self.mock_session.get.assert_not_called()
    post_url = self.mock_session.post.call_args.args[0]
    self.assertEqual(
        post_url, f"{_MR_API_BASE}/discussions/{discussion_diff}/notes"
    )
    self.assertEqual(reply.comment_id, "3999")

  # Governing: docs/openspec/specs/tech/components/gitlab/spec.md#req-0009
  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0004
  def test_list_verify_threads_skips_ineligible_roots_bots_and_non_command_text(
      self,
  ):
    discussions = [
        _discussion(
            "b" * 40,
            notes=[
                _note(3010, "<!-- codemender-finding:f_top -->\nTop-level"),
                _note(3011, "System notice", system=True, author_id=802),
                _note(
                    3012,
                    "```\n@codemender verify\n```\nUse `@codemender verify`",
                    author_id=801,
                ),
            ],
        ),
        _discussion(
            "c" * 40,
            notes=[
                _note(
                    3020,
                    "<!-- codemender-finding:f_old -->\nStale inline",
                    note_type="DiffNote",
                    position={"head_sha": "0" * 40, "new_line": 5},
                ),
                _note(3021, "@codemender verify", author_id=803),
            ],
        ),
        _discussion(
            "d" * 40,
            notes=[
                _note(
                    3030,
                    "<!-- codemender-finding:spoofed -->\nHuman spoof",
                    author_id=802,
                ),
                _note(3031, "@codemender verify", author_id=802),
            ],
        ),
        _discussion("e" * 40, notes=[_note(3040, "Plain bot note")]),
        _discussion("f" * 40, notes=[_note(3050, system=True)]),
        _discussion(
            "0c" * 20,
            notes=[
                _note(
                    3060,
                    "<!-- codemender-finding:f_self_root -->\n"
                    "@codemender verify",
                )
            ],
        ),
        _discussion("0d" * 20, notes=[]),
        _discussion(
            "0e" * 20,
            notes=[
                _note(5001, "<!-- codemender-finding:f_bots -->\nPatch"),
                _note(5002, "@codemender verify", author_id=701),
                _note(
                    5003,
                    "@codemender verify",
                    author_id=811,
                    username="svc",
                    author_bot=True,
                ),
                _note(
                    5004,
                    "@codemender verify",
                    author_id=812,
                    username="Project_42_Bot_abc",
                ),
                _note(
                    5005,
                    "@codemender verify",
                    author_id=813,
                    username="group_7_bot",
                ),
                _note(5006, "@codemender verify", author_id=None),
                _note(5007, "@codemender verify", author_id="bad-id"),
            ],
        ),
        _discussion(
            "0b" * 20,
            notes=[
                _note(
                    3005, "<!-- codemender-finding:f_mixed -->\nMixed replies"
                ),
                _note(
                    3006,
                    "@codemender verify",
                    author_id=805,
                    author_bot=True,
                ),
                _note(3007, "@codemender verify", author_id=802),
            ],
        ),
    ]
    self._stub_verify_session(discussions)
    host = GitLabRepoHost(env=self.default_env, session=self.mock_session)
    threads = host.list_verify_threads()

    self.assertEqual([thread.finding_id for thread in threads], ["f_mixed"])
    self.assertEqual(threads[0].kind, "patch")

  # Governing: docs/openspec/specs/tech/components/gitlab/spec.md#req-0009
  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0004
  def test_list_verify_threads_skips_completed_verdicts_across_discussions(
      self,
  ):
    completed_first = [
        _discussion(
            "1" * 40,
            notes=[
                _note(6001, "<!-- codemender-finding:f_verified -->\nPatch"),
                _note(6002, "@codemender verify", author_id=805),
                _note(
                    6003,
                    "<!-- codemender-verify:done finding:f_verified"
                    " status:VERIFIED -->\nVerified",
                ),
                _note(6004, "@codemender verify", author_id=806),
            ],
        ),
        _discussion(
            "2" * 40,
            notes=[
                _note(6011, "<!-- codemender-finding:f_dismissed -->\nPatch"),
                _note(6012, "@codemender verify", author_id=805),
                _note(
                    6013,
                    "<!-- codemender-verify:done finding:f_dismissed"
                    " status:dismissed -->\nDismissed",
                ),
            ],
        ),
        _discussion(
            "3" * 40,
            notes=[
                _note(6021, "<!-- codemender-finding:f_open -->\nPatch"),
                _note(6022, "@codemender verify", author_id=805),
                _note(
                    6023,
                    "<!-- codemender-verify:done finding:f_open status:open -->"
                    "\nOpen",
                ),
            ],
        ),
        _discussion(
            "4" * 40,
            notes=[
                _note(
                    6025, "<!-- codemender-finding:f_verified -->\nDuplicate"
                ),
                _note(6026, "@codemender verify", author_id=807),
            ],
        ),
    ]
    eligible_first = [completed_first[3], *completed_first[:3]]
    for order_label, discussions in (
        ("completed_first", completed_first),
        ("eligible_first", eligible_first),
    ):
      with self.subTest(order=order_label):
        self._stub_verify_session(discussions)
        host = GitLabRepoHost(env=self.default_env, session=self.mock_session)
        self.assertEqual(host.list_verify_threads(), [])

  # Governing: docs/openspec/specs/tech/components/gitlab/spec.md#req-0009
  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0004
  def test_list_verify_threads_retries_crashed_active_and_fresh_failed_threads(
      self,
  ):
    discussions = [
        _discussion(
            "4" * 40,
            notes=[
                _note(6031, "<!-- codemender-finding:f_crashed_retry -->\nPatch"),
                _note(6032, "@codemender verify", author_id=806),
                _note(
                    6033,
                    "<!-- codemender-verify:done finding:f_crashed_retry"
                    " status:DISMISSED -->\nHuman spoofed verdict",
                    author_id=999,
                ),
            ],
        ),
        _discussion(
            "5" * 40,
            notes=[
                _note(6041, "<!-- codemender-finding:f_active -->\nPatch"),
                _note(6042, "@codemender verify", author_id=806),
                _note(
                    6043,
                    "<!-- codemender-verify:in-progress finding:f_active -->"
                    "\nVerifying",
                ),
            ],
        ),
        _discussion(
            "6" * 40,
            notes=[
                _note(6051, "<!-- codemender-finding:f_failed_skipped -->\nPatch"),
                _note(6052, "@codemender verify", author_id=806),
                _note(
                    6053,
                    "<!-- codemender-verify:failed finding:f_failed_skipped -->"
                    "\nTimeout",
                ),
            ],
        ),
        _discussion(
            "7" * 40,
            notes=[
                _note(6061, "<!-- codemender-finding:f_failed_retried -->\nPatch"),
                _note(6062, "@codemender verify", author_id=806),
                _note(
                    6063,
                    "<!-- codemender-verify:failed finding:f_failed_retried -->"
                    "\nMissing file path",
                ),
                _note(6064, "@codemender verify", author_id=807),
            ],
        ),
        _discussion(
            "8" * 40,
            notes=[
                _note(6071, "<!-- codemender-finding:f_human_talk -->\nPatch"),
                _note(6072, "@codemender verify", author_id=806),
                _note(
                    6073,
                    "<!-- codemender-verify:failed finding:f_human_talk -->"
                    "\nSpoofed human failure tag",
                    author_id=807,
                ),
                _note(
                    6074,
                    "<!-- codemender-verify:failed finding:other_id -->"
                    "\nBot failure for another finding",
                ),
                _note(6075, "Looks risky, please check", author_id=808),
            ],
        ),
    ]
    self._stub_verify_session(discussions)
    host = GitLabRepoHost(env=self.default_env, session=self.mock_session)
    threads = host.list_verify_threads()

    self.assertEqual(
        [thread.finding_id for thread in threads],
        ["f_crashed_retry", "f_active", "f_failed_retried", "f_human_talk"],
    )

  # Governing: docs/openspec/specs/tech/components/gitlab/spec.md#req-0009
  def test_list_verify_threads_allows_human_bot_prefix_and_checks_finding_id(
      self,
  ):
    discussions = [
        _discussion(
            "6" * 40,
            notes=[
                _note(7001, "<!-- codemender-finding:f_target -->\nPatch"),
                _note(
                    7002,
                    "@codemender verify",
                    author_id=820,
                    username="bot-ops",
                ),
                _note(
                    7003,
                    "<!-- codemender-verify:done finding:other_finding"
                    " status:DISMISSED -->\nWrong finding tag",
                ),
            ],
        ),
    ]
    self._stub_verify_session(discussions)
    host = GitLabRepoHost(env=self.default_env, session=self.mock_session)
    threads = host.list_verify_threads()

    self.assertEqual([thread.finding_id for thread in threads], ["f_target"])


if __name__ == "__main__":
  unittest.main()
