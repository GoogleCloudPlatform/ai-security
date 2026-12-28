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

# Governing: docs/openspec/specs/tech/components/repohost/spec.md#req-0013
# Governing: docs/openspec/specs/tech/components/launcher/spec.md#req-0007
"""Shared plain-text UTC logging, level parsing, and tail alignment.

Kept strictly on the Python standard library so lightweight entrypoints such as
`cm-runner version` never pull in third-party packages like PyYAML.
"""

from __future__ import annotations

from collections.abc import Iterator
import contextlib
import contextvars
from datetime import datetime
from datetime import timezone
import logging
import sys
from typing import TypeVar

DEFAULT_LOG_LEVEL: str = "info"
LOG_LEVELS: tuple[str, ...] = ("debug", "info", "warning", "error")
PACKAGE_LOGGERS: tuple[str, ...] = (
    "codemender",
    "launcher",
    "repohost",
    "artifactstore",
)

_TIMESTAMP_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
_LOG_LEVEL_VALUES: dict[str, int] = {
    "debug": logging.DEBUG,
    "info": logging.INFO,
    "warning": logging.WARNING,
    "error": logging.ERROR,
    "critical": logging.ERROR,
}
_TASK_ID: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "codemender_task_id", default=None
)
_HandlerT = TypeVar("_HandlerT", bound=logging.Handler)


def parse_log_level(
    raw: str | None,
    *,
    default: str = DEFAULT_LOG_LEVEL,
    allow_critical: bool = False,
) -> str:
  """Validates and normalizes a raw log-level string.

  Args:
    raw: Candidate log-level string, or `None` / whitespace to use `default`.
    default: Value returned when `raw` is `None` or empty after stripping.
    allow_critical: Whether to accept `"critical"` alongside `LOG_LEVELS`.

  Returns:
    The stripped, lowercased log level (or `default`), preserving `"critical"`
    when `allow_critical=True`.

  Raises:
    ValueError: If `raw` is not a string, contains a NUL byte, or is outside
      the allowed level names.
  """
  if raw is None:
    return default
  if not isinstance(raw, str) or "\x00" in raw:
    raise ValueError(
        "Invalid log level; expected a string without NUL bytes."
    )
  stripped = raw.strip()
  if not stripped:
    return default
  normalized = stripped.lower()
  allowed = (*LOG_LEVELS, "critical") if allow_critical else LOG_LEVELS
  if normalized not in allowed:
    raise ValueError(
        f"Invalid log level {raw!r}; expected one of: {', '.join(allowed)}."
    )
  return normalized


def log_level_to_int(
    level: str | None, *, default: int = logging.INFO
) -> int:
  """Maps a log-level name to a `logging` integer via a fixed allowlist.

  Never calls `getattr(logging, ...)` so arbitrary attribute names such as
  `"getLogger"` cannot reach `Logger.setLevel`.

  Args:
    level: Candidate level name (case-insensitive, surrounding whitespace
      ignored).
    default: Numeric level returned when `level` is missing, non-string, empty,
      or not in the allowlist.

  Returns:
    A numeric `logging` level, clamping `"critical"` to `logging.ERROR`.
  """
  if not isinstance(level, str):
    return default
  normalized = level.strip().lower()
  if not normalized:
    return default
  return _LOG_LEVEL_VALUES.get(normalized, default)


def get_task_id() -> str | None:
  """Returns the active task ID for the current execution context, if any."""
  return _TASK_ID.get()


@contextlib.contextmanager
def task_log_context(task_id: str | None) -> Iterator[None]:
  """Binds `task_id` into logging context for the duration of the block."""
  token = _TASK_ID.set(task_id)
  try:
    yield
  finally:
    _TASK_ID.reset(token)


class CodeMenderFormatter(logging.Formatter):
  """Plain-text formatter emitting UTC ISO-8601 timestamps and optional task ID."""

  def usesTime(self) -> bool:
    """Always requests `record.asctime` from `logging.Formatter.format`."""
    return True

  def formatTime(
      self, record: logging.LogRecord, datefmt: str | None = None
  ) -> str:
    """Formats `record.created` in UTC ISO-8601 with a trailing `Z`."""
    dt = datetime.fromtimestamp(record.created, tz=timezone.utc)
    return dt.strftime(datefmt or _TIMESTAMP_FORMAT)

  def formatMessage(self, record: logging.LogRecord) -> str:
    """Formats the message line without mutating formatter state across threads."""
    task_id = getattr(record, "task_id", None) or get_task_id()
    if task_id:
      return (
          f"{record.asctime} [{record.levelname}] {record.name}"
          f" [{task_id}] {record.message}"
      )
    return (
        f"{record.asctime} [{record.levelname}] {record.name} {record.message}"
    )


