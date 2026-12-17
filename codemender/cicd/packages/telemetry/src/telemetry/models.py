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

# Governing: docs/openspec/specs/tech/components/telemetry/spec.md#req-0001
# Governing: docs/openspec/specs/tech/components/telemetry/spec.md#req-0002
# Governing: docs/openspec/specs/tech/components/telemetry/spec.md#req-0003
# Governing: docs/openspec/specs/tech/components/telemetry/spec.md#req-0007
"""V1 telemetry record schema, zero-code validation, and runtime config."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
import datetime
import enum
import json
import logging
import os
from pathlib import Path
from typing import Any, Self
import uuid

import attrs
from telemetry import validators
from telemetry.validators import ValidationError


logger = logging.getLogger(__name__)

SCHEMA_VERSION = 1

DEFAULT_BQ_DATASET = "codemender_telemetry"
DEFAULT_BQ_TABLE = "task_runs"
DEFAULT_TIMEOUT_SECONDS = 10.0

ENV_BQ_PROJECT = "CODEMENDER_TELEMETRY_BQ_PROJECT"
ENV_BQ_DATASET = "CODEMENDER_TELEMETRY_BQ_DATASET"
ENV_BQ_TABLE = "CODEMENDER_TELEMETRY_BQ_TABLE"
ENV_TIMEOUT_SECONDS = "CODEMENDER_TELEMETRY_TIMEOUT_SECONDS"
ENV_CREDENTIALS_PATH = "CODEMENDER_TELEMETRY_CREDENTIALS_PATH"

_MAX_MAPPING_DEPTH = 16
_CM_STATS_INT_FIELDS = (
    "input_tokens",
    "cached_tokens",
    "output_tokens",
    "thought_tokens",
    "total_tokens",
    "total_turns",
    "tool_calls",
)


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


def _bq_meta(bq_type: str, bq_mode: str) -> dict[str, str]:
  """Builds `attrs` field metadata describing a BigQuery schema column."""
  return {"bq_type": bq_type, "bq_mode": bq_mode}


def _default_event_id() -> str:
  return str(uuid.uuid4())


def _default_recorded_at() -> datetime.datetime:
  return datetime.datetime.now(datetime.timezone.utc)


def _format_utc_timestamp(value: datetime.datetime) -> str:
  utc_dt = value.astimezone(datetime.timezone.utc)
  return utc_dt.isoformat().replace("+00:00", "Z")


def _convert_task_status(value: Any) -> TaskStatus:
  if isinstance(value, TaskStatus):
    return value
  if not isinstance(value, str):
    raise ValidationError("task_status must be a valid TaskStatus string.")
  try:
    return TaskStatus(value.strip().upper())
  except ValueError as exc:
    raise ValidationError(
        "task_status must be one of SUCCESS, NO_FIX, TIMEOUT, CANCELLED,"
        " or FAILURE."
    ) from exc


def _convert_verify_verdict(value: Any) -> VerifyVerdict | None:
  if value is None:
    return None
  if isinstance(value, VerifyVerdict):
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
  """Validates `CmStats.models` for direct Python construction."""
  if value is None:
    return ()
  if isinstance(value, (str, bytes, Mapping)) or not isinstance(
      value, Iterable
  ):
    raise ValidationError("cm_stats.models must be a sequence of model IDs.")
  cleaned: set[str] = set()
  for entry in value:
    if not validators.is_safe_identifier(entry):
      raise ValidationError(
          "cm_stats.models entries must be single-line bounded safe IDs."
      )
    cleaned.add(entry)
  if len(cleaned) > validators.MAX_MODELS_COUNT:
    raise ValidationError(
        f"cm_stats.models exceeds maximum of {validators.MAX_MODELS_COUNT}."
    )
  return tuple(sorted(cleaned))


def _sanitize_untrusted_id(field_name: str) -> Callable[[Any], str | None]:
  """Returns an `attrs` converter degrading invalid sandbox IDs to `None`."""

  def _converter(value: Any) -> str | None:
    if value is None:
      return None
    if validators.is_safe_identifier(value):
      return value
    logger.warning(
        "Degrading invalid untrusted telemetry field %s to NULL.", field_name
    )
    return None

  return _converter


def _utf8_byte_length(value: str, limit: int) -> int | None:
  """Returns UTF-8 byte length of `value`, or `None` if invalid/over `limit`."""
  if len(value) > limit:
    return None
  try:
    length = len(value.encode("utf-8"))
  except UnicodeEncodeError:
    return None
  return None if length > limit else length


def _exceeds_mapping_byte_limit(
    mapping: Mapping[str, Any], limit: int
) -> bool:
  """Estimates UTF-8 serialized byte size iteratively and stops past `limit`."""
  total = 0
  stack: list[tuple[Any, int]] = [(mapping, 0)]
  while stack:
    current, depth = stack.pop()
    if depth > _MAX_MAPPING_DEPTH:
      return True
    if isinstance(current, str):
      str_bytes = _utf8_byte_length(current, limit - total)
      if str_bytes is None:
        return True
      total += str_bytes + 2
    elif isinstance(current, bytes):
      total += len(current) + 2
    elif isinstance(current, Mapping):
      total += 2
      for key, val in current.items():
        stack.append((key, depth + 1))
        stack.append((val, depth + 1))
        total += 2
        if total > limit:
          return True
    elif isinstance(current, (list, tuple)):
      total += 2
      for entry in current:
        stack.append((entry, depth + 1))
        total += 1
        if total > limit:
          return True
    else:
      total += 16
    if total > limit:
      return True
  return False


def _decode_untrusted_stats_mapping(
    raw: str | bytes | Mapping[str, Any],
) -> Mapping[str, Any] | None:
  """Bounds and parses an untrusted `cm stats --json` payload into a mapping."""
  if isinstance(raw, bytes):
    if len(raw) > validators.MAX_CM_STATS_BYTES:
      logger.warning("Dropping oversized telemetry cm_stats payload.")
      return None
    try:
      decoded = json.loads(raw.decode("utf-8"))
    except (ValueError, RecursionError):
      logger.warning("Dropping unparseable telemetry cm_stats JSON payload.")
      return None
  elif isinstance(raw, str):
    if _utf8_byte_length(raw, validators.MAX_CM_STATS_BYTES) is None:
      logger.warning("Dropping oversized or invalid telemetry cm_stats.")
      return None
    try:
      decoded = json.loads(raw)
    except (ValueError, RecursionError):
      logger.warning("Dropping unparseable telemetry cm_stats JSON payload.")
      return None
  elif isinstance(raw, Mapping):
    if _exceeds_mapping_byte_limit(raw, validators.MAX_CM_STATS_BYTES):
      logger.warning("Dropping oversized or invalid telemetry cm_stats.")
      return None
    return raw
  else:
    logger.warning("Dropping non-object telemetry cm_stats payload.")
    return None

  if not isinstance(decoded, Mapping):
    logger.warning("Dropping non-object telemetry cm_stats JSON payload.")
    return None
  if _exceeds_mapping_byte_limit(decoded, validators.MAX_CM_STATS_BYTES):
    logger.warning("Dropping oversized or deeply nested telemetry cm_stats.")
    return None
  return decoded


def _collect_untrusted_models(raw: Mapping[str, Any]) -> tuple[str, ...]:
  """Normalizes singular `model` and plural `models` into sorted safe IDs."""
  candidates: list[Any] = []
  raw_single = raw.get("model")
  if raw_single is not None:
    if isinstance(raw_single, str):
      candidates.append(raw_single)
    else:
      logger.warning("Dropping invalid telemetry cm_stats.model field.")

  raw_plural = raw.get("models")
  if raw_plural is not None:
    if isinstance(raw_plural, (list, tuple)):
      candidates.extend(raw_plural)
    else:
      logger.warning("Degrading non-list telemetry cm_stats.models to [].")

  valid: set[str] = set()
  dropped = 0
  for candidate in candidates:
    if validators.is_safe_identifier(candidate):
      valid.add(candidate)
    else:
      dropped += 1
  if dropped:
    logger.warning(
        "Dropped %d invalid telemetry cm_stats.models entries.", dropped
    )
  ordered = sorted(valid)
  if len(ordered) > validators.MAX_MODELS_COUNT:
    logger.warning(
        "Truncating telemetry cm_stats.models to %d entries.",
        validators.MAX_MODELS_COUNT,
    )
    ordered = ordered[: validators.MAX_MODELS_COUNT]
  return tuple(ordered)


def _extract_untrusted_counts(
    raw: Mapping[str, Any],
) -> dict[str, int | None]:
  """Validates untrusted `cm_stats` integer counts, degrading bad values."""
  counts: dict[str, int | None] = {}
  for field_name in _CM_STATS_INT_FIELDS:
    value = raw.get(field_name)
    if value is None:
      counts[field_name] = None
    elif validators.is_valid_non_negative_int64(value):
      counts[field_name] = value
    else:
      logger.warning(
          "Degrading invalid telemetry cm_stats.%s to NULL.", field_name
      )
      counts[field_name] = None
  return counts


def _extract_untrusted_duration(raw: Mapping[str, Any]) -> float | None:
  """Validates untrusted `cm_stats.duration_seconds`, degrading invalid."""
  value = raw.get("duration_seconds")
  if value is None:
    return None
  if validators.is_valid_non_negative_float(value):
    numeric = float(value)
    return 0.0 if numeric == 0.0 else numeric
  logger.warning(
      "Degrading invalid telemetry cm_stats.duration_seconds to NULL."
  )
  return None


def _convert_untrusted_cm_stats(value: Any) -> CmStats | None:
  if value is None or isinstance(value, CmStats):
    return value
  return CmStats.from_untrusted(value)


def _default_if_none(default: Any) -> Callable[[Any], Any]:
  """Returns a converter replacing `None` with `default` and stripping `str`."""

  def _converter(value: Any) -> Any:
    if value is None:
      return default
    return validators.strip_if_str(value)

  return _converter


def _convert_timeout_seconds(value: Any) -> float:
  if value is None:
    return DEFAULT_TIMEOUT_SECONDS
  return validators.convert_finite_float(
      "timeout_seconds", min_value=0.0, strict_min=True
  )(value)


def _parse_env_float(raw: str, *, field_name: str) -> float:
  try:
    parsed = float(raw)
  except ValueError as exc:
    raise ValidationError(f"{field_name} must be a finite number.") from exc
  return parsed


def _env_optional_str(env: Mapping[str, str], key: str) -> str | None:
  raw = env.get(key)
  if raw is None:
    return None
  stripped = raw.strip()
  return stripped or None


# Governing: docs/openspec/specs/tech/components/telemetry/spec.md#req-0002
# Governing: docs/openspec/specs/tech/components/telemetry/spec.md#req-0007
@attrs.define(frozen=True)
class BigQueryFieldSpec:
  """Code-owned BigQuery schema field specification for offline parity tests.

  Attributes:
    name: BigQuery column or nested subfield name.
    field_type: BigQuery type string (`INT64`, `STRING`, `FLOAT64`, `BOOL`,
      `TIMESTAMP`, or `RECORD`).
    mode: BigQuery mode string (`REQUIRED`, `NULLABLE`, or `REPEATED`).
    fields: Nested child field specs when `field_type == "RECORD"`.
  """

  name: str
  field_type: str
  mode: str
  fields: tuple[BigQueryFieldSpec, ...] = ()


# Governing: docs/openspec/specs/tech/components/telemetry/spec.md#req-0002
# Governing: docs/openspec/specs/tech/components/telemetry/spec.md#req-0003
# Governing: docs/openspec/specs/tech/components/telemetry/spec.md#req-0007
@attrs.define(frozen=True, kw_only=True)
class CmStats:
  """Validated engine usage summary extracted from `cm stats --json`.

  All fields are nullable or repeated scalars; source code, prompts, and
  extra keys from the sandbox are dropped before serialization.
  """

  models: tuple[str, ...] = attrs.field(
      default=(),
      converter=_convert_strict_models,
      metadata=_bq_meta("STRING", "REPEATED"),
  )
  input_tokens: int | None = attrs.field(
      default=None,
      converter=attrs.converters.optional(
          validators.convert_int64("cm_stats.input_tokens", min_value=0)
      ),
      metadata=_bq_meta("INT64", "NULLABLE"),
  )
  cached_tokens: int | None = attrs.field(
      default=None,
      converter=attrs.converters.optional(
          validators.convert_int64("cm_stats.cached_tokens", min_value=0)
      ),
      metadata=_bq_meta("INT64", "NULLABLE"),
  )
  output_tokens: int | None = attrs.field(
      default=None,
      converter=attrs.converters.optional(
          validators.convert_int64("cm_stats.output_tokens", min_value=0)
      ),
      metadata=_bq_meta("INT64", "NULLABLE"),
  )
  thought_tokens: int | None = attrs.field(
      default=None,
      converter=attrs.converters.optional(
          validators.convert_int64("cm_stats.thought_tokens", min_value=0)
      ),
      metadata=_bq_meta("INT64", "NULLABLE"),
  )
  total_tokens: int | None = attrs.field(
      default=None,
      converter=attrs.converters.optional(
          validators.convert_int64("cm_stats.total_tokens", min_value=0)
      ),
      metadata=_bq_meta("INT64", "NULLABLE"),
  )
  total_turns: int | None = attrs.field(
      default=None,
      converter=attrs.converters.optional(
          validators.convert_int64("cm_stats.total_turns", min_value=0)
      ),
      metadata=_bq_meta("INT64", "NULLABLE"),
  )
  tool_calls: int | None = attrs.field(
      default=None,
      converter=attrs.converters.optional(
          validators.convert_int64("cm_stats.tool_calls", min_value=0)
      ),
      metadata=_bq_meta("INT64", "NULLABLE"),
  )
  duration_seconds: float | None = attrs.field(
      default=None,
      converter=attrs.converters.optional(
          validators.convert_finite_float(
              "cm_stats.duration_seconds", min_value=0.0
          )
      ),
      metadata=_bq_meta("FLOAT64", "NULLABLE"),
  )

  @classmethod
  def from_untrusted(
      cls, raw: str | bytes | Mapping[str, Any] | None
  ) -> Self | None:
    """Parses and sanitizes an untrusted sandbox `cm stats --json` payload.

    Enforces `MAX_CM_STATS_BYTES` before JSON decoding, merges singular
    `"model"` and plural `"models"` into deduplicated sorted `models`,
    drops extra keys, and degrades invalid individual fields to `None`
    with redacted `stderr` warnings.

    Args:
      raw: Raw JSON string/bytes, parsed mapping, or `None` from the sandbox.

    Returns:
      Sanitized `CmStats` instance, or `None` if `raw` is `None`, oversized,
      unparseable, or not a JSON object.
    """
    if raw is None:
      return None
    mapping = _decode_untrusted_stats_mapping(raw)
    if mapping is None:
      return None
    models = _collect_untrusted_models(mapping)
    counts = _extract_untrusted_counts(mapping)
    duration = _extract_untrusted_duration(mapping)
    return cls(models=models, duration_seconds=duration, **counts)

  @classmethod
  def from_dict(cls, data: Mapping[str, Any]) -> Self:
    """Deserializes a `CmStats` strictly from an allowlisted mapping.

    Args:
      data: Mapping containing `CmStats` fields. Extra keys are ignored.

    Returns:
      Validated `CmStats` instance.

    Raises:
      ValidationError: If `data` is not a mapping or a field fails validation.
    """
    if not isinstance(data, Mapping):
      raise ValidationError("CmStats data must be a mapping.")
    known = {field.name for field in attrs.fields(cls)}
    filtered = {key: val for key, val in data.items() if key in known}
    try:
      return cls(**filtered)
    except TypeError as exc:
      raise ValidationError("Invalid CmStats fields.") from exc

  @classmethod
  def from_json(cls, raw_json: str | bytes) -> Self:
    """Deserializes a `CmStats` strictly from a UTF-8 JSON string or bytes.

    Args:
      raw_json: JSON-encoded `CmStats` object.

    Returns:
      Validated `CmStats` instance.

    Raises:
      ValidationError: If JSON decoding or field validation fails.
    """
    try:
      parsed = json.loads(raw_json)
    except (ValueError, TypeError, RecursionError) as exc:
      raise ValidationError("Invalid CmStats JSON.") from exc
    return cls.from_dict(parsed)

  @classmethod
  def bigquery_schema(cls) -> tuple[BigQueryFieldSpec, ...]:
    """Returns the ordered BigQuery subfield specifications for `CmStats`."""
    return tuple(
        BigQueryFieldSpec(
            name=field.name,
            field_type=field.metadata["bq_type"],
            mode=field.metadata["bq_mode"],
        )
        for field in attrs.fields(cls)
    )

  def to_dict(self) -> dict[str, Any]:
    """Serializes `CmStats` strictly to its allowlisted BigQuery row dict."""
    row: dict[str, Any] = {}
    for field in attrs.fields(type(self)):
      value = getattr(self, field.name)
      row[field.name] = list(value) if field.name == "models" else value
    return row

  def to_json(self) -> str:
    """Serializes `CmStats` into a deterministic JSON string."""
    return json.dumps(self.to_dict(), sort_keys=True)


# Governing: docs/openspec/specs/tech/components/telemetry/spec.md#req-0002
# Governing: docs/openspec/specs/tech/components/telemetry/spec.md#req-0003
# Governing: docs/openspec/specs/tech/components/telemetry/spec.md#req-0007
@attrs.define(frozen=True, kw_only=True)
class TelemetryRecord:
  """Code-free V1 telemetry record representing one executed task attempt.

  Outer-host fields raise `ValidationError` (without echoing raw values) on
  direct construction; use `try_create()` to fail open and skip invalid
  records with a redacted `stderr` warning. Untrusted sandbox inputs
  (`cm_version`, `error_code`, and `cm_stats`) automatically degrade invalid
  values to `None` with redacted `stderr` warnings.
  """

  schema_version: int = attrs.field(
      default=SCHEMA_VERSION,
      converter=validators.convert_int64("schema_version", min_value=1),
      metadata=_bq_meta("INT64", "REQUIRED"),
  )
  event_id: str = attrs.field(
      factory=_default_event_id,
      validator=validators.validate_opaque_id,
      metadata=_bq_meta("STRING", "REQUIRED"),
  )
  recorded_at: datetime.datetime = attrs.field(
      factory=_default_recorded_at,
      converter=validators.convert_utc_timestamp,
      metadata=_bq_meta("TIMESTAMP", "REQUIRED"),
  )
  run_id: str = attrs.field(
      validator=validators.validate_opaque_id,
      metadata=_bq_meta("STRING", "REQUIRED"),
  )
  task_id: str = attrs.field(
      validator=validators.validate_opaque_id,
      metadata=_bq_meta("STRING", "REQUIRED"),
  )
  ci_run_id: str | None = attrs.field(
      default=None,
      validator=validators.validate_optional_opaque_id,
      metadata=_bq_meta("STRING", "NULLABLE"),
  )
  sandbox_execution_id: str | None = attrs.field(
      default=None,
      validator=validators.validate_optional_opaque_id,
      metadata=_bq_meta("STRING", "NULLABLE"),
  )
  host_provider: str = attrs.field(
      converter=validators.strip_lower_if_str,
      validator=validators.validate_open_lowercase_str,
      metadata=_bq_meta("STRING", "REQUIRED"),
  )
  host_domain: str | None = attrs.field(
      default=None,
      converter=attrs.converters.optional(validators.strip_lower_if_str),
      validator=validators.validate_optional_host_domain,
      metadata=_bq_meta("STRING", "NULLABLE"),
  )
  organization: str = attrs.field(
      converter=validators.strip_lower_if_str,
      validator=validators.validate_open_lowercase_str,
      metadata=_bq_meta("STRING", "REQUIRED"),
  )
  repository: str = attrs.field(
      converter=validators.strip_lower_if_str,
      validator=validators.validate_repository_slug,
      metadata=_bq_meta("STRING", "REQUIRED"),
  )
  pr_number: int | None = attrs.field(
      default=None,
      converter=attrs.converters.optional(
          validators.convert_int64("pr_number", min_value=1)
      ),
      metadata=_bq_meta("INT64", "NULLABLE"),
  )
  head_sha: str | None = attrs.field(
      default=None,
      converter=attrs.converters.optional(validators.strip_lower_if_str),
      validator=validators.validate_optional_commit_sha,
      metadata=_bq_meta("STRING", "NULLABLE"),
  )
  event_type: str = attrs.field(
      converter=validators.strip_lower_if_str,
      validator=validators.validate_open_lowercase_str,
      metadata=_bq_meta("STRING", "REQUIRED"),
  )
  execution_mode: str = attrs.field(
      converter=validators.strip_lower_if_str,
      validator=validators.validate_open_lowercase_str,
      metadata=_bq_meta("STRING", "REQUIRED"),
  )
  cm_runner_version: str | None = attrs.field(
      default=None,
      converter=attrs.converters.optional(validators.strip_if_str),
      validator=validators.validate_optional_safe_identifier,
      metadata=_bq_meta("STRING", "NULLABLE"),
  )
  cm_version: str | None = attrs.field(
      default=None,
      converter=_sanitize_untrusted_id("cm_version"),
      metadata=_bq_meta("STRING", "NULLABLE"),
  )
  task_status: TaskStatus = attrs.field(
      converter=_convert_task_status,
      metadata=_bq_meta("STRING", "REQUIRED"),
  )
  exit_code: int | None = attrs.field(
      default=None,
      converter=attrs.converters.optional(
          validators.convert_int64("exit_code")
      ),
      metadata=_bq_meta("INT64", "NULLABLE"),
  )
  error_code: str | None = attrs.field(
      default=None,
      converter=_sanitize_untrusted_id("error_code"),
      metadata=_bq_meta("STRING", "NULLABLE"),
  )
  duration_seconds: float = attrs.field(
      converter=validators.convert_finite_float(
          "duration_seconds", min_value=0.0
      ),
      metadata=_bq_meta("FLOAT64", "REQUIRED"),
  )
  worker_duration_seconds: float | None = attrs.field(
      default=None,
      converter=attrs.converters.optional(
          validators.convert_finite_float(
              "worker_duration_seconds", min_value=0.0
          )
      ),
      metadata=_bq_meta("FLOAT64", "NULLABLE"),
  )
  finding_count: int | None = attrs.field(
      default=None,
      converter=attrs.converters.optional(
          validators.convert_int64("finding_count", min_value=0)
      ),
      metadata=_bq_meta("INT64", "NULLABLE"),
  )
  fix_produced: bool | None = attrs.field(
      default=None,
      converter=validators.convert_optional_bool("fix_produced"),
      metadata=_bq_meta("BOOL", "NULLABLE"),
  )
  verify_verdict: VerifyVerdict | None = attrs.field(
      default=None,
      converter=_convert_verify_verdict,
      metadata=_bq_meta("STRING", "NULLABLE"),
  )
  cm_stats: CmStats | None = attrs.field(
      default=None,
      converter=_convert_untrusted_cm_stats,
      metadata=_bq_meta("RECORD", "NULLABLE"),
  )

  def __attrs_post_init__(self) -> None:
    self._validate_error_code_invariants()
    self._validate_outcome_invariants()

  @classmethod
  def try_create(cls, **kwargs: Any) -> Self | None:
    """Builds a `TelemetryRecord` or fails open by returning `None`.

    If an outer-host field fails validation, logs one redacted warning to
    `stderr` without echoing raw rejected values and returns `None` so callers
    skip emission without failing the CI workflow.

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

  @classmethod
  def from_dict(cls, data: Mapping[str, Any]) -> Self:
    """Deserializes a `TelemetryRecord`, dropping non-allowlisted keys.

    Args:
      data: Mapping of telemetry fields. Unknown extra keys are dropped to
        enforce the zero-code allowlist.

    Returns:
      Validated `TelemetryRecord`.

    Raises:
      ValidationError: If `data` is not a mapping or any outer-host field is
        missing or invalid.
    """
    if not isinstance(data, Mapping):
      raise ValidationError("TelemetryRecord data must be a mapping.")
    known = {field.name for field in attrs.fields(cls)}
    filtered = {key: val for key, val in data.items() if key in known}
    try:
      return cls(**filtered)
    except TypeError as exc:
      raise ValidationError(
          "Invalid or missing TelemetryRecord fields."
      ) from exc

  @classmethod
  def from_json(cls, raw_json: str | bytes) -> Self:
    """Deserializes a `TelemetryRecord` from UTF-8 JSON.

    Args:
      raw_json: JSON-encoded telemetry record object.

    Returns:
      Validated `TelemetryRecord`.

    Raises:
      ValidationError: If JSON decoding or outer-host validation fails.
    """
    try:
      parsed = json.loads(raw_json)
    except (ValueError, TypeError, RecursionError) as exc:
      raise ValidationError("Invalid TelemetryRecord JSON.") from exc
    return cls.from_dict(parsed)

  @classmethod
  def bigquery_schema(cls) -> tuple[BigQueryFieldSpec, ...]:
    """Returns the ordered V1 BigQuery table schema derived from this model."""
    specs: list[BigQueryFieldSpec] = []
    for field in attrs.fields(cls):
      nested = CmStats.bigquery_schema() if field.name == "cm_stats" else ()
      specs.append(
          BigQueryFieldSpec(
              name=field.name,
              field_type=field.metadata["bq_type"],
              mode=field.metadata["bq_mode"],
              fields=nested,
          )
      )
    return tuple(specs)

  def to_bigquery_row(self) -> dict[str, Any]:
    """Serializes this record strictly to its zero-code BigQuery JSON row."""
    row: dict[str, Any] = {}
    for field in attrs.fields(type(self)):
      value = getattr(self, field.name)
      if field.name == "recorded_at":
        row[field.name] = _format_utc_timestamp(value)
      elif isinstance(value, enum.StrEnum):
        row[field.name] = str(value)
      elif isinstance(value, CmStats):
        row[field.name] = value.to_dict()
      else:
        row[field.name] = value
    return row

  def to_dict(self) -> dict[str, Any]:
    """Serializes this record into a JSON-compatible dictionary."""
    return self.to_bigquery_row()

  def to_json(self) -> str:
    """Serializes this record into a deterministic JSON string."""
    return json.dumps(self.to_dict(), sort_keys=True)

  def _validate_error_code_invariants(self) -> None:
    if (
        self.task_status in (TaskStatus.SUCCESS, TaskStatus.NO_FIX)
        and self.error_code is not None
    ):
      raise ValidationError(
          "error_code must be None when task_status is SUCCESS or NO_FIX."
      )

  def _validate_outcome_invariants(self) -> None:
    if self.event_type != "find-diff" and self.finding_count is not None:
      raise ValidationError(
          "finding_count must be None for non-'find-diff' tasks."
      )
    if (
        self.event_type == "find-diff"
        and self.task_status != TaskStatus.SUCCESS
        and self.finding_count is not None
    ):
      raise ValidationError(
          "finding_count must be None on non-SUCCESS 'find-diff' tasks."
      )
    if self.event_type != "fix" and self.fix_produced is not None:
      raise ValidationError("fix_produced must be None for non-'fix' tasks.")
    if (
        self.event_type == "fix"
        and self.task_status != TaskStatus.SUCCESS
        and self.fix_produced is not False
    ):
      raise ValidationError(
          "fix_produced must be False on non-SUCCESS 'fix' tasks."
      )
    if self.event_type != "verify" and self.verify_verdict is not None:
      raise ValidationError(
          "verify_verdict must be None for non-'verify' tasks."
      )
    if (
        self.event_type == "verify"
        and self.task_status != TaskStatus.SUCCESS
        and self.verify_verdict is not None
    ):
      raise ValidationError(
          "verify_verdict must be None on non-SUCCESS 'verify' tasks."
      )


