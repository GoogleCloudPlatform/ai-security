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

# Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0009
# Governing: docs/openspec/specs/tech/systems/codemender-runner/spec.md#req-0001

"""Shared HTTP helpers for repository host REST adapters."""

from collections.abc import Mapping, Sequence
import datetime
import re
from typing import Any
import urllib.parse

import requests

from repohost.models import (
    RepoHostAuthError,
    RepoHostError,
    RepoHostRateLimitError,
)

_LINK_NEXT_RESULTS = re.compile(r'<([^>]+)>\s*;\s*rel="next"', re.IGNORECASE)

MAX_PAGINATION_PAGES = 100


def _origin_tuple(url: str) -> tuple[str, str, int]:
  """Extracts normalized (scheme, hostname, effective_port) for a URL."""
  parsed = urllib.parse.urlsplit(url)
  # Reject backslash or userinfo authorities because urllib3/requests
  # normalizes `\` as a path separator, creating a parser differential.
  if "\\" in parsed.netloc or "@" in parsed.netloc:
    return ("", "", -1)
  scheme = (parsed.scheme or "").lower()
  hostname = (parsed.hostname or "").lower()
  try:
    port = parsed.port
  except ValueError:
    port = -1
  if port is None:
    port = 443 if scheme == "https" else (80 if scheme == "http" else -1)
  return (scheme, hostname, port)


def same_origin(first_url: str, second_url: str) -> bool:
  """Returns True when both are HTTP(S) URLs sharing scheme, host, and port."""
  first_scheme, first_host, first_port = _origin_tuple(first_url)
  if first_scheme not in ("http", "https") or not first_host or first_port <= 0:
    return False
  return (first_scheme, first_host, first_port) == _origin_tuple(second_url)


def _extract_next_url(response: requests.Response) -> str | None:
  """Extracts the next page URL from response links or the Link header."""
  next_link = (response.links or {}).get("next")
  if isinstance(next_link, Mapping):
    url = str(next_link.get("url") or "").strip()
    if url:
      return url
  headers = response.headers or {}
  link_header = headers.get("Link") or headers.get("link") or ""
  if link_header:
    match = _LINK_NEXT_RESULTS.search(str(link_header))
    if match:
      return match.group(1).strip()
  return None


def scrub(text: str, tokens: Sequence[str] = ()) -> str:
  """Redacts secret tokens from error strings and response payloads."""
  for secret in tokens:
    if secret:
      text = text.replace(secret, "[REDACTED]")
  return text


def is_rate_limit(response: requests.Response) -> bool:
  """Returns True if the HTTP response indicates API rate limiting."""
  if response.status_code == 429:
    return True
  if response.status_code == 403:
    lower_headers = {
        str(key).lower(): str(value)
        for key, value in (response.headers or {}).items()
    }
    if (
        lower_headers.get("ratelimit-remaining") == "0"
        or lower_headers.get("x-ratelimit-remaining") == "0"
    ):
      return True
    text_lower = (response.text or "").lower()
    if "rate limit" in text_lower or "abuse detection" in text_lower:
      return True
  return False


def check_response(
    response: requests.Response,
    context: str,
    tokens: Sequence[str] = (),
    *,
    host_name: str,
) -> None:
  """Raises a scrubbed RepoHostError subclass for HTTP error responses."""
  safe_text = scrub(response.text or "", tokens)
  safe_context = scrub(context, tokens)
  if is_rate_limit(response):
    raise RepoHostRateLimitError(
        f"{host_name} API rate limit exceeded for {safe_context}: {safe_text}",
        status_code=response.status_code,
    )
  if response.status_code in (401, 403):
    raise RepoHostAuthError(
        f"{host_name} API authentication failed ({response.status_code}) for "
        f"{safe_context}: {safe_text}",
        status_code=response.status_code,
    )
  if response.status_code >= 400:
    raise RepoHostError(
        f"{host_name} API error {response.status_code} for {safe_context}: "
        f"{safe_text}",
        status_code=response.status_code,
    )
  if 300 <= response.status_code < 400:
    raise RepoHostError(
        f"{host_name} API unexpected redirect ({response.status_code}) for "
        f"{safe_context}: {safe_text}",
        status_code=response.status_code,
    )


def parse_utc_timestamp(value: Any) -> datetime.datetime | None:
  """Parses an ISO-8601 string or datetime into a UTC-aware datetime.

  Args:
    value: Raw timestamp value from a repository host API payload.

  Returns:
    A timezone-aware UTC `datetime.datetime`, or `None` if `value` is empty
    or cannot be parsed as ISO-8601.
  """
  if value is None:
    return None
  if isinstance(value, datetime.datetime):
    if value.tzinfo is None:
      return value.replace(tzinfo=datetime.timezone.utc)
    return value.astimezone(datetime.timezone.utc)
  if not isinstance(value, str):
    return None
  raw = value.strip()
  if not raw:
    return None
  if raw.endswith("z"):
    raw = raw[:-1] + "Z"
  try:
    parsed = datetime.datetime.fromisoformat(raw)
  except ValueError:
    return None
  if parsed.tzinfo is None:
    return parsed.replace(tzinfo=datetime.timezone.utc)
  return parsed.astimezone(datetime.timezone.utc)


def parse_json(
    response: requests.Response, context: str, tokens: Sequence[str] = ()
) -> Any:
  """Parses JSON from a response, raising a scrubbed RepoHostError on failure."""
  try:
    return response.json()
  except ValueError as error:
    raise RepoHostError(
        f"Invalid JSON response for {scrub(context, tokens)}: "
        f"{scrub(str(error), tokens)} ({scrub(response.text or '', tokens)})"
    ) from error


def get_pages(
    session: Any,
    url: str,
    context: str,
    *,
    api_url: str,
    headers: Mapping[str, str],
    tokens: Sequence[str] = (),
    host_name: str,
    max_pages: int = MAX_PAGINATION_PAGES,
    verify: str | bool | None = None,
) -> list[dict[str, Any]]:
  """Fetches all pages of a paginated GET endpoint with same-origin checks."""
  results: list[dict[str, Any]] = []
  current_url: str | None = url
  http_session = session if session is not None else requests
  pages_fetched = 0
  request_kwargs: dict[str, Any] = {
      "headers": headers,
      "timeout": 15,
      "allow_redirects": False,
  }
  if verify is not None:
    request_kwargs["verify"] = verify

  while current_url:
    if pages_fetched >= max_pages:
      raise RepoHostError(
          f"{host_name} API pagination exceeded maximum page limit "
          f"({max_pages}) for {scrub(context, tokens)}"
      )
    if not same_origin(api_url, current_url):
      raise RepoHostError(
          "Refusing to follow cross-origin pagination URL for "
          f"{scrub(context, tokens)}: {scrub(current_url, tokens)}"
      )
    try:
      response = http_session.get(current_url, **request_kwargs)
    except requests.RequestException as error:
      raise RepoHostError(
          f"{host_name} API request failed for {scrub(context, tokens)}: "
          f"{scrub(str(error), tokens)}"
      ) from error
    check_response(response, context, tokens, host_name=host_name)
    data = parse_json(response, context, tokens)
    if isinstance(data, list):
      results.extend(item for item in data if isinstance(item, dict))
    pages_fetched += 1
    current_url = _extract_next_url(response)
  return results
