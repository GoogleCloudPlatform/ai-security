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
"""Internal regex-free validators and Zone 2 sanitizers for `telemetry`."""

from collections.abc import Mapping
import enum
import itertools
import json
import logging
import math
import string
from typing import Any
import unicodedata


logger = logging.getLogger("telemetry.models")

INT64_MIN = -(2**63)
INT64_MAX = 2**63 - 1
MAX_SAFE_ID_LEN = 128
MAX_OPEN_STR_LEN = 256
MAX_CM_STATS_BYTES = 65_536
MAX_MODELS_COUNT = 32
MAX_MODELS_SCAN = 4096

_ASCII_ALNUM = frozenset(string.ascii_letters + string.digits)
_HEX_LOWER = frozenset("0123456789abcdef")

_SAFE_ID_CHARS = _ASCII_ALNUM | frozenset("._:+-")
_MODEL_ID_CHARS = _SAFE_ID_CHARS | frozenset("/@")
_MODEL_TAG_CHARS = _ASCII_ALNUM | frozenset("_-")


class ValidationError(Exception):
  """Raised when a telemetry record field fails validation."""


def has_control_chars(value: str) -> bool:
  """Returns True if `value` contains ASCII/Unicode control or line breaks."""
  return any(
      unicodedata.category(ch).startswith("C")
      or unicodedata.category(ch) in ("Zl", "Zp")
      for ch in value
  )


def _coerce_id_str(value: Any) -> str | None:
  if type(value) is str:
    return value
  return str(value) if isinstance(value, enum.StrEnum) else None


def safe_id_or_none(value: Any) -> str | None:
  """Returns a flat safe identifier (`cm_version`, `error_code`), or None."""
  text = _coerce_id_str(value)
  if text is None or not 1 <= len(text) <= MAX_SAFE_ID_LEN:
    return None
  if text[0] not in _ASCII_ALNUM or not set(text) <= _SAFE_ID_CHARS:
    return None
  return None if ".." in text else text


def safe_model_id_or_none(value: Any) -> str | None:
  """Returns a safe model ID (Vertex `/` and `@` tags; rejects URLs/emails)."""
  text = _coerce_id_str(value)
  if (
      text is None
      or not 1 <= len(text) <= MAX_SAFE_ID_LEN
      or text[0] not in _ASCII_ALNUM
      or not set(text) <= _MODEL_ID_CHARS
      or "://" in text
  ):
    return None
  prefix, sep, tag = text.partition("@")
  if sep and (
      ":" in prefix
      or not tag
      or tag[0] not in _ASCII_ALNUM
      or not set(tag) <= _MODEL_TAG_CHARS
  ):
    return None
  if any(part in ("", ".", "..") for part in prefix.split("/")):
    return None
  return text


def check_int64(
    value: Any, field_name: str, *, min_value: int = INT64_MIN
) -> int:
  """Validates a strict `INT64` integer (rejecting `bool`)."""
  if type(value) is not int:
    raise ValidationError(f"{field_name} must be an integer.")
  if value < min_value or value > INT64_MAX:
    raise ValidationError(
        f"{field_name} must be between {min_value} and {INT64_MAX}."
    )
  return value


def check_finite_float(value: Any, field_name: str) -> float:
  """Validates a finite non-negative float, normalizing -0.0."""
  if type(value) not in (int, float):
    raise ValidationError(f"{field_name} must be a finite number.")
  try:
    numeric = float(value)
  except OverflowError as exc:
    raise ValidationError(f"{field_name} must be a finite number.") from exc
  if not math.isfinite(numeric):
    raise ValidationError(f"{field_name} must be a finite number.")
  if numeric < 0.0:
    raise ValidationError(f"{field_name} must be >= 0.0.")
  return 0.0 if numeric == 0.0 else numeric


def check_opaque_id(value: Any, field_name: str) -> str:
  """Validates an unmodified non-empty opaque correlation ID."""
  text = _coerce_id_str(value)
  if text is None or not text.strip():
    raise ValidationError(f"{field_name} must be a non-empty string.")
  if any(unicodedata.category(ch) in ("Cc", "Cs", "Zl", "Zp") for ch in text):
    raise ValidationError(f"{field_name} contains invalid characters.")
  return text


def check_open_str(value: Any, field_name: str) -> str:
  """Trims, lowercases, and validates a bounded URL-free open identifier."""
  if not isinstance(value, str):
    raise ValidationError(f"{field_name} must be a non-empty bounded string.")
  text = value.strip().lower()
  if not 1 <= len(text) <= MAX_OPEN_STR_LEN:
    raise ValidationError(f"{field_name} must be a non-empty bounded string.")
  if has_control_chars(value) or any(ch.isspace() for ch in text):
    raise ValidationError(
        f"{field_name} must not contain whitespace or control characters."
    )
  if any(bad in text for bad in ("://", "@", "?", "#")):
    raise ValidationError(
        f"{field_name} must not contain URLs, query parameters, or credentials."
    )
  return text


