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
# Governing: docs/openspec/specs/tech/components/gitlab/spec.md#req-0009
# Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0010

"""Unit tests for `GitLabArtifactStore`."""

from __future__ import annotations

import contextlib
import json
import os
import unittest
from collections.abc import Callable, Iterator, Mapping, Sequence
from typing import Any, TypeAlias
from unittest import mock

import requests
from requests.adapters import HTTPAdapter

from artifactstore import (
    ArtifactStoreAuthError,
    ArtifactStoreError,
    ArtifactStoreRateLimitError,
)
from codemender.sarif import SarifDocument

from repohost import test_workflow_helpers as helpers
from repohost.gitlab import GitLabArtifactStore
from repohost.gitlab import test_gitlab_helpers as gitlab_helpers

_RouteTarget: TypeAlias = Callable[[], requests.Response] | BaseException


def _response_factory(
    *,
    status_code: int = 200,
    json_payload: Any = None,
    body_bytes: bytes | None = None,
    headers: Mapping[str, str] | None = None,
) -> Callable[[], requests.Response]:
  """Builds a factory producing a fresh `requests.Response` per request."""

  def _build() -> requests.Response:
    response = requests.Response()
    response.status_code = status_code
    if headers:
      response.headers.update(headers)
    if body_bytes is not None:
      response._content = body_bytes
    elif json_payload is not None:
      response._content = json.dumps(json_payload).encode("utf-8")
    else:
      response._content = b""
    response._content_consumed = True
    return response

  return _build


class _FakeHttpTransport:
  """In-memory `HTTPAdapter.send` fake recording every request and hop."""

  def __init__(self, routes: Sequence[tuple[str, _RouteTarget]]) -> None:
    self._routes = list(routes)
    self.requests: list[tuple[str, dict[str, Any], dict[str, Any]]] = []

  def send(
      self,
      request: requests.PreparedRequest,
      **kwargs: Any,
  ) -> requests.Response:
    url = request.url or ""
    self.requests.append((url, dict(request.headers), dict(kwargs)))
    for pattern, target in self._routes:
      if pattern in url:
        if isinstance(target, BaseException):
          raise target
        response = target()
        response.request = request
        response.url = url
        return response
    raise AssertionError(f"Unexpected request URL: {url}")


