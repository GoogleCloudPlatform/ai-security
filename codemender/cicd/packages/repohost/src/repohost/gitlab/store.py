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

"""GitLab CI job artifact implementation of `ArtifactStore`."""

import logging
import os
import re
import urllib.parse
from collections.abc import Mapping
from typing import Any

import requests

from artifactstore import (
    ArtifactStore,
    ArtifactStoreAuthError,
    ArtifactStoreError,
    ArtifactStoreRateLimitError,
)
from codemender.sarif import SarifDocument, SarifError

from repohost import rest
from repohost.gitlab.repo_host import GITLAB_API_URL
from repohost.models import (
    RepoHostAuthError,
    RepoHostError,
    RepoHostRateLimitError,
)

logger = logging.getLogger("codemender-gitlab-artifactstore")

_DEFAULT_SCAN_JOB_NAME = "codemender-scan"
_REQUEST_TIMEOUT_SECONDS = 30
_MAX_SARIF_BYTES = 20 * 1024 * 1024
_JOB_LIST_MISSING_STATUSES = frozenset({403, 404})
_ARTIFACT_MISSING_STATUSES = frozenset({403, 404, 410})
# Strip query strings (such as GCS/S3/Azure presigned URL signatures) from
# request exception strings before they are logged to CI job output.
_URL_QUERY_RE = re.compile(r"\?[^\s'\")>]+")


class _GitLabArtifactSession(requests.Session):
  """`requests.Session` that drops `JOB-TOKEN` on cross-origin redirects."""

  def rebuild_auth(
      self,
      prepared_request: requests.PreparedRequest,
      response: requests.Response,
  ) -> None:
    """Strips `JOB-TOKEN` alongside standard auth on origin changes."""
    super().rebuild_auth(prepared_request, response)
    old_url = response.request.url
    new_url = prepared_request.url
    if old_url and new_url and self.should_strip_auth(old_url, new_url):
      prepared_request.headers.pop("JOB-TOKEN", None)


def _translate_or_ignore_missing(
    error: RepoHostError,
    *,
    missing_statuses: frozenset[int],
) -> None:
  """Raises the matching `ArtifactStoreError` or returns for missing statuses."""
  # Check rate limits before missing_statuses because HTTP 403 can be either.
  if isinstance(error, RepoHostRateLimitError):
    raise ArtifactStoreRateLimitError(str(error)) from error
  if error.status_code in missing_statuses:
    return
  if isinstance(error, RepoHostAuthError):
    raise ArtifactStoreAuthError(str(error)) from error
  raise ArtifactStoreError(str(error)) from error


