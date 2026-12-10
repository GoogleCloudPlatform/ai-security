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
# Governing: docs/openspec/specs/tech/components/launcher/spec.md#req-0002
# Governing: docs/openspec/specs/tech/components/worker/spec.md#req-0004
# Governing: docs/openspec/specs/tech/systems/codemender-runner/spec.md#req-0005
# Governing: docs/openspec/specs/tech/systems/distributed-execution-and-transit/spec.md#req-0003
# Governing: docs/openspec/specs/tech/systems/security-and-trust-zones/spec.md#req-0003
"""Safe repository archive packaging, extraction, and flattening helpers."""

from collections.abc import Mapping, Sequence
import configparser
import io
import os
from pathlib import Path, PurePosixPath
import shutil
import stat
import subprocess
import tarfile
import tempfile
from typing import Any

from launcher.validators import ValidationError, check_git_ref
import yaml

__all__ = [
    "create_repo_archive_excluding_sensitive_files",
    "create_repo_bundle",
    "flatten_repo_if_nested",
    "safe_git_run",
    "unpack_tar_gz_preserving_permissions",
]

_EXCLUDE_PATHS = frozenset(
    {".cm_project", ".exploit", ".codemender-cache", "__pycache__"}
)
_CODEMENDER_CONFIG_NAMES = (
    ".codemender.yaml",
    ".codemender.yml",
    "codemender.yaml",
    "codemender.yml",
)
_CODEMENDER_CONFIG_FILES = frozenset(_CODEMENDER_CONFIG_NAMES)
_GIT_CONFIG_TEMPLATE = (
    "{extensions}[core]\n"
    "\trepositoryformatversion = {format_version}\n"
    "\tfilemode = true\n"
    "\tbare = false\n"
)
_DEFAULT_GIT_CONFIG = _GIT_CONFIG_TEMPLATE.format(
    extensions="", format_version="0"
).encode("utf-8")


def _generate_git_config_allowlist(
    orig_config_text: str | None = None,
) -> bytes:
  """Builds a minimal `.git/config` containing only safe format settings.

  Args:
    orig_config_text: Raw `.git/config` text from the source repository.

  Returns:
    UTF-8 `.git/config` bytes with only allowlisted format and extension keys.
  """
  if not orig_config_text:
    return _DEFAULT_GIT_CONFIG

  parser = configparser.ConfigParser(
      allow_no_value=True, strict=False, interpolation=None
  )
  try:
    parser.read_string(orig_config_text)
  except configparser.Error:
    return _DEFAULT_GIT_CONFIG

  version = (
      parser.get("core", "repositoryformatversion", fallback="") or ""
  ).strip()
  format_version = version if version.isdigit() and version.isascii() else "0"

  ext_lines: list[str] = []
  for key in ("objectformat", "refstorage"):
    ext_value = (parser.get("extensions", key, fallback="") or "").strip()
    if ext_value.isalnum() and ext_value.isascii():
      ext_lines.append(f"\t{key} = {ext_value}")

  if ext_lines and format_version == "0":
    format_version = "1"

  extensions = "\n".join(["[extensions]", *ext_lines, ""]) if ext_lines else ""
  return _GIT_CONFIG_TEMPLATE.format(
      extensions=extensions, format_version=format_version
  ).encode("utf-8")


def _tar_filter_excluding_sensitive_files(
    member: tarfile.TarInfo,
) -> tarfile.TarInfo | None:
  """Tar filter excluding sensitive and unwanted files per REQ-0002."""
  parts = member.name.replace("\\", "/").strip("/").split("/")
  for part in parts:
    if part in _EXCLUDE_PATHS or part.startswith("gha-creds-"):
      return None
  # Strip .git/hooks entirely
  if len(parts) >= 2 and parts[0] == ".git" and parts[1] == "hooks":
    return None
  # Strip .git/objects/info/alternates
  if (
      len(parts) >= 4
      and parts[0] == ".git"
      and parts[1] == "objects"
      and parts[2] == "info"
      and parts[3] == "alternates"
  ):
    return None
  # Strip .codemender/command_policy.yaml
  if parts == [".codemender", "command_policy.yaml"] or (
      len(parts) >= 2
      and parts[0] == ".codemender"
      and parts[1] == "command_policy.yaml"
  ):
    return None
  return member


_BASE_SAFE_GIT_ARGS: tuple[str, ...] = (
    "-c",
    "core.hooksPath=/dev/null",
    "-c",
    "core.fsmonitor=false",
    "-c",
    "submodule.recurse=false",
    "-c",
    "diff.external=",
    "-c",
    "diff.textconv=false",
    "-c",
    "commit.gpgsign=false",
)