class TestGitLabArtifactStore(gitlab_helpers.IsolatedEnvironTestCase):
  """Behavioral tests for GitLab pipeline job SARIF hydration and security."""

  def setUp(self) -> None:
    super().setUp()
    os.environ.pop("REQUESTS_CA_BUNDLE", None)
    os.environ.pop("CURL_CA_BUNDLE", None)

  def _base_env(self, **overrides: str) -> dict[str, str]:
    env = {
        "CI_API_V4_URL": "https://gitlab.example.com/api/v4",
        "CI_PROJECT_ID": "4242",
        "CI_PIPELINE_ID": "9901",
        "CODEMENDER_GITLAB_TOKEN": gitlab_helpers.SAMPLE_GITLAB_TOKEN,
        "CI_JOB_TOKEN": gitlab_helpers.SAMPLE_JOB_TOKEN,
    }
    env.update(overrides)
    return env

  @contextlib.contextmanager
  def _patched_store(
      self,
      routes: Sequence[tuple[str, _RouteTarget]],
      *,
      env_overrides: Mapping[str, str] | None = None,
      default_scan_job: bool = True,
  ) -> Iterator[tuple[GitLabArtifactStore, _FakeHttpTransport]]:
    all_routes = list(routes)
    if default_scan_job and not any(
        "/pipelines/" in pattern for pattern, _ in all_routes
    ):
      all_routes.insert(
          0,
          (
              "/pipelines/",
              _response_factory(
                  json_payload=[{"id": 9, "name": "codemender-scan"}]
              ),
          ),
      )
    transport = _FakeHttpTransport(all_routes)
    env = self._base_env(**(env_overrides or {}))
    with mock.patch.object(HTTPAdapter, "send", side_effect=transport.send):
      yield GitLabArtifactStore(env=env), transport

  def test_happy_path_selects_latest_scan_job_caches_batch_and_separates_headers(
      self,
  ) -> None:
    two_findings_bytes = json.dumps(
        helpers.make_sarif([
            {"finding_id": "fp-alpha", "path": "a.py", "line": 3},
            {"finding_id": "fp-beta", "path": "b.py", "line": 7},
        ])
    ).encode("utf-8")
    routes = [
        (
            "/pipelines/9901/jobs?per_page=100",
            _response_factory(
                json_payload=[
                    {"id": 100, "name": "lint", "status": "success"},
                    {
                        "id": 101,
                        "name": "codemender-scan",
                        "status": "success",
                    },
                ],
                headers={
                    "Link": (
                        "<https://gitlab.example.com/api/v4/projects/4242/"
                        'pipelines/9901/jobs?page=2>; rel="next"'
                    )
                },
            ),
        ),
        (
            "/pipelines/9901/jobs?page=2",
            _response_factory(
                json_payload=[
                    {
                        "id": 205,
                        "name": "codemender-scan",
                        "status": "failed",
                    },
                    {"id": 206, "name": "other-job", "status": "success"},
                ]
            ),
        ),
        (
            "/jobs/205/artifacts/report.sarif",
            _response_factory(body_bytes=two_findings_bytes),
        ),
    ]
    with self._patched_store(
        routes,
        env_overrides={"CI_SERVER_TLS_CA_FILE": "/etc/ssl/gitlab-ca.pem"},
        default_scan_job=False,
    ) as (store, transport):
      alpha_sarif = store.get_finding_sarif("fp-alpha", change_id="19")
      beta_sarif = store.get_finding_sarif("fp-beta", change_id="19")
      missing_sarif = store.get_finding_sarif("fp-unknown")

    self.assertIsNotNone(alpha_sarif)
    self.assertIsNotNone(beta_sarif)
    self.assertIsNone(missing_sarif)
    assert alpha_sarif is not None and beta_sarif is not None
    self.assertEqual(
        [
            finding.finding_id
            for finding in SarifDocument.from_dict(alpha_sarif).to_findings()
        ],
        ["fp-alpha"],
    )
    self.assertEqual(
        [
            finding.finding_id
            for finding in SarifDocument.from_dict(beta_sarif).to_findings()
        ],
        ["fp-beta"],
    )
    self.assertEqual(len(transport.requests), 3)
    _, jobs_headers, jobs_kwargs = transport.requests[0]
    _, artifact_headers, artifact_kwargs = transport.requests[2]
    self.assertEqual(
        jobs_headers.get("PRIVATE-TOKEN"),
        gitlab_helpers.SAMPLE_GITLAB_TOKEN,
    )
    self.assertEqual(
        artifact_headers.get("JOB-TOKEN"),
        gitlab_helpers.SAMPLE_JOB_TOKEN,
    )
    self.assertNotIn("PRIVATE-TOKEN", artifact_headers)
    self.assertEqual(jobs_kwargs.get("verify"), "/etc/ssl/gitlab-ca.pem")
    self.assertEqual(artifact_kwargs.get("verify"), "/etc/ssl/gitlab-ca.pem")

  def test_redirects_preserve_same_origin_strip_cross_origin_and_limit_hops(
      self,
  ) -> None:
    sarif_bytes = json.dumps(
        helpers.single_finding_sarif("fp-1", "app.py")
    ).encode("utf-8")

    with self._patched_store([
        (
            "/jobs/9/artifacts/report.sarif",
            _response_factory(
                status_code=302,
                headers={"Location": "/api/v4/redirect-same"},
            ),
        ),
        (
            "/api/v4/redirect-same",
            _response_factory(
                status_code=302,
                headers={
                    "Location": (
                        "https://storage.googleapis.com/bucket/"
                        "report.sarif?sig=1"
                    )
                },
            ),
        ),
        (
            "https://storage.googleapis.com/",
            _response_factory(body_bytes=sarif_bytes),
        ),
    ]) as (cross_store, cross_transport):
      self.assertIsNotNone(cross_store.get_finding_sarif("fp-1"))

    self.assertEqual(len(cross_transport.requests), 4)
    _, same_origin_headers, _ = cross_transport.requests[2]
    _, cross_origin_headers, _ = cross_transport.requests[3]
    self.assertEqual(
        same_origin_headers.get("JOB-TOKEN"),
        gitlab_helpers.SAMPLE_JOB_TOKEN,
    )
    self.assertNotIn("JOB-TOKEN", cross_origin_headers)
    self.assertNotIn("PRIVATE-TOKEN", cross_origin_headers)

    # An off-origin redirect bouncing back to GitLab never regains JOB-TOKEN.
    with self._patched_store([
        (
            "/jobs/9/artifacts/report.sarif",
            _response_factory(
                status_code=302,
                headers={"Location": "https://storage.googleapis.com/hop1"},
            ),
        ),
        (
            "https://storage.googleapis.com/hop1",
            _response_factory(
                status_code=302,
                headers={"Location": "https://gitlab.example.com/api/v4/bounce"},
            ),
        ),
        ("/api/v4/bounce", _response_factory(body_bytes=sarif_bytes)),
    ]) as (bounce_store, bounce_transport):
      self.assertIsNotNone(bounce_store.get_finding_sarif("fp-1"))

    _, bounce_headers, _ = bounce_transport.requests[3]
    self.assertNotIn("JOB-TOKEN", bounce_headers)

    # HTTPS-to-HTTP redirect on the same host also strips JOB-TOKEN.
    with self._patched_store([
        (
            "/jobs/9/artifacts/report.sarif",
            _response_factory(
                status_code=302,
                headers={
                    "Location": "http://gitlab.example.com/api/v4/downgraded"
                },
            ),
        ),
        ("/api/v4/downgraded", _response_factory(body_bytes=sarif_bytes)),
    ]) as (downgrade_store, downgrade_transport):
      self.assertIsNotNone(downgrade_store.get_finding_sarif("fp-1"))

    _, downgraded_headers, _ = downgrade_transport.requests[2]
    self.assertNotIn("JOB-TOKEN", downgraded_headers)

    # Redirect loops stop via requests.TooManyRedirects and scrub secrets.
    loop_response = _response_factory(
        status_code=302,
        headers={
            "Location": (
                f"https://gitlab.example.com/api/v4/hop"
                f"?token={gitlab_helpers.SAMPLE_JOB_TOKEN}"
            )
        },
    )
    with (
        self._patched_store([
            ("/jobs/9/artifacts/report.sarif", loop_response),
            ("/api/v4/hop", loop_response),
        ]) as (loop_store, _),
        self.assertRaises(ArtifactStoreError) as loop_error,
    ):
      loop_store.get_finding_sarif("fp-1")
    self.assertNotIn(
        gitlab_helpers.SAMPLE_JOB_TOKEN, str(loop_error.exception)
    )

  def test_missing_env_and_graceful_none_fallbacks_cache_single_load(
      self,
  ) -> None:
    for missing_key in (
        "CI_PROJECT_ID",
        "CI_PIPELINE_ID",
        "CODEMENDER_GITLAB_TOKEN",
        "CI_JOB_TOKEN",
    ):
      with self.subTest(missing_key=missing_key):
        env = self._base_env()
        del env[missing_key]
        transport = _FakeHttpTransport([])
        with mock.patch.object(HTTPAdapter, "send", side_effect=transport.send):
          store = GitLabArtifactStore(env=env)
          with self.assertLogs(
              "codemender-gitlab-artifactstore", level="WARNING"
          ) as logged:
            self.assertIsNone(store.get_finding_sarif("fp-1"))
          self.assertIn(missing_key, "\n".join(logged.output))
          self.assertIsNone(store.get_finding_sarif("fp-2"))
        self.assertEqual(len(transport.requests), 0)

    fallback_routes: list[tuple[str, list[tuple[str, _RouteTarget]]]] = [
        (
            "no_scan_job",
            [(
                "/pipelines/",
                _response_factory(json_payload=[{"id": 10, "name": "build"}]),
            )],
        ),
        (
            "non_integer_job_id",
            [(
                "/pipelines/",
                _response_factory(
                    json_payload=[{"id": "bad", "name": "codemender-scan"}]
                ),
            )],
        ),
        ("jobs_403", [("/pipelines/", _response_factory(status_code=403))]),
        ("jobs_404", [("/pipelines/", _response_factory(status_code=404))]),
        ("artifact_403", [("/artifacts/", _response_factory(status_code=403))]),
        ("artifact_404", [("/artifacts/", _response_factory(status_code=404))]),
        ("artifact_410", [("/artifacts/", _response_factory(status_code=410))]),
        ("empty_artifact", [("/artifacts/", _response_factory(body_bytes=b""))]),
        (
            "non_utf8_bytes",
            [("/artifacts/", _response_factory(body_bytes=b"\xff\xfe"))],
        ),
        ("corrupt_json", [("/artifacts/", _response_factory(body_bytes=b"{bad"))]),
        (
            "invalid_sarif_schema",
            [(
                "/artifacts/",
                _response_factory(json_payload={"version": "2.1.0"}),
            )],
        ),
    ]
    for label, routes in fallback_routes:
      with (
          self.subTest(case=label),
          self._patched_store(routes) as (store, transport),
      ):
        self.assertIsNone(store.get_finding_sarif("fp-1"))
        calls_after_first = len(transport.requests)
        self.assertIsNone(store.get_finding_sarif("fp-2"))
        self.assertEqual(len(transport.requests), calls_after_first)

    oversized_bytes = b"x" * (20 * 1024 * 1024 + 1)
    with (
        self._patched_store(
            [("/artifacts/", _response_factory(body_bytes=oversized_bytes))]
        ) as (oversized_store, _),
        self.assertLogs(
            "codemender-gitlab-artifactstore", level="WARNING"
        ) as logs,
    ):
      self.assertIsNone(oversized_store.get_finding_sarif("fp-1"))
    self.assertTrue(any("larger than" in line for line in logs.output))

  def test_error_mapping_and_secret_scrubbing(self) -> None:
    jobs_error_cases: tuple[
        tuple[str, _RouteTarget, type[Exception], bool], ...
    ] = (
        (
            "jobs_401",
            _response_factory(
                status_code=401,
                body_bytes=(
                    f"Unauthorized {gitlab_helpers.SAMPLE_GITLAB_TOKEN}".encode()
                ),
            ),
            ArtifactStoreAuthError,
            True,
        ),
        (
            "jobs_429",
            _response_factory(status_code=429, body_bytes=b"Jobs rate limited"),
            ArtifactStoreRateLimitError,
            False,
        ),
        (
            "jobs_500",
            _response_factory(
                status_code=500,
                body_bytes=(
                    f"Server error {gitlab_helpers.SAMPLE_GITLAB_TOKEN}".encode()
                ),
            ),
            ArtifactStoreError,
            True,
        ),
    )
    for label, target, expected_error, checks_scrub in jobs_error_cases:
      with (
          self.subTest(jobs_error=label),
          self._patched_store(
              [("/pipelines/", target)], default_scan_job=False
          ) as (store, _),
          self.assertRaises(expected_error) as error_context,
      ):
        store.get_finding_sarif("fp-1")
      if checks_scrub:
          self.assertNotIn(
              gitlab_helpers.SAMPLE_GITLAB_TOKEN, str(error_context.exception)
          )
          self.assertIn("[REDACTED]", str(error_context.exception))

    artifact_error_cases: tuple[
        tuple[str, _RouteTarget, type[Exception], bool], ...
    ] = (
        (
            "artifact_401",
            _response_factory(
                status_code=401,
                body_bytes=f"Denied {gitlab_helpers.SAMPLE_JOB_TOKEN}".encode(),
            ),
            ArtifactStoreAuthError,
            True,
        ),
        (
            "artifact_429",
            _response_factory(status_code=429, body_bytes=b"Too Many"),
            ArtifactStoreRateLimitError,
            False,
        ),
        (
            "artifact_403_header_limit",
            _response_factory(
                status_code=403,
                headers={"RateLimit-Remaining": "0"},
                body_bytes=b"Quota exhausted",
            ),
            ArtifactStoreRateLimitError,
            False,
        ),
        (
            "artifact_403_abuse_body",
            _response_factory(
                status_code=403,
                body_bytes=b"Abuse detection triggered",
            ),
            ArtifactStoreRateLimitError,
            False,
        ),
        (
            "artifact_500",
            _response_factory(
                status_code=500,
                body_bytes=(
                    f"Server error {gitlab_helpers.SAMPLE_JOB_TOKEN}".encode()
                ),
            ),
            ArtifactStoreError,
            True,
        ),
        (
            "artifact_network_error",
            requests.ConnectionError(
                f"download failed with {gitlab_helpers.SAMPLE_JOB_TOKEN}"
            ),
            ArtifactStoreError,
            True,
        ),
    )
    for label, target, expected_error, checks_scrub in artifact_error_cases:
      with (
          self.subTest(artifact_error=label),
          self._patched_store([("/artifacts/", target)]) as (
              store,
              transport,
          ),
      ):
        with self.assertRaises(expected_error) as error_context:
          store.get_finding_sarif("fp-1")
        if checks_scrub:
          self.assertNotIn(
              gitlab_helpers.SAMPLE_JOB_TOKEN, str(error_context.exception)
          )
          self.assertIn("[REDACTED]", str(error_context.exception))
        if label == "artifact_network_error":
          self.assertIn("CI_API_V4_URL", str(error_context.exception))
          self.assertIn("CI_SERVER_TLS_CA_FILE", str(error_context.exception))
        calls_after_failure = len(transport.requests)
        self.assertIsNone(store.get_finding_sarif("fp-2"))
        self.assertEqual(len(transport.requests), calls_after_failure)

    with (
        self._patched_store([(
            "/artifacts/",
            requests.ConnectionError(
                "HTTPSConnectionPool(host='storage.googleapis.com', port=443): "
                "Max retries exceeded with url: /bucket/report.sarif"
                "?X-Goog-Signature=TOPSECRET_SIG_98765&X-Goog-Expires=600 "
                "(Caused by SSLError('cert failed'))"
            ),
        )]) as (presigned_store, _),
        self.assertRaises(ArtifactStoreError) as presigned_error,
    ):
      presigned_store.get_finding_sarif("fp-1")
    self.assertNotIn("TOPSECRET_SIG_98765", str(presigned_error.exception))
    self.assertNotIn("X-Goog-Signature", str(presigned_error.exception))
    self.assertIn("?[REDACTED]", str(presigned_error.exception))


if __name__ == "__main__":
  unittest.main()