class GitLabArtifactStore(ArtifactStore):
  """ArtifactStore backed by GitLab CI pipeline job artifacts.

  Locates the latest scan job in the current merge request pipeline and
  downloads its `report.sarif` artifact once per batch to serve single-finding
  SARIF documents during verification.
  """

  def __init__(
      self,
      *,
      gitlab_token: str | None = None,
      env: Mapping[str, str] | None = None,
  ) -> None:
    """Initializes `GitLabArtifactStore` from CI environment variables.

    Args:
      gitlab_token: Optional GitLab API token used to list pipeline jobs.
      env: Optional environment mapping; defaults to `os.environ`.
    """
    source = os.environ if env is None else env
    self._project_id: str = source.get("CI_PROJECT_ID", "").strip()
    self._pipeline_id: str = source.get("CI_PIPELINE_ID", "").strip()
    self._gitlab_token: str = (
        gitlab_token
        if gitlab_token is not None
        else source.get("CODEMENDER_GITLAB_TOKEN", "")
    ).strip()
    self._job_token: str = source.get("CI_JOB_TOKEN", "").strip()
    raw_api_url = source.get("CI_API_V4_URL") or GITLAB_API_URL
    self._api_url: str = raw_api_url.strip().rstrip("/")
    self._session: requests.Session = _GitLabArtifactSession()
    ca_file = source.get("CI_SERVER_TLS_CA_FILE", "").strip()
    if ca_file:
      self._session.verify = ca_file
    self._loaded: bool = False
    self._findings_cache: dict[str, dict[str, Any]] = {}

  def _tokens(self) -> tuple[str, str]:
    """Returns candidate secret tokens to scrub from error messages."""
    return (self._gitlab_token, self._job_token)

  def get_finding_sarif(
      self,
      finding_id: str,
      *,
      change_id: str | None = None,
  ) -> Mapping[str, Any] | None:
    """Retrieves a single-result SARIF document for `finding_id`.

    Args:
      finding_id: Deterministic finding identifier to extract from the report.
      change_id: Optional merge request identifier (unused for pipeline-scoped
        artifact lookup).

    Returns:
      Single-result SARIF 2.1.0 mapping when available, or `None` when the
      scan job or artifact is missing, expired, denied, or unreadable.

    Raises:
      ArtifactStoreAuthError: If GitLab rejects authentication (HTTP 401).
      ArtifactStoreRateLimitError: If GitLab API rate limit is exceeded.
      ArtifactStoreError: If an unexpected API or network error occurs.
    """
    del change_id
    if not self._loaded:
      # Set before loading so a failed lookup is never retried in the batch.
      self._loaded = True
      self._findings_cache = self._load_batch_findings()
    return self._findings_cache.get(finding_id)

  def _load_batch_findings(self) -> dict[str, dict[str, Any]]:
    """Loads and indexes per-finding SARIF slices from `report.sarif`."""
    missing_vars = [
        name
        for name, value in (
            ("CI_PROJECT_ID", self._project_id),
            ("CI_PIPELINE_ID", self._pipeline_id),
            ("CODEMENDER_GITLAB_TOKEN", self._gitlab_token),
            ("CI_JOB_TOKEN", self._job_token),
        )
        if not value
    ]
    if missing_vars:
      logger.warning(
          "Skipping GitLab artifact lookup because %s is unset;"
          " falling back to trusted bot notes.",
          ", ".join(missing_vars),
      )
      return {}
    job_id = self._find_scan_job_id()
    if not job_id:
      return {}
    raw_bytes = self._download_report_sarif(job_id)
    if not raw_bytes:
      return {}
    try:
      sarif_text = raw_bytes.decode("utf-8")
      sarif_document = SarifDocument.from_json(sarif_text)
    except (UnicodeDecodeError, SarifError, ValueError) as error:
      logger.warning(
          "Ignoring unreadable report.sarif from GitLab job %s: %s",
          job_id,
          error,
      )
      return {}

    findings_by_id: dict[str, dict[str, Any]] = {}
    for finding in sarif_document.to_findings():
      if finding.finding_id and finding.document:
        findings_by_id.setdefault(finding.finding_id, finding.document)
    return findings_by_id

  def _fetch_pipeline_jobs(self) -> list[dict[str, Any]]:
    """Fetches paginated jobs for the configured pipeline."""
    encoded_project = urllib.parse.quote(self._project_id, safe="")
    encoded_pipeline = urllib.parse.quote(self._pipeline_id, safe="")
    jobs_url = (
        f"{self._api_url}/projects/{encoded_project}"
        f"/pipelines/{encoded_pipeline}/jobs?per_page=100"
    )
    headers = {
        "Accept": "application/json",
        "PRIVATE-TOKEN": self._gitlab_token,
    }
    context = f"pipeline {self._pipeline_id} jobs"
    try:
      return rest.get_pages(
          self._session,
          jobs_url,
          context,
          api_url=self._api_url,
          headers=headers,
          tokens=self._tokens(),
          host_name="GitLab",
      )
    except RepoHostError as error:
      _translate_or_ignore_missing(
          error, missing_statuses=_JOB_LIST_MISSING_STATUSES
      )
      return []

  def _find_scan_job_id(self) -> str | None:
    """Finds the latest `codemender-scan` job ID in the active pipeline."""
    jobs = self._fetch_pipeline_jobs()
    if not jobs:
      return None

    scan_job_ids = [
        job["id"]
        for job in jobs
        if job.get("name") == _DEFAULT_SCAN_JOB_NAME
        and isinstance(job.get("id"), int)
    ]
    return str(max(scan_job_ids)) if scan_job_ids else None

  def _download_report_sarif(self, job_id: str) -> bytes | None:
    """Downloads `report.sarif` from `job_id`, dropping `JOB-TOKEN` off-origin."""
    encoded_project = urllib.parse.quote(self._project_id, safe="")
    encoded_job = urllib.parse.quote(job_id, safe="")
    artifact_url = (
        f"{self._api_url}/projects/{encoded_project}"
        f"/jobs/{encoded_job}/artifacts/report.sarif"
    )
    context = f"job {job_id} report.sarif artifact"

    try:
      response = self._session.get(
          artifact_url,
          headers={"JOB-TOKEN": self._job_token},
          timeout=_REQUEST_TIMEOUT_SECONDS,
      )
    except requests.RequestException as error:
      safe_context = rest.scrub(context, self._tokens())
      safe_error = _URL_QUERY_RE.sub(
          "?[REDACTED]", rest.scrub(str(error), self._tokens())
      )
      raise ArtifactStoreError(
          f"Failed to download {safe_context} from GitLab: {safe_error}."
          " Check CI_API_V4_URL, CI_SERVER_TLS_CA_FILE, and proxy settings."
      ) from error

    if not (200 <= response.status_code < 300):
      try:
        rest.check_response(
            response,
            context,
            self._tokens(),
            host_name="GitLab",
        )
      except RepoHostError as error:
        _translate_or_ignore_missing(
            error, missing_statuses=_ARTIFACT_MISSING_STATUSES
        )
        return None

    raw_bytes = response.content
    if len(raw_bytes) > _MAX_SARIF_BYTES:
      logger.warning(
          "Ignoring GitLab report.sarif larger than %d bytes",
          _MAX_SARIF_BYTES,
      )
      return None
    return raw_bytes
