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
# Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0001
# Governing: docs/openspec/specs/tech/systems/security-and-trust-zones/spec.md#req-0003
# ADR: ADR-0003
# ADR: ADR-0005

"""GitLab merge request source-branch checkout and ancestry checks."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from launcher.cache import safe_git_run
from repohost.models import ChangeContext, RepoHostError

_SHA_RE = re.compile(r"^[0-9a-fA-F]{7,64}\Z")


_COMMIT_FIELD_LABELS: dict[str, tuple[str, str]] = {
    "head_sha": (
        "merge request source commit",
        "CI_MERGE_REQUEST_SOURCE_BRANCH_SHA or CI_COMMIT_SHA",
    ),
    "base_sha": (
        "merge request diff-base commit",
        "CI_MERGE_REQUEST_DIFF_BASE_SHA",
    ),
}


# Governing: docs/openspec/specs/tech/components/gitlab/spec.md#req-0006
@dataclass(frozen=True)
class CheckoutOutcome:
  """Verified local commit SHAs and checkout state for a GitLab MR scan.

  Attributes:
    head_sha: Resolved merge request source-branch commit SHA checked out at
      HEAD.
    base_sha: Resolved merge request diff-base commit SHA verified locally.
    switched_head: True when HEAD was detached at `head_sha` from a
      merged-results or different commit; False when HEAD already matched.
  """

  head_sha: str
  base_sha: str
  switched_head: bool


# Governing: docs/openspec/specs/tech/components/gitlab/spec.md#req-0006
def prepare_gitlab_mr_checkout(
    repo_dir: Path | str,
    *,
    change_context: ChangeContext,
) -> CheckoutOutcome:
  """Verifies MR ancestry and detaches HEAD at the MR source commit.

  Args:
    repo_dir: Path to the local Git repository cloned by GitLab Runner.
    change_context: Discovered merge request change context.

  Returns:
    Resolved `head_sha`, `base_sha`, and whether `HEAD` was switched.

  Raises:
    RepoHostError: On fork MRs, unsafe `.git` metadata, missing merge-base
      ancestry, or `git checkout` failures.
  """
  if change_context.is_fork is not False:
    mr_ref = (
        f"!{change_context.change_id}"
        if change_context.change_id
        else "this merge request"
    )
    raise RepoHostError(
        f"Refusing to check out merge request {mr_ref}: fork merge requests"
        " are not supported, or the source and target project IDs could not"
        " be verified. If this is a same-project merge request, ensure"
        " CI_MERGE_REQUEST_SOURCE_PROJECT_ID and CI_MERGE_REQUEST_PROJECT_ID"
        " (or CI_PROJECT_ID) are set."
    )
  repo_path = _validate_repo_git_dir(repo_dir)
  head = _resolve_mr_commit(repo_path, change_context.head_sha, "head_sha")
  base = _resolve_mr_commit(repo_path, change_context.base_sha, "base_sha")
  _verify_merge_base_ancestry(repo_path, base, head)
  switched = _detach_head_if_needed(repo_path, head)
  return CheckoutOutcome(head_sha=head, base_sha=base, switched_head=switched)


# Governing: docs/openspec/specs/tech/components/gitlab/spec.md#req-0006
def _validate_repo_git_dir(repo_dir: Path | str) -> Path:
  """Validates `repo_dir` and `.git` symlink/metadata boundaries."""
  if not isinstance(repo_dir, (Path, str)):
    raise RepoHostError(
        f"Invalid repository path {repo_dir!r}: expected a filesystem path"
        " string or Path."
    )
  raw_str = str(repo_dir)
  if not raw_str.strip() or "\x00" in raw_str:
    raise RepoHostError(
        "Repository path is empty or contains NUL bytes; check CI_PROJECT_DIR."
    )
  raw_path = Path(repo_dir)
  if raw_path.is_symlink():
    raise RepoHostError(
        f"Refusing to use symlinked repository directory {raw_path}; pass the"
        " real clone directory instead."
    )
  try:
    repo_path = raw_path.resolve()
  except (OSError, RuntimeError) as err:
    raise RepoHostError(
        f"Failed to resolve repository path {raw_path}: {err}"
    ) from err
  if not repo_path.is_dir():
    raise RepoHostError(
        f"Repository directory does not exist: {repo_path}. Ensure the job"
        " clones the repository before running CodeMender (GIT_STRATEGY:"
        " clone)."
    )

  git_dir = repo_path / ".git"
  if git_dir.is_symlink():
    raise RepoHostError(
        f"Refusing to use repository at {repo_path} because .git is a symlink"
        f" ({git_dir})."
    )
  if git_dir.is_file():
    raise RepoHostError(
        f"Git worktree checkouts (.git file at {git_dir}) are not supported;"
        " use a standalone clone (GIT_STRATEGY: clone)."
    )
  if not git_dir.is_dir():
    raise RepoHostError(
        f"No .git directory found in {repo_path}. Ensure GitLab Runner cloned"
        " the repository (set GIT_STRATEGY: clone, not none)."
    )

  for name in ("config", "config.worktree", "shallow"):
    if (git_dir / name).is_symlink():
      raise RepoHostError(
          f"Refusing to use repository at {repo_path} because .git/{name} is"
          " a symlink."
      )
  if (git_dir / "config.worktree").exists():
    raise RepoHostError(
        f"Refusing to use repository at {repo_path} because"
        " .git/config.worktree is present; per-worktree Git configs are not"
        " supported."
    )
  return repo_path


# Governing: docs/openspec/specs/tech/components/gitlab/spec.md#req-0006
def _run_git(
    repo_path: Path,
    args: Sequence[str],
) -> tuple[int, str, str]:
  """Runs `safe_git_run` and translates OS launch errors to `RepoHostError`."""
  try:
    proc = safe_git_run(args, cwd=repo_path)
  except OSError as err:
    subcmd = f"git {args[0]}" if args else "git"
    raise RepoHostError(
        f"Failed to run local '{subcmd}' in {repo_path}"
        f" (is git installed on PATH?): {err}"
    ) from err
  return (
      proc.returncode,
      proc.stdout.decode("utf-8", errors="replace"),
      proc.stderr.decode("utf-8", errors="replace"),
  )


# Governing: docs/openspec/specs/tech/components/gitlab/spec.md#req-0006
def _resolve_mr_commit(
    repo_path: Path,
    raw_sha: str,
    field_name: str,
) -> str:
  """Verifies that `raw_sha` is a valid hex SHA present in `repo_path`."""
  label, env_hint = _COMMIT_FIELD_LABELS.get(
      field_name, (field_name, field_name)
  )
  cleaned = (raw_sha or "").strip()
  if not _SHA_RE.match(cleaned):
    raise RepoHostError(
        f"Invalid {label} ({field_name}={raw_sha!r}): expected a 7-64"
        f" character hex commit SHA (check {env_hint})."
    )
  rc, stdout, raw_stderr = _run_git(
      repo_path,
      [
          "rev-parse",
          "--verify",
          "--quiet",
          "--end-of-options",
          f"{cleaned}^{{commit}}",
      ],
  )
  resolved = stdout.strip()
  if rc != 0 or not resolved:
    stderr = raw_stderr.strip()
    if stderr:
      raise RepoHostError(
          f"Git failed while verifying {label} {cleaned} ({field_name}):"
          f" {stderr}"
      )
    raise RepoHostError(
        f"The {label} {cleaned} ({field_name}, from {env_hint}) is missing"
        " from the local Git clone because the clone is too shallow."
        ' Increase git_depth (GIT_DEPTH) or set git_depth: "0" to fetch full'
        " history."
    )
  return resolved


# Governing: docs/openspec/specs/tech/components/gitlab/spec.md#req-0006
def _verify_merge_base_ancestry(
    repo_path: Path,
    base_sha: str,
    head_sha: str,
) -> None:
  """Verifies that `base_sha` and `head_sha` share a local common ancestor."""
  rc, stdout, _ = _run_git(
      repo_path,
      ["merge-base", "--all", "--end-of-options", base_sha, head_sha],
  )
  merge_bases = [
      line.strip().lower() for line in stdout.splitlines() if line.strip()
  ]
  if rc != 0 or not merge_bases:
    raise RepoHostError(
        f"Cannot find a common ancestor between merge request diff-base"
        f" {base_sha} and source commit {head_sha} in the local Git clone"
        " (the clone is too shallow or the branches have unrelated"
        ' histories). Increase git_depth (GIT_DEPTH) or set git_depth: "0"'
        " to fetch full history."
    )


# Governing: docs/openspec/specs/tech/components/gitlab/spec.md#req-0006
def _detach_head_if_needed(
    repo_path: Path,
    resolved_head: str,
) -> bool:
  """Switches HEAD to `resolved_head` when GitLab checked out a merge commit.

  In merged-results pipelines, GitLab Runner checks out a temporary merge
  commit combining the target and source branches. Switching back to the MR
  source commit ensures we scan the author's actual code and that inline
  suggestion line numbers match the MR's Changes tab.
  """
  head_rc, head_stdout, head_stderr = _run_git(
      repo_path,
      ["rev-parse", "--verify", "--quiet", "--end-of-options", "HEAD^{commit}"],
  )
  current_head = head_stdout.strip()
  if head_rc != 0 or not current_head:
    detail = head_stderr.strip()
    suffix = f": {detail}" if detail else "."
    raise RepoHostError(
        f"Could not determine the current HEAD commit in {repo_path}"
        f" (repository may have no commits or a corrupt HEAD){suffix}"
    )
  if current_head == resolved_head:
    return False
  # `--force` clears files from the temporary merge commit; `--` disambiguates
  # `resolved_head` as a commit rather than a file path.
  checkout_rc, _, checkout_stderr = _run_git(
      repo_path,
      ["checkout", "--quiet", "--detach", "--force", resolved_head, "--"],
  )
  if checkout_rc != 0:
    detail = checkout_stderr.strip() or f"exit code {checkout_rc}"
    raise RepoHostError(
        f"Failed to switch repository checkout from {current_head} to"
        f" merge request source commit {resolved_head}: {detail}"
    )
  return True
