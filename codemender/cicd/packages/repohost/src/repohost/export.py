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

# Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0004
# Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0005
# Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0012
# Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0013

"""Unified artifact and bounded `cm-logs/` diagnostic bundle export."""

from collections.abc import Mapping, Sequence
import dataclasses
import datetime
import hashlib
import json
import logging
import math
import os
from pathlib import Path
from typing import Any

from codemender.log_format import align_truncated_tail, sanitize_log_error
from launcher.cache import (
    ArtifactCache,
    ArtifactCacheError,
    ArtifactNotFoundError,
)
from launcher.validators import (
    finding_id_error,
    relative_key_error,
    single_segment_error,
)

# Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0013
logger = logging.getLogger(__name__)

# Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0012
LOG_BUNDLE_DIR = "cm-logs"
LOG_BUNDLE_SUMMARY_FILE = "summary.json"
LOG_BUNDLE_MAX_LOG_BYTES = 5 * 1024 * 1024
LOG_BUNDLE_MAX_RECEIPT_BYTES = 1 * 1024 * 1024
LOG_BUNDLE_MAX_SUMMARY_BYTES = 1 * 1024 * 1024
LOG_BUNDLE_MAX_TOTAL_BYTES = 50 * 1024 * 1024
LOG_BUNDLE_MAX_FILES = 100
LOG_BUNDLE_MAX_ERROR_CHARS = 4096
_LOG_BUNDLE_SCHEMA_VERSION = 1
_ERROR_TRUNCATED_SUFFIX = "... [truncated]"


# Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0012
@dataclasses.dataclass(frozen=True)
class AttemptedTask:
  """Invocation-scoped metadata for one dispatched task.

  Attributes:
    task_id: Unique task directory identifier under `tasks/<task_id>/`.
    command: CodeMender command executed by the task (e.g., `"find-diff"`,
      `"fix"`, `"verify"`).
    finding_id: Optional finding identifier associated with the task.
    fingerprint: Optional SARIF fingerprint associated with the finding.
  """

  task_id: str
  command: str
  finding_id: str | None = None
  fingerprint: str | None = None


def write_artifact_bytes(
    out_root: Path, rel_path: str, data: bytes
) -> None:
  """Safely writes artifact bytes inside `out_root` without symlink escape."""
  if out_root.is_symlink():
    raise ValueError(f"Refusing symlinked artifact directory: {out_root}")
  parts = Path(rel_path).parts
  if not parts or rel_path.endswith(("/", "\\")):
    raise ValueError(f"Unsafe relative artifact path: {rel_path!r}")
  resolved_root = out_root.resolve()
  current = resolved_root
  for part in parts:
    if part in ("", ".", "..") or Path(part).is_absolute():
      raise ValueError(f"Unsafe relative artifact path: {rel_path!r}")
    current = current / part
    if current.is_symlink():
      raise ValueError(f"Refusing to write through symlink: {current}")
  resolved_target = current.resolve()
  if not resolved_target.is_relative_to(resolved_root):
    raise ValueError(f"Artifact path escapes out_dir: {rel_path!r}")
  current.parent.mkdir(parents=True, exist_ok=True)
  flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
  if hasattr(os, "O_NOFOLLOW"):
    flags |= os.O_NOFOLLOW
  fd = os.open(current, flags, 0o644)
  try:
    fh = os.fdopen(fd, "wb")
  except Exception:
    os.close(fd)
    raise
  with fh:
    fh.write(data)


def _export_cached_file(
    cache: ArtifactCache,
    out_root: Path,
    cache_key: str,
    relative_destination: str,
    *,
    skip_blank: bool = False,
) -> None:
  """Best-effort writes one cached artifact under `out_root` when present."""
  try:
    payload = cache.get_bytes(cache_key)
    if payload and (not skip_blank or payload.strip()):
      write_artifact_bytes(out_root, relative_destination, payload)
  except ArtifactNotFoundError:
    pass
  except (ArtifactCacheError, OSError, ValueError) as error:
    logger.warning(
        "Could not export %s: %s",
        relative_destination,
        sanitize_log_error(str(error)),
    )


# Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0004
# Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0012
def verify_cache_id(finding_id: str) -> str:
  """Computes the cache-safe verify identifier matching `Workflow` staging."""
  if finding_id_error(finding_id) is None:
    return finding_id
  digest = hashlib.sha256(finding_id.encode("utf-8")).hexdigest()[:16]
  return f"verify_{digest}"


# Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0012
@dataclasses.dataclass
class _TaskBundleState:
  """In-memory inspection and export state for one task in `cm-logs/`."""

  task_id: str
  receipt_entry: dict[str, Any]
  log_entry: dict[str, Any]
  raw_receipt_bytes: bytes | None = None
  command: str | None = None
  status: str | None = None
  exit_code: int | None = None
  duration_seconds: int | float | None = None
  error: str | None = None

  @property
  def is_failed_or_missing(self) -> bool:
    """Returns True when the receipt is unavailable, invalid, or failed."""
    return (
        self.raw_receipt_bytes is None
        or bool(self.receipt_entry["parse_error"])
        or self.status == "FAILURE"
        or (self.exit_code is not None and self.exit_code != 0)
    )


# Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0012
def _validate_attempted_tasks(
    attempted_tasks: Sequence[AttemptedTask],
) -> dict[str, AttemptedTask]:
  """Filters invalid task IDs and deduplicates `AttemptedTask` by `task_id`."""
  valid_tasks: dict[str, AttemptedTask] = {}
  for task in attempted_tasks:
    if single_segment_error(task.task_id) is not None:
      logger.warning(
          "Skipping invalid task during artifact export: %r",
          task.task_id,
      )
      continue
    if task.task_id not in valid_tasks:
      valid_tasks[task.task_id] = task
  return valid_tasks


# Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0012
def _read_task_receipt(
    cache: ArtifactCache,
    task_id: str,
) -> _TaskBundleState:
  """Reads a bounded `receipt.json` and leniently parses metadata for summary."""
  max_receipt_bytes = LOG_BUNDLE_MAX_RECEIPT_BYTES
  receipt_entry: dict[str, Any] = {
      "path": None,
      "bytes": 0,
      "total_bytes": None,
      "status": "missing",
      "parse_error": False,
  }
  log_entry: dict[str, Any] = {
      "path": None,
      "bytes": 0,
      "total_bytes": None,
      "truncated": False,
      "status": "missing",
  }
  state = _TaskBundleState(
      task_id=task_id, receipt_entry=receipt_entry, log_entry=log_entry
  )
  receipt_key = f"tasks/{task_id}/output/receipt.json"
  try:
    data, total_bytes = cache.get_tail_bytes(receipt_key, max_receipt_bytes + 1)
  except ArtifactNotFoundError:
    return state
  except ArtifactCacheError as error:
    logger.warning(
        "Could not read %s: %s", receipt_key, sanitize_log_error(str(error))
    )
    receipt_entry["status"] = "error"
    return state

  receipt_entry["total_bytes"] = total_bytes
  if total_bytes > max_receipt_bytes:
    receipt_entry["status"] = "oversized"
    return state

  state.raw_receipt_bytes = data
  try:
    parsed = json.loads(data.decode("utf-8"))
  except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
    receipt_entry["parse_error"] = True
    return state

  if not isinstance(parsed, dict):
    receipt_entry["parse_error"] = True
    return state

  raw_task_id = parsed.get("task_id")
  if not isinstance(raw_task_id, str) or raw_task_id != task_id:
    receipt_entry["parse_error"] = True
    return state

  raw_command = parsed.get("command")
  if isinstance(raw_command, str) and raw_command:
    state.command = raw_command
  raw_status = parsed.get("status")
  if isinstance(raw_status, str):
    state.status = raw_status
  raw_exit_code = parsed.get("exit_code")
  if isinstance(raw_exit_code, int) and not isinstance(raw_exit_code, bool):
    state.exit_code = raw_exit_code
  raw_duration = parsed.get("duration_seconds")
  if (
      isinstance(raw_duration, (int, float))
      and not isinstance(raw_duration, bool)
      and math.isfinite(raw_duration)
  ):
    state.duration_seconds = raw_duration
  raw_error = parsed.get("error")
  if isinstance(raw_error, str):
    state.error = raw_error
  return state


# Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0012
def _truncation_banner(kept: int, total_bytes: int) -> bytes:
  """Formats the leading banner prepended to truncated `runner.log` exports."""
  return (
      f"[cm-logs] truncated: kept last {kept} of {total_bytes} bytes"
      " (dropped leading bytes)\n"
  ).encode("utf-8")


# Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0012
def _format_truncated_log(
    data: bytes, total_bytes: int, cap: int
) -> bytes | None:
  """Trims a `runner.log` tail to a newline/UTF-8 boundary within `cap` bytes."""
  worst_banner_len = len(
      _truncation_banner(min(cap, total_bytes), total_bytes)
  )
  if cap <= worst_banner_len:
    return None
  body = align_truncated_tail(data[-(cap - worst_banner_len) :])
  payload = _truncation_banner(len(body), total_bytes) + body
  assert len(payload) <= cap
  return payload


# Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0012
def _cap_error(value: str | None, max_chars: int) -> tuple[str | None, bool]:
  """Caps an error string once upfront, returning `(value, was_truncated)`."""
  if value is None or len(value) <= max_chars:
    return value, False
  if max_chars <= 0:
    return None, True
  if max_chars <= len(_ERROR_TRUNCATED_SUFFIX):
    return _ERROR_TRUNCATED_SUFFIX[:max_chars], True
  return (
      value[: max_chars - len(_ERROR_TRUNCATED_SUFFIX)]
      + _ERROR_TRUNCATED_SUFFIX,
      True,
  )


# Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0012
def _serialize_summary(summary: dict[str, Any]) -> bytes:
  """Deterministically serializes `summary.json` to UTF-8 JSON bytes."""
  return (
      json.dumps(summary, indent=2, sort_keys=True, allow_nan=False) + "\n"
  ).encode("utf-8")


# Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0012
def _fit_summary_json(
    summary: dict[str, Any],
    prioritized_tasks: Sequence[dict[str, Any]],
    *,
    summary_cap: int,
) -> bytes | None:
  """Fits `summary.json` within `summary_cap` without evicting exported files."""
  encoded = _serialize_summary(summary)
  if len(encoded) <= summary_cap:
    return encoded

  total_tasks = len(prioritized_tasks)
  summary["truncated"] = True
  summary["tasks"] = []
  summary["omitted_tasks"] = total_tasks
  base_encoded = _serialize_summary(summary)
  if len(base_encoded) > summary_cap:
    return None

  kept: list[dict[str, Any]] = []
  used_bytes = len(base_encoded)
  for entry in prioritized_tasks:
    entry_bytes = json.dumps(
        entry, indent=2, sort_keys=True, allow_nan=False
    ).encode("utf-8")
    indented_len = len(entry_bytes) + 4 * (entry_bytes.count(b"\n") + 1)
    delta = indented_len + (4 if not kept else 2)
    if used_bytes + delta > summary_cap:
      break
    kept.append(entry)
    used_bytes += delta

  summary["tasks"] = kept
  summary["omitted_tasks"] = total_tasks - len(kept)
  encoded = _serialize_summary(summary)
  while kept and len(encoded) > summary_cap:
    kept.pop()
    summary["omitted_tasks"] = total_tasks - len(kept)
    encoded = _serialize_summary(summary)
  return encoded if len(encoded) <= summary_cap else None


# Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0005
# Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0012
def _export_scan_mode_artifacts(
    cache: ArtifactCache,
    out_root: Path,
    valid_tasks: Mapping[str, AttemptedTask],
) -> None:
  """Exports scan reports, finding SARIFs, and diffs for attempted tasks."""
  if "find" in valid_tasks:
    for cache_key, relative_destination in (
        ("tasks/find/output/report.sarif", "report.sarif"),
        ("tasks/find/output/report.md", "report.md"),
    ):
      _export_cached_file(cache, out_root, cache_key, relative_destination)

    scan_meta = None
    try:
      scan_meta = cache.get_scan_meta()
    except ArtifactNotFoundError as error:
      logger.debug(
          "No scan metadata to export per-finding files: %s",
          sanitize_log_error(str(error)),
      )
    except ArtifactCacheError as error:
      logger.warning(
          "Could not read scan metadata to export per-finding files: %s",
          sanitize_log_error(str(error)),
      )
    if scan_meta is not None:
      for finding_id in scan_meta.finding_ids:
        _export_cached_file(
            cache,
            out_root,
            f"findings/{finding_id}.sarif",
            f"findings/{finding_id}.sarif",
        )

  for task in valid_tasks.values():
    if task.command != "fix" or not task.finding_id:
      continue
    if single_segment_error(task.finding_id) is not None:
      logger.warning(
          "Skipping fix diff export for unsafe finding_id %r on task %r",
          task.finding_id,
          task.task_id,
      )
      continue
    # Skip blank diffs because they indicate the fix produced no patch.
    _export_cached_file(
        cache,
        out_root,
        f"tasks/{task.task_id}/output/{task.finding_id}.diff",
        f"fixes/{task.finding_id}.diff",
        skip_blank=True,
    )


# Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0012
def _resolve_verify_sarif_key(
    cache: ArtifactCache,
    cache_id: str,
    v_task: str,
) -> str:
  """Resolves a validated cache key for the verified finding SARIF."""
  receipt = None
  try:
    receipt = cache.get_receipt(v_task)
  except ArtifactNotFoundError:
    receipt = None
  except ArtifactCacheError as error:
    logger.warning(
        "Could not read verify receipt for %s to resolve SARIF key: %s",
        v_task,
        sanitize_log_error(str(error)),
    )

  if receipt is not None and isinstance(receipt.artifacts, Mapping):
    candidate = receipt.artifacts.get("sarif")
    if isinstance(candidate, str) and candidate.strip():
      if relative_key_error(candidate) is None:
        return candidate
      logger.warning(
          "Ignoring unsafe verify SARIF artifact key in %s receipt: %r",
          v_task,
          candidate,
      )

  return f"tasks/{v_task}/output/{cache_id}.sarif"


# Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0012
def _export_verify_mode_artifacts(
    cache: ArtifactCache,
    out_root: Path,
    valid_tasks: Mapping[str, AttemptedTask],
) -> None:
  """Exports `verified/finding-<cache_id>.sarif` for attempted verify tasks."""
  for task in valid_tasks.values():
    if (
        task.command != "verify"
        or not task.finding_id
        or not task.finding_id.strip()
    ):
      continue
    cache_id = verify_cache_id(task.finding_id)
    expected_task_id = f"verify-{cache_id}"
    if task.task_id != expected_task_id:
      logger.warning(
          "Skipping verify SARIF export for task %r whose ID does not match"
          " expected %r",
          task.task_id,
          expected_task_id,
      )
      continue
    sarif_key = _resolve_verify_sarif_key(cache, cache_id, task.task_id)
    _export_cached_file(
        cache, out_root, sarif_key, f"verified/finding-{cache_id}.sarif"
    )


# Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0012
def _export_log_bundle(
    cache: ArtifactCache,
    out_root: Path,
    *,
    mode: str,
    valid_tasks: Mapping[str, AttemptedTask],
    run_status: str | None,
    run_error: str | None,
) -> None:
  """Exports bounded `cm-logs/` receipts, logs, and deterministic summary."""
  max_log_bytes = LOG_BUNDLE_MAX_LOG_BYTES
  max_receipt_bytes = LOG_BUNDLE_MAX_RECEIPT_BYTES
  max_summary_bytes = LOG_BUNDLE_MAX_SUMMARY_BYTES
  max_total_bytes = LOG_BUNDLE_MAX_TOTAL_BYTES
  max_files = LOG_BUNDLE_MAX_FILES
  max_error_chars = LOG_BUNDLE_MAX_ERROR_CHARS

  bundle_dir = out_root / LOG_BUNDLE_DIR
  if bundle_dir.is_symlink() or (
      bundle_dir.exists() and not bundle_dir.is_dir()
  ):
    logger.warning(
        "Refusing to export log bundle to symlink or non-directory: %s",
        bundle_dir,
    )
    return

  # Pass 1: Read and leniently inspect receipts (bounded to max_receipt_bytes).
  states: dict[str, _TaskBundleState] = {
      tid: _read_task_receipt(cache, tid) for tid in valid_tasks
  }
  bundle_truncated = any(
      s.receipt_entry["status"] == "oversized" for s in states.values()
  )

  prioritized = sorted(
      states.values(),
      key=lambda s: (
          not s.is_failed_or_missing,
          s.task_id != "find",
          s.task_id,
      ),
  )

  # Reserve summary.json first (1 file slot + summary byte reserve).
  remaining_files = max(0, max_files - 1)
  summary_reserve = min(max_summary_bytes, max_total_bytes)
  remaining_bytes = max(0, max_total_bytes - summary_reserve)
  task_files = 0
  task_bytes = 0

  # Pass 2: Task-priority-first export (each task's receipt.json, then runner.log).
  for state in prioritized:
    if state.raw_receipt_bytes is not None:
      raw_bytes = state.raw_receipt_bytes
      size = len(raw_bytes)
      if remaining_files < 1 or size > remaining_bytes:
        state.receipt_entry["status"] = "omitted"
        bundle_truncated = True
      else:
        rel_in_bundle = f"tasks/{state.task_id}/receipt.json"
        rel_dest = f"{LOG_BUNDLE_DIR}/{rel_in_bundle}"
        try:
          write_artifact_bytes(out_root, rel_dest, raw_bytes)
        except (OSError, ValueError) as error:
          logger.warning(
              "Could not export %s: %s",
              rel_dest,
              sanitize_log_error(str(error)),
          )
          state.receipt_entry["status"] = "error"
        else:
          remaining_files -= 1
          remaining_bytes -= size
          task_files += 1
          task_bytes += size
          state.receipt_entry["path"] = rel_in_bundle
          state.receipt_entry["bytes"] = size
          state.receipt_entry["status"] = "exported"

    if remaining_files < 1:
      state.log_entry["status"] = "omitted"
      state.log_entry["truncated"] = True
      bundle_truncated = True
      continue
    cap = min(max_log_bytes, remaining_bytes)
    log_key = f"tasks/{state.task_id}/output/runner.log"
    try:
      data, total_bytes = cache.get_tail_bytes(log_key, cap)
    except ArtifactNotFoundError:
      state.log_entry["status"] = "missing"
      continue
    except ArtifactCacheError as error:
      logger.warning(
          "Could not read %s: %s", log_key, sanitize_log_error(str(error))
      )
      state.log_entry["status"] = "error"
      continue

    state.log_entry["total_bytes"] = total_bytes
    if total_bytes == 0:
      payload: bytes | None = b""
      log_truncated = False
    elif total_bytes <= cap and len(data) == total_bytes:
      payload = data
      log_truncated = False
    else:
      payload = _format_truncated_log(data, total_bytes, cap)
      log_truncated = True
      if payload is None:
        state.log_entry["status"] = "omitted"
        state.log_entry["truncated"] = True
        bundle_truncated = True
        continue

    rel_in_bundle = f"tasks/{state.task_id}/runner.log"
    rel_dest = f"{LOG_BUNDLE_DIR}/{rel_in_bundle}"
    try:
      write_artifact_bytes(out_root, rel_dest, payload)
    except (OSError, ValueError) as error:
      logger.warning(
          "Could not export %s: %s", rel_dest, sanitize_log_error(str(error))
      )
      state.log_entry["status"] = "error"
      continue
    size = len(payload)
    remaining_files -= 1
    remaining_bytes -= size
    task_files += 1
    task_bytes += size
    state.log_entry["path"] = rel_in_bundle
    state.log_entry["bytes"] = size
    state.log_entry["truncated"] = log_truncated
    state.log_entry["status"] = "exported"
    if log_truncated:
      bundle_truncated = True

  # Pass 3: Fit deterministic summary.json within summary_cap without eviction.
  capped_run_error, run_error_truncated = _cap_error(run_error, max_error_chars)
  if run_error_truncated:
    bundle_truncated = True

  def _build_task_entry(state: _TaskBundleState) -> dict[str, Any]:
    nonlocal bundle_truncated
    task = valid_tasks[state.task_id]
    capped_error, err_truncated = _cap_error(state.error, max_error_chars)
    if err_truncated:
      bundle_truncated = True
    return {
        "task_id": state.task_id,
        "command": state.command or task.command or None,
        "finding_id": task.finding_id,
        "fingerprint": task.fingerprint,
        "status": state.status,
        "exit_code": state.exit_code,
        "duration_seconds": state.duration_seconds,
        "error": capped_error,
        "receipt": state.receipt_entry,
        "log": state.log_entry,
    }

  task_entries_by_id = {
      state.task_id: _build_task_entry(state) for state in prioritized
  }
  all_tasks = [
      task_entries_by_id[state.task_id]
      for state in sorted(
          states.values(), key=lambda s: (s.task_id != "find", s.task_id)
      )
  ]
  prioritized_tasks = [task_entries_by_id[state.task_id] for state in prioritized]

  summary: dict[str, Any] = {
      "schema_version": _LOG_BUNDLE_SCHEMA_VERSION,
      "mode": mode,
      "generated_at": datetime.datetime.now(datetime.UTC).strftime(
          "%Y-%m-%dT%H:%M:%SZ"
      ),
      "status": run_status,
      "error": capped_run_error,
      "limits": {
          "max_error_chars": max_error_chars,
          "max_files": max_files,
          "max_log_bytes": max_log_bytes,
          "max_receipt_bytes": max_receipt_bytes,
          "max_summary_bytes": max_summary_bytes,
          "max_total_bytes": max_total_bytes,
      },
      "truncated": bundle_truncated,
      "exported_files": task_files,
      "exported_bytes": task_bytes,
      "task_count": len(all_tasks),
      "omitted_tasks": 0,
      "tasks": all_tasks,
  }

  summary_cap = min(max_summary_bytes, max(0, max_total_bytes - task_bytes))
  summary_bytes = (
      _fit_summary_json(
          summary,
          prioritized_tasks,
          summary_cap=summary_cap,
      )
      if max_files >= 1
      else None
  )

  if summary_bytes is not None:
    summary_rel = f"{LOG_BUNDLE_DIR}/{LOG_BUNDLE_SUMMARY_FILE}"
    try:
      write_artifact_bytes(out_root, summary_rel, summary_bytes)
    except (OSError, ValueError) as error:
      logger.warning(
          "Could not export %s: %s",
          summary_rel,
          sanitize_log_error(str(error)),
      )
  else:
    logger.warning(
        "Skipping %s/%s because it would exceed bundle limits"
        " (max_files=%d, summary_cap=%d, max_total_bytes=%d).",
        LOG_BUNDLE_DIR,
        LOG_BUNDLE_SUMMARY_FILE,
        max_files,
        summary_cap,
        max_total_bytes,
    )


# Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0005
# Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0012
def export_artifacts(
    cache: ArtifactCache | None,
    out_dir: str | Path | None,
    *,
    mode: str = "scan",
    attempted_tasks: Sequence[AttemptedTask] = (),
    run_status: str | None = None,
    run_error: str | None = None,
) -> None:
  """Exports mode artifacts and a bounded `cm-logs/` diagnostic bundle.

  In `"scan"` mode, exports available `report.sarif`, `report.md`, and
  `findings/*.sarif` when `"find"` was attempted, plus non-blank
  `fixes/<finding_id>.diff` for attempted `fix` tasks. In `"verify"` mode,
  exports available `verified/finding-<cache_id>.sarif` for attempted
  `verify-<cache_id>` tasks. In both modes, exports the bounded
  `cm-logs/` bundle scoped strictly to `attempted_tasks`.

  Raises:
    ValueError: If `mode` is not `"scan"` or `"verify"`.
  """
  if mode not in ("scan", "verify"):
    raise ValueError(
        f"Invalid export mode {mode!r}; expected 'scan' or 'verify'."
    )

  if cache is None or not out_dir or not str(out_dir).strip():
    return
  out_root = Path(out_dir).expanduser()
  if out_root.is_symlink():
    logger.warning(
        "Refusing symlinked artifact output directory: %s", out_root
    )
    return
  try:
    out_root.mkdir(parents=True, exist_ok=True)
  except OSError as error:
    logger.warning(
        "Could not create artifact output directory: %s",
        sanitize_log_error(str(error)),
    )
    return

  valid_tasks = _validate_attempted_tasks(attempted_tasks)
  if mode == "scan":
    _export_scan_mode_artifacts(cache, out_root, valid_tasks)
  _export_log_bundle(
      cache,
      out_root,
      mode=mode,
      valid_tasks=valid_tasks,
      run_status=run_status,
      run_error=run_error,
  )
  if mode == "verify":
    _export_verify_mode_artifacts(
        cache,
        out_root,
        valid_tasks,
    )
