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
"""Git URL and repository manipulation utilities for CodeMender Agent."""

import base64
from dataclasses import dataclass
import logging
import os
import posixpath
import re
import subprocess
from typing import List, Optional, Sequence, Tuple

logger = logging.getLogger("codemender-orchestrator")


def _canonicalize_posix_relative(path: str) -> str:
  """Collapses '.', '..', and duplicate slashes into a repo-relative path."""
  # Prepend a single '/' after lstrip('/') to avoid POSIX '//' preservation and
  # clamp excess leading '..' segments at the repository root.
  canonical = posixpath.normpath("/" + path.lstrip("/")).lstrip("/")
  return "" if canonical == "." else canonical


def normalize_repo_relative_path(
    path: str, repo_dir: Optional[str] = None
) -> str:
  """Normalizes a file path to a canonical repo-relative POSIX path."""
  if not path:
    return ""
  p = path.strip().replace("\\", "/")
  if not p:
    return ""
  if repo_dir:
    clean_repo_dir = posixpath.normpath(
        "/" + os.path.abspath(repo_dir).replace("\\", "/").lstrip("/")
    )
    if p.startswith("/"):
      clean_p = posixpath.normpath("/" + p.lstrip("/"))
      if clean_p == clean_repo_dir:
        return ""
      if clean_p.startswith(clean_repo_dir + "/"):
        p = clean_p[len(clean_repo_dir) + 1 :]
      else:
        try:
          rel = os.path.relpath(clean_p, clean_repo_dir).replace("\\", "/")
          if not rel.startswith("../") and rel != "..":
            p = rel
        except ValueError:
          pass

  # Canonicalize before stripping runner mount prefixes so paths like
  # /github/workspace/scripts/../.github/workflows/ci.yml collapse cleanly.
  p = _canonicalize_posix_relative(p)

  # Strip leading CI runner mount patterns if present (e.g.
  # /__w/<owner>/<repo>/... or /github/workspace/...).
  p = re.sub(r"^/?__w/[^/]+/[^/]+(?:/[^/]+)?/", "", p)
  p = re.sub(r"^/?github/workspace/", "", p)

  return _canonicalize_posix_relative(p)


def enforce_https_url(url: str) -> str:
  """Converts SSH git URLs to HTTPS format to support token-based authentication."""
  url = url.strip()
  if url.startswith("git@") or url.startswith("ssh://"):
    # Match git@host:owner/repo.git or ssh://git@host/owner/repo.git
    match = re.search(r"(?:ssh://)?git@([^:/]+)[:/](.+)$", url)
    if match:
      host = match.group(1)
      path = match.group(2)
      return f"https://{host}/{path}"
  return url


def sanitize_git_url(url: str) -> str:
  """Removes embedded credentials and query parameters from Git URLs."""
  # Enforce HTTPS format
  cleaned = enforce_https_url(url)
  # Strip username/password credentials
  cleaned = re.sub(r"(https?://)[^@]+@", r"\1", cleaned)
  # Strip query parameters or fragment identifiers (?branch=main or #readme)
  cleaned = cleaned.split("?")[0].split("#")[0].strip()
  return cleaned


def validate_https_git_url(url: str) -> str:
  """Sanitizes `url` and verifies it uses an explicit `https://` scheme.

  Args:
    url: Repository URL (HTTPS or SSH).

  Returns:
    Sanitized `https://` repository URL.

  Raises:
    ValueError: If the sanitized URL does not start with `https://`, starts
      with `-`, or contains whitespace or control characters.
  """
  cleaned = sanitize_git_url(url)
  if (
      not cleaned.startswith("https://")
      or any(ch.isspace() or ord(ch) < 0x20 for ch in cleaned)
      or len(cleaned) <= len("https://")
  ):
    raise ValueError(f"Repository URL must use https:// scheme: {url!r}")
  return cleaned


def get_git_auth_header(token: str) -> str:
  """Generates a Basic authentication header value for GitHub Git transactions."""
  auth_str = f"x-access-token:{token}"
  auth_b64 = base64.b64encode(auth_str.encode("utf-8")).decode("utf-8")
  return f"http.extraheader=AUTHORIZATION: Basic {auth_b64}"


def parse_repo_owner_and_name(repo_url: str) -> Tuple[str, str]:
  """Extracts (owner, repo_name) from a GitHub repository URL."""
  clean_url = sanitize_git_url(repo_url).rstrip("/")
  if clean_url.endswith(".git"):
    clean_url = clean_url[:-4]

  match = re.search(r"[:/]([^/]+)/([^/]+)$", clean_url)
  if match:
    return match.group(1), match.group(2)
  raise ValueError(f"Could not parse owner and repo name from URL: {repo_url}")


_SAFE_GIT_CONFIG_ARGS: Tuple[str, ...] = (
    "-c",
    "core.hooksPath=/dev/null",
    "-c",
    "core.fsmonitor=false",
)