# Governing: docs/openspec/specs/tech/components/launcher/spec.md#req-0002
# Governing: docs/openspec/specs/tech/systems/security-and-trust-zones/spec.md#req-0003
def safe_git_run(
    args: Sequence[str],
    *,
    cwd: Path | str,
    check: bool = False,
) -> subprocess.CompletedProcess[bytes]:
  """Executes `git` with a scrubbed environment and safe configuration flags."""
  safe_dir = Path(cwd).resolve().as_posix()
  git_env = {
      "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
      "HOME": os.environ.get("HOME", tempfile.gettempdir()),
      "LANG": "C.UTF-8",
      "GIT_TERMINAL_PROMPT": "0",
      "GIT_CONFIG_NOSYSTEM": "1",
      "GIT_CONFIG_GLOBAL": "/dev/null",
      "GIT_OPTIONAL_LOCKS": "0",
      "GIT_AUTHOR_NAME": "codemender",
      "GIT_AUTHOR_EMAIL": "codemender@users.noreply.github.com",
      "GIT_COMMITTER_NAME": "codemender",
      "GIT_COMMITTER_EMAIL": "codemender@users.noreply.github.com",
  }

  cmd = [
      "git",
      *_BASE_SAFE_GIT_ARGS,
      "-c",
      f"safe.directory={safe_dir}",
      *args,
  ]
  return subprocess.run(
      cmd,
      cwd=cwd,
      stdin=subprocess.DEVNULL,
      capture_output=True,
      env=git_env,
      check=check,
  )


_safe_git_run = safe_git_run


def _add_git_dir(tar: tarfile.TarFile, git_dir: Path) -> None:
  """Adds explicit allowlisted .git metadata to the archive."""
  tar_git_info = tarfile.TarInfo(name=".git")
  tar_git_info.type = tarfile.DIRTYPE
  tar_git_info.mode = 0o755
  tar.addfile(tar_git_info)

  # 1. Allowlisted config
  config_path = git_dir / "config"
  orig_cfg = ""
  if config_path.is_file():
    orig_cfg = config_path.read_text(encoding="utf-8", errors="replace")
  allowlist_bytes = _generate_git_config_allowlist(orig_cfg)
  cfg_info = tarfile.TarInfo(name=".git/config")
  cfg_info.size = len(allowlist_bytes)
  cfg_info.mode = config_path.stat().st_mode if config_path.is_file() else 0o644
  cfg_info.mtime = (
      int(config_path.stat().st_mtime)
      if config_path.is_file()
      else int(git_dir.stat().st_mtime)
  )
  tar.addfile(cfg_info, io.BytesIO(allowlist_bytes))

  # 2. Allowlisted files
  for filename in ("HEAD", "FETCH_HEAD", "index", "packed-refs", "shallow"):
    file_path = git_dir / filename
    if file_path.is_file():
      tar.add(str(file_path), arcname=f".git/{filename}", recursive=False)

  # 3. Allowlisted directories
  for dirname in ("refs", "objects", "reftable"):
    dir_path = git_dir / dirname
    if dir_path.is_dir():
      tar.add(
          str(dir_path),
          arcname=f".git/{dirname}",
          recursive=True,
          filter=_tar_filter_excluding_sensitive_files,
      )


def _is_safe_project_path(p: Any, repo_path: Path) -> bool:
  """Validates that a project path does not escape the repository."""
  if not isinstance(p, str) or not p.strip():
    return False
  p_raw = p.strip()
  if "\\" in p_raw:
    return False
  norm_p = p_raw.replace("\\", "/")
  posix_p = PurePosixPath(norm_p)
  if posix_p.is_absolute() or ".." in posix_p.parts or not posix_p.parts:
    return False

  resolved_repo = repo_path.resolve()
  curr = repo_path
  for part in posix_p.parts:
    if part in (".", ""):
      continue
    curr = curr / part
    if curr.is_symlink():
      try:
        resolved_link = curr.resolve()
        if not resolved_link.is_relative_to(resolved_repo):
          return False
      except (OSError, RuntimeError, ValueError):
        return False
  return True


def _check_submodules_and_partial_clones(
    repo_path: Path, git_dir: Path | None
) -> None:
  """Validates that repository snapshot contains no submodules or partial clones."""
  if (repo_path / ".gitmodules").exists() or (
      git_dir and (git_dir / "modules").exists()
  ):
    raise ValidationError("Submodules detected in repository snapshot.")
  if git_dir:
    git_config_path = git_dir / "config"
    if git_config_path.exists():
      parser = configparser.ConfigParser(
          allow_no_value=True, strict=False, interpolation=None
      )
      try:
        parser.read_string(
            git_config_path.read_text(encoding="utf-8", errors="replace")
        )
      except configparser.Error as exc:
        raise ValidationError(
            f"Failed to parse git config in repository snapshot: {exc}"
        ) from exc

      if parser.has_section("extensions") and parser.has_option(
          "extensions", "partialclone"
      ):
        raise ValidationError("Partial clone detected in repository snapshot.")

      if parser.has_option("core", "partialclonefilter") or (
          parser.get("core", "promisor", fallback="").lower() in ("true", "1")
      ):
        raise ValidationError("Partial clone detected in repository snapshot.")

      for sec in parser.sections():
        if sec.lower().startswith("remote ") or sec.lower() == "remote":
          if parser.get(sec, "promisor", fallback="").lower() in (
              "true",
              "1",
          ) or parser.has_option(sec, "partialclonefilter"):
            raise ValidationError(
                "Partial clone detected in repository snapshot."
            )