# Governing: docs/openspec/specs/tech/components/telemetry/spec.md#req-0001
# Governing: docs/openspec/specs/tech/components/telemetry/spec.md#req-0005
@attrs.define(frozen=True, kw_only=True)
class TelemetryConfig:
  """Runtime configuration for opt-in BigQuery telemetry.

  Telemetry activates only when `project_id` is explicitly set. `dataset`,
  `table`, and `timeout_seconds` apply deterministic defaults whenever omitted
  or passed as `None`.
  """

  project_id: str | None = attrs.field(
      default=None,
      converter=attrs.converters.optional(validators.strip_if_str),
      validator=validators.validate_optional_gcp_project_id,
  )
  dataset: str = attrs.field(
      default=DEFAULT_BQ_DATASET,
      converter=_default_if_none(DEFAULT_BQ_DATASET),
      validator=validators.validate_bq_dataset,
  )
  table: str = attrs.field(
      default=DEFAULT_BQ_TABLE,
      converter=_default_if_none(DEFAULT_BQ_TABLE),
      validator=validators.validate_bq_table,
  )
  timeout_seconds: float = attrs.field(
      default=DEFAULT_TIMEOUT_SECONDS,
      converter=_convert_timeout_seconds,
  )
  credentials_path: Path | None = attrs.field(
      default=None,
      converter=validators.convert_optional_path,
  )

  @classmethod
  def from_env(cls, env: Mapping[str, str] | None = None) -> Self:
    """Builds a `TelemetryConfig` strictly from dedicated telemetry env vars.

    Never reads `GOOGLE_CLOUD_PROJECT` or `GCP_PROJECT_ID` so telemetry stays
    off unless explicitly configured. Never mutates `env`.

    Args:
      env: Read-only environment mapping (defaults to `os.environ`).

    Returns:
      Validated `TelemetryConfig` (disabled when
      `CODEMENDER_TELEMETRY_BQ_PROJECT` is unset or blank).

    Raises:
      ValidationError: If telemetry is enabled and any configured value is
        invalid.
    """
    source = os.environ if env is None else env
    project_id = _env_optional_str(source, ENV_BQ_PROJECT)
    if project_id is None:
      return cls(project_id=None)
    timeout_raw = _env_optional_str(source, ENV_TIMEOUT_SECONDS)
    timeout = (
        None
        if timeout_raw is None
        else _parse_env_float(timeout_raw, field_name="timeout_seconds")
    )
    return cls(
        project_id=project_id,
        dataset=_env_optional_str(source, ENV_BQ_DATASET),
        table=_env_optional_str(source, ENV_BQ_TABLE),
        timeout_seconds=timeout,
        credentials_path=_env_optional_str(source, ENV_CREDENTIALS_PATH),
    )

  @classmethod
  def from_dict(cls, data: Mapping[str, Any]) -> Self:
    """Deserializes a `TelemetryConfig` from a mapping.

    Args:
      data: Mapping containing `TelemetryConfig` fields.

    Returns:
      Validated `TelemetryConfig`.

    Raises:
      ValidationError: If `data` is not a mapping or contains invalid fields.
    """
    if not isinstance(data, Mapping):
      raise ValidationError("TelemetryConfig data must be a mapping.")
    try:
      return cls(**data)
    except TypeError as exc:
      raise ValidationError("Invalid TelemetryConfig fields.") from exc

  @classmethod
  def from_json(cls, raw_json: str | bytes) -> Self:
    """Deserializes a `TelemetryConfig` from UTF-8 JSON.

    Args:
      raw_json: JSON-encoded configuration object.

    Returns:
      Validated `TelemetryConfig`.

    Raises:
      ValidationError: If JSON decoding or validation fails.
    """
    try:
      parsed = json.loads(raw_json)
    except (ValueError, TypeError, RecursionError) as exc:
      raise ValidationError("Invalid TelemetryConfig JSON.") from exc
    return cls.from_dict(parsed)

  @property
  def enabled(self) -> bool:
    """Returns True when a BigQuery destination project is configured."""
    return self.project_id is not None

  @property
  def table_id(self) -> str | None:
    """Returns `project.dataset.table` when enabled, or `None` when disabled."""
    if self.project_id is None:
      return None
    return f"{self.project_id}.{self.dataset}.{self.table}"

  def to_dict(self) -> dict[str, Any]:
    """Serializes this config into a JSON-compatible dictionary."""
    return {
        "project_id": self.project_id,
        "dataset": self.dataset,
        "table": self.table,
        "timeout_seconds": self.timeout_seconds,
        "credentials_path": (
            str(self.credentials_path)
            if self.credentials_path is not None
            else None
        ),
    }

  def to_json(self) -> str:
    """Serializes this config into a deterministic JSON string."""
    return json.dumps(self.to_dict(), sort_keys=True)
