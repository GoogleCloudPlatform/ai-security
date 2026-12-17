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
"""Reusable `attrs` validators and converters for telemetry models.

Error messages intentionally omit raw rejected values so outer-host failures
(such as credentialed URLs) never leak into `stderr` diagnostics.
"""

from __future__ import annotations

from collections.abc import Callable
import datetime
import math
from pathlib import Path
import re
from typing import Any
import unicodedata

import attrs


INT64_MIN = -(1 << 63)
INT64_MAX = (1 << 63) - 1
MAX_SAFE_ID_LEN = 128
MAX_OPEN_STR_LEN = 256
MAX_CORRELATION_ID_LEN = 512
MAX_CM_STATS_BYTES = 65_536
MAX_MODELS_COUNT = 32

_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/+-]*\Z")
_COMMIT_SHA_RE = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")
_HOST_DOMAIN_RE = re.compile(
    r"^[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?(?::[0-9]{1,5})?\Z"
)
_GCP_PROJECT_RE = re.compile(r"^[a-z][a-z0-9-]{4,28}[a-z0-9]\Z")
_BQ_DATASET_RE = re.compile(r"^[A-Za-z0-9_]{1,1024}\Z")
_BQ_TABLE_RE = re.compile(r"^[A-Za-z0-9_-]{1,1024}\Z")


class ValidationError(Exception):
  """Raised when a telemetry record field or config value fails validation."""


def has_control_chars(value: str) -> bool:
  """Returns True if `value` contains any ASCII or Unicode control character.

  Args:
    value: String to inspect.

  Returns:
    True when any character is a control character (including NUL, newline,
    carriage return, or tab), else False.
  """
  return any(
      ord(ch) < 32 or ord(ch) == 127 or unicodedata.category(ch).startswith("C")
      for ch in value
  )


def is_safe_identifier(value: Any) -> bool:
  """Returns True when `value` is a single-line, length-bounded safe ID.

  Args:
    value: Candidate identifier (for example `cm_version`, `error_code`, or a
      model ID).

  Returns:
    True if `value` is a non-empty bounded safe identifier without whitespace,
    control characters, URL schemes, or traversal sequences.
  """
  if not isinstance(value, str):
    return False
  if not value or len(value) > MAX_SAFE_ID_LEN:
    return False
  if has_control_chars(value) or "://" in value or ".." in value:
    return False
  return bool(_SAFE_ID_RE.match(value))


def is_valid_non_negative_int64(value: Any) -> bool:
  """Returns True when `value` is a non-negative 64-bit integer (not bool).

  Args:
    value: Candidate count value to inspect.

  Returns:
    True if `value` is an `int` (excluding `bool`) in `[0, INT64_MAX]`.
  """
  return (
      isinstance(value, int)
      and not isinstance(value, bool)
      and 0 <= value <= INT64_MAX
  )


def is_valid_non_negative_float(value: Any) -> bool:
  """Returns True when `value` is a finite non-negative number (not bool).

  Args:
    value: Candidate duration value to inspect.

  Returns:
    True if `value` is an `int` or `float` (excluding `bool`) that is finite
    and `>= 0.0`.
  """
  if isinstance(value, bool) or not isinstance(value, (int, float)):
    return False
  try:
    numeric = float(value)
  except OverflowError:
    return False
  return math.isfinite(numeric) and numeric >= 0.0


def strip_if_str(value: Any) -> Any:
  """Returns `value.strip()` for `str` inputs, leaving other types unchanged.

  Args:
    value: Candidate field value.

  Returns:
    Stripped `str` if `value` is a `str`, otherwise `value` unchanged so
    validators can reject non-string types cleanly.
  """
  return value.strip() if isinstance(value, str) else value


def strip_lower_if_str(value: Any) -> Any:
  """Returns `value.strip().lower()` for `str` inputs, else `value` unchanged.

  Args:
    value: Candidate field value.

  Returns:
    Trimmed, lowercased `str` if `value` is a `str`, otherwise `value`.
  """
  return value.strip().lower() if isinstance(value, str) else value


def check_opaque_id(value: Any, *, field_name: str) -> str:
  """Validates a non-empty opaque correlation ID without modifying its text.

  Args:
    value: Candidate correlation identifier.
    field_name: Field name included in `ValidationError`.

  Returns:
    The exact unmodified string `value`.

  Raises:
    ValidationError: If `value` is not a non-empty string, exceeds the length
      bound, or contains control characters.
  """
  if not isinstance(value, str) or not value.strip():
    raise ValidationError(f"{field_name} must be a non-empty string.")
  if len(value) > MAX_CORRELATION_ID_LEN:
    raise ValidationError(
        f"{field_name} exceeds maximum length of {MAX_CORRELATION_ID_LEN}."
    )
  if has_control_chars(value):
    raise ValidationError(f"{field_name} must not contain control characters.")
  return value