def _check_symlink_and_device_boundaries(repo_path: Path) -> None:
  """Validates that repository contains no escaping symlinks, loops, or devices."""
  for root_str, dirs, files in os.walk(repo_path, followlinks=False):
    root = Path(root_str)
    dirs[:] = [
        d
        for d in dirs
        if d not in _EXCLUDE_PATHS
        and not (root == repo_path / ".git" and d == "hooks")
    ]
    for name in (*dirs, *files):
      if name in _EXCLUDE_PATHS or name.startswith("gha-creds-"):
        continue
      if root == repo_path / ".git" and name == "hooks":
        continue
      p = root / name
      try:
        st = p.lstat()
      except OSError as exc:
        raise ValidationError(
            f"Cannot access repository path {p}: {exc}"
        ) from exc
      mode = st.st_mode
      if (
          stat.S_ISCHR(mode)
          or stat.S_ISBLK(mode)
          or stat.S_ISFIFO(mode)
          or stat.S_ISSOCK(mode)
      ):
        raise ValidationError(
            f"Special device or FIFO file rejected in repository: {p}"
        )
      if stat.S_ISLNK(mode):
        raw_link = os.readlink(p)
        posix_link = PurePosixPath(raw_link)
        if (
            posix_link.is_absolute()
            or raw_link.startswith(("/", "\\"))
            or "\\" in raw_link
        ):
          raise ValidationError(
              f"Absolute symlink target rejected: {p} -> {raw_link}"
          )
        curr = p.parent
        for part in raw_link.replace("\\", "/").split("/"):
          if not part or part == ".":
            continue
          if part == "..":
            parent = curr.parent
            if parent == curr or not parent.is_relative_to(repo_path):
              raise ValidationError(
                  f"Symlink {p} escapes repository root via '..': {raw_link}"
              )
            curr = parent
          else:
            curr = curr / part
        try:
          os.stat(p)
          resolved = p.resolve()
        except OSError as exc:
          if getattr(
              exc, "errno", None
          ) == 40 or "Too many levels of symbolic links" in str(exc):
            raise ValidationError(
                f"Symlink loop detected at {p}: {exc}"
            ) from exc
          resolved = p.resolve()
        except RuntimeError as exc:
          raise ValidationError(f"Symlink loop detected at {p}: {exc}") from exc
        if not resolved.is_relative_to(repo_path):
          raise ValidationError(
              f"Symlink {p} resolves outside repository root {repo_path}."
          )


# Governing: docs/openspec/specs/tech/components/launcher/spec.md#req-0002
# Governing: docs/openspec/specs/tech/systems/security-and-trust-zones/spec.md#req-0003
def create_repo_bundle(
    repo_dir: Path | str,
    base_ref: str | None,
    dest_path: Path | str,
) -> Path:
  """Packages repository commits and ref tips into a self-contained Git bundle.

  When ``base_ref`` is provided, packages both ``HEAD`` and ``base_ref`` so
  differential scanning has the required ancestry graph inside the sandbox.
  When ``base_ref`` is ``None``, packages ``HEAD`` alone (supporting shallow
  ``--depth 1`` verify checkouts).

  Args:
    repo_dir: Path to the target Git repository to package.
    base_ref: Valid Git ref for diff base commit, or ``None`` for HEAD-only
      bundling.
    dest_path: Destination path for the generated `.bundle` archive.

  Returns:
    Resolved Path to the created Git bundle file.

  Raises:
    ValidationError: If repository does not exist, submodules or partial clones
      are detected, worktree pointer files are used, or git ancestry check
      fails.
  """
  if base_ref is not None:
    check_git_ref(base_ref, field_name="base_ref")

  repo_path = Path(repo_dir).expanduser().resolve()
  if not repo_path.exists() or not repo_path.is_dir():
    raise ValidationError(f"Repository directory does not exist: {repo_path}")

  out_path = Path(dest_path).expanduser().resolve()
  out_path.parent.mkdir(parents=True, exist_ok=True)

  git_entry = repo_path / ".git"
  git_dir: Path | None = None
  if git_entry.is_dir():
    git_dir = git_entry
  elif git_entry.is_file():
    raise ValidationError("Git worktree pointer files are not supported.")
  else:
    raise ValidationError(f"Repository is not a Git repository: {repo_path}")

  _check_submodules_and_partial_clones(repo_path, git_dir)
  _check_symlink_and_device_boundaries(repo_path)

  bundle_refs = ["HEAD"]
  if base_ref is not None:
    effective_base_ref = base_ref.strip()

    rev_check = safe_git_run(
        [
            "rev-parse",
            "--verify",
            "--end-of-options",
            f"{effective_base_ref}^{{commit}}",
        ],
        cwd=repo_path,
    )
    if rev_check.returncode != 0:
      stderr = rev_check.stderr.decode("utf-8", errors="replace")
      raise ValidationError(
          f"Unexpected git error while reading base_ref"
          f" {effective_base_ref!r}: {stderr.strip()}"
      )

    merge_base = safe_git_run(
        [
            "merge-base",
            "--end-of-options",
            effective_base_ref,
            "HEAD",
        ],
        cwd=repo_path,
    )
    if merge_base.returncode != 0:
      raise ValidationError(
          f"Base ref {effective_base_ref!r} has no common merge-base with HEAD"
          " (shallow clone missing history)."
      )
    bundle_refs.append(effective_base_ref)

  with tempfile.TemporaryDirectory() as tmp_dir:
    tmp_bundle = Path(tmp_dir) / "repo.bundle"
    bundle_res = safe_git_run(
        ["bundle", "create", str(tmp_bundle), *bundle_refs],
        cwd=repo_path,
    )
    if bundle_res.returncode != 0:
      stderr = bundle_res.stderr.decode("utf-8", errors="replace")
      raise ValidationError(f"Failed to create git bundle: {stderr.strip()}")

    tmp_dest = out_path.with_name(f"{out_path.name}.tmp.{os.getpid()}")
    shutil.copy2(tmp_bundle, tmp_dest)
    tmp_dest.replace(out_path)

  return out_path


