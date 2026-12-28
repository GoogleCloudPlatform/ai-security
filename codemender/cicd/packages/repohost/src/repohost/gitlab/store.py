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
# Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0013

"""GitLab CI job artifact implementation of `ArtifactStore`."""

from collections.abc import Mapping
import contextlib
import logging
import os
import re
from typing import Any
import urllib.parse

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

# Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0013
logger = logging.getLogger(__name__)

_DEFAULT_SCAN_JOB_NAME = "codemender-scan"
_REQUEST_TIMEOUT_SECONDS = 30
_MAX_SARIF_BYTES = 20 * 1024 * 1024
_DOWNLOAD_CHUNK_BYTES = 65536
_MAX_REDIRECTS = 10
_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
_JOB_LIST_MISSING_STATUSES = frozenset({403, 404})
_ARTIFACT_MISSING_STATUSES = frozenset({403, 404, 410})
# Strip query strings (such as GCS/S3/Azure presigned URL signatures) from
# error and exception strings before they are logged to CI job output.
_URL_QUERY_RE = re.compile(r"\?[^\s'\")>]+")


def _scrub_url_queries(text: str) -> str:
  """Redacts URL query strings such as presigned object-storage signatures."""
  return _URL_QUERY_RE.sub("?[REDACTED]", text)


def _translate_or_ignore_missing(
    error: RepoHostError,
    *,
    missing_statuses: frozenset[int],
) -> None:
  """Raises the matching `ArtifactStoreError` or returns for missing statuses."""
  # Check rate limits before missing_statuses because HTTP 403 can be either.
  safe_message = _scrub_url_queries(str(error))
  if isinstance(error, RepoHostRateLimitError):
    raise ArtifactStoreRateLimitError(safe_message) from error
  if error.status_code in missing_statuses:
    return
  if isinstance(error, RepoHostAuthError):
    raise ArtifactStoreAuthError(safe_message) from error
  raise ArtifactStoreError(safe_message) from error


def _resolve_redirect_url(
    response: requests.Response,
    current_url: str,
    *,
    safe_context: str,
) -> str:
  """Extracts and validates an HTTP(S) redirect target from `response`."""
  location = str(response.headers.get("Location") or "").strip()
  if not location:
    raise ArtifactStoreError(
        f"GitLab returned redirect {response.status_code} without"
        f" Location header for {safe_context}."
    )
  next_url = urllib.parse.urljoin(current_url, location)
  scheme = urllib.parse.urlsplit(next_url).scheme.lower()
  if scheme not in ("http", "https"):
    raise ArtifactStoreError(
        f"Refusing unsupported redirect scheme {scheme!r} for"
        f" {safe_context}."
    )
  return next_url


def _read_bounded_response(
    response: requests.Response,
    max_bytes: int,
) -> bytes | None:
  """Streams `response` up to `max_bytes`, returning `None` if exceeded."""
  buffer = bytearray()
  for chunk in response.iter_content(chunk_size=_DOWNLOAD_CHUNK_BYTES):
    if not chunk:
      continue
    buffer.extend(chunk)
    if len(buffer) > max_bytes:
      logger.warning(
          "Ignoring GitLab report.sarif larger than %d bytes",
          max_bytes,
      )
      return None
  return bytes(buffer)


def _parse_sarif_findings(
    raw_bytes: bytes,
    *,
    job_id: str,
) -> dict[str, dict[str, Any]] | None:
  """Decodes and indexes SARIF findings by ID, or returns `None` on error."""
  try:
    sarif_text = raw_bytes.decode("utf-8")
    sarif_document = SarifDocument.from_json(sarif_text)
  except (UnicodeDecodeError, SarifError, ValueError) as error:
    logger.warning(
        "Ignoring unreadable report.sarif from GitLab job %s: %s",
        job_id,
        error,
    )
    return None

  findings_by_id: dict[str, dict[str, Any]] = {}
  for finding in sarif_document.to_findings():
    if finding.finding_id and finding.document:
      findings_by_id.setdefault(finding.finding_id, finding.document)
  return findings_by_id


