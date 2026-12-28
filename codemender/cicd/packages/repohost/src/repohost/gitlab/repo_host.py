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
# Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0013
# Governing: docs/openspec/specs/tech/components/gitlab/spec.md#req-0006
# Governing: docs/openspec/specs/tech/components/gitlab/spec.md#req-0007
# Governing: docs/openspec/specs/tech/components/gitlab/spec.md#req-0009
# Governing: docs/openspec/specs/tech/systems/codemender-runner/spec.md#req-0001
# Governing: docs/openspec/specs/tech/systems/codemender-runner/spec.md#req-0003
# Governing: docs/openspec/specs/tech/systems/security-and-trust-zones/spec.md#req-0002

"""GitLab repository host implementation for CodeMender."""

from collections.abc import Mapping, Sequence
import dataclasses
import json
import logging
import os
from pathlib import Path
import re
from typing import Any, Self
import urllib.parse

import requests

from codemender.vcs.git import (
    is_protected_config_path,
    normalize_repo_relative_path,
)
from repohost.base import RepoHost
from repohost.formatting import (
    FINDING_TAG_RE,
    STICKY_SUMMARY_MARKER,
    VERIFY_TAG_RE,
    contains_code_fence,
    finding_tag,
    format_patch_comment,
    format_suggestion_block,
    has_verify_command,
    sanitize_markdown_commands_and_mentions,
    terminate_open_fence,
    truncate_markdown_comment,
    truncate_status_description,
)
from repohost.models import (
    ChangeContext,
    Comment,
    InvalidOutputError,
    OUTPUT_KEY_PATTERN,
    RepoHostAuthError,
    RepoHostError,
    SecurityGate,
    SecurityGateState,
    SuggestedEdit,
)
from repohost.rest import (
    check_response,
    get_pages,
    is_rate_limit,
    parse_json,
    parse_utc_timestamp,
    scrub,
)

# Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0013
logger = logging.getLogger(__name__)

GITLAB_API_URL = "https://gitlab.com/api/v4"

DEFAULT_CI_OUTPUT_PATH = ".codemender-cache/ci-outputs.json"

MAX_GITLAB_NOTE_CHARACTERS = 1_000_000
MAX_GITLAB_SUGGESTION_LINES_ABOVE = 100

_GITLAB_TRUNCATION_NOTICE = (
    "\n\n---\n"
    "*⚠️ This comment was truncated because it exceeded GitLab's 1,000,000"
    " character limit. See the pipeline job artifacts for the full output.*"
)

_SHA_RE = re.compile(r"^[0-9a-fA-F]{40,64}\Z")
_DISCUSSION_ID_RE = re.compile(r"^[0-9a-fA-F]{40}\Z")
_NOTE_ID_RE = re.compile(r"^[1-9][0-9]*\Z")
_AWARD_EMOJI_NAME_RE = re.compile(r"^[a-zA-Z0-9_+-]+\Z")
_DIFF_HUNK_HEADER_RE = re.compile(r"^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@")
_GITLAB_BOT_USERNAME_RE = re.compile(
    r"^(?:project|group)_[0-9]+_bot.*\Z",
    re.IGNORECASE,
)
_COMPLETED_VERIFY_STATUSES = frozenset({"VERIFIED", "DISMISSED", "OPEN"})

_SECURITY_GATE_STATE_TO_GITLAB: Mapping[SecurityGateState, str] = {
    SecurityGateState.PENDING: "pending",
    SecurityGateState.SUCCESS: "success",
    SecurityGateState.FAILURE: "failed",
    SecurityGateState.ERROR: "failed",
}

_REACTION_TO_GITLAB_AWARD: Mapping[str, str] = {
    "+1": "thumbsup",
    "-1": "thumbsdown",
    "laugh": "smile",
    "confused": "thinking",
    "heart": "heart",
    "hooray": "tada",
    "rocket": "rocket",
    "eyes": "eyes",
}

sanitize_gitlab_markdown = sanitize_markdown_commands_and_mentions


@dataclasses.dataclass(frozen=True)
class _GitLabDiffFile:
  """GitLab MR diff entry for building inline discussion `position` payloads.

  Stores GitLab's raw `old_path`/`new_path` (required for renamed files) and
  maps each anchorable `new_line` to its `old_line` (for unchanged context
  lines) or `None` (for added lines).
  """

  old_path: str
  new_path: str
  new_to_old_line: Mapping[int, int | None]


@dataclasses.dataclass(frozen=True)
class _GitLabDiffPositionIndex:
  """Cached GitLab MR diff lookup table for building inline `position` dicts.

  Lazily loaded from GitLab's live MR `diff_refs` (`base_sha`, `start_sha`,
  `head_sha`) and `/diffs` endpoint for one scanned head commit.
  """

  base_sha: str
  start_sha: str
  head_sha: str
  files_by_new_path: Mapping[str, _GitLabDiffFile]

  @classmethod
  def from_api(
      cls,
      base_sha: str,
      start_sha: str,
      head_sha: str,
      raw_diffs: Sequence[Mapping[str, Any]],
  ) -> Self:
    """Indexes anchorable file diffs from GitLab's `/diffs` API response."""
    files_by_new_path: dict[str, _GitLabDiffFile] = {}
    for entry in raw_diffs:
      if entry.get("deleted_file") or entry.get("too_large"):
        continue

      old_path = entry.get("old_path")
      new_path = entry.get("new_path")
      raw_diff = entry.get("diff")
      if (
          not isinstance(old_path, str)
          or not isinstance(new_path, str)
          or not isinstance(raw_diff, str)
      ):
        continue

      lookup_key = normalize_repo_relative_path(new_path)
      if not lookup_key:
        continue

      new_to_old_line = _parse_diff_line_map(raw_diff)
      if not new_to_old_line:
        continue

      # Preserve GitLab's raw paths for position payloads while indexing by
      # normalized path so lookups match paths from Workflow.
      files_by_new_path[lookup_key] = _GitLabDiffFile(
          old_path=old_path,
          new_path=new_path,
          new_to_old_line=new_to_old_line,
      )
    return cls(base_sha, start_sha, head_sha, files_by_new_path)

  def build_position(
      self, normalized_path: str, anchor_line: int
  ) -> dict[str, Any] | None:
    """Builds a GitLab text diff `position` dict, or `None` if unanchorable."""
    file_diff = self.files_by_new_path.get(normalized_path)
    if file_diff is None or anchor_line not in file_diff.new_to_old_line:
      return None
    position: dict[str, Any] = {
        "position_type": "text",
        "base_sha": self.base_sha,
        "start_sha": self.start_sha,
        "head_sha": self.head_sha,
        "old_path": file_diff.old_path,
        "new_path": file_diff.new_path,
        "new_line": anchor_line,
    }
    # GitLab requires both old_line and new_line on unchanged context lines,
    # while added lines must send only new_line without old_line.
    if (old_line := file_diff.new_to_old_line[anchor_line]) is not None:
      position["old_line"] = old_line
    return position


def is_fork_from_env(env: Mapping[str, str]) -> bool | None:
  """Returns whether GitLab CI environment variables indicate a fork MR."""
  # Fork MR jobs often run in the fork project itself, where CI_PROJECT_ID
  # equals CI_MERGE_REQUEST_SOURCE_PROJECT_ID rather than the upstream repo.
  # Use CI_MERGE_REQUEST_PROJECT_ID as the target repo (falling back to
  # CI_PROJECT_ID when unset) and flag cross-project jobs as forks too.
  source_project_id = env.get("CI_MERGE_REQUEST_SOURCE_PROJECT_ID", "").strip()
  merge_request_project_id = env.get("CI_MERGE_REQUEST_PROJECT_ID", "").strip()
  ci_project_id = env.get("CI_PROJECT_ID", "").strip()
  target_project_id = merge_request_project_id or ci_project_id

  if not source_project_id or not target_project_id:
    return None

  return source_project_id != target_project_id or (
      bool(merge_request_project_id)
      and bool(ci_project_id)
      and merge_request_project_id != ci_project_id
  )