# Governing: SPEC-LAUNCHER/REQ-0002, docs/openspec/specs/tech/systems/security-and-trust-zones/spec.md#req-0003
def create_repo_archive_excluding_sensitive_files(
    repo_dir: Path | str,
    dest_path: Path | str,
    base_ref: str,
) -> Path:
  """Packages repository into .tar.gz excluding sensitive credentials and hooks.

  Args:
    repo_dir: Path to the target Git repository to package.
    dest_path: Destination path for the generated `.tar.gz` archive.
    base_ref: Valid Git ref for diff base commit pinning.

  Returns:
    Resolved Path to the created archive.

  Raises:
    ValidationError: If `base_ref` is invalid, submodules or partial clones are
      detected, symlink escape or cycle is found, worktree pointer files are
      used, or git ancestry check fails.
  """
  check_git_ref(base_ref, field_name="base_ref")

  repo_path = Path(repo_dir).resolve()
  out_path = Path(dest_path).resolve()
  out_path.parent.mkdir(parents=True, exist_ok=True)

  # Resolve git directory
  git_entry = repo_path / ".git"
  git_dir: Path | None = None
  if git_entry.is_dir():
    git_dir = git_entry
  elif git_entry.is_file():
    raise ValidationError("Git worktree pointer files are not supported.")

  # 1. Submodule and partial clone guards (REQ-0002 #6, security-and-trust-zones #req-0003)
  _check_submodules_and_partial_clones(repo_path, git_dir)

  # 2. Symlink boundary and special device checks (REQ-0002 #4)
  _check_symlink_and_device_boundaries(repo_path)

  # 3. Base-commit CodeMender configuration pinning (REQ-0002 #3, security-and-trust-zones #req-0003)
  pinned_configs: dict[str, bytes] = {}
  effective_base_ref = base_ref.strip()

  if git_dir:
    rev_check = _safe_git_run(
        [
            "rev-parse",
            "--verify",
            "--end-of-options",
            f"{effective_base_ref}^{{commit}}",
        ],
        cwd=repo_path,
    )
    if rev_check.returncode != 0:
      stderr = rev_check.stderr.decode("utf-8", errors="replace")
      raise ValidationError(
          "Unexpected git error while reading base_ref"
          f" {effective_base_ref!r}: {stderr.strip()}"
      )

    # Verify git merge-base ancestry to HEAD per REQ-0002 Gate 8
    merge_base = _safe_git_run(
        [
            "merge-base",
            "--end-of-options",
            effective_base_ref,
            "HEAD",
        ],
        cwd=repo_path,
    )
    if merge_base.returncode != 0:
      raise ValidationError(
          f"Base ref {effective_base_ref!r} has no common merge-base with"
          " HEAD (shallow clone missing history)."
      )
    for config_name in _CODEMENDER_CONFIG_NAMES:
      try:
        proc = _safe_git_run(
            [
                "cat-file",
                "-p",
                "--end-of-options",
                f"{effective_base_ref}:{config_name}",
            ],
            cwd=repo_path,
        )
      except FileNotFoundError as exc:
        raise ValidationError(f"Git executable not found: {exc}") from exc
      except OSError as exc:
        raise ValidationError(f"Failed to execute git: {exc}") from exc

      if proc.returncode == 0:
        raw_config_bytes = proc.stdout
        try:
          parsed = yaml.safe_load(raw_config_bytes)
        except Exception as exc:
          raise ValidationError(
              f"Failed to parse {config_name} from base_ref"
              f" {effective_base_ref!r}: {exc}"
          ) from exc

        if isinstance(parsed, dict):
          disallowed_keys = [
              k for k in parsed if k not in ("scan", "project_paths")
          ]
          unsafe_paths = False
          if "project_paths" in parsed:
            if not isinstance(parsed["project_paths"], list):
              unsafe_paths = True
            else:
              for p in parsed["project_paths"]:
                if not _is_safe_project_path(p, repo_path):
                  unsafe_paths = True
                  break

          if not disallowed_keys and not unsafe_paths:
            # Preserve original bytes and formatting to prevent false-positive git diffs
            cleaned_bytes = raw_config_bytes
          else:
            filtered: dict[str, Any] = {}
            for key in ("scan", "project_paths"):
              if key in parsed:
                filtered[key] = parsed[key]
            if "project_paths" in filtered and isinstance(
                filtered["project_paths"], list
            ):
              safe_paths = []
              for p in filtered["project_paths"]:
                if _is_safe_project_path(p, repo_path):
                  safe_paths.append(p.strip())
              filtered["project_paths"] = safe_paths
            cleaned_bytes = yaml.safe_dump(filtered, sort_keys=False).encode(
                "utf-8"
            )
        elif parsed is None:
          cleaned_bytes = raw_config_bytes
        else:
          cleaned_bytes = b"{}\n"
        pinned_configs[config_name] = cleaned_bytes
      else:
        stderr = proc.stderr.decode("utf-8", errors="replace")
        stderr_lower = stderr.lower()
        if (
            "does not exist in" in stderr_lower
            or "exists on disk, but not in" in stderr_lower
            or "not a valid object name" in stderr_lower
        ):
          # File simply not present in base_ref; skip
          pass
        else:
          raise ValidationError(
              f"Unexpected git error while reading {config_name} from"
              f" {effective_base_ref!r}: {stderr.strip()}"
          )

  if len(pinned_configs) > 1:
    raise ValidationError(
        "Multiple CodeMender configuration files detected in base_ref: "
        + ", ".join(sorted(pinned_configs.keys()))
    )

  def _tar_filter(member: tarfile.TarInfo) -> tarfile.TarInfo | None:
    item = _tar_filter_excluding_sensitive_files(member)
    if item is None:
      return None
    parts = item.name.replace("\\", "/").strip("/").split("/")
    if len(parts) == 1 and parts[0] in _CODEMENDER_CONFIG_FILES:
      return None
    return item

  with tempfile.TemporaryDirectory() as tmp_dir:
    staging_path = Path(tmp_dir) / "staging_repo"

    def _ignore_staging_copy(src: str, names: list[str]) -> set[str]:
      ignored: set[str] = set()
      src_p = Path(src)
      for name in names:
        p = src_p / name
        if git_dir and (
            p == git_dir / "hooks"
            or p == git_dir / "config"
            or p == git_dir / "objects" / "info" / "alternates"
        ):
          ignored.add(name)
        elif name in _EXCLUDE_PATHS or name.startswith("gha-creds-"):
          ignored.add(name)
        elif out_path == p or (
            out_path.is_relative_to(repo_path) and p == out_path
        ):
          ignored.add(name)
      return ignored

    def _copy_or_link(
        src: str, dst: str, *, follow_symlinks: bool = True
    ) -> None:
      try:
        os.link(src, dst, follow_symlinks=follow_symlinks)
      except OSError:
        shutil.copy2(src, dst, follow_symlinks=follow_symlinks)

    shutil.copytree(
        repo_path,
        staging_path,
        symlinks=True,
        ignore=_ignore_staging_copy,
        copy_function=_copy_or_link,
    )

    staging_git_dir = staging_path / ".git"
    if staging_git_dir.is_dir():
      staging_config_path = staging_git_dir / "config"
      orig_cfg = ""
      orig_mode = 0o644
      if git_dir and (git_dir / "config").is_file():
        cfg_file = git_dir / "config"
        orig_cfg = cfg_file.read_text(encoding="utf-8", errors="replace")
        try:
          orig_mode = cfg_file.stat().st_mode
        except OSError:
          pass
      elif staging_config_path.is_file():
        orig_cfg = staging_config_path.read_text(
            encoding="utf-8", errors="replace"
        )
        try:
          orig_mode = staging_config_path.stat().st_mode
        except OSError:
          pass

      allowlist_bytes = _generate_git_config_allowlist(orig_cfg)
      staging_config_path.unlink(missing_ok=True)
      staging_config_path.write_bytes(allowlist_bytes)
      try:
        staging_config_path.chmod(orig_mode & 0o777)
      except OSError:
        pass

      _safe_git_run(
          ["checkout", "--detach", "HEAD"],
          cwd=staging_path,
      )

      _safe_git_run(
          [
              "rm",
              "--cached",
              "-r",
              "--ignore-unmatch",
              ".codemender/command_policy.yaml",
              "__pycache__",
              ".cm_project",
              ".exploit",
              ".codemender-cache",
          ],
          cwd=staging_path,
      )

      ls_creds = _safe_git_run(
          ["ls-files", "gha-creds-*"],
          cwd=staging_path,
      )
      if ls_creds.returncode == 0 and ls_creds.stdout.strip():
        _safe_git_run(
            ["rm", "--cached", "--ignore-unmatch", "gha-creds-*"],
            cwd=staging_path,
        )

      (staging_path / ".codemender" / "command_policy.yaml").unlink(
          missing_ok=True
      )

      if pinned_configs:
        for cfg_name, cfg_bytes in pinned_configs.items():
          cfg_file = staging_path / cfg_name
          if cfg_file.exists():
            cfg_file.unlink()
          cfg_file.write_bytes(cfg_bytes)
          _safe_git_run(
              ["add", "-f", cfg_name],
              cwd=staging_path,
          )
        for other_cfg in _CODEMENDER_CONFIG_NAMES:
          if other_cfg not in pinned_configs:
            (staging_path / other_cfg).unlink(missing_ok=True)
            _safe_git_run(
                ["rm", "--cached", "--ignore-unmatch", other_cfg],
                cwd=staging_path,
            )
      else:
        for other_cfg in _CODEMENDER_CONFIG_NAMES:
          (staging_path / other_cfg).unlink(missing_ok=True)
          _safe_git_run(
              ["rm", "--cached", "--ignore-unmatch", other_cfg],
              cwd=staging_path,
          )

      diff_proc = _safe_git_run(
          [
              "diff-index",
              "--quiet",
              "--cached",
              "HEAD",
              "--",
          ],
          cwd=staging_path,
      )
      if diff_proc.returncode != 0:
        _safe_git_run(
            [
                "commit",
                "-m",
                "codemender snapshot [pinned config]",
            ],
            cwd=staging_path,
        )

    tmp_tar = Path(tmp_dir) / "archive.tar.gz"
    with tarfile.open(tmp_tar, "w:gz") as tar:
      for entry in sorted(staging_path.iterdir(), key=lambda p: p.name):
        name = entry.name
        if name in _EXCLUDE_PATHS or name.startswith("gha-creds-"):
          continue
        if name in _CODEMENDER_CONFIG_FILES:
          # Repository configs are strictly pinned to base_ref; skip working-tree copy
          continue
        if name == ".codemender":
          # Exclude .codemender/command_policy.yaml, credentials, and excluded paths
          for root_str, dirs, files in os.walk(entry):
            root = Path(root_str)
            dirs[:] = [
                d
                for d in dirs
                if d not in _EXCLUDE_PATHS and not d.startswith("gha-creds-")
            ]
            for d in dirs:
              d_path = root / d
              d_info = tar.gettarinfo(
                  str(d_path), arcname=str(d_path.relative_to(staging_path))
              )
              if _tar_filter(d_info) is None:
                continue
              tar.addfile(d_info)
            for f in files:
              if (
                  f == "command_policy.yaml"
                  or f in _EXCLUDE_PATHS
                  or f.startswith("gha-creds-")
              ):
                continue
              f_path = root / f
              rel_f = f_path.relative_to(staging_path)
              t_info = tar.gettarinfo(str(f_path), arcname=str(rel_f))
              if _tar_filter(t_info) is None:
                continue
              if t_info.issym() or t_info.islnk():
                tar.addfile(t_info)
              else:
                with f_path.open("rb") as fh:
                  tar.addfile(t_info, fh)
        elif name == ".git" and staging_git_dir.is_dir():
          _add_git_dir(tar, staging_git_dir)
        else:
          tar.add(
              str(entry),
              arcname=name,
              filter=_tar_filter,
              recursive=True,
          )

      for cfg_name, cfg_bytes in sorted(pinned_configs.items()):
        t_info = tarfile.TarInfo(name=cfg_name)
        t_info.size = len(cfg_bytes)
        cfg_local = staging_path / cfg_name
        if cfg_local.exists():
          try:
            st = cfg_local.stat()
            t_info.mode = st.st_mode
            t_info.mtime = int(st.st_mtime)
          except OSError:
            t_info.mode = 0o644
            t_info.mtime = int(staging_path.stat().st_mtime)
        else:
          t_info.mode = 0o644
          t_info.mtime = int(staging_path.stat().st_mtime)
        tar.addfile(t_info, io.BytesIO(cfg_bytes))
    shutil.copyfile(tmp_tar, out_path)
  return out_path


