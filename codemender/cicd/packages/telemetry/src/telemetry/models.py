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
"""V1 zero-code telemetry models and allowlist serialization."""

from collections.abc import Callable
from collections.abc import Mapping
import datetime
import enum
from functools import partial
import logging
from typing import Any
from typing import Self
import uuid

import attrs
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


def _blank_to_none(value: Any) -> Any:
  return None if isinstance(value, str) and not value.strip() else value


def _optional_field(
    converter: Callable[[Any], Any], *, host_string: bool = False
) -> Any:
  """Treats blank CI expressions as absent only for optional host strings."""
  optional = attrs.converters.optional(converter)
  return attrs.field(
      default=None,
      converter=[_blank_to_none, optional] if host_string else optional,
  )


def _count_field(name: str) -> Any:
  return _optional_field(partial(validators.sanitize_count, field_name=name))


def _convert_task_status(value: Any) -> TaskStatus:
  if not isinstance(value, str):
    raise ValidationError("task_status must be a valid TaskStatus string.")
  try:
    return TaskStatus(value.strip().upper())
  except ValueError as exc:
    raise ValidationError("task_status must be a valid TaskStatus.") from exc


def _convert_verify_verdict(value: Any) -> VerifyVerdict:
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


# Governing: docs/openspec/specs/tech/components/telemetry/spec.md#req-0002
# Governing: docs/openspec/specs/tech/components/telemetry/spec.md#req-0003
# Governing: docs/openspec/specs/tech/components/telemetry/spec.md#req-0007
@attrs.define(frozen=True, kw_only=True)
class CmStats:
  """Validated engine usage summary extracted from `cm stats --json`."""

  models: tuple[str, ...] = attrs.field(
      default=(), converter=validators.sanitize_models
  )
  input_tokens: int | None = _count_field("input_tokens")
  cached_tokens: int | None = _count_field("cached_tokens")
  output_tokens: int | None = _count_field("output_tokens")
  thought_tokens: int | None = _count_field("thought_tokens")
  total_tokens: int | None = _count_field("total_tokens")
  total_turns: int | None = _count_field("total_turns")
  tool_calls: int | None = _count_field("tool_calls")
  duration_seconds: float | None = _optional_field(
      validators.sanitize_stats_duration
  )

  @classmethod
  def from_untrusted(
      cls, raw: Self | str | bytes | bytearray | Mapping[str, Any] | None
  ) -> Self | None:
    """Sanitizes an untrusted sandbox `cm stats --json` payload.

    Args:
      raw: JSON text or bytes, a mapping, an existing summary, or `None`.

    Returns:
      Sanitized `CmStats`, or `None` if `raw` is missing, oversized, or invalid.
    """
    if raw is None or isinstance(raw, cls):
      return raw
    if isinstance(raw, (bytes, bytearray, str)):
      raw = validators.decode_raw_stats_json(raw)
      if raw is None:
        return None
    if not isinstance(raw, Mapping):
      logger.warning("Dropping non-object telemetry cm_stats payload.")
      return None
    measurements = {
        field.name: raw.get(field.name)
        for field in attrs.fields(cls)
        if field.name != "models"
    }
    # The converter reads both "model" and "models" with one scan budget.
    return cls(models=raw, **measurements)

  def to_dict(self) -> dict[str, Any]:
    """Serializes `CmStats` strictly to its allowlisted dictionary."""
    row = attrs.asdict(self, recurse=False)
    row["models"] = list(self.models)
    return row