def _extract_gitlab_id(payload: Any) -> int | None:
  """Returns the positive integer `id` field from a GitLab JSON mapping.

  In Python `bool` is a subclass of `int`, so `isinstance(True, int)` is True;
  explicitly reject booleans when validating numeric IDs from JSON responses.
  """
  if not isinstance(payload, Mapping):
    return None
  raw_id = payload.get("id")
  if isinstance(raw_id, int) and not isinstance(raw_id, bool) and raw_id > 0:
    return raw_id
  return None


def _discussion_notes(discussion: Any) -> Sequence[Any]:
  """Returns the notes sequence from a GitLab discussion mapping, or ()."""
  if not isinstance(discussion, Mapping):
    return ()
  notes = discussion.get("notes")
  if not isinstance(notes, Sequence) or isinstance(notes, (str, bytes)):
    return ()
  return notes


def _parse_discussion_root_note(
    discussion_data: Any, merge_request_iid: str
) -> tuple[str, str, Mapping[str, Any]]:
  """Extracts `(discussion_id, note_id, root_note)` from a discussion JSON."""
  is_mapping = isinstance(discussion_data, Mapping)
  raw_id = discussion_data.get("id") if is_mapping else None
  discussion_id = raw_id.strip() if isinstance(raw_id, str) else ""
  notes = _discussion_notes(discussion_data)
  root_note = notes[0] if notes and isinstance(notes[0], Mapping) else None
  note_id = _extract_gitlab_id(root_note)
  if (
      not _DISCUSSION_ID_RE.match(discussion_id)
      or root_note is None
      or note_id is None
  ):
    raise RepoHostError(
        f"Unexpected GitLab discussion API response for !{merge_request_iid}: "
        "expected a 40-char hex discussion 'id' and positive integer root "
        "note 'id'; verify CI_API_V4_URL, proxy settings, or GitLab API v4 "
        "compatibility."
    )
  return discussion_id, str(note_id), root_note


def _is_diff_note(note: Mapping[str, Any]) -> bool:
  """Returns True if `note` is an inline merge request diff note."""
  return note.get("type") == "DiffNote" or isinstance(
      note.get("position"), Mapping
  )


def _is_diff_note_outdated(
    note: Mapping[str, Any], current_head_sha: str
) -> bool:
  """Returns True if `note` is a diff note whose head SHA does not match."""
  if not _is_diff_note(note):
    return False
  position = note.get("position")
  pos_head = (
      str(position.get("head_sha") or "").strip()
      if isinstance(position, Mapping)
      else ""
  )
  return not (current_head_sha and pos_head == current_head_sha)


def _parse_note_id(raw_comment_id: str) -> str:
  """Validates that `raw_comment_id` is a positive ASCII integer note ID."""
  cleaned = str(raw_comment_id or "").strip()
  if not _NOTE_ID_RE.match(cleaned):
    raise RepoHostError(f"Invalid GitLab comment_id: {raw_comment_id!r}")
  return cleaned


def _is_bot_author(author: Mapping[str, Any]) -> bool:
  """Returns True if a note author appears to be an external bot account."""
  if author.get("bot") is True:
    return True
  username = str(author.get("username") or "").strip()
  return bool(username and _GITLAB_BOT_USERNAME_RE.match(username))


def _parse_bot_verify_reply_state(
    reply_body: str, finding_id: str
) -> str | None:
  """Returns `'done'`, `'failed'`, or `None` for a bot reply on `finding_id`."""
  tag_match = VERIFY_TAG_RE.match(reply_body.lstrip())
  if tag_match is None or tag_match.group(2) != finding_id:
    return None
  state = tag_match.group(1)
  if state == "done":
    tag_status = (tag_match.group(3) or "").strip().upper()
    return "done" if tag_status in _COMPLETED_VERIFY_STATUSES else None
  if state == "failed":
    return "failed"
  return None


def _classify_verify_replies(
    notes: Sequence[Any],
    *,
    finding_id: str,
    current_user_id: int,
) -> tuple[bool, bool]:
  """Scans thread replies for a completed verdict or pending verify request.

  Returns:
    `(is_completed, has_verify_request)` where `is_completed` is True if the
    bot already posted a terminal verdict, and `has_verify_request` is True if
    a non-bot `@codemender verify` reply appears after any bot `failed` reply.
  """
  has_verify_request = False
  for reply_note in notes[1:]:
    if not isinstance(reply_note, Mapping) or reply_note.get("system"):
      continue
    author = reply_note.get("author")
    author_mapping = author if isinstance(author, Mapping) else {}
    author_id = _extract_gitlab_id(author_mapping)
    reply_body = str(reply_note.get("body") or "")

    if author_id == current_user_id:
      reply_state = _parse_bot_verify_reply_state(reply_body, finding_id)
      if reply_state == "done":
        return True, False
      if reply_state == "failed":
        has_verify_request = False
      continue

    if author_id is None or _is_bot_author(author_mapping):
      continue

    if not has_verify_request and has_verify_command(reply_body):
      has_verify_request = True

  return False, has_verify_request


def _parse_diff_line_map(diff_text: str) -> dict[int, int | None]:
  """Maps visible new-file lines in a unified diff to old lines (or None)."""
  line_map: dict[int, int | None] = {}
  old_line: int | None = None
  new_line: int | None = None
  for raw_line in diff_text.split("\n"):
    hunk_match = _DIFF_HUNK_HEADER_RE.match(raw_line)
    if hunk_match:
      old_line = int(hunk_match.group(1))
      new_line = int(hunk_match.group(2))
      continue
    if old_line is None or new_line is None or raw_line.startswith("\\"):
      continue
    if raw_line.startswith("+"):
      line_map[new_line] = None
      new_line += 1
    elif raw_line.startswith("-"):
      old_line += 1
    elif raw_line.startswith(" "):
      line_map[new_line] = old_line
      old_line += 1
      new_line += 1
  return line_map


def truncate_gitlab_note(
    markdown_text: str,
    maximum_characters: int = MAX_GITLAB_NOTE_CHARACTERS,
) -> str:
  """Truncates a GitLab note on a line boundary and closes open blocks.

  Preserves the leading `STICKY_SUMMARY_MARKER` line so future runs can still
  find and update the truncated note, closes any open code fences or `<details>`
  blocks, and appends `_GITLAB_TRUNCATION_NOTICE` within `maximum_characters`.
  """
  return truncate_markdown_comment(
      markdown_text,
      maximum_characters=maximum_characters,
      truncation_notice=_GITLAB_TRUNCATION_NOTICE,
      close_details=True,
  )


