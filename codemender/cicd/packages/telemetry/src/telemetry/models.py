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

# Governing: docs/openspec/specs/tech/components/telemetry/spec.md#req-0002
# Governing: docs/openspec/specs/tech/components/telemetry/spec.md#req-0003
# Governing: docs/openspec/specs/tech/components/telemetry/spec.md#req-0007
"""Sink-agnostic V1 telemetry record models and zero-code allowlist."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
import datetime
import enum
import logging
from typing import Any, Self
import uuid

import attrs
from telemetry import sanitizers
from telemetry import validators
from telemetry.validators import ValidationError


logger = logging.getLogger(__name__)

SCHEMA_VERSION = 1


class TaskStatus(enum.StrEnum):
  """Canonical execution outcome status for a telemetry task attempt."""

  SUCCESS = "SUCCESS"
  NO_FIX = "NO_FIX"
  TIMEOUT = "TIMEOUT"
  CANCELLED = "CANCELLED"
  FAILURE = "FAILURE"


class VerifyVerdict(enum.StrEnum):
  """Canonical verification verdict emitted on successful `verify` tasks."""

  DISMISSED = "DISMISSED"
  VERIFIED = "VERIFIED"
  OPEN = "OPEN"


def _uint64_field(name: str) -> Any:
  return attrs.field(
      default=None,
      converter=attrs.converters.optional(
          validators.convert_int64(name, min_value=0)
      ),
  )


def _opaque_id_field(*, required: bool = True, **kwargs: Any) -> Any:
  if not required:
    kwargs.setdefault("default", None)
  return attrs.field(
      validator=validators.as_validator(
          validators.check_opaque_id, optional=not required
      ),
      **kwargs,
  )


def _open_str_field(*, required: bool = True) -> Any:
  converter = (
      validators.strip_lower_if_str
      if required
      else attrs.converters.optional(validators.strip_lower_if_str)
  )
  kwargs: dict[str, Any] = {} if required else {"default": None}
  return attrs.field(
      converter=converter,
      validator=validators.as_validator(
          validators.check_open_lowercase_str, optional=not required
      ),
      **kwargs,
  )


def _sandbox_id_field(name: str) -> Any:
  return attrs.field(
      default=None,
      converter=lambda value: sanitizers.sanitize_identifier(
          value, field_name=name
      ),
  )


def _convert_task_status(value: Any) -> TaskStatus:
  if isinstance(value, TaskStatus):
    return value
  if not isinstance(value, str):
    raise ValidationError("task_status must be a valid TaskStatus string.")
  try:
    return TaskStatus(value.strip().upper())
  except ValueError as exc:
    raise ValidationError("task_status must be a valid TaskStatus.") from exc


def _convert_verify_verdict(value: Any) -> VerifyVerdict | None:
  if value is None or isinstance(value, VerifyVerdict):
    return value
  if not isinstance(value, str):
    raise ValidationError("verify_verdict must be a string or None.")
  normalized = value.strip().upper()
  if normalized == "FALSE_POSITIVE":
    return VerifyVerdict.DISMISSED
  try:
    return VerifyVerdict(normalized)
  except ValueError as exc:
    raise ValidationError(
        "verify_verdict must be DISMISSED, VERIFIED, OPEN, or FALSE_POSITIVE."
    ) from exc


def _convert_strict_models(value: Any) -> tuple[str, ...]:
  if value is None:
    return ()
  if isinstance(
      value, (str, bytes, bytearray, memoryview, Mapping)
  ) or not isinstance(value, Iterable):
    raise ValidationError("cm_stats.models must be a sequence of model IDs.")
  cleaned = {
      validators.check_safe_identifier(entry, field_name="cm_stats.models")
      for entry in value
  }
  if len(cleaned) > validators.MAX_MODELS_COUNT:
    raise ValidationError(
        f"cm_stats.models exceeds maximum of {validators.MAX_MODELS_COUNT}."
    )
  return tuple(sorted(cleaned))


def _convert_untrusted_cm_stats(value: Any) -> CmStats | None:
  if value is None or isinstance(value, CmStats):
    return value
  return CmStats.from_untrusted(value)


# Governing: docs/openspec/specs/tech/components/telemetry/spec.md#req-0002
# Governing: docs/openspec/specs/tech/components/telemetry/spec.md#req-0003
# Governing: docs/openspec/specs/tech/components/telemetry/spec.md#req-0007
@attrs.define(frozen=True, kw_only=True)
class CmStats:
  """Validated engine usage summary extracted from `cm stats --json`."""

  models: tuple[str, ...] = attrs.field(
      default=(), converter=_convert_strict_models
  )
  input_tokens: int | None = _uint64_field("cm_stats.input_tokens")
  cached_tokens: int | None = _uint64_field("cm_stats.cached_tokens")
  output_tokens: int | None = _uint64_field("cm_stats.output_tokens")
  thought_tokens: int | None = _uint64_field("cm_stats.thought_tokens")
  total_tokens: int | None = _uint64_field("cm_stats.total_tokens")
  total_turns: int | None = _uint64_field("cm_stats.total_turns")
  tool_calls: int | None = _uint64_field("cm_stats.tool_calls")
  duration_seconds: float | None = attrs.field(
      default=None,
      converter=attrs.converters.optional(
          validators.convert_finite_float("cm_stats.duration_seconds")
      ),
  )

  @classmethod
  def from_untrusted(
      cls, raw: str | bytes | Mapping[str, Any] | None
  ) -> Self | None:
    """Sanitizes an untrusted sandbox `cm stats --json` payload.

    Args:
      raw: Raw JSON string/bytes, parsed mapping, or `None` from the sandbox.

    Returns:
      Sanitized `CmStats`, or `None` if `raw` is missing, oversized, or invalid.
    """
    parsed = sanitizers.sanitize_cm_stats(raw)
    return None if parsed is None else cls(**parsed)

  def to_dict(self) -> dict[str, Any]:
    """Serializes `CmStats` strictly to its allowlisted dictionary."""
    return {
        f.name: (
            list(getattr(self, f.name))
            if f.name == "models"
            else getattr(self, f.name)
        )
        for f in attrs.fields(type(self))
    }


# Governing: docs/openspec/specs/tech/components/telemetry/spec.md#req-0002
# Governing: docs/openspec/specs/tech/components/telemetry/spec.md#req-0003
# Governing: docs/openspec/specs/tech/components/telemetry/spec.md#req-0007
@attrs.define(frozen=True, kw_only=True)
class TelemetryRecord:
  """Code-free V1 telemetry record representing one executed task attempt.

  Outer-host fields raise `ValidationError` without echoing raw values; use
  `try_create()` to fail open and skip invalid records with a redacted `stderr`
  warning. Untrusted sandbox inputs (`cm_version`, `error_code`, `cm_stats`)
  degrade invalid values to `None` with redacted warnings.
  """

  # Identity and correlation
  schema_version: int = attrs.field(
      default=SCHEMA_VERSION,
      converter=validators.convert_int64("schema_version", min_value=1),
  )
  event_id: str = _opaque_id_field(factory=lambda: str(uuid.uuid4()))
  recorded_at: datetime.datetime = attrs.field(
      factory=lambda: datetime.datetime.now(datetime.timezone.utc),
      converter=validators.convert_utc_timestamp,
  )
  run_id: str = _opaque_id_field()
  task_id: str = _opaque_id_field()
  ci_run_id: str | None = _opaque_id_field(required=False)
  sandbox_execution_id: str | None = _opaque_id_field(required=False)

  # Repository and PR context
  host_provider: str = _open_str_field()
  host_domain: str | None = _open_str_field(required=False)
  organization: str = _open_str_field()
  repository: str = attrs.field(
      converter=validators.strip_lower_if_str,
      validator=validators.as_validator(validators.check_repository_slug),
  )
  pr_number: int | None = attrs.field(
      default=None,
      converter=attrs.converters.optional(
          validators.convert_int64("pr_number", min_value=1)
      ),
  )
  head_sha: str | None = attrs.field(
      default=None,
      converter=attrs.converters.optional(validators.strip_lower_if_str),
      validator=validators.as_validator(
          validators.check_commit_sha, optional=True
      ),
  )

  # Execution and timings
  event_type: str = _open_str_field()
  execution_mode: str = _open_str_field()
  cm_runner_version: str | None = attrs.field(
      default=None,
      converter=attrs.converters.optional(validators.strip_if_str),
      validator=validators.as_validator(
          validators.check_safe_identifier, optional=True
      ),
  )
  cm_version: str | None = _sandbox_id_field("cm_version")
  task_status: TaskStatus = attrs.field(converter=_convert_task_status)
  exit_code: int | None = attrs.field(
      default=None,
      converter=attrs.converters.optional(
          validators.convert_int64("exit_code")
      ),
  )
  error_code: str | None = _sandbox_id_field("error_code")
  duration_seconds: float = attrs.field(
      converter=validators.convert_finite_float("duration_seconds"),
  )
  worker_duration_seconds: float | None = attrs.field(
      default=None,
      converter=attrs.converters.optional(
          validators.convert_finite_float("worker_duration_seconds")
      ),
  )

  # Run outcomes and engine usage
  finding_count: int | None = _uint64_field("finding_count")
  fix_produced: bool | None = attrs.field(
      default=None,
      converter=validators.convert_optional_bool("fix_produced"),
  )
  verify_verdict: VerifyVerdict | None = attrs.field(
      default=None, converter=_convert_verify_verdict
  )
  cm_stats: CmStats | None = attrs.field(
      default=None, converter=_convert_untrusted_cm_stats
  )

  def __attrs_post_init__(self) -> None:
    if (
        self.task_status in (TaskStatus.SUCCESS, TaskStatus.NO_FIX)
        and self.error_code is not None
    ):
      raise ValidationError(
          "error_code must be None when task_status is SUCCESS or NO_FIX."
      )
    self._validate_outcome_invariants()

  @classmethod
  def try_create(cls, **kwargs: Any) -> Self | None:
    """Builds a `TelemetryRecord` or fails open by returning `None`.

    Logs one redacted warning to `stderr` without echoing raw rejected values
    whenever outer-host validation fails.

    Args:
      **kwargs: Field keyword arguments for `TelemetryRecord`.

    Returns:
      Validated `TelemetryRecord`, or `None` when validation fails.
    """
    try:
      return cls(**kwargs)
    except ValidationError as exc:
      logger.warning("Skipping telemetry record: %s", exc)
      return None
    except TypeError:
      logger.warning(
          "Skipping telemetry record: invalid or missing required fields."
      )
      return None

  def to_dict(self) -> dict[str, Any]:
    """Serializes this record strictly to its zero-code allowlisted dict."""
    row: dict[str, Any] = {}
    for field in attrs.fields(type(self)):
      value = getattr(self, field.name)
      if field.name == "recorded_at":
        utc = value.astimezone(datetime.timezone.utc)
        row[field.name] = utc.isoformat().replace("+00:00", "Z")
      elif isinstance(value, enum.StrEnum):
        row[field.name] = str(value)
      elif isinstance(value, CmStats):
        row[field.name] = value.to_dict()
      else:
        row[field.name] = value
    return row

  def _validate_outcome_invariants(self) -> None:
    ok = self.task_status == TaskStatus.SUCCESS
    if self.finding_count is not None and not (
        self.event_type == "find-diff" and ok
    ):
      raise ValidationError(
          "finding_count is only allowed on SUCCESS 'find-diff' tasks."
      )
    if self.event_type != "fix" and self.fix_produced is not None:
      raise ValidationError("fix_produced must be None for non-'fix' tasks.")
    if self.event_type == "fix" and not ok and self.fix_produced is not False:
      raise ValidationError(
          "fix_produced must be False on non-SUCCESS 'fix' tasks."
      )
    if self.verify_verdict is not None and not (
        self.event_type == "verify" and ok
    ):
      raise ValidationError(
          "verify_verdict is only allowed on SUCCESS 'verify' tasks."
      )