def validate_opaque_id(
    instance: Any, attribute: attrs.Attribute[Any], value: Any
) -> None:
  """`attrs` validator for unmodified opaque correlation IDs.

  Args:
    instance: Model instance being validated (unused).
    attribute: Attribute descriptor providing the field name.
    value: Candidate value.

  Raises:
    ValidationError: If `value` is not a valid opaque correlation ID.
  """
  del instance
  check_opaque_id(value, field_name=attribute.name)


validate_optional_opaque_id = attrs.validators.optional(validate_opaque_id)


def check_open_lowercase_str(value: Any, *, field_name: str) -> str:
  """Validates a trimmed, lowercased open identifier string.

  Args:
    value: Candidate open identifier (for example `host_provider`,
      `organization`, `event_type`, or `execution_mode`).
    field_name: Field name included in `ValidationError`.

  Returns:
    The validated open lowercase string `value`.

  Raises:
    ValidationError: If `value` is empty, oversized, contains whitespace,
      control characters, URL schemes, or credential markers.
  """
  if not isinstance(value, str) or not value:
    raise ValidationError(f"{field_name} must be a non-empty string.")
  if len(value) > MAX_OPEN_STR_LEN:
    raise ValidationError(
        f"{field_name} exceeds maximum length of {MAX_OPEN_STR_LEN}."
    )
  if has_control_chars(value) or any(ch.isspace() for ch in value):
    raise ValidationError(
        f"{field_name} must not contain whitespace or control characters."
    )
  if any(bad in value for bad in ("://", "@", "?", "#")):
    raise ValidationError(
        f"{field_name} must not contain URLs, query parameters, or"
        " credentials."
    )
  return value


def validate_open_lowercase_str(
    instance: Any, attribute: attrs.Attribute[Any], value: Any
) -> None:
  """`attrs` validator for trimmed, lowercased open identifier strings.

  Args:
    instance: Model instance being validated (unused).
    attribute: Attribute descriptor providing the field name.
    value: Candidate value.

  Raises:
    ValidationError: If `value` fails open-string validation.
  """
  del instance
  check_open_lowercase_str(value, field_name=attribute.name)


def check_host_domain(value: Any, *, field_name: str = "host_domain") -> str:
  """Validates a trimmed, lowercased self-hosted domain (with optional port).

  Args:
    value: Candidate hostname string.
    field_name: Field name included in `ValidationError`.

  Returns:
    The validated lowercase hostname `value`.

  Raises:
    ValidationError: If `value` is not a valid hostname or has an invalid port.
  """
  if not isinstance(value, str) or not value:
    raise ValidationError(f"{field_name} must be a non-empty hostname.")
  if has_control_chars(value) or ".." in value:
    raise ValidationError(f"{field_name} must be a valid hostname.")
  if not _HOST_DOMAIN_RE.match(value):
    raise ValidationError(f"{field_name} must be a valid hostname.")
  if ":" in value:
    _, port_str = value.rsplit(":", 1)
    port = int(port_str)
    if not 1 <= port <= 65535:
      raise ValidationError(f"{field_name} port must be between 1 and 65535.")
  return value


def validate_host_domain(
    instance: Any, attribute: attrs.Attribute[Any], value: Any
) -> None:
  """`attrs` validator for self-hosted domain names.

  Args:
    instance: Model instance being validated (unused).
    attribute: Attribute descriptor providing the field name.
    value: Candidate value.

  Raises:
    ValidationError: If `value` is not a valid hostname.
  """
  del instance
  check_host_domain(value, field_name=attribute.name)


validate_optional_host_domain = attrs.validators.optional(validate_host_domain)


def check_repository_slug(
    value: Any, *, field_name: str = "repository"
) -> str:
  """Validates a host-relative repository slug (supports nested groups).

  Args:
    value: Candidate repository slug (for example `acme/platform/app`).
    field_name: Field name included in `ValidationError`.

  Returns:
    The validated repository slug `value`.

  Raises:
    ValidationError: If `value` is not a safe host-relative repository slug.
  """
  if not isinstance(value, str) or not value or len(value) > MAX_OPEN_STR_LEN:
    raise ValidationError(
        f"{field_name} must be a non-empty bounded repository slug."
    )
  if has_control_chars(value) or any(ch.isspace() for ch in value):
    raise ValidationError(
        f"{field_name} must not contain whitespace or control characters."
    )
  if (
      any(bad in value for bad in ("://", "@", "\\", ":", "//", "?", "#"))
      or value.startswith("/")
      or value.endswith("/")
  ):
    raise ValidationError(
        f"{field_name} must be a host-relative slug without URLs,"
        " credentials, or local paths."
    )
  parts = value.split("/")
  if len(parts) < 2 or any(
      not part or part in (".", "..") or part.startswith("~") for part in parts
  ):
    raise ValidationError(
        f"{field_name} must be a host-relative slug like 'org/repo'."
    )
  return value