class GitLabRepoHost(RepoHost):
  """GitLab repository hosting platform adapter for CodeMender.

  Runs on the outer GitLab Runner job container where CI variables and
  optional Reporter-scoped project/group access tokens reside. Implements
  merge request context discovery, commit status reporting with Reporter-token
  graceful degradation, sticky merge request summary notes, and CI output
  artifact emission.
  """

  def __init__(
      self,
      *,
      token: str | None = None,
      project_id: str | None = None,
      mr_iid: int | str | None = None,
      head_sha: str | None = None,
      base_sha: str | None = None,
      env: Mapping[str, str] | None = None,
      api_url: str | None = None,
      session: requests.Session | None = None,
      output_path: str | None = None,
  ) -> None:
    self._env: dict[str, str] = (
        dict(os.environ) if env is None else dict(env)
    )
    raw_api_url = (
        api_url or self._env.get("CI_API_V4_URL") or GITLAB_API_URL
    ).strip()
    self._api_url: str = raw_api_url.rstrip("/") or GITLAB_API_URL
    self._token: str = (
        token
        if token is not None
        else self._env.get("CODEMENDER_GITLAB_TOKEN", "")
    ).strip()
    self._project_id: str | None = (
        str(project_id).strip()
        if project_id is not None and str(project_id).strip()
        else None
    )
    self._mr_iid: str | None = (
        str(mr_iid).strip()
        if mr_iid is not None and str(mr_iid).strip()
        else None
    )
    self._head_sha: str | None = (
        head_sha.strip() if head_sha is not None and head_sha.strip() else None
    )
    self._base_sha: str | None = (
        base_sha.strip() if base_sha is not None and base_sha.strip() else None
    )
    self._output_path: str | None = (
        output_path.strip()
        if output_path is not None and output_path.strip()
        else None
    )
    self._session: requests.Session = (
        session if session is not None else requests.Session()
    )
    # Support self-hosted GitLab instances with custom/internal TLS roots.
    ca_file = self._env.get("CI_SERVER_TLS_CA_FILE", "").strip()
    if ca_file:
      self._session.verify = ca_file
    self._cached_context: ChangeContext | None = None
    self._current_user_id: int | None = None
    self._note_to_discussion: dict[str, str] = {}
    self._cached_position_index: _GitLabDiffPositionIndex | None = None
    self._cached_position_index_key: tuple[str, str, str] | None = None

  def _require_token(self, operation: str) -> None:
    """Raises RepoHostAuthError if CODEMENDER_GITLAB_TOKEN is missing."""
    if not self._token:
      raise RepoHostAuthError(
          "GitLab API token (CODEMENDER_GITLAB_TOKEN) is required for "
          f"{operation}"
      )

  def _headers(self) -> dict[str, str]:
    """Builds GitLab REST request headers, preferring PRIVATE-TOKEN over JOB-TOKEN."""
    headers = {"Accept": "application/json"}
    if self._token:
      headers["PRIVATE-TOKEN"] = self._token
    else:
      # Automatic CI_JOB_TOKEN can read MR metadata when no PAT/project token
      # is configured, though it cannot post MR notes or commit statuses.
      job_token = self._env.get("CI_JOB_TOKEN", "").strip()
      if job_token:
        headers["JOB-TOKEN"] = job_token
    return headers

  def _tokens(self) -> tuple[str, str]:
    """Returns candidate secret tokens to redact from error messages."""
    return (self._token, self._env.get("CI_JOB_TOKEN", "").strip())

  def _request(
      self,
      method: str,
      url: str,
      context: str,
      *,
      error_prefix: str | None = None,
      json_payload: Mapping[str, Any] | None = None,
      timeout: int = 20,
  ) -> requests.Response:
    method_upper = method.upper()
    try:
      if method_upper == "GET":
        return self._session.get(
            url,
            headers=self._headers(),
            timeout=timeout,
            allow_redirects=False,
        )
      if method_upper == "POST":
        return self._session.post(
            url,
            headers=self._headers(),
            json=json_payload,
            timeout=timeout,
            allow_redirects=False,
        )
      if method_upper == "PUT":
        return self._session.put(
            url,
            headers=self._headers(),
            json=json_payload,
            timeout=timeout,
            allow_redirects=False,
        )
      return self._session.request(
          method_upper,
          url,
          headers=self._headers(),
          json=json_payload,
          timeout=timeout,
          allow_redirects=False,
      )
    except requests.RequestException as error:
      prefix = (
          scrub(error_prefix, self._tokens())
          if error_prefix
          else f"GitLab API request failed for {scrub(context, self._tokens())}"
      )
      raise RepoHostError(
          f"{prefix}: {scrub(str(error), self._tokens())}"
      ) from error

  # Governing: docs/openspec/specs/tech/components/gitlab/spec.md#req-0006
  def _validate_project_identifier(self, raw_project: str) -> str:
    """Validates a GitLab project ID or namespace/project path."""
    cleaned = str(raw_project).strip()
    if not cleaned:
      raise RepoHostError(
          "Could not determine GitLab project from environment; expected "
          "CI_PROJECT_PATH or CI_PROJECT_ID."
      )
    if (
        any(seg in ("", ".", "..") for seg in cleaned.split("/"))
        or ".." in cleaned
    ):
      raise RepoHostError(
          f"Invalid GitLab project identifier {raw_project!r} (check "
          "CI_PROJECT_PATH or CI_PROJECT_ID)."
      )
    return cleaned

  def _resolve_repo_id(self) -> str:
    """Resolves and validates the canonical project path or ID."""
    raw_project = (
        self._project_id
        or self._env.get("CI_PROJECT_PATH", "").strip()
        or self._env.get("CI_PROJECT_ID", "").strip()
    )
    return self._validate_project_identifier(raw_project)

  def _encoded_project_id(self, fallback_repo_id: str | None = None) -> str:
    """Returns URL-encoded GitLab project ID or namespace/project path."""
    raw_project = (
        self._project_id
        or fallback_repo_id
        or self._env.get("CI_PROJECT_PATH", "").strip()
        or self._env.get("CI_PROJECT_ID", "").strip()
        or ""
    )
    validated = self._validate_project_identifier(raw_project)
    return urllib.parse.quote(validated, safe="")

  def _resolve_env_head_sha(self) -> str:
    """Returns the candidate head commit SHA from explicit args or CI env."""
    return (
        self._head_sha
        or self._env.get("CI_MERGE_REQUEST_SOURCE_BRANCH_SHA", "").strip()
        or self._env.get("CI_COMMIT_SHA", "").strip()
    )

  # Governing: docs/openspec/specs/tech/components/gitlab/spec.md#req-0006
  def _resolve_merge_request_iid(self) -> str:
    """Resolves and validates the project-scoped merge request IID."""
    raw_iid = (
        self._mr_iid
        if self._mr_iid is not None
        else self._env.get("CI_MERGE_REQUEST_IID", "").strip()
    )
    if not raw_iid:
      raise RepoHostError(
          "Missing GitLab merge request IID (CI_MERGE_REQUEST_IID). Ensure "
          "this job runs in a merge request pipeline."
      )
    try:
      parsed_iid = int(str(raw_iid).strip())
    except (ValueError, TypeError) as error:
      raise RepoHostError(
          f"Invalid GitLab merge request IID (CI_MERGE_REQUEST_IID="
          f"{raw_iid!r}): expected a positive integer."
      ) from error
    if parsed_iid <= 0 or str(parsed_iid) != str(raw_iid).strip():
      raise RepoHostError(
          "GitLab merge request IID (CI_MERGE_REQUEST_IID) must be a positive "
          f"integer, got: {raw_iid!r}"
      )
    return str(parsed_iid)

  def _resolve_merge_request_target(self) -> tuple[str, str]:
    """Returns `(encoded_project_id, merge_request_iid)` for MR API calls."""
    if self._cached_context is not None:
      return (
          self._encoded_project_id(self._cached_context.repo_id),
          self._cached_context.change_id,
      )
    return (
        self._encoded_project_id(),
        self._resolve_merge_request_iid(),
    )

  def _get_current_user_id(self) -> int:
    """Fetches and caches the authenticated bot user's numeric GitLab ID."""
    if self._current_user_id is not None:
      return self._current_user_id
    user_url = f"{self._api_url}/user"
    response = self._request(
        "GET", user_url, "authenticated GitLab user", timeout=15
    )
    check_response(
        response,
        "authenticated GitLab user",
        self._tokens(),
        host_name="GitLab",
    )
    user_data = parse_json(
        response, "authenticated GitLab user", self._tokens()
    )
    if not isinstance(user_data, Mapping):
      raise RepoHostError(
          "Unexpected GitLab /user API response: expected JSON object"
      )
    user_id = _extract_gitlab_id(user_data)
    if user_id is None:
      raise RepoHostError(
          "Unexpected GitLab /user API response: missing valid integer id"
      )
    self._current_user_id = user_id
    return user_id

  def _build_note_url(
      self,
      note_data: Mapping[str, Any],
      merge_request_iid: str,
      note_id: str,
  ) -> str:
    """Extracts the note URL from the API response or builds a fallback MR link."""
    explicit_url = str(
        note_data.get("web_url") or note_data.get("url") or ""
    ).strip()
    if explicit_url:
      return explicit_url
    # GitLab's Merge Request Notes API often omits `web_url` from note objects,
    # so construct the direct anchor URL from the CI project URL when available.
    project_url = (
        self._env.get("CI_MERGE_REQUEST_PROJECT_URL")
        or self._env.get("CI_PROJECT_URL")
        or ""
    ).strip().rstrip("/")
    if project_url and note_id:
      return f"{project_url}/-/merge_requests/{merge_request_iid}#note_{note_id}"
    return ""

  def _read_env_refs(
      self,
  ) -> tuple[str, str, str, str, bool | None]:
    """Reads commit SHAs, branch refs, and fork status from CI environment."""
    head_sha = self._resolve_env_head_sha()
    base_sha = (
        self._base_sha
        or self._env.get("CI_MERGE_REQUEST_DIFF_BASE_SHA", "").strip()
    )
    base_ref = self._env.get("CI_MERGE_REQUEST_TARGET_BRANCH_NAME", "").strip()
    head_ref = (
        self._env.get("CI_MERGE_REQUEST_SOURCE_BRANCH_NAME", "").strip()
        or self._env.get("CI_COMMIT_REF_NAME", "").strip()
    )
    is_fork = is_fork_from_env(self._env)
    return head_sha, base_sha, base_ref, head_ref, is_fork

  def _get_pages(self, url: str, context: str) -> list[dict[str, Any]]:
    """Fetches all pages of a GitLab paginated GET endpoint."""
    return get_pages(
        self._session,
        url,
        context,
        api_url=self._api_url,
        headers=self._headers(),
        tokens=self._tokens(),
        host_name="GitLab",
    )

  def _fetch_mr_metadata(
      self, encoded_project_id: str, merge_request_iid: str
  ) -> Mapping[str, Any]:
    """Fetches merge request metadata JSON from the GitLab REST API."""
    mr_url = (
        f"{self._api_url}/projects/{encoded_project_id}"
        f"/merge_requests/{merge_request_iid}"
    )
    context = f"merge request !{merge_request_iid}"
    response = self._request(
        "GET",
        mr_url,
        context,
        error_prefix=f"Failed to fetch {context}",
        timeout=15,
    )
    check_response(response, context, self._tokens(), host_name="GitLab")
    data = parse_json(response, context, self._tokens())
    if not isinstance(data, Mapping):
      raise RepoHostError(
          f"Unexpected GitLab MR API response for !{merge_request_iid}"
      )
    return data

  def _fill_missing_refs_from_api(
      self,
      repo_id: str,
      change_id: str,
      head_sha: str,
      base_sha: str,
      base_ref: str,
      head_ref: str,
      is_fork: bool | None,
  ) -> tuple[str, str, str, str, bool | None]:
    """Populates missing SHAs, refs, and fork status from the GitLab MR API."""
    data = self._fetch_mr_metadata(
        self._encoded_project_id(repo_id), change_id
    )
    diff_refs = (
        data.get("diff_refs")
        if isinstance(data.get("diff_refs"), Mapping)
        else {}
    )
    if not head_sha:
      head_sha = str(
          diff_refs.get("head_sha") or data.get("sha") or ""
      ).strip()
    if not base_sha:
      base_sha = str(diff_refs.get("base_sha") or "").strip()
    if not base_ref:
      base_ref = str(data.get("target_branch") or "").strip()
    if not head_ref:
      head_ref = str(data.get("source_branch") or "").strip()
    if is_fork is None:
      api_src = str(data.get("source_project_id") or "").strip()
      api_tgt = str(data.get("target_project_id") or "").strip()
      is_fork = not (bool(api_src) and bool(api_tgt) and api_src == api_tgt)
    return head_sha, base_sha, base_ref, head_ref, is_fork

  # Governing: docs/openspec/specs/tech/components/gitlab/spec.md#req-0006
  def _validate_commit_shas(self, base_sha: str, head_sha: str) -> None:
    """Validates that base and head commit SHAs are 40-64 char hex strings."""
    if not base_sha or not _SHA_RE.match(base_sha):
      raise RepoHostError(
          f"Invalid or missing merge request diff-base commit (base_sha="
          f"{base_sha!r}). Expected a 40-64 character hex SHA from "
          "CI_MERGE_REQUEST_DIFF_BASE_SHA or the GitLab MR API."
      )
    if not head_sha or not _SHA_RE.match(head_sha):
      raise RepoHostError(
          f"Invalid or missing merge request source commit (head_sha="
          f"{head_sha!r}). Expected a 40-64 character hex SHA from "
          "CI_MERGE_REQUEST_SOURCE_BRANCH_SHA, CI_COMMIT_SHA, or the GitLab "
          "MR API."
      )

  def get_change_context(self) -> ChangeContext:
    """Discovers the merge request change context from CI environment or API."""
    if self._cached_context is not None:
      return self._cached_context

    repo_id = self._resolve_repo_id()
    change_id = self._resolve_merge_request_iid()
    head_sha, base_sha, base_ref, head_ref, is_fork = self._read_env_refs()

    if not head_sha or not base_sha:
      head_sha, base_sha, base_ref, head_ref, is_fork = (
          self._fill_missing_refs_from_api(
              repo_id,
              change_id,
              head_sha,
              base_sha,
              base_ref,
              head_ref,
              is_fork,
          )
      )

    self._validate_commit_shas(base_sha, head_sha)

    context = ChangeContext(
        repo_id=repo_id,
        change_id=change_id,
        base_sha=base_sha,
        head_sha=head_sha,
        base_ref=base_ref,
        head_ref=head_ref,
        is_fork=True if is_fork is None else is_fork,
    )
    self._cached_context = context
    self._head_sha = head_sha
    self._base_sha = base_sha
    return context

  def _resolve_status_target(self) -> tuple[str, str]:
    """Returns `(encoded_project_id, head_sha)` for commit status API calls."""
    if self._cached_context is not None:
      return (
          self._encoded_project_id(self._cached_context.repo_id),
          self._cached_context.head_sha,
      )
    encoded_project = self._encoded_project_id()
    head_sha = self._resolve_env_head_sha()
    if not head_sha:
      ctx = self.get_change_context()
      return self._encoded_project_id(ctx.repo_id), ctx.head_sha
    if not _SHA_RE.match(head_sha):
      raise RepoHostError(f"Invalid head_sha for commit status: {head_sha!r}")
    return encoded_project, head_sha

  def set_security_gate(self, gate: SecurityGate) -> None:
    """Publishes a security quality gate evaluation on the head commit."""
    if not self._token:
      logger.warning(
          "Skipping GitLab commit status update: CODEMENDER_GITLAB_TOKEN is "
          "not configured."
      )
      return

    encoded_project, head_sha = self._resolve_status_target()

    gitlab_state = _SECURITY_GATE_STATE_TO_GITLAB.get(gate.state, "failed")
    clean_description = truncate_status_description(gate.description)
    payload: dict[str, Any] = {
        "state": gitlab_state,
        "name": gate.context,
        "description": clean_description,
    }
    if gate.target_url:
      payload["target_url"] = gate.target_url

    url = f"{self._api_url}/projects/{encoded_project}/statuses/{head_sha}"
    response = self._request(
        "POST",
        url,
        f"security gate on {head_sha}",
        error_prefix=f"Failed to post commit status on {head_sha}",
        json_payload=payload,
        timeout=20,
    )

    # Reporter-scoped tokens can post MR notes and discussions, but GitLab
    # requires Developer+ role to post commit statuses. Log and continue rather
    # than failing the pipeline when a Reporter token receives 403 Forbidden.
    if response.status_code == 403 and not is_rate_limit(response):
      logger.warning(
          "GitLab API returned 403 Forbidden when posting commit status on %s "
          "(Reporter token lacks status permission); continuing without "
          "commit status.",
          head_sha,
      )
      return

    check_response(
        response,
        f"security gate on {head_sha}",
        self._tokens(),
        host_name="GitLab",
    )

  def _reject_symlink_path(self, out_path: Path) -> None:
    """Raises RepoHostError if `out_path` or any parent directory is a symlink."""
    if out_path.is_symlink() or any(p.is_symlink() for p in out_path.parents):
      raise RepoHostError(
          f"Refusing to read or write symlinked CI output path: {out_path}"
      )

  def _merge_and_write_ci_outputs(
      self, out_path: Path, normalized: Mapping[str, str]
  ) -> None:
    """Merges normalized CI outputs into `out_path` after symlink checks."""
    self._reject_symlink_path(out_path)
    existing_data: dict[str, str] = {}
    try:
      if out_path.exists():
        raw_content = out_path.read_text(encoding="utf-8").strip()
        if raw_content:
          parsed = json.loads(raw_content)
          if not isinstance(parsed, dict):
            raise RepoHostError(
                f"Existing CI output file {out_path} does not contain a "
                "JSON object"
            )
          for k, v in parsed.items():
            existing_data[str(k)] = "" if v is None else str(v)
      existing_data.update(normalized)
      out_path.parent.mkdir(parents=True, exist_ok=True)
      self._reject_symlink_path(out_path)
      out_path.write_text(
          json.dumps(existing_data, indent=2, sort_keys=True) + "\n",
          encoding="utf-8",
      )
    except RepoHostError:
      raise
    except (OSError, ValueError, TypeError) as e:
      raise RepoHostError(
          f"Failed to write GitLab CI outputs to {out_path}: {e}"
      ) from e

  def emit_ci_outputs(self, outputs: Mapping[str, str]) -> None:
    """Emits key-value outputs for subsequent CI steps or jobs."""
    # 1. Validate keys and primitive values before touching disk.
    normalized: dict[str, str] = {}
    for key, val in outputs.items():
      if not isinstance(key, str) or not OUTPUT_KEY_PATTERN.match(key):
        raise InvalidOutputError(
            f"Invalid CI output key: {key!r}. Output keys must be non-empty "
            "and contain only alphanumeric characters, underscores, "
            "hyphens, or dots."
        )
      if val is None:
        val_str = ""
      elif isinstance(val, (str, int, float, bool)):
        val_str = val if isinstance(val, str) else str(val)
      else:
        raise InvalidOutputError(
            f"Invalid CI output value for key {key!r}: expected primitive "
            f"string, number, or boolean, got {type(val).__name__}"
        )
      if "\x00" in val_str:
        raise InvalidOutputError(
            f"Invalid CI output value for key {key!r}: null bytes are not "
            "allowed"
        )
      normalized[key] = val_str

    output_path_str = (
        self._output_path
        or self._env.get("CODEMENDER_CI_OUTPUT_PATH", "").strip()
        or DEFAULT_CI_OUTPUT_PATH
    )
    self._merge_and_write_ci_outputs(Path(output_path_str), normalized)

  # Governing: docs/openspec/specs/tech/components/gitlab/spec.md#req-0007
  def upsert_summary(self, body: str) -> Comment:
    """Creates or updates the sticky summary note, raising on errors."""
    # 1. Require an API token (CI_JOB_TOKEN cannot post or edit MR notes) and
    # resolve the target MR and authenticated bot user ID.
    self._require_token("upsert_summary")

    encoded_project_id, merge_request_iid = self._resolve_merge_request_target()
    current_user_id = self._get_current_user_id()

    # 2. Sanitize untrusted Markdown, prepend the sticky HTML marker once, and
    # truncate to GitLab's 1,000,000-character limit.
    cleaned_body = (body or "").strip()
    if cleaned_body.startswith(STICKY_SUMMARY_MARKER):
      cleaned_body = cleaned_body[len(STICKY_SUMMARY_MARKER) :].lstrip("\r\n")
    sanitized_body = sanitize_markdown_commands_and_mentions(cleaned_body)
    marked_body = (
        f"{STICKY_SUMMARY_MARKER}\n{sanitized_body}"
        if sanitized_body
        else STICKY_SUMMARY_MARKER
    )
    prepared_body = truncate_gitlab_note(
        marked_body, maximum_characters=MAX_GITLAB_NOTE_CHARACTERS
    )

    # 3. Search existing MR notes for a sticky summary authored by this bot
    # user. Ignore system activity notes and notes from other users so a human
    # cannot spoof the HTML marker to hijack or suppress bot summaries.
    notes_list_url = (
        f"{self._api_url}/projects/{encoded_project_id}"
        f"/merge_requests/{merge_request_iid}/notes?per_page=100"
    )
    existing_notes = self._get_pages(
        notes_list_url, f"merge request !{merge_request_iid} notes"
    )

    existing_note_id: str | None = None
    for note_item in existing_notes:
      if note_item.get("system") or _is_diff_note(note_item):
        continue
      note_body = str(note_item.get("body") or "").strip()
      author = note_item.get("author")
      author_id = author.get("id") if isinstance(author, Mapping) else None
      if (
          note_body.startswith(STICKY_SUMMARY_MARKER)
          and author_id == current_user_id
      ):
        parsed_note_id = _extract_gitlab_id(note_item)
        if parsed_note_id is not None:
          existing_note_id = str(parsed_note_id)
          break

    # 4. Update the existing summary note in place (PUT) or create one (POST).
    if existing_note_id:
      request_method = "PUT"
      request_url = (
          f"{self._api_url}/projects/{encoded_project_id}"
          f"/merge_requests/{merge_request_iid}/notes/{existing_note_id}"
      )
      request_context = (
          f"updating sticky summary note {existing_note_id} on "
          f"!{merge_request_iid}"
      )
    else:
      request_method = "POST"
      request_url = (
          f"{self._api_url}/projects/{encoded_project_id}"
          f"/merge_requests/{merge_request_iid}/notes"
      )
      request_context = f"creating sticky summary note on !{merge_request_iid}"

    response = self._request(
        request_method,
        request_url,
        request_context,
        json_payload={"body": prepared_body},
        timeout=20,
    )
    check_response(
        response,
        request_context,
        self._tokens(),
        host_name="GitLab",
    )

    response_data = parse_json(
        response,
        f"sticky summary note on !{merge_request_iid}",
        self._tokens(),
    )
    if not isinstance(response_data, Mapping):
      raise RepoHostError(
          f"Unexpected GitLab note API response for !{merge_request_iid}"
      )

    parsed_response_id = _extract_gitlab_id(response_data)
    note_id = (
        str(parsed_response_id)
        if parsed_response_id is not None
        else (existing_note_id or "")
    )
    if not note_id:
      raise RepoHostError(
          f"Unexpected GitLab note API response for !{merge_request_iid}: "
          "missing valid integer id"
      )
    return self._comment_from_note(
        response_data,
        comment_id=note_id,
        mr_iid=merge_request_iid,
        finding_id=None,
        outdated=False,
        kind="summary",
        body=str(response_data.get("body") or prepared_body),
    )

  def _comment_from_note(
      self,
      note: Mapping[str, Any],
      *,
      comment_id: str,
      mr_iid: str,
      finding_id: str | None,
      outdated: bool,
      kind: str,
      body: str,
  ) -> Comment:
    """Builds a trusted bot Comment from a GitLab note API payload."""
    author_obj = note.get("author")
    author = (
        str(author_obj.get("username") or "").strip() or None
        if isinstance(author_obj, Mapping)
        else None
    )
    return Comment(
        comment_id=comment_id,
        url=self._build_note_url(note, mr_iid, comment_id),
        finding_id=finding_id,
        outdated=outdated,
        kind=kind,
        body=body,
        author=author,
        is_bot_comment=True,
        created_at=parse_utc_timestamp(note.get("created_at")),
        updated_at=parse_utc_timestamp(note.get("updated_at")),
    )

  @staticmethod
  def _bot_note_id(note: Any, user_id: int) -> str | None:
    """Returns the note ID if `note` is a non-system note authored by bot."""
    if not isinstance(note, Mapping) or note.get("system"):
      return None
    author = note.get("author")
    parsed_id = _extract_gitlab_id(note)
    if (
        not isinstance(author, Mapping)
        or author.get("id") != user_id
        or parsed_id is None
    ):
      return None
    return str(parsed_id)

  def _post_json(
      self, url: str, context: str, payload: Mapping[str, Any]
  ) -> Mapping[str, Any]:
    """Posts `payload` as JSON and returns the parsed JSON response mapping."""
    response = self._request("POST", url, context, json_payload=payload)
    check_response(response, context, self._tokens(), host_name="GitLab")
    data = parse_json(response, context, self._tokens())
    if not isinstance(data, Mapping):
      safe_ctx = scrub(context, self._tokens())
      raise RepoHostError(f"Unexpected GitLab API response for {safe_ctx}")
    return data

  def _fetch_discussions(
      self, encoded_project_id: str, merge_request_iid: str
  ) -> list[dict[str, Any]]:
    """Fetches paginated MR discussions and caches note-to-discussion IDs."""
    discussions_url = (
        f"{self._api_url}/projects/{encoded_project_id}"
        f"/merge_requests/{merge_request_iid}/discussions?per_page=100"
    )
    discussions = self._get_pages(
        discussions_url, f"merge request !{merge_request_iid} discussions"
    )
    for discussion in discussions:
      disc_id = str(discussion.get("id") or "").strip()
      if not _DISCUSSION_ID_RE.match(disc_id):
        continue
      for note in _discussion_notes(discussion):
        note_id = _extract_gitlab_id(note)
        if note_id is not None:
          self._note_to_discussion[str(note_id)] = disc_id
    return discussions

  def _comments_from_discussion(
      self,
      discussion: Mapping[str, Any],
      *,
      user_id: int,
      head_sha: str,
      mr_iid: str,
  ) -> list[Comment]:
    """Extracts bot summary, finding, and verify-reply Comments from notes."""
    notes = _discussion_notes(discussion)
    if not notes:
      return []

    found: list[Comment] = []
    root_note = notes[0]
    root_outdated = (
        _is_diff_note_outdated(root_note, head_sha)
        if isinstance(root_note, Mapping)
        else False
    )
    root_id = self._bot_note_id(root_note, user_id)
    if root_id is not None:
      body = str(root_note.get("body") or "")
      stripped = body.lstrip()
      if not _is_diff_note(root_note) and stripped.startswith(
          STICKY_SUMMARY_MARKER
      ):
        found.append(
            self._comment_from_note(
                root_note,
                comment_id=root_id,
                mr_iid=mr_iid,
                finding_id=None,
                outdated=False,
                kind="summary",
                body=body,
            )
        )
      else:
        finding_match = FINDING_TAG_RE.match(stripped)
        if finding_match is not None:
          found.append(
              self._comment_from_note(
                  root_note,
                  comment_id=root_id,
                  mr_iid=mr_iid,
                  finding_id=finding_match.group(1),
                  outdated=root_outdated,
                  kind="suggestion" if "```suggestion" in body else "patch",
                  body=body,
              )
          )

    for reply_note in notes[1:]:
      reply_id = self._bot_note_id(reply_note, user_id)
      if reply_id is None:
        continue
      reply_body = str(reply_note.get("body") or "")
      verify_match = VERIFY_TAG_RE.match(reply_body.lstrip())
      if verify_match is None:
        continue
      found.append(
          self._comment_from_note(
              reply_note,
              comment_id=reply_id,
              mr_iid=mr_iid,
              finding_id=verify_match.group(2),
              outdated=(
                  root_outdated
                  or _is_diff_note_outdated(reply_note, head_sha)
              ),
              kind="reply",
              body=reply_body,
          )
      )
    return found

  def _resolve_target_head_sha(self) -> str:
    """Returns the scanned MR head SHA from cache, CI env, or MR API."""
    if self._cached_context is not None:
      return self._cached_context.head_sha
    return self._resolve_env_head_sha() or self.get_change_context().head_sha

  # Governing: docs/openspec/specs/tech/components/gitlab/spec.md#req-0009
  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0003
  def list_existing_comments(self) -> Sequence[Comment]:
    """Lists existing CodeMender comments on the merge request.

    Returns:
      Bot-authored summary, finding, and verify-reply comments in merge
      request order.

    Raises:
      RepoHostAuthError: If CODEMENDER_GITLAB_TOKEN is missing or rejected.
      RepoHostError: If MR context discovery or discussion pagination fails.
    """
    self._require_token("list_existing_comments")
    project_id, mr_iid = self._resolve_merge_request_target()
    user_id = self._get_current_user_id()
    head_sha = self._resolve_target_head_sha()
    comments: list[Comment] = []
    for discussion in self._fetch_discussions(project_id, mr_iid):
      comments.extend(
          self._comments_from_discussion(
              discussion, user_id=user_id, head_sha=head_sha, mr_iid=mr_iid
          )
      )
    return comments

  # Governing: docs/openspec/specs/tech/components/gitlab/spec.md#req-0009
  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0009
  def post_suggestion(self, suggestion: SuggestedEdit) -> Comment:
    """Posts an inline suggestion or fallback patch discussion on the MR.

    Args:
      suggestion: Finding fix metadata, patch diff, and optional anchor info.

    Returns:
      Comment representing the newly created merge request discussion note.

    Raises:
      RepoHostAuthError: If CODEMENDER_GITLAB_TOKEN is missing or rejected.
      ValueError: If `suggestion.finding_id` is empty or unsafe for HTML tags.
      RepoHostError: If MR context resolution or the GitLab API fails.
    """
    self._require_token("post_suggestion")
    finding_id = suggestion.finding_id.strip()
    project_id, mr_iid = self._resolve_merge_request_target()

    anchor_line = (
        suggestion.line
        if suggestion.line is not None and suggestion.line > 0
        else None
    )
    normalized_path = normalize_repo_relative_path(suggestion.file_path or "")

    # 1. Load the cached MR diff position index (live diff_refs SHAs, raw
    # old/new paths, and new->old line map) and build GitLab's inline
    # `position` payload if the finding's line appears in the diff.
    position = None
    if anchor_line is not None and normalized_path:
      position_index = self._load_diff_position_index(
          project_id, mr_iid, self._resolve_target_head_sha()
      )
      if position_index is not None:
        position = position_index.build_position(normalized_path, anchor_line)

    # 2. If anchorable, post inline: Tier 1 (one-click committable suggestion)
    # when eligible, else Tier 2a (inline collapsible patch comment).
    if position is not None and anchor_line is not None:
      inline_body = self._format_inline_suggestion_body(
          suggestion,
          anchor_line=anchor_line,
          normalized_path=normalized_path,
      )
      if inline_body is not None:
        body = inline_body
        kind = "suggestion"
      else:
        body = self._format_fallback_patch_body(suggestion)
        kind = "patch"

      comment = self._post_discussion(
          project_id, mr_iid, body, finding_id, kind=kind, position=position
      )
      if comment is not None:
        return comment

    # 3. Otherwise fall back to Tier 2b: top-level collapsible patch discussion
    fallback_body = self._format_fallback_patch_body(suggestion)
    comment = self._post_discussion(
        project_id, mr_iid, fallback_body, finding_id
    )
    assert comment is not None  # Top-level posts never return None.
    return comment

  def _load_diff_position_index(
      self, project_id: str, mr_iid: str, head_sha: str
  ) -> _GitLabDiffPositionIndex | None:
    """Fetches and caches the GitLab diff position index for `head_sha`."""
    normalized_head = head_sha.strip().lower()
    if not _SHA_RE.match(normalized_head):
      return None

    cache_key = (project_id, mr_iid, normalized_head)
    if self._cached_position_index_key == cache_key:
      return self._cached_position_index

    raw_refs = self._fetch_mr_metadata(project_id, mr_iid).get("diff_refs")
    diff_refs = raw_refs if isinstance(raw_refs, Mapping) else {}
    base_sha = str(diff_refs.get("base_sha") or "").strip()
    start_sha = str(diff_refs.get("start_sha") or "").strip()
    mr_head_sha = str(diff_refs.get("head_sha") or "").strip()

    has_valid_refs = all(
        _SHA_RE.match(sha) for sha in (base_sha, start_sha, mr_head_sha)
    )
    if not has_valid_refs or mr_head_sha.lower() != normalized_head:
      logger.info(
          "Skipping inline diff anchoring on !%s: MR head %r != scanned %s.",
          mr_iid,
          mr_head_sha or "<missing>",
          normalized_head,
      )
      self._cached_position_index = None
    else:
      diffs_url = (
          f"{self._api_url}/projects/{project_id}"
          f"/merge_requests/{mr_iid}/diffs?per_page=100"
      )
      diffs = self._get_pages(diffs_url, f"merge request !{mr_iid} diffs")
      self._cached_position_index = _GitLabDiffPositionIndex.from_api(
          base_sha, start_sha, mr_head_sha, diffs
      )

    # Cache only after MR metadata succeeded so transient 429/5xx can retry.
    self._cached_position_index_key = cache_key
    return self._cached_position_index

  def _format_inline_suggestion_body(
      self,
      suggestion: SuggestedEdit,
      *,
      anchor_line: int,
      normalized_path: str,
  ) -> str | None:
    """Formats a GitLab `suggestion:-N+0` body, or `None` when ineligible."""
    start_line = (
        anchor_line if suggestion.start_line is None else suggestion.start_line
    )
    if start_line <= 0 or start_line > anchor_line:
      return None
    lines_above = anchor_line - start_line
    # Re-check protected paths here as defense in depth for direct callers.
    if (
        is_protected_config_path(normalized_path)
        or suggestion.replacement is None
        or lines_above > MAX_GITLAB_SUGGESTION_LINES_ABOVE
        or contains_code_fence(suggestion.replacement)
    ):
      return None

    tag = finding_tag(suggestion.finding_id)
    suggestion_block = format_suggestion_block(
        suggestion.replacement,
        lines_above=lines_above,
        lines_below=0,
    )
    raw_summary = (suggestion.summary or "").strip()
    if raw_summary:
      # Sanitize `/` and `@` and close open fences only in prose, keeping the
      # committable replacement code block untouched.
      sanitized_summary = terminate_open_fence(
          sanitize_markdown_commands_and_mentions(raw_summary)
      )
      rendered_body = f"{tag}\n{sanitized_summary}\n\n{suggestion_block}"
    else:
      rendered_body = f"{tag}\n{suggestion_block}"
    # Never truncate committable suggestion code; downgrade to Tier 2 instead.
    if len(rendered_body) > MAX_GITLAB_NOTE_CHARACTERS:
      return None
    return rendered_body

  def _format_fallback_patch_body(self, suggestion: SuggestedEdit) -> str:
    """Formats, sanitizes, and bounds a collapsible Tier 2 patch discussion."""
    tag = finding_tag(suggestion.finding_id)
    cleaned_finding_id = suggestion.finding_id.strip()
    reason = (
        (suggestion.summary or "").strip()
        or "CodeMender generated a fallback patch."
    )
    job_url = self._env.get("CI_JOB_URL", "").strip().rstrip("/")
    artifacts_url = f"{job_url}/artifacts/browse" if job_url else ""
    rendered_body = format_patch_comment(
        tag=tag,
        header=f"Finding `{cleaned_finding_id}`",
        reason=reason,
        patch=suggestion.patch,
        artifacts_url=artifacts_url,
        maximum_characters=MAX_GITLAB_NOTE_CHARACTERS,
        collapsible=True,
        change_noun="MR",
        artifacts_label="pipeline job artifacts",
        truncation_notice=_GITLAB_TRUNCATION_NOTICE,
    )
    return truncate_gitlab_note(
        sanitize_markdown_commands_and_mentions(rendered_body),
        maximum_characters=MAX_GITLAB_NOTE_CHARACTERS,
    )

  def _post_discussion(
      self,
      project_id: str,
      mr_iid: str,
      body: str,
      finding_id: str,
      *,
      kind: str = "patch",
      position: Mapping[str, Any] | None = None,
  ) -> Comment | None:
    """Posts an MR discussion; returns `None` when GitLab rejects `position`."""
    url = (
        f"{self._api_url}/projects/{project_id}"
        f"/merge_requests/{mr_iid}/discussions"
    )
    payload: dict[str, Any] = {"body": body}
    if position is not None:
      payload["position"] = dict(position)
      context = f"posting anchored discussion for {finding_id} on !{mr_iid}"
    else:
      context = f"posting discussion for finding {finding_id} on !{mr_iid}"

    response = self._request("POST", url, context, json_payload=payload)

    # GitLab returns 400/422 when a diff position cannot be anchored; log a
    # scrubbed diagnostic and return None so the caller falls back to Tier 2b.
    if position is not None and response.status_code in (400, 422):
      logger.info(
          "GitLab rejected anchored %s for %s on !%s (HTTP %s: %s); "
          "falling back to top-level MR discussion.",
          kind,
          finding_id,
          mr_iid,
          response.status_code,
          scrub((response.text or "").strip(), self._tokens())[:300],
      )
      return None

    check_response(response, context, self._tokens(), host_name="GitLab")
    discussion_data = parse_json(response, context, self._tokens())
    discussion_id, note_id, root_note = _parse_discussion_root_note(
        discussion_data, mr_iid
    )
    self._note_to_discussion[note_id] = discussion_id
    return self._comment_from_note(
        root_note,
        comment_id=note_id,
        mr_iid=mr_iid,
        finding_id=finding_id,
        outdated=False,
        kind=kind,
        body=str(root_note.get("body") or body),
    )

  def _resolve_discussion_id(
      self, note_id: str, project_id: str, mr_iid: str
  ) -> str:
    """Returns the parent discussion ID for `note_id`, fetching if uncached."""
    discussion_id = self._note_to_discussion.get(note_id)
    if discussion_id is None:
      self._fetch_discussions(project_id, mr_iid)
      discussion_id = self._note_to_discussion.get(note_id)
    if discussion_id is None:
      raise RepoHostError(
          f"GitLab discussion not found for note {note_id} on !{mr_iid}"
      )
    return discussion_id

  # Governing: docs/openspec/specs/tech/components/gitlab/spec.md#req-0009
  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0004
  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0007
  def reply_to_comment(self, comment_id: str, body: str) -> Comment:
    """Replies to an existing merge request discussion note.

    Args:
      comment_id: Positive ASCII integer ID of a note in the target discussion.
      body: Raw Markdown reply text to sanitize, truncate, and post.

    Returns:
      Comment representing the newly created reply note.

    Raises:
      RepoHostAuthError: If CODEMENDER_GITLAB_TOKEN is missing or rejected.
      RepoHostError: If `comment_id` is invalid, the parent discussion is not
        found, or the GitLab API rejects the reply.
    """
    self._require_token("reply_to_comment")
    note_id = _parse_note_id(comment_id)
    project_id, mr_iid = self._resolve_merge_request_target()
    disc_id = self._resolve_discussion_id(note_id, project_id, mr_iid)
    prepared = truncate_gitlab_note(
        sanitize_markdown_commands_and_mentions((body or "").strip()),
        maximum_characters=MAX_GITLAB_NOTE_CHARACTERS,
    )
    notes_url = (
        f"{self._api_url}/projects/{project_id}/merge_requests/{mr_iid}"
        f"/discussions/{disc_id}/notes"
    )
    context = f"replying to discussion {disc_id} on !{mr_iid}"
    data = self._post_json(notes_url, context, {"body": prepared})
    parsed_id = _extract_gitlab_id(data)
    if parsed_id is None:
      raise RepoHostError(
          f"Invalid GitLab reply note ID in API response for !{mr_iid}"
      )
    reply_id = str(parsed_id)
    self._note_to_discussion[reply_id] = disc_id
    return self._comment_from_note(
        data,
        comment_id=reply_id,
        mr_iid=mr_iid,
        finding_id=None,
        outdated=False,
        kind="reply",
        body=str(data.get("body") or prepared),
    )

  # Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0004
  def add_reaction(self, comment_id: str, reaction: str) -> None:
    """Adds an award emoji reaction to a merge request note.

    Args:
      comment_id: Positive ASCII integer ID of the target merge request note.
      reaction: Platform-neutral reaction name (e.g. 'eyes', '+1') or GitLab
        award emoji shortcode.

    Raises:
      RepoHostAuthError: If CODEMENDER_GITLAB_TOKEN is missing or rejected.
      RepoHostError: If `comment_id` or `reaction` is invalid or the API fails.
    """
    self._require_token("add_reaction")
    note_id = _parse_note_id(comment_id)
    cleaned = str(reaction or "").strip()
    award_name = _REACTION_TO_GITLAB_AWARD.get(cleaned, cleaned)
    if not _AWARD_EMOJI_NAME_RE.match(award_name):
      raise RepoHostError(f"Invalid GitLab award emoji name: {reaction!r}")
    project_id, mr_iid = self._resolve_merge_request_target()
    award_url = (
        f"{self._api_url}/projects/{project_id}/merge_requests/{mr_iid}"
        f"/notes/{note_id}/award_emoji"
    )
    context = f"award emoji {award_name!r} on note {note_id} (!{mr_iid})"
    response = self._request(
        "POST", award_url, context, json_payload={"name": award_name}
    )
    if (
        response.status_code == 404
        and "has already been taken" in (response.text or "").lower()
    ):
      return
    check_response(response, context, self._tokens(), host_name="GitLab")

  # Governing: docs/openspec/specs/tech/components/gitlab/spec.md#req-0009
  def get_live_head_sha(self) -> str:
    """Fetches the merge request's current live head commit SHA from GitLab."""
    self._require_token("get_live_head_sha")
    encoded_project_id, merge_request_iid = (
        self._resolve_merge_request_target()
    )
    data = self._fetch_mr_metadata(encoded_project_id, merge_request_iid)
    diff_refs = (
        data.get("diff_refs")
        if isinstance(data.get("diff_refs"), Mapping)
        else {}
    )
    # Check top-level `sha` first (which falls back to source_branch_head
    # before a merge request diff is persisted), then `diff_refs.head_sha`.
    live_head = str(
        data.get("sha") or diff_refs.get("head_sha") or ""
    ).strip()
    if not live_head or not _SHA_RE.match(live_head):
      raise RepoHostError(
          "Invalid or missing live head commit SHA for merge request"
          f" !{merge_request_iid} (got {live_head!r})."
      )
    return live_head

  def list_verify_threads(self) -> list[Comment]:
    """Discovers uncompleted bot finding threads requesting verification.

    Returns:
      Deduplicated list of eligible finding root `Comment` objects for current
      MR finding discussions that have a non-bot `@codemender verify` reply
      after any bot `failed` reply and no completed verdict across any thread.

    Raises:
      RepoHostAuthError: If `CODEMENDER_GITLAB_TOKEN` is missing or rejected.
      RepoHostError: If fetching merge request discussions fails.
    """
    self._require_token("list_verify_threads")
    change_context = self.get_change_context()
    encoded_project_id = self._encoded_project_id(change_context.repo_id)
    current_user_id = self._get_current_user_id()
    completed_finding_ids: set[str] = set()
    candidates_by_finding_id: dict[str, Comment] = {}
    for discussion in self._fetch_discussions(
        encoded_project_id, change_context.change_id
    ):
      completed_id, candidate = self._parse_verify_thread(
          discussion,
          merge_request_iid=change_context.change_id,
          head_sha=change_context.head_sha,
          current_user_id=current_user_id,
      )
      if completed_id:
        completed_finding_ids.add(completed_id)
      elif candidate is not None and candidate.finding_id:
        candidates_by_finding_id.setdefault(candidate.finding_id, candidate)

    return [
        thread
        for finding_id, thread in candidates_by_finding_id.items()
        if finding_id not in completed_finding_ids
    ]

  def _parse_verify_thread(
      self,
      discussion: Mapping[str, Any],
      *,
      merge_request_iid: str,
      head_sha: str,
      current_user_id: int,
  ) -> tuple[str | None, Comment | None]:
    """Parses one discussion as `(completed_finding_id, candidate_thread)`.

    Skips non-bot roots, outdated diff notes, and non-finding notes, returning
    at most one populated element.
    """
    notes = _discussion_notes(discussion)
    if not notes:
      return None, None

    root_note = notes[0]
    root_comment_id = self._bot_note_id(root_note, current_user_id)
    if root_comment_id is None:
      return None, None

    # Skip outdated threads before scanning replies.
    if _is_diff_note_outdated(root_note, head_sha):
      return None, None

    root_body = str(root_note.get("body") or "")
    finding_match = FINDING_TAG_RE.match(root_body.lstrip())
    if finding_match is None:
      return None, None

    finding_id = finding_match.group(1)
    is_completed, has_verify_request = _classify_verify_replies(
        notes, finding_id=finding_id, current_user_id=current_user_id
    )
    if is_completed:
      return finding_id, None
    if not has_verify_request:
      return None, None

    comment = self._comment_from_note(
        root_note,
        comment_id=root_comment_id,
        mr_iid=merge_request_iid,
        finding_id=finding_id,
        outdated=False,
        kind="suggestion" if "```suggestion" in root_body else "patch",
        body=root_body,
    )
    return None, comment