class GitLabArtifactStore(ArtifactStore):
  """ArtifactStore backed by GitLab CI pipeline job artifacts.

  Locates the latest usable scan job in the current merge request pipeline and
  downloads its `report.sarif` artifact once per batch to serve single-finding
  SARIF documents during verification.
  """

  def __init__(
      self,
      *,
      gitlab_token: str | None = None,
      env: Mapping[str, str] | None = None,
      session: requests.Session | None = None,
  ) -> None:
    """Initializes `GitLabArtifactStore` from CI environment variables.

    Args:
      gitlab_token: Optional GitLab API token used to list pipeline jobs.
      env: Optional environment mapping; defaults to `os.environ`.
      session: Optional `requests.Session` reused across HTTP requests.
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
    raw_api_url = (source.get("CI_API_V4_URL") or "").strip().rstrip("/")
    self._api_url: str = raw_api_url or GITLAB_API_URL
    self._ca_file: str = source.get("CI_SERVER_TLS_CA_FILE", "").strip()
    self._session: requests.Session | None = session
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
    missing_variables = [
        name
        for name, value in (
            ("CI_PROJECT_ID", self._project_id),
            ("CI_PIPELINE_ID", self._pipeline_id),
            ("CODEMENDER_GITLAB_TOKEN", self._gitlab_token),
            ("CI_JOB_TOKEN", self._job_token),
        )
        if not value
    ]
    if missing_variables:
      logger.warning(
          "Skipping GitLab artifact lookup because %s is unset;"
          " falling back to trusted bot notes.",
          ", ".join(missing_variables),
      )
      return {}

    session_context = (
        contextlib.nullcontext(self._session)
        if self._session is not None
        else requests.Session()
    )
    with session_context as session:
      for job_id in self._find_scan_job_ids(session):
        raw_bytes = self._download_report_sarif(session, job_id)
        if not raw_bytes:
          continue
        findings_by_id = _parse_sarif_findings(raw_bytes, job_id=job_id)
        if findings_by_id is not None:
          return findings_by_id
    return {}

  def _fetch_pipeline_jobs(
      self, session: requests.Session
  ) -> list[dict[str, Any]]:
    """Fetches paginated pipeline jobs, including retried scan jobs."""
    encoded_project = urllib.parse.quote(self._project_id, safe="")
    encoded_pipeline = urllib.parse.quote(self._pipeline_id, safe="")
    jobs_url = (
        f"{self._api_url}/projects/{encoded_project}"
        f"/pipelines/{encoded_pipeline}/jobs?per_page=100&include_retried=true"
    )
    headers = {
        "Accept": "application/json",
        "PRIVATE-TOKEN": self._gitlab_token,
    }
    context = f"pipeline {self._pipeline_id} jobs"
    try:
      return rest.get_pages(
          session,
          jobs_url,
          context,
          api_url=self._api_url,
          headers=headers,
          tokens=self._tokens(),
          host_name="GitLab",
          verify=self._ca_file or None,
      )
    except RepoHostError as error:
      _translate_or_ignore_missing(
          error, missing_statuses=_JOB_LIST_MISSING_STATUSES
      )
      return []

  def _find_scan_job_ids(self, session: requests.Session) -> list[str]:
    """Returns matching `codemender-scan` job IDs ordered newest first."""
    jobs = self._fetch_pipeline_jobs(session)
    if not jobs:
      return []

    scan_job_ids: set[int] = set()
    for job in jobs:
      if job.get("name") != _DEFAULT_SCAN_JOB_NAME:
        continue
      job_id = job.get("id")
      if (
          isinstance(job_id, int)
          and not isinstance(job_id, bool)
          and job_id > 0
      ):
        scan_job_ids.add(job_id)
    return [str(job_id) for job_id in sorted(scan_job_ids, reverse=True)]

  def _download_request_kwargs(
      self, *, is_trusted_origin: bool
  ) -> dict[str, Any]:
    """Builds per-hop request options, stripping secrets and CA off-origin."""
    headers = {"JOB-TOKEN": self._job_token} if is_trusted_origin else {}
    request_kwargs: dict[str, Any] = {
        "headers": headers,
        "timeout": _REQUEST_TIMEOUT_SECONDS,
        "allow_redirects": False,
        "stream": True,
    }
    if not is_trusted_origin:
      # Never forward GitLab's private CA bundle to external object storage.
      request_kwargs["verify"] = True
    elif self._ca_file:
      request_kwargs["verify"] = self._ca_file
    return request_kwargs

  def _raise_or_ignore_artifact_error(
      self, response: requests.Response, *, context: str
  ) -> None:
    """Translates non-2xx responses unless the status marks a missing file."""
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

  def _download_report_sarif(
      self, session: requests.Session, job_id: str
  ) -> bytes | None:
    """Streams `report.sarif`, dropping `JOB-TOKEN` and custom CA off-origin."""
    encoded_project = urllib.parse.quote(self._project_id, safe="")
    encoded_job = urllib.parse.quote(job_id, safe="")
    current_url = (
        f"{self._api_url}/projects/{encoded_project}"
        f"/jobs/{encoded_job}/artifacts/report.sarif"
    )
    context = f"job {job_id} report.sarif artifact"
    safe_context = rest.scrub(context, self._tokens())
    is_trusted_origin = True

    try:
      for _ in range(_MAX_REDIRECTS + 1):
        request_kwargs = self._download_request_kwargs(
            is_trusted_origin=is_trusted_origin
        )
        with session.get(current_url, **request_kwargs) as response:
          if response.status_code in _REDIRECT_STATUSES:
            next_url = _resolve_redirect_url(
                response, current_url, safe_context=safe_context
            )
            is_trusted_origin = is_trusted_origin and rest.same_origin(
                self._api_url, next_url
            )
            current_url = next_url
            continue
          if 200 <= response.status_code < 300:
            return _read_bounded_response(response, _MAX_SARIF_BYTES)
          self._raise_or_ignore_artifact_error(response, context=context)
          return None
    except requests.RequestException as error:
      safe_error = _scrub_url_queries(
          rest.scrub(str(error), self._tokens())
      )
      raise ArtifactStoreError(
          f"Failed to download {safe_context} from GitLab: {safe_error}."
          " Check CI_API_V4_URL, CI_SERVER_TLS_CA_FILE, and proxy settings."
      ) from error

    raise ArtifactStoreError(
        f"Exceeded {_MAX_REDIRECTS} redirects downloading {safe_context}"
        " from GitLab."
    )