def validate_repository_slug(
    instance: Any, attribute: attrs.Attribute[Any], value: Any
) -> None:
  """`attrs` validator for host-relative repository slugs.

  Args:
    instance: Model instance being validated (unused).
    attribute: Attribute descriptor providing the field name.
    value: Candidate value.

  Raises:
    ValidationError: If `value` is not a valid host-relative repository slug.
  """
  del instance
  check_repository_slug(value, field_name=attribute.name)


def check_commit_sha(value: Any, *, field_name: str = "head_sha") -> str:
  """Validates a 40- or 64-character lowercase hexadecimal Git commit SHA.

  Args:
    value: Candidate commit SHA string.
    field_name: Field name included in `ValidationError`.

  Returns:
    The validated commit SHA `value`.

  Raises:
    ValidationError: If `value` is not a 40- or 64-char hex commit SHA.
  """
  if not isinstance(value, str) or not _COMMIT_SHA_RE.match(value):
    raise ValidationError(
        f"{field_name} must be a 40- or 64-character hexadecimal commit SHA."
    )
  return value


def validate_commit_sha(
    instance: Any, attribute: attrs.Attribute[Any], value: Any
) -> None:
  """`attrs` validator for Git commit SHAs.

  Args:
    instance: Model instance being validated (unused).
    attribute: Attribute descriptor providing the field name.
    value: Candidate value.

  Raises:
    ValidationError: If `value` is not a valid commit SHA.
  """
  del instance
  check_commit_sha(value, field_name=attribute.name)


validate_optional_commit_sha = attrs.validators.optional(validate_commit_sha)


def validate_safe_identifier(
    instance: Any, attribute: attrs.Attribute[Any], value: Any
) -> None:
  """`attrs` validator requiring a single-line, length-bounded safe ID.

  Args:
    instance: Model instance being validated (unused).
    attribute: Attribute descriptor providing the field name.
    value: Candidate identifier.

  Raises:
    ValidationError: If `value` is not a safe identifier.
  """
  del instance
  if not is_safe_identifier(value):
    raise ValidationError(
        f"{attribute.name} must be a single-line bounded safe identifier."
    )


validate_optional_safe_identifier = attrs.validators.optional(
    validate_safe_identifier
)