def is_git_repository(repo_dir: str) -> bool:
  """Verifies whether repo_dir is inside a valid Git working tree."""
  if not repo_dir or not os.path.isdir(repo_dir):
    return False

  try:
    res = subprocess.run(
        ["git", *_SAFE_GIT_CONFIG_ARGS, "rev-parse", "--is-inside-work-tree"],
        cwd=repo_dir,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    return res.returncode == 0 and (res.stdout or "").strip() == "true"
  except (OSError, subprocess.SubprocessError):
    return False


def ref_exists(repo_dir: str, ref: str) -> bool:
  """Verifies that ref is a valid, existing Git commit reference in repo_dir."""
  if not repo_dir or not os.path.isdir(repo_dir):
    return False
  clean_ref = (ref or "").strip()
  if not clean_ref or clean_ref.startswith("-"):
    return False

  try:
    res = subprocess.run(
        [
            "git",
            *_SAFE_GIT_CONFIG_ARGS,
            "rev-parse",
            "--verify",
            "--quiet",
            "--end-of-options",
            f"{clean_ref}^{{commit}}",
        ],
        cwd=repo_dir,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    return res.returncode == 0
  except (OSError, subprocess.SubprocessError):
    return False


@dataclass(frozen=True)
class SuggestionHunk:
  """A contiguous RIGHT-side line range replaceable by a GitHub suggestion block."""

  path: str
  start_line: int
  end_line: int
  replacement_lines: List[str]


_HUNK_HEADER_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
_DIFF_GIT_RE = re.compile(r"^diff --git (?:[abciwo]/)?(.+?) (?:[abciwo]/)?(.+)$")

_PROTECTED_CONFIG_PREFIXES = (
    ".github",
    ".gitlab",
    ".codemender",
)
_PROTECTED_CONFIG_FILES = frozenset({
    ".gitlab-ci.yml",
    ".gitlab-ci.yaml",
    ".codemender.yaml",
    ".codemender.yml",
    "codemender.yaml",
    "codemender.yml",
})


def is_protected_config_path(path: str) -> bool:
  """Returns True when `path` targets CI workflow or CodeMender config."""
  normalized = normalize_repo_relative_path(path).lower()
  if not normalized:
    return False
  if normalized in _PROTECTED_CONFIG_FILES:
    return True
  return any(
      normalized == prefix or normalized.startswith(f"{prefix}/")
      for prefix in _PROTECTED_CONFIG_PREFIXES
  )


def _read_head_file_lines(repo_dir: str, path: str) -> Optional[List[str]]:
  """Reads a file's contents at HEAD (the PR head commit), bypassing the mutated working tree."""
  raw = _run_git_for_bytes(repo_dir, ["show", f"HEAD:{path}"])
  if raw is None:
    return None
  lines = raw.decode("utf-8", errors="replace").split("\n")
  if lines and lines[-1] == "":
    lines.pop()
  return lines


def _build_suggestion_hunk(
    repo_dir: str,
    path: str,
    old_start: int,
    old_count: int,
    body: List[str],
    head_cache: dict,
) -> Tuple[Optional[SuggestionHunk], Optional[str]]:
  """Converts one unified-diff hunk body into a suggestion anchor plus replacement text.

  Returns:
    (hunk, None) on success, (None, None) when the hunk contains no changes, or
    (None, reason) when the hunk cannot be expressed as a GitHub suggestion.
  """
  change_indices = [k for k, b in enumerate(body) if b[:1] in ("+", "-")]
  if not change_indices:
    # Context-only hunk: nothing to suggest.
    return None, None

  first, last = change_indices[0], change_indices[-1]
  window = body[first : last + 1]

  # Trim surrounding context so the anchor range stays as narrow as possible,
  # which maximizes the chance it falls inside the Pull Request's diff hunks.
  leading_old = sum(1 for b in body[:first] if b[:1] in (" ", "-"))
  consumed_old = sum(1 for b in window if b[:1] in (" ", "-"))
  replacement = [b[1:] for b in window if b[:1] in (" ", "+")]
  anchor_start = old_start + leading_old

  # Standard case: the hunk replaces one or more existing lines.
  if consumed_old > 0:
    return (
        SuggestionHunk(
            path=path,
            start_line=anchor_start,
            end_line=anchor_start + consumed_old - 1,
            replacement_lines=replacement,
        ),
        None,
    )

  # Pure insertion: no existing lines are consumed, so resolve which old line
  # the new content is inserted in front of. Git's zero-length range form
  # (`@@ -5,0 +6,2 @@`) anchors *after* line 5; a context-bearing hunk whose
  # change window is insert-only inserts *before* the computed anchor line.
  insert_before = (old_start + 1) if old_count == 0 else anchor_start

  if path not in head_cache:
    head_cache[path] = _read_head_file_lines(repo_dir, path)
  head_lines = head_cache[path]
  if not head_lines:
    return None, f"cannot read '{path}' at HEAD to anchor an insertion"

  # Prefer anchoring on the preceding line so the insertion reads naturally.
  preceding = insert_before - 1
  if 1 <= preceding <= len(head_lines):
    return (
        SuggestionHunk(
            path=path,
            start_line=preceding,
            end_line=preceding,
            replacement_lines=[head_lines[preceding - 1]] + replacement,
        ),
        None,
    )

  # Insertion at the very top of the file: anchor the following line instead.
  if 1 <= insert_before <= len(head_lines):
    return (
        SuggestionHunk(
            path=path,
            start_line=insert_before,
            end_line=insert_before,
            replacement_lines=replacement + [head_lines[insert_before - 1]],
        ),
        None,
    )

  return None, f"cannot anchor an insertion in '{path}'"


def parse_patch_to_suggestions(
    repo_dir: str, patch_diff: str
) -> Tuple[List[SuggestionHunk], List[str]]:
  """Converts a unified diff produced against HEAD into GitHub suggestion hunks.

  The patch is generated by `git diff HEAD` where HEAD is the Pull Request head
  commit, so the diff's OLD side corresponds to the RIGHT side of the Pull
  Request's own diff. Suggestion anchors are therefore derived from the old
  line numbers.

  Returns:
    A tuple of (hunks, blockers). A non-empty `blockers` list means the patch
    cannot be fully represented as suggestions and the caller must fall back.
  """
  hunks: List[SuggestionHunk] = []
  blockers: List[str] = []

  if not patch_diff or not patch_diff.strip():
    return hunks, ["patch is empty"]

  lines = patch_diff.splitlines()
  head_cache: dict = {}
  current_path: Optional[str] = None
  file_blocked = False
  i = 0

  while i < len(lines):
    line = lines[i]

    # 1. File header: resolve the target path and reset per-file state
    file_match = _DIFF_GIT_RE.match(line)
    if file_match:
      old_path, new_path = file_match.group(1), file_match.group(2)
      current_path = normalize_repo_relative_path(new_path)
      file_blocked = False
      if old_path != new_path:
        blockers.append(f"renames '{old_path}' to '{new_path}'")
        file_blocked = True
      elif is_protected_config_path(current_path):
        lowered = current_path.lower()
        if lowered == ".github" or lowered.startswith(".github/"):
          blockers.append(
              f"modifies workflow or GitHub configuration '{current_path}'"
          )
        else:
          blockers.append(
              f"modifies CI or CodeMender configuration '{current_path}'"
          )
        file_blocked = True
      i += 1
      continue

    # 2. Structural markers that cannot be expressed as a suggestion
    label = current_path or "unknown file"
    if line.startswith("new file mode"):
      blockers.append(f"creates a new file '{label}'")
      file_blocked = True
    elif line.startswith("deleted file mode") or line.startswith("+++ /dev/null"):
      blockers.append(f"deletes file '{label}'")
      file_blocked = True
    elif line.startswith("Binary files ") or line.startswith("GIT binary patch"):
      blockers.append(f"contains a binary change to '{label}'")
      file_blocked = True

    # 3. Hunk header: collect the body and convert it
    hunk_match = _HUNK_HEADER_RE.match(line)
    if not hunk_match:
      i += 1
      continue

    old_start = int(hunk_match.group(1))
    old_count = int(hunk_match.group(2)) if hunk_match.group(2) is not None else 1
    body: List[str] = []
    i += 1
    while i < len(lines):
      candidate = lines[i]
      if _HUNK_HEADER_RE.match(candidate) or candidate.startswith("diff --git "):
        break
      # Skip the "\ No newline at end of file" marker
      if candidate.startswith("\\"):
        i += 1
        continue
      if candidate == "":
        body.append(" ")
      elif candidate[0] in " +-":
        body.append(candidate)
      i += 1

    if file_blocked or not current_path:
      continue

    hunk, reason = _build_suggestion_hunk(
        repo_dir, current_path, old_start, old_count, body, head_cache
    )
    if reason:
      blockers.append(reason)
    elif hunk:
      hunks.append(hunk)

  if not hunks and not blockers:
    blockers.append("patch contains no applicable changes")

  return hunks, blockers

# How long the working-tree helpers below wait for one Git call.
_WORKTREE_GIT_TIMEOUT_SEC = 120


def _pathspecs_excluding(exclude: Sequence[str]) -> List[str]:
  """Returns pathspecs for everything under the current folder except `exclude`."""
  return ["--", ".", *(f":(exclude){path}" for path in exclude)]


def _run_git_for_bytes(repo_dir: str, args: Sequence[str]) -> Optional[bytes]:
  """Runs one Git command and returns its stdout exactly as Git wrote it.

  stderr is captured separately, so a Git warning can never end up in the
  returned bytes.

  Args:
    repo_dir: Folder to run Git in.
    args: Arguments after `git`.

  Returns:
    stdout as bytes, or None (with the reason logged) if Git could not be run,
    timed out, or exited non-zero.
  """
  try:
    res = subprocess.run(
        ["git", *_SAFE_GIT_CONFIG_ARGS, *args],
        cwd=repo_dir,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=_WORKTREE_GIT_TIMEOUT_SEC,
        check=False,
    )
  except (OSError, subprocess.SubprocessError) as exc:
    logger.error("Could not run 'git %s' in %s: %s", args[0], repo_dir, exc)
    return None
  stderr = res.stderr.decode("utf-8", errors="replace").strip()
  if res.returncode != 0:
    logger.error(
        "'git %s' in %s exited %d: %s", args[0], repo_dir, res.returncode, stderr
    )
    return None
  if stderr:
    logger.debug("'git %s' stderr: %s", args[0], stderr)
  return res.stdout


def list_uncommitted_paths(
    repo_dir: str, exclude: Sequence[str] = ()
) -> Optional[List[str]]:
  """Lists modified, staged and untracked files under `repo_dir`.

  Files ignored by `.gitignore` are not listed. Nor is anything in `exclude`
  (paths relative to `repo_dir`) or beneath it.

  Args:
    repo_dir: A folder inside a Git working tree.
    exclude: Paths to leave out, such as files another tool writes.

  Returns:
    The paths, as `git status` reports them, in Git's order. Empty when the
    working tree is clean. None if Git failed.
  """
  out = _run_git_for_bytes(
      repo_dir,
      [
          "status",
          "--porcelain=v1",
          "-z",
          "--untracked-files=all",
          *_pathspecs_excluding(exclude),
      ],
  )
  if out is None:
    return None
  entries = out.decode("utf-8", errors="replace").split("\0")
  paths = []
  index = 0
  while index < len(entries):
    entry = entries[index]
    index += 1
    if len(entry) < 4:
      continue
    paths.append(entry[3:])
    # With -z, a rename or copy entry is followed by the original path.
    if any(code in "RC" for code in entry[:2]):
      index += 1
  return paths


def diff_working_tree(
    repo_dir: str, exclude: Sequence[str] = ()
) -> Optional[bytes]:
  """Returns every change under `repo_dir` since HEAD, as a patch.

  Untracked files are first marked intent-to-add (`git add -N`) so that files
  created since HEAD appear in the patch. This records only their names in the
  index, not their contents. Ignored files, and anything in `exclude`, are left
  out.

  The patch is returned as bytes, exactly as Git wrote it, so Windows line
  endings and binary changes survive and `git apply` accepts it. Colour,
  prefixes, external diff tools and text conversion are set explicitly, so a
  caller's Git configuration cannot change the format.

  Args:
    repo_dir: A folder inside a Git working tree.
    exclude: Paths to leave out, such as files another tool writes.

  Returns:
    The patch, empty when nothing changed, or None if Git failed.
  """
  # Untracked files are marked intent-to-add so they appear in diff. We pass
  # ["--", "."] without explicit pathspecs for excluded files, because passing
  # an excluded pathspec (e.g. :(exclude).cm_project) causes git add to fail if
  # that path is also listed in .gitignore. git add -N natively ignores .gitignore entries.
  if _run_git_for_bytes(repo_dir, ["add", "--intent-to-add", "--", "."]) is None:
    return None
  pathspecs = _pathspecs_excluding(exclude)
  return _run_git_for_bytes(
      repo_dir,
      [
          "diff",
          "--binary",
          "--no-color",
          "--no-ext-diff",
          "--no-textconv",
          "--no-relative",
          "--src-prefix=a/",
          "--dst-prefix=b/",
          "HEAD",
          *pathspecs,
      ],
  )


def reset_working_tree(
    repo_dir: str, exclude: Sequence[str] = ()
) -> bool:
  """Resets tracked file modifications and removes untracked files outside `exclude`.

  Runs `git checkout HEAD -- .` (excluding `exclude`) and `git clean -fd`
  (excluding `exclude`).

  Args:
    repo_dir: A folder inside a Git working tree.
    exclude: Paths to leave untouched, such as metadata directories.

  Returns:
    True on success, False if Git failed.
  """
  pathspecs = _pathspecs_excluding(exclude)
  if _run_git_for_bytes(repo_dir, ["checkout", "HEAD", *pathspecs]) is None:
    return False

  clean_cmd = ["clean", "-fd"]
  for ex in exclude:
    clean_cmd.extend(["-e", ex])
  if _run_git_for_bytes(repo_dir, clean_cmd) is None:
    return False

  return True