def _validate_tar_member(member: tarfile.TarInfo, abs_dest: Path) -> Path:
  """Validates a single tar member before extraction, returning its target path.

  Args:
    member: Tar member metadata to inspect.
    abs_dest: Canonical resolved path of the destination directory.

  Returns:
    Normalized target `Path` inside `abs_dest`.

  Raises:
    ValueError: If the member has an unsafe path, link target, or file type.
  """
  name = member.name
  if not isinstance(name, str) or not name or "\x00" in name:
    raise ValueError(f"Invalid tar member name: {name!r}")

  posix_name = PurePosixPath(name)
  if posix_name.is_absolute() or name.startswith(("/", "\\")) or "\\" in name:
    raise ValueError(f"Absolute or backslash path in tar archive: {name!r}")

  if ".." in posix_name.parts or ".." in name.split("/"):
    raise ValueError(f"Path traversal ('..') in tar archive member: {name!r}")

  target_path = abs_dest.joinpath(*posix_name.parts)
  real_target = target_path.resolve()
  if not target_path.is_relative_to(abs_dest) or not real_target.is_relative_to(
      abs_dest
  ):
    raise ValueError(
        f"Tar member {name!r} resolves outside destination directory."
    )
  if target_path == abs_dest and not member.isdir():
    raise ValueError(
        f"Tar member {name!r} targets destination root but is not a directory."
    )

  if member.ischr() or member.isblk() or member.isfifo() or member.isdev():
    raise ValueError(
        f"Special device or FIFO file rejected in tar archive: {name!r}"
    )

  if member.issym() or member.islnk():
    linkname = member.linkname
    if not isinstance(linkname, str) or not linkname or "\x00" in linkname:
      raise ValueError(
          f"Invalid link target for tar member {name!r}: {linkname!r}"
      )
    posix_link = PurePosixPath(linkname)
    if (
        posix_link.is_absolute()
        or linkname.startswith(("/", "\\"))
        or "\\" in linkname
    ):
      raise ValueError(
          f"Absolute link target in tar member {name!r}: {linkname!r}"
      )
    link_base = target_path.parent if member.issym() else abs_dest
    real_link_target = (link_base / linkname).resolve()
    if not real_link_target.is_relative_to(abs_dest):
      raise ValueError(
          f"Link target {linkname!r} for tar member {name!r} escapes"
          " destination directory."
      )
  elif not (member.isfile() or member.isdir()):
    raise ValueError(
        f"Unsupported tar member type {member.type!r} for {name!r}."
    )

  return target_path