# Governing: docs/openspec/specs/tech/components/telemetry/spec.md#req-0002
# Governing: docs/openspec/specs/tech/components/telemetry/spec.md#req-0003
# Governing: docs/openspec/specs/tech/components/telemetry/spec.md#req-0007
@attrs.define(frozen=True, kw_only=True)
class TelemetryRecord:
  """One executed task attempt, with only the fields allowed in V1.

  Invalid host metadata raises `ValidationError`. Invalid sandbox measurements
  become `None` without dropping the attempt.
  """

  # Identity and correlation
  schema_version: int = attrs.field(init=False, default=SCHEMA_VERSION)
  event_id: str = attrs.field(init=False, factory=lambda: str(uuid.uuid4()))
  recorded_at: datetime.datetime = attrs.field(
      init=False, factory=lambda: datetime.datetime.now(datetime.UTC)
  )
  run_id: str = attrs.field(
      converter=partial(validators.check_opaque_id, field_name="run_id")
  )
  task_id: str = attrs.field(
      converter=partial(validators.check_opaque_id, field_name="task_id")
  )
  ci_run_id: str | None = _optional_field(
      partial(validators.check_opaque_id, field_name="ci_run_id"),
      host_string=True,
  )
  sandbox_execution_id: str | None = _optional_field(
      partial(validators.check_opaque_id, field_name="sandbox_execution_id"),
      host_string=True,
  )

  # Repository and PR context
  host_provider: str = attrs.field(
      converter=partial(validators.check_open_str, field_name="host_provider")
  )
  host_domain: str | None = _optional_field(
      partial(validators.check_open_str, field_name="host_domain"),
      host_string=True,
  )
  organization: str = attrs.field(
      converter=partial(validators.check_open_str, field_name="organization")
  )
  repository: str = attrs.field(converter=validators.check_repository)
  pr_number: int | None = _optional_field(
      partial(validators.check_int64, field_name="pr_number", min_value=1)
  )
  head_sha: str | None = _optional_field(
      validators.check_commit_sha, host_string=True
  )

  # Execution and timings
  event_type: str = attrs.field(
      converter=partial(validators.check_open_str, field_name="event_type")
  )
  execution_mode: str = attrs.field(
      converter=partial(validators.check_open_str, field_name="execution_mode")
  )
  cm_runner_version: str | None = _optional_field(
      validators.check_safe_host_id, host_string=True
  )
  cm_version: str | None = _optional_field(
      partial(validators.sanitize_id, field_name="cm_version")
  )
  task_status: TaskStatus = attrs.field(converter=_convert_task_status)
  exit_code: int | None = _optional_field(
      partial(validators.check_int64, field_name="exit_code")
  )
  error_code: str | None = _optional_field(
      partial(validators.sanitize_id, field_name="error_code")
  )
  duration_seconds: float = attrs.field(
      converter=partial(
          validators.check_finite_float, field_name="duration_seconds"
      )
  )
  worker_duration_seconds: float | None = _optional_field(
      partial(
          validators.check_finite_float, field_name="worker_duration_seconds"
      )
  )

  # Run outcomes and engine usage
  finding_count: int | None = _optional_field(
      partial(validators.check_int64, field_name="finding_count", min_value=0)
  )
  fix_produced: bool | None = _optional_field(validators.check_fix_produced)
  verify_verdict: VerifyVerdict | None = _optional_field(
      _convert_verify_verdict
  )
  cm_stats: CmStats | None = _optional_field(CmStats.from_untrusted)

  def __attrs_post_init__(self) -> None:
    if self.task_status == TaskStatus.NO_FIX and self.event_type != "fix":
      raise ValidationError("NO_FIX is only allowed on 'fix' tasks.")
    success = self.task_status == TaskStatus.SUCCESS
    if self.finding_count is not None and not (
        self.event_type == "find-diff" and success
    ):
      logger.warning("Clearing inapplicable telemetry finding_count.")
      object.__setattr__(self, "finding_count", None)
    if self.verify_verdict is not None and not (
        self.event_type == "verify" and success
    ):
      logger.warning("Clearing inapplicable telemetry verify_verdict.")
      object.__setattr__(self, "verify_verdict", None)
    if self.event_type != "fix" and self.fix_produced is not None:
      logger.warning("Clearing inapplicable telemetry fix_produced.")
      object.__setattr__(self, "fix_produced", None)
    if self.event_type == "fix" and not success:
      if self.fix_produced:
        logger.warning("Correcting telemetry fix_produced on unsuccessful fix.")
      object.__setattr__(self, "fix_produced", False)
    if (
        self.task_status in (TaskStatus.SUCCESS, TaskStatus.NO_FIX)
        and self.error_code is not None
    ):
      logger.warning(
          "Clearing untrusted telemetry error_code on %s task.",
          self.task_status.value,
      )
      object.__setattr__(self, "error_code", None)

  @classmethod
  def try_create(cls, **kwargs: Any) -> Self | None:
    """Builds a record or logs a redacted warning for invalid host metadata.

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
    row = attrs.asdict(self, recurse=False)
    row["recorded_at"] = self.recorded_at.isoformat().replace("+00:00", "Z")
    row["task_status"] = self.task_status.value
    if self.verify_verdict is not None:
      row["verify_verdict"] = self.verify_verdict.value
    if self.cm_stats is not None:
      row["cm_stats"] = self.cm_stats.to_dict()
    return row