class PackageScopedDebugFilter(logging.Filter):
  """Rejects non-package records emitted below the root logger's level.

  Attaching this filter to handlers ensures third-party loggers that explicitly
  call `setLevel(logging.DEBUG)` do not leak `DEBUG` records onto root handlers
  when package-scoped `DEBUG` is active.
  """

  def filter(self, record: logging.LogRecord) -> bool:
    """Allows records at/above root level or originating from `PACKAGE_LOGGERS`."""
    if record.levelno >= logging.getLogger().level:
      return True
    return record.name in PACKAGE_LOGGERS or any(
        record.name.startswith(f"{pkg}.") for pkg in PACKAGE_LOGGERS
    )


def configure_handler(handler: _HandlerT) -> _HandlerT:
  """Applies `CodeMenderFormatter` and `PackageScopedDebugFilter` to `handler`.

  Args:
    handler: Target `logging.Handler` to configure in place.

  Returns:
    The configured `handler`.
  """
  handler.setFormatter(CodeMenderFormatter())
  if not any(isinstance(f, PackageScopedDebugFilter) for f in handler.filters):
    handler.addFilter(PackageScopedDebugFilter())
  return handler


def align_truncated_tail(data: bytes) -> bytes:
  """Aligns a byte-truncated log tail to a clean line or UTF-8 boundary.

  If `data` contains an interior newline (strictly before the final byte),
  discards the leading partial line up to and including that newline. Otherwise
  strips any leading UTF-8 continuation bytes (`0x80..0xBF`) left by a
  mid-character byte slice.

  Args:
    data: Byte slice representing the tail of a truncated log.

  Returns:
    The aligned byte suffix.
  """
  newline_idx = data.find(b"\n")
  if 0 <= newline_idx < len(data) - 1:
    return data[newline_idx + 1 :]
  start = 0
  while start < len(data) and (data[start] & 0xC0) == 0x80:
    start += 1
  return data[start:]


def snapshot_log_levels() -> tuple[int, dict[str, int]]:
  """Returns the current root logger level and `PACKAGE_LOGGERS` levels."""
  root = logging.getLogger()
  return (
      root.level,
      {name: logging.getLogger(name).level for name in PACKAGE_LOGGERS},
  )


def restore_log_levels(snapshot: tuple[int, dict[str, int]]) -> None:
  """Restores root and package logger levels captured by `snapshot_log_levels`."""
  root_level, package_levels = snapshot
  logging.getLogger().setLevel(root_level)
  for name, level in package_levels.items():
    logging.getLogger(name).setLevel(level)


def apply_log_level(
    level: str | None, *, default: int = logging.INFO
) -> int:
  """Applies `level` while keeping `DEBUG` scoped to `PACKAGE_LOGGERS`.

  When `level` resolves to `logging.DEBUG`, the root logger is kept at
  `logging.INFO` so third-party libraries do not emit `DEBUG` chatter, and each
  logger in `PACKAGE_LOGGERS` is set to `logging.DEBUG`. Otherwise the root
  logger is set to the resolved level and each package logger is reset to
  `logging.NOTSET` to inherit from root.

  Args:
    level: Candidate level name passed to `log_level_to_int`.
    default: Fallback numeric level passed to `log_level_to_int`.

  Returns:
    The numeric `logging` level resolved from `level`.
  """
  numeric = log_level_to_int(level, default=default)
  root = logging.getLogger()
  if numeric == logging.DEBUG:
    root.setLevel(logging.INFO)
    for name in PACKAGE_LOGGERS:
      logging.getLogger(name).setLevel(logging.DEBUG)
  else:
    root.setLevel(numeric)
    for name in PACKAGE_LOGGERS:
      logging.getLogger(name).setLevel(logging.NOTSET)
  return numeric


@contextlib.contextmanager
def scoped_stderr_logging(
    level: str | None = DEFAULT_LOG_LEVEL,
) -> Iterator[None]:
  """Temporarily logs to `sys.stderr` with `CodeMenderFormatter` at `level`.

  Leaves unrelated root handlers (such as `unittest.TestCase.assertLogs`)
  untouched and restores prior root and package logger levels on exit.

  Args:
    level: Desired verbosity level (default: `DEFAULT_LOG_LEVEL`).

  Yields:
    None while the scoped handler and levels are active.
  """
  snapshot = snapshot_log_levels()
  root = logging.getLogger()
  handler = configure_handler(logging.StreamHandler(sys.stderr))
  root.addHandler(handler)
  try:
    apply_log_level(level)
    yield
  finally:
    root.removeHandler(handler)
    handler.close()
    restore_log_levels(snapshot)
