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
"""Fail-open sanitizers for untrusted sandbox (Zone 2) telemetry payloads.

Because the sandbox runs untrusted PR code, engine-reported values
(`cm_version`, `error_code`, and `cm stats --json`) must be byte-bounded,
stripped of unallowlisted keys, and degraded to `None` or empty tuples on
invalid input instead of raising. This prevents compromised sandbox payloads
from leaking code or suppressing outer-host telemetry. For strict outer-host
(Zone 1) checks that raise `ValidationError`, see `validators.py`.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
import json
import logging
from typing import Any

from telemetry import validators


logger = logging.getLogger(__name__)

CM_STATS_INT_FIELDS = (
    "input_tokens",
    "cached_tokens",
    "output_tokens",
    "thought_tokens",
    "total_tokens",
    "total_turns",
    "tool_calls",
)


def _encode_mapping_only(obj: Any) -> Any:
  if isinstance(obj, Mapping):
    return dict(obj)
  raise TypeError(f"Unsupported type: {type(obj).__name__}")


_SIZE_ENCODER = json.JSONEncoder(
    allow_nan=True,
    ensure_ascii=False,
    separators=(",", ":"),
    default=_encode_mapping_only,
)


def sanitize_identifier(value: Any, *, field_name: str) -> str | None:
  """Returns `value` if it is a safe ID, else warns and returns `None`.

  Args:
    value: Untrusted identifier (for example `cm_version` or `error_code`).
    field_name: Field name logged in redacted warnings.

  Returns:
    Validated safe identifier string, or `None` when absent or invalid.
  """
  if value is None:
    return None
  if validators.is_safe_identifier(value):
    return value
  logger.warning(
      "Degrading invalid untrusted telemetry field %s to NULL.", field_name
  )
  return None


def sanitize_cm_stats(
    raw: str | bytes | Mapping[str, Any] | None,
) -> dict[str, Any] | None:
  """Bounds, parses, and sanitizes an untrusted `cm stats --json` payload.

  Enforces `MAX_CM_STATS_BYTES` before JSON parsing, drops lone surrogates,
  oversized integers, circular references, and excessive nesting, merges
  singular `"model"` and plural `"models"`, drops unallowlisted keys, and
  degrades invalid individual fields to `None`.

  Args:
    raw: Raw JSON string/bytes, parsed mapping, or `None`.

  Returns:
    Allowlisted dictionary ready for `CmStats(**parsed)`, or `None` if `raw`
    is missing, oversized, deeply nested, or not a valid JSON object.
  """
  if raw is None:
    return None
  mapping = _decode_stats_mapping(raw)
  if mapping is None:
    return None
  sanitized: dict[str, Any] = {
      "models": _collect_models(mapping),
      "duration_seconds": _sanitize_field(
          mapping,
          "duration_seconds",
          validators.is_valid_non_negative_float,
          _normalize_zero,
      ),
  }
  for name in CM_STATS_INT_FIELDS:
    sanitized[name] = _sanitize_field(
        mapping, name, validators.is_valid_non_negative_int64
    )
  return sanitized


def _normalize_zero(value: int | float) -> float:
  num = float(value)
  return 0.0 if num == 0.0 else num


def _sanitize_field(
    raw: Mapping[str, Any],
    name: str,
    is_valid: Callable[[Any], bool],
    coerce: Callable[[Any], Any] = lambda value: value,
) -> Any:
  val = raw.get(name)
  if val is None:
    return None
  if is_valid(val):
    return coerce(val)
  logger.warning("Degrading invalid telemetry cm_stats.%s to NULL.", name)
  return None


def _parse_json_bytes(raw: bytes, limit: int) -> Any:
  if len(raw) > limit:
    logger.warning("Dropping oversized telemetry cm_stats payload.")
    return None
  try:
    return json.loads(raw.decode("utf-8"))
  except (ValueError, RecursionError):
    logger.warning("Dropping unparseable telemetry cm_stats JSON payload.")
    return None


def _parse_json_str(raw: str, limit: int) -> Any:
  try:
    if len(raw) > limit or len(raw.encode("utf-8")) > limit:
      logger.warning("Dropping oversized telemetry cm_stats payload.")
      return None
    return json.loads(raw)
  except (UnicodeEncodeError, ValueError, RecursionError):
    logger.warning("Dropping unparseable telemetry cm_stats JSON payload.")
    return None


def _exceeds_byte_limit(mapping: Mapping[str, Any], limit: int) -> bool:
  total = 0
  try:
    for chunk in _SIZE_ENCODER.iterencode(mapping):
      if len(chunk) > limit - total:
        return True
      total += len(chunk.encode("utf-8"))
      if total > limit:
        return True
  except (ValueError, TypeError, RecursionError, UnicodeEncodeError):
    return True
  return False


def _decode_stats_mapping(raw: Any) -> Mapping[str, Any] | None:
  limit = validators.MAX_CM_STATS_BYTES
  match raw:
    case bytes():
      decoded = _parse_json_bytes(raw, limit)
    case str():
      decoded = _parse_json_str(raw, limit)
    case Mapping():
      decoded = raw
    case _:
      logger.warning("Dropping non-object telemetry cm_stats payload.")
      return None

  if not isinstance(decoded, Mapping):
    if decoded is not None:
      logger.warning("Dropping non-object telemetry cm_stats JSON payload.")
    return None
  if _exceeds_byte_limit(decoded, limit):
    logger.warning("Dropping oversized or invalid telemetry cm_stats.")
    return None
  return decoded


def _collect_models(raw: Mapping[str, Any]) -> tuple[str, ...]:
  candidates: list[Any] = []
  match raw.get("model"):
    case None:
      pass
    case str() as single:
      candidates.append(single)
    case _:
      logger.warning("Dropping invalid telemetry cm_stats.model field.")

  match raw.get("models"):
    case None:
      pass
    case list() | tuple() as plural:
      candidates.extend(plural)
    case _:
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