def check_repository(value: Any) -> str:
  """Trims, lowercases, and validates a host-relative repository slug."""
  slug = check_open_str(value, "repository")
  if "\\" in slug or ":" in slug:
    raise ValidationError(
        "repository must be a host-relative slug without local paths."
    )
  parts = slug.split("/")
  if len(parts) < 2 or any(
      part in ("", ".", "..") or part.startswith("~") for part in parts
  ):
    raise ValidationError(
        "repository must be a host-relative slug like 'org/repo'."
    )
  return slug


def check_commit_sha(value: Any) -> str:
  """Validates a 40- or 64-character lowercase hexadecimal commit SHA."""
  if isinstance(value, str) and not has_control_chars(value):
    sha = value.strip().lower()
    if len(sha) in (40, 64) and set(sha) <= _HEX_LOWER:
      return sha
  raise ValidationError(
      "head_sha must be a 40- or 64-character hexadecimal commit SHA."
  )


def check_safe_host_id(value: Any) -> str:
  """Validates a trusted single-line flat safe identifier."""
  text = _coerce_id_str(value)
  if text is not None and not has_control_chars(text):
    cleaned = safe_id_or_none(text.strip())
    if cleaned is not None:
      return cleaned
  raise ValidationError(
      "cm_runner_version must be a single-line bounded safe identifier."
  )


def check_fix_produced(value: Any) -> bool:
  """Validates a strict boolean for `fix_produced`."""
  if isinstance(value, bool):
    return value
  raise ValidationError("fix_produced must be a boolean or None.")


def sanitize_id(value: Any, field_name: str) -> str | None:
  """Fail-open Zone 2 sanitizer for flat safe identifiers."""
  cleaned = safe_id_or_none(value)
  if cleaned is not None:
    return cleaned
  logger.warning(
      "Degrading invalid untrusted telemetry field %s to NULL.", field_name
  )
  return None


def sanitize_count(value: Any, field_name: str) -> int | None:
  """Fail-open Zone 2 sanitizer for non-negative `INT64` usage counts."""
  try:
    return check_int64(value, f"cm_stats.{field_name}", min_value=0)
  except ValidationError:
    logger.warning(
        "Degrading invalid telemetry cm_stats.%s to NULL.", field_name
    )
    return None


def sanitize_stats_duration(value: Any) -> float | None:
  """Fail-open Zone 2 sanitizer for `cm_stats.duration_seconds`."""
  try:
    return check_finite_float(value, "cm_stats.duration_seconds")
  except ValidationError:
    logger.warning(
        "Degrading invalid telemetry cm_stats.duration_seconds to NULL."
    )
    return None


def sanitize_models(value: Any) -> tuple[str, ...]:
  """Combines models from a raw usage mapping or a direct model list."""
  single = ()
  if isinstance(value, Mapping):
    if (model := value.get("model")) is not None:
      single = (model,)
    value = value.get("models")
  if value is None:
    value = ()
  elif not isinstance(value, (list, tuple)):
    logger.warning("Degrading non-list telemetry cm_stats.models to [].")
    value = ()
  if len(single) + len(value) > MAX_MODELS_SCAN:
    logger.warning(
        "Truncating oversized telemetry cm_stats.models scan to %d entries.",
        MAX_MODELS_SCAN,
    )
  valid: set[str] = set()
  dropped = 0
  candidates = itertools.chain(single, value)
  for entry in itertools.islice(candidates, MAX_MODELS_SCAN):
    cleaned = safe_model_id_or_none(entry)
    if cleaned is not None:
      valid.add(cleaned)
    else:
      dropped += 1
  if dropped:
    logger.warning(
        "Dropped %d invalid telemetry cm_stats.models entries.", dropped
    )
  ordered = sorted(valid)
  if len(ordered) > MAX_MODELS_COUNT:
    logger.warning(
        "Truncating telemetry cm_stats.models to %d entries.", MAX_MODELS_COUNT
    )
    ordered = ordered[:MAX_MODELS_COUNT]
  return tuple(ordered)


def decode_raw_stats_json(
    raw: bytes | bytearray | str,
) -> Mapping[str, Any] | None:
  """Enforces the pre-parse UTF-8 byte cap and decodes a JSON object."""
  try:
    if len(raw) > MAX_CM_STATS_BYTES or (
        isinstance(raw, str) and len(raw.encode("utf-8")) > MAX_CM_STATS_BYTES
    ):
      logger.warning("Dropping oversized telemetry cm_stats payload.")
      return None
    text = raw if isinstance(raw, str) else raw.decode("utf-8")
    decoded = json.loads(text)
  except (ValueError, RecursionError):
    logger.warning("Dropping unparseable telemetry cm_stats JSON payload.")
    return None
  if not isinstance(decoded, Mapping):
    logger.warning("Dropping non-object telemetry cm_stats JSON payload.")
    return None
  return decoded