def _resolve_archive_path(
    base_dir: Path,
    rel_path: str,
    abs_dest: Path,
    archive_links: dict[Path, tuple[Path, str]],
    active_links: frozenset[Path] = frozenset(),
    depth: int = 0,
    forbid_symlinks: frozenset[Path] = frozenset(),
) -> Path:
  """Resolves `rel_path` from `base_dir` step-by-step across archive links.

  Args:
    base_dir: Starting directory inside `abs_dest` for resolving `rel_path`.
    rel_path: Relative link target path string.
    abs_dest: Canonical resolved path of the destination root directory.
    archive_links: Mapping of archive link paths to `(link_base, linkname)`.
    active_links: Set of link paths currently being resolved (for cycle checks).
    depth: Current recursion depth across chained archive links.
    forbid_symlinks: Optional set of symlink paths that MUST NOT be targeted or
      traversed (used to forbid hardlinks from targeting symlinks).

  Returns:
    Fully resolved target `Path` inside `abs_dest`.

  Raises:
    ValueError: If any intermediate hop escapes `abs_dest`, forms a symlink
      cycle, exceeds the maximum link recursion depth, or traverses a forbidden
      symlink.
  """
  if depth > 32:
    raise ValueError("Excessive symlink recursion depth in tar archive.")
  current = base_dir
  if not current.is_relative_to(abs_dest):
    raise ValueError("Link base resolves outside destination directory.")

  for part in rel_path.split("/"):
    if not part or part == ".":
      continue
    if part == "..":
      parent = current.parent
      if parent == current or not parent.is_relative_to(abs_dest):
        raise ValueError(
            f"Link target {rel_path!r} escapes destination directory."
        )
      current = parent
      continue

    current = current / part
    real_current = current.resolve()
    if not current.is_relative_to(abs_dest) or not real_current.is_relative_to(
        abs_dest
    ):
      raise ValueError(
          f"Link target {rel_path!r} escapes destination directory."
      )

    if current in forbid_symlinks:
      raise ValueError(
          f"Hardlink target {rel_path!r} targets or traverses symbolic link"
          f" {current}."
      )

    if current in archive_links:
      if current in active_links:
        raise ValueError(f"Symlink cycle detected in tar archive at {current}.")
      target_base, target_linkname = archive_links[current]
      current = _resolve_archive_path(
          target_base,
          target_linkname,
          abs_dest,
          archive_links,
          active_links | {current},
          depth + 1,
          forbid_symlinks=forbid_symlinks,
      )

  return current


