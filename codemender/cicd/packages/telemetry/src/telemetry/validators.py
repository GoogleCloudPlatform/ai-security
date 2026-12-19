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
"""Strict validators and converters for trusted outer-host (Zone 1) inputs.

Validates CI-host metadata and config by raising `ValidationError` (without
echoing raw rejected values) so `TelemetryRecord.try_create()` skips invalid
records rather than leaking URLs or credentials. For untrusted sandbox (Zone 2)
inputs that degrade to `None` without dropping the record, see `sanitizers.py`.
"""

from __future__ import annotations

from collections.abc import Callable
import datetime
import math
from pathlib import Path
import string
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
MAX_IDENT_LEN = 1024

_ASCII_LOWER = frozenset(string.ascii_lowercase)
_ASCII_LOWER_DIGIT = frozenset(string.ascii_lowercase + string.digits)
_ASCII_ALNUM = frozenset(string.ascii_letters + string.digits)
_HEX_LOWER = frozenset("0123456789abcdef")

_GCP_PROJECT_CHARS = _ASCII_LOWER_DIGIT | frozenset("-")
DATASET_CHARS = _ASCII_ALNUM | frozenset("_")
TABLE_CHARS = DATASET_CHARS | frozenset("-")
_SAFE_ID_CHARS = _ASCII_ALNUM | frozenset("._:/+-")

_AttrValidator = Callable[[Any, Any, Any], None]


class ValidationError(Exception):
  """Raised when a telemetry record field or config value fails validation."""


def has_control_chars(value: str) -> bool:
  """Returns True if `value` contains any ASCII or Unicode control character."""
  return any(
      ord(ch) < 32 or ord(ch) == 127 or unicodedata.category(ch).startswith("C")
      for ch in value
  )


def is_safe_identifier(value: Any) -> bool:
  """Returns True when `value` is a single-line, length-bounded safe ID."""
  if type(value) is not str or not 1 <= len(value) <= MAX_SAFE_ID_LEN:
    return False
  if value[0] not in _ASCII_ALNUM or not set(value) <= _SAFE_ID_CHARS:
    return False
  return "://" not in value and ".." not in value


def is_valid_non_negative_int64(value: Any) -> bool:
  """Returns True when `value` is a non-negative 64-bit integer (not bool)."""
  return type(value) is int and 0 <= value <= INT64_MAX


def is_valid_non_negative_float(value: Any) -> bool:
  """Returns True when `value` is a finite non-negative number (not bool)."""
  if type(value) not in (int, float):
    return False
  try:
    numeric = float(value)
  except OverflowError:
    return False
  return math.isfinite(numeric) and numeric >= 0.0


def strip_if_str(value: Any) -> Any:
  """Returns `value.strip()` for `str` inputs, leaving other types unchanged."""
  return value.strip() if isinstance(value, str) else value


def strip_lower_if_str(value: Any) -> Any:
  """Returns `value.strip().lower()` for `str` inputs, else `value`."""
  return value.strip().lower() if isinstance(value, str) else value


def as_validator(
    check_fn: Callable[..., Any], *, optional: bool = False, **kwargs: Any
) -> _AttrValidator:
  """Adapts a `check_*(value, *, field_name, ...)` helper for `attrs`.

  Args:
    check_fn: Validation function accepting `(value, field_name=..., **kwargs)`.
    optional: When True, permits `None` without calling `check_fn`.
    **kwargs: Extra keyword arguments forwarded to `check_fn`.

  Returns:
    An `attrs` validator callable.
  """

  def _validator(
      instance: Any, attribute: attrs.Attribute[Any], value: Any
  ) -> None:
    del instance
    check_fn(value, field_name=attribute.name, **kwargs)

  return attrs.validators.optional(_validator) if optional else _validator


def check_charset(
    value: Any,
    *,
    field_name: str,
    allowed: frozenset[str],
    max_len: int,
    description: str,
) -> str:
  """Validates length and allowed ASCII characters for an identifier.

  Raises:
    ValidationError: If `value` is empty, oversized, or has disallowed chars.
  """
  if (
      not isinstance(value, str)
      or not 1 <= len(value) <= max_len
      or not set(value) <= allowed
  ):
    raise ValidationError(f"{field_name} must be {description}.")
  return value