def convert_int64(
    field_name: str,
    *,
    min_value: int = INT64_MIN,
    max_value: int = INT64_MAX,
) -> Callable[[Any], int]:
  """Returns an `attrs` converter validating strict `INT64` bounds.

  Args:
    field_name: Field name included in `ValidationError`.
    min_value: Inclusive lower bound.
    max_value: Inclusive upper bound.

  Returns:
    Converter callable accepting only `int` (excluding `bool` and `float`)
    within `[min_value, max_value]`.
  """

  def _converter(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
      raise ValidationError(f"{field_name} must be an integer.")
    if value < min_value or value > max_value:
      raise ValidationError(
          f"{field_name} must be between {min_value} and {max_value}."
      )
    return value

  return _converter


def convert_finite_float(
    field_name: str,
    *,
    min_value: float = 0.0,
    strict_min: bool = False,
) -> Callable[[Any], float]:
  """Returns an `attrs` converter validating finite numeric bounds.

  Args:
    field_name: Field name included in `ValidationError`.
    min_value: Lower bound (`>=` by default, or `>` when `strict_min=True`).
    strict_min: Whether values equal to `min_value` are rejected.

  Returns:
    Converter callable returning a finite `float` and rejecting `bool` inputs.
  """

  def _converter(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
      raise ValidationError(f"{field_name} must be a finite number.")
    try:
      numeric = float(value)
    except OverflowError as exc:
      raise ValidationError(f"{field_name} must be a finite number.") from exc
    if not math.isfinite(numeric):
      raise ValidationError(f"{field_name} must be a finite number.")
    if strict_min and numeric <= min_value:
      raise ValidationError(f"{field_name} must be > {min_value}.")
    if not strict_min and numeric < min_value:
      raise ValidationError(f"{field_name} must be >= {min_value}.")
    return 0.0 if numeric == 0.0 else numeric

  return _converter


def convert_optional_bool(field_name: str) -> Callable[[Any], bool | None]:
  """Returns an `attrs` converter accepting `bool` or `None` strictly.

  Args:
    field_name: Field name included in `ValidationError`.

  Returns:
    Converter callable returning `bool | None` without coercing ints/strings.
  """

  def _converter(value: Any) -> bool | None:
    if value is None:
      return None
    if not isinstance(value, bool):
      raise ValidationError(f"{field_name} must be a boolean or None.")
    return value

  return _converter


def convert_utc_timestamp(value: Any) -> datetime.datetime:
  """Converts a timezone-aware `datetime` or RFC 3339 string into UTC.

  Args:
    value: Timezone-aware `datetime.datetime` or ISO-8601/RFC 3339 string with
      an explicit UTC offset or `Z` suffix.

  Returns:
    UTC timezone-aware `datetime.datetime`.

  Raises:
    ValidationError: If `value` is naive, unparseable, or an unsupported type.
  """
  if isinstance(value, datetime.datetime):
    if value.tzinfo is None or value.utcoffset() is None:
      raise ValidationError("recorded_at must be timezone-aware.")
    try:
      return value.astimezone(datetime.timezone.utc)
    except OverflowError as exc:
      raise ValidationError("recorded_at is out of UTC range.") from exc
  if isinstance(value, str):
    if not value.strip() or has_control_chars(value):
      raise ValidationError("recorded_at must be a valid RFC 3339 timestamp.")
    try:
      parsed = datetime.datetime.fromisoformat(value.strip())
    except ValueError as exc:
      raise ValidationError(
          "recorded_at must be a valid RFC 3339 timestamp."
      ) from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
      raise ValidationError("recorded_at must include a timezone offset.")
    try:
      return parsed.astimezone(datetime.timezone.utc)
    except OverflowError as exc:
      raise ValidationError("recorded_at is out of UTC range.") from exc
  raise ValidationError(
      "recorded_at must be a timezone-aware datetime or RFC 3339 string."
  )


def check_gcp_project_id(
    value: Any, *, field_name: str = "project_id"
) -> str:
  """Validates a standard GCP project ID.

  Args:
    value: Candidate GCP project ID.
    field_name: Field name included in `ValidationError`.

  Returns:
    The validated GCP project ID `value`.

  Raises:
    ValidationError: If `value` is not a valid standard GCP project ID.
  """
  if not isinstance(value, str) or not _GCP_PROJECT_RE.match(value):
    raise ValidationError(
        f"{field_name} must be a valid GCP project ID (6-30 lowercase"
        " letters, digits, or hyphens)."
    )
  return value


def validate_gcp_project_id(
    instance: Any, attribute: attrs.Attribute[Any], value: Any
) -> None:
  """`attrs` validator for optional GCP project IDs.

  Args:
    instance: Model instance being validated (unused).
    attribute: Attribute descriptor providing the field name.
    value: Candidate project ID.

  Raises:
    ValidationError: If `value` is not a valid GCP project ID.
  """
  del instance
  check_gcp_project_id(value, field_name=attribute.name)


validate_optional_gcp_project_id = attrs.validators.optional(
    validate_gcp_project_id
)


def validate_bq_dataset(
    instance: Any, attribute: attrs.Attribute[Any], value: Any
) -> None:
  """`attrs` validator for BigQuery dataset identifiers.

  Args:
    instance: Model instance being validated (unused).
    attribute: Attribute descriptor providing the field name.
    value: Candidate dataset identifier.

  Raises:
    ValidationError: If `value` is not a valid BigQuery dataset ID.
  """
  del instance
  if not isinstance(value, str) or not _BQ_DATASET_RE.match(value):
    raise ValidationError(
        f"{attribute.name} must be a valid BigQuery dataset name."
    )


def validate_bq_table(
    instance: Any, attribute: attrs.Attribute[Any], value: Any
) -> None:
  """`attrs` validator for BigQuery table identifiers.

  Args:
    instance: Model instance being validated (unused).
    attribute: Attribute descriptor providing the field name.
    value: Candidate table identifier.

  Raises:
    ValidationError: If `value` is not a valid BigQuery table ID.
  """
  del instance
  if not isinstance(value, str) or not _BQ_TABLE_RE.match(value):
    raise ValidationError(
        f"{attribute.name} must be a valid BigQuery table name."
    )


def convert_optional_path(value: Any) -> Path | None:
  """Converts a non-empty path string or `Path` into a `Path`, or `None`.

  Rejects empty strings, whitespace-only strings, and control characters
  before calling `Path(...)` so blank inputs never become `Path(".")`.

  Args:
    value: Candidate filesystem path or `None`.

  Returns:
    `Path` instance when `value` is set, or `None`.

  Raises:
    ValidationError: If `value` is blank, contains control characters, or is
      not a `Path` or `str`.
  """
  if value is None:
    return None
  if isinstance(value, Path):
    raw = str(value)
  elif isinstance(value, str):
    raw = value.strip()
  else:
    raise ValidationError("credentials_path must be a string or Path.")
  if not raw.strip() or has_control_chars(raw):
    raise ValidationError(
        "credentials_path must be a non-empty path without control characters."
    )
  return Path(raw)