def _validate_archive_members(
    members: Sequence[tarfile.TarInfo], abs_dest: Path
) -> list[tuple[tarfile.TarInfo, Path]]:
  """Validates all tar members and cross-member link topology before extraction.

  Args:
    members: Sequence of `TarInfo` entries read from the archive.
    abs_dest: Canonical resolved destination root directory.

  Returns:
    Ordered list of `(member, target_path)` pairs safe to extract.

  Raises:
    ValueError: If any member or cross-member link chain violates safety checks.
  """
  validated: list[tuple[tarfile.TarInfo, Path]] = []
  archive_links: dict[Path, tuple[Path, str]] = {}
  archive_symlinks: set[Path] = set()

  for member in members:
    target_path = _validate_tar_member(member, abs_dest)
    if member.issym() or member.islnk():
      if target_path in archive_links:
        raise ValueError(
            f"Duplicate link target path in tar archive: {member.name!r}"
        )
      link_base = target_path.parent if member.issym() else abs_dest
      archive_links[target_path] = (link_base, member.linkname)
      if member.issym():
        archive_symlinks.add(target_path)
    validated.append((member, target_path))

  frozen_symlinks = frozenset(archive_symlinks)
  seen_non_links: set[Path] = set()
  for member, target_path in validated:
    if not (member.issym() or member.islnk()):
      if target_path in archive_links:
        raise ValueError(
            f"Tar member {member.name!r} collides with archive link"
            f" {target_path}."
        )
      seen_non_links.add(target_path)
    elif target_path in seen_non_links:
      raise ValueError(
          f"Archive link {member.name!r} collides with member {target_path}."
      )

    # Reject any member whose parent directory traverses a symlink or
    # hardlink anywhere in the archive (regardless of member order).
    for ancestor in target_path.parents:
      if ancestor == abs_dest or not ancestor.is_relative_to(abs_dest):
        break
      if ancestor in archive_links:
        raise ValueError(
            f"Tar member {member.name!r} traverses archive link {ancestor}."
        )

    if member.issym() or member.islnk():
      link_base, linkname = archive_links[target_path]
      _resolve_archive_path(
          link_base,
          linkname,
          abs_dest,
          archive_links,
          frozenset({target_path}),
          forbid_symlinks=frozen_symlinks if member.islnk() else frozenset(),
      )

  return validated