def check_opaque_id(value: Any, *, field_name: str) -> str:
  """Validates a non-empty opaque correlation ID without modifying its text.

  Raises:
    ValidationError: If `value` is empty, oversized, or has control chars.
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


def check_open_lowercase_str(value: Any, *, field_name: str) -> str:
  """Validates a trimmed, lowercased open identifier string.

  Raises:
    ValidationError: If `value` is empty, uppercase, oversized, has whitespace
      or control chars, or contains URL/query/credential markers.
  """
  if not isinstance(value, str) or not 1 <= len(value) <= MAX_OPEN_STR_LEN:
    raise ValidationError(f"{field_name} must be a non-empty bounded string.")
  if value != value.lower():
    raise ValidationError(f"{field_name} must be lowercase.")
  if has_control_chars(value) or any(ch.isspace() for ch in value):
    raise ValidationError(
        f"{field_name} must not contain whitespace or control characters."
    )
  if any(bad in value for bad in ("://", "@", "?", "#")):
    raise ValidationError(
        f"{field_name} must not contain URLs, query parameters, or credentials."
    )
  return value


def check_repository_slug(
    value: Any, *, field_name: str = "repository"
) -> str:
  """Validates a host-relative repository slug (supports nested groups).

  Raises:
    ValidationError: If `value` is not lowercase or contains URLs, credentials,
      query/fragments, local paths, traversal segments, whitespace, or control
      characters.
  """
  if not isinstance(value, str) or not 1 <= len(value) <= MAX_OPEN_STR_LEN:
    raise ValidationError(
        f"{field_name} must be a non-empty bounded repository slug."
    )
  if value != value.lower():
    raise ValidationError(f"{field_name} must be lowercase.")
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


def check_commit_sha(value: Any, *, field_name: str = "head_sha") -> str:
  """Validates a 40- or 64-character lowercase hexadecimal Git commit SHA.

  Raises:
    ValidationError: If `value` is not a 40- or 64-char hex commit SHA.
  """
  if (
      not isinstance(value, str)
      or len(value) not in (40, 64)
      or not set(value) <= _HEX_LOWER
  ):
    raise ValidationError(
        f"{field_name} must be a 40- or 64-character hexadecimal commit SHA."
    )
  return value


def check_gcp_project_id(value: Any, *, field_name: str = "project_id") -> str:
  """Validates a standard GCP project ID (6-30 lowercase chars/digits/hyphens).

  Raises:
    ValidationError: If `value` is not a valid GCP project ID.
  """
  if (
      not isinstance(value, str)
      or not 6 <= len(value) <= 30
      or value[0] not in _ASCII_LOWER
      or value[-1] not in _ASCII_LOWER_DIGIT
      or not set(value) <= _GCP_PROJECT_CHARS
  ):
    raise ValidationError(
        f"{field_name} must be a valid GCP project ID (6-30 lowercase"
        " letters, digits, or hyphens)."
    )
  return value


def check_safe_identifier(value: Any, *, field_name: str) -> str:
  """Validates a single-line, length-bounded safe identifier.

  Raises:
    ValidationError: If `value` fails `is_safe_identifier()`.
  """
  if not is_safe_identifier(value):
    raise ValidationError(
        f"{field_name} must be a single-line bounded safe identifier."
    )
  return value


def convert_int64(
    field_name: str,
    *,
    min_value: int = INT64_MIN,
    max_value: int = INT64_MAX,
) -> Callable[[Any], int]:
  """Returns an `attrs` converter validating strict `INT64` bounds."""

  def _converter(value: Any) -> int:
    if type(value) is not int:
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
  """Returns an `attrs` converter validating finite numeric bounds."""

  def _converter(value: Any) -> float:
    if type(value) not in (int, float):
      raise ValidationError(f"{field_name} must be a finite number.")
    try:
      numeric = float(value)
    except OverflowError as exc:
      raise ValidationError(f"{field_name} must be a finite number.") from exc
    if not math.isfinite(numeric):
      raise ValidationError(f"{field_name} must be a finite number.")
    if (strict_min and numeric <= min_value) or (
        not strict_min and numeric < min_value
    ):
      op = ">" if strict_min else ">="
      raise ValidationError(f"{field_name} must be {op} {min_value}.")
    return 0.0 if numeric == 0.0 else numeric

  return _converter


def convert_optional_bool(field_name: str) -> Callable[[Any], bool | None]:
  """Returns an `attrs` converter accepting `bool` or `None` strictly."""

  def _converter(value: Any) -> bool | None:
    if value is None:
      return None
    if not isinstance(value, bool):
      raise ValidationError(f"{field_name} must be a boolean or None.")
    return value

  return _converter


def convert_utc_timestamp(value: Any) -> datetime.datetime:
  """Normalizes a timezone-aware `datetime` into UTC.

  Raises:
    ValidationError: If `value` is not timezone-aware or overflows UTC range.
  """
  if not isinstance(value, datetime.datetime) or value.tzinfo is None:
    raise ValidationError("recorded_at must be a timezone-aware datetime.")
  try:
    if value.utcoffset() is None:
      raise ValidationError("recorded_at must be a timezone-aware datetime.")
    return value.astimezone(datetime.timezone.utc)
  except (OverflowError, TypeError, ValueError) as exc:
    raise ValidationError(
        "recorded_at must have a valid UTC-convertible timezone."
    ) from exc


def convert_optional_path(value: Any) -> Path | None:
  """Converts a non-empty path string or `Path` into a `Path`, or `None`.

  Raises:
    ValidationError: If `value` is blank, contains control chars, or is invalid.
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