def _extract_validated_members(
    tar: tarfile.TarFile,
    validated: Sequence[tuple[tarfile.TarInfo, Path]],
    abs_dest: Path,
) -> None:
  """Extracts pre-validated tar members and restores `0o777` permission bits.

  Args:
    tar: Open `TarFile` handle.
    validated: Pre-validated `(member, target_path)` pairs.
    abs_dest: Canonical resolved destination root directory.

  Raises:
    ValueError: If a parent path resolves outside `abs_dest` or the PEP 706
      tar filter rejects a member.
  """
  dir_modes: list[tuple[Path, int]] = []
  for member, target_path in validated:
    if target_path != abs_dest:
      parent_real = target_path.parent.resolve()
      if not parent_real.is_relative_to(abs_dest):
        raise ValueError(
            f"Tar member {member.name!r} parent resolves outside destination."
        )
    try:
      if hasattr(tarfile, "data_filter"):
        tar.extract(member, path=abs_dest, set_attrs=False, filter="tar")
      else:
        tar.extract(member, path=abs_dest, set_attrs=False)
    except getattr(tarfile, "FilterError", ()) as exc:
      raise ValueError(
          f"Tar filter rejected member {member.name!r}: {exc}"
      ) from exc

    if member.mode:
      mode = member.mode & 0o777
      if member.isdir():
        dir_modes.append((target_path, mode))
      elif (
          member.isfile()
          and not member.issym()
          and not target_path.is_symlink()
      ):
        target_path.chmod(mode)

  # Apply directory modes in reverse depth order so restrictive directory
  # permissions do not block extracting child files during the loop.
  for dir_path, mode in sorted(
      dir_modes, key=lambda item: len(item[0].parts), reverse=True
  ):
    if dir_path.is_dir() and not dir_path.is_symlink():
      dir_path.chmod(mode)


# Governing: docs/openspec/specs/tech/components/worker/spec.md#req-0004
# Governing: docs/openspec/specs/tech/systems/codemender-runner/spec.md#req-0005
# Governing: docs/openspec/specs/tech/systems/distributed-execution-and-transit/spec.md#req-0003
def unpack_tar_gz_preserving_permissions(
    archive_path: Path, dest_dir: Path
) -> None:
  """Validates and extracts a `.tar.gz` archive while preserving POSIX modes.

  Inspects all archive members before extracting any member so malicious
  archives fail atomically without writing partial files to `dest_dir`.

  Args:
    archive_path: Path to the source tar archive.
    dest_dir: Destination directory to extract into.

  Raises:
    ValueError: If any member fails tar-slip, link-escape, or file-type checks.
    tarfile.TarError: If the archive cannot be read as a valid tar archive.
  """
  archive_path = Path(archive_path)
  dest_dir = Path(dest_dir)
  dest_dir.mkdir(parents=True, exist_ok=True)
  abs_dest = dest_dir.resolve()

  with tarfile.open(archive_path, mode="r:*") as tar:
    validated = _validate_archive_members(tar.getmembers(), abs_dest)
    _extract_validated_members(tar, validated, abs_dest)


def _ensure_symlinks_within(root_dir: Path) -> None:
  """Raises `ValueError` if any symlink under `root_dir` resolves outside it."""
  abs_root = root_dir.resolve()
  stack = [abs_root]
  while stack:
    current = stack.pop()
    for path in current.iterdir():
      if path.is_symlink():
        try:
          os.stat(path)
          resolved = path.resolve()
        except OSError as exc:
          if getattr(
              exc, "errno", None
          ) == 40 or "Too many levels of symbolic links" in str(exc):
            raise ValueError(f"Symlink loop detected at {path}.") from exc
          resolved = path.resolve()
        except RuntimeError as exc:
          raise ValueError(f"Symlink loop detected at {path}.") from exc
        if not resolved.is_relative_to(abs_root):
          raise ValueError(
              f"Symlink {path} resolves outside boundary {abs_root}."
          )
      elif path.is_dir():
        stack.append(path)


# Governing: docs/openspec/specs/tech/components/find-diff/spec.md#req-0002
# Governing: docs/openspec/specs/tech/components/worker/spec.md#req-0004
def flatten_repo_if_nested(repo_dir: Path) -> None:
  """Promotes a single top-level wrapper directory's contents into `repo_dir`.

  If `repo_dir / ".git"` does not exist and `repo_dir` contains exactly one
  entry which is a non-symlink directory, validates that all symlinks inside
  the wrapper resolve strictly within the wrapper boundary, then moves all
  children (including dotfiles like `.git`) directly into `repo_dir` and
  removes the wrapper.

  Args:
    repo_dir: Path to the unpacked repository directory.

  Raises:
    ValueError: If any symlink inside the nested wrapper resolves outside the
      wrapper directory or `repo_dir` after promotion.
  """
  repo_dir = Path(repo_dir)
  if not repo_dir.is_dir():
    return

  git_entry = repo_dir / ".git"
  if git_entry.exists() or git_entry.is_symlink():
    return

  entries = list(repo_dir.iterdir())
  if len(entries) != 1:
    return

  wrapper = entries[0]
  if not wrapper.is_dir() or wrapper.is_symlink():
    return

  # Rename wrapper to a temporary directory first so a child sharing the same
  # name as the wrapper directory (e.g. `project/project`) can be moved up
  # without colliding with the wrapper path itself, and so any symlink
  # referencing `../<wrapper_name>` resolves outside `temp_wrapper`.
  temp_wrapper = Path(tempfile.mkdtemp(prefix=".cm_flatten_", dir=repo_dir))
  temp_wrapper.rmdir()
  wrapper.rename(temp_wrapper)
  try:
    _ensure_symlinks_within(temp_wrapper)
  except ValueError:
    temp_wrapper.rename(wrapper)
    raise

  for child in list(temp_wrapper.iterdir()):
    shutil.move(child, repo_dir / child.name)

  temp_wrapper.rmdir()
